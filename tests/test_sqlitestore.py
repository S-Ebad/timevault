"""SQLite-specific behaviour: the index.db file, its schema, transactions and connections.

Behaviour every store shares is in test_snapshotstore.py, which runs against this
store too. These tests open index.db directly with `sqlite3` to look inside it.
"""

import gc
import sqlite3
import warnings
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from typing import Self, cast, override

import pytest

from tests.helpers import make_snapshot
from timevault import snapshot as snapshot_module
from timevault.databasestore import SqliteSnapshotStore


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "index.db"


@pytest.fixture
def sqlite_store(tmp_path: Path) -> SqliteSnapshotStore:
    return SqliteSnapshotStore(tmp_path)


@pytest.fixture
def db(
    sqlite_store: SqliteSnapshotStore, db_path: Path
) -> Iterator[sqlite3.Connection]:
    """A separate connection to the store's index.db, for looking inside it."""
    _ = sqlite_store  # the store has to exist first: it creates the file
    with closing(sqlite3.connect(db_path)) as conn:
        yield conn


def count_rows(db: sqlite3.Connection, table: str) -> int:
    (count,) = cast(tuple[int], db.execute(f"SELECT COUNT(*) FROM {table}").fetchone())
    return count


class TestSchema:
    def test_creates_index_db_on_first_open(self, tmp_path: Path, db_path: Path):
        _ = SqliteSnapshotStore(tmp_path)
        assert db_path.is_file()

    def test_creates_both_tables(self, db: sqlite3.Connection):
        rows = cast(
            list[tuple[str]],
            db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall(),
        )
        assert {name for (name,) in rows} >= {"snapshots", "entries"}

    def test_sets_schema_version(self, db: sqlite3.Connection):
        assert db.execute("PRAGMA user_version").fetchone() == (1,)

    def test_tables_reject_values_of_the_wrong_type(self, db: sqlite3.Connection):
        # STRICT tables: TEXT columns don't silently accept a BLOB
        with pytest.raises(sqlite3.IntegrityError):
            _ = db.execute(
                "INSERT INTO snapshots (id, created_at) VALUES (?, ?)", (b"x", "now")
            )

    def test_opening_twice_keeps_data_and_version(self, tmp_path: Path, db_path: Path):
        snapshot = make_snapshot()
        SqliteSnapshotStore(tmp_path).save(snapshot)

        reopened = SqliteSnapshotStore(tmp_path)

        assert reopened.list_snapshots() == [snapshot]
        with closing(sqlite3.connect(db_path)) as conn:
            assert conn.execute("PRAGMA user_version").fetchone() == (1,)


class TestSave:
    def test_stores_one_entry_row_per_file(
        self, sqlite_store: SqliteSnapshotStore, db: sqlite3.Connection
    ):
        sqlite_store.save(make_snapshot({"a.txt": "1" * 64, "sub/b.txt": "2" * 64}))

        assert count_rows(db, "snapshots") == 1
        assert count_rows(db, "entries") == 2

    def test_empty_snapshot_stores_no_entry_rows(
        self, sqlite_store: SqliteSnapshotStore, db: sqlite3.Connection
    ):
        sqlite_store.save(make_snapshot({}))

        assert count_rows(db, "snapshots") == 1
        assert count_rows(db, "entries") == 0

    def test_failed_save_leaves_no_rows(
        self, sqlite_store: SqliteSnapshotStore, db: sqlite3.Connection
    ):
        # make the entries insert fail after the snapshot row is already written
        with db:
            _ = db.execute("""
                CREATE TRIGGER fail_entries BEFORE INSERT ON entries
                BEGIN SELECT RAISE(ABORT, 'simulated failure'); END
            """)

        with pytest.raises(sqlite3.IntegrityError, match="simulated failure"):
            sqlite_store.save(make_snapshot())

        assert count_rows(db, "snapshots") == 0
        assert count_rows(db, "entries") == 0
        assert sqlite_store.list_snapshots() == []


def test_reopening_sees_saved_snapshots(tmp_path: Path):
    first, second = make_snapshot(message="first"), make_snapshot({}, message="second")
    store = SqliteSnapshotStore(tmp_path)
    store.save(first)
    store.save(second)

    reopened = SqliteSnapshotStore(tmp_path)

    assert reopened.list_snapshots() == [first, second]
    assert reopened.get(first.id) == first
    assert reopened.latest() == second


def test_latest_breaks_timestamp_ties_like_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """With equal `created_at`, `latest` is the last snapshot `list_snapshots` returns."""

    class FrozenClock(datetime):
        @classmethod
        @override
        def now(cls, tz: tzinfo | None = None) -> Self:
            return cls(2026, 1, 1, tzinfo=UTC)

    monkeypatch.setattr(snapshot_module, "datetime", FrozenClock)
    snapshots = [make_snapshot({"f.txt": str(i) * 64}) for i in range(5)]
    monkeypatch.undo()
    assert len({s.created_at for s in snapshots}) == 1

    store = SqliteSnapshotStore(tmp_path)
    for s in snapshots:
        store.save(s)

    listed = store.list_snapshots()
    assert sorted(s.id for s in listed) == sorted(s.id for s in snapshots)
    assert store.latest() == listed[-1]


def test_closes_every_connection(tmp_path: Path):
    """An unclosed sqlite3 connection raises ResourceWarning when it's garbage collected."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)

        store = SqliteSnapshotStore(tmp_path)
        snapshot = make_snapshot()
        store.save(snapshot)
        _ = store.get(snapshot.id)
        _ = store.get("deadbeef")
        _ = store.latest()
        _ = store.list_snapshots()

        del store
        _ = gc.collect()

    unclosed = [w for w in caught if issubclass(w.category, ResourceWarning)]
    assert unclosed == []
