"""Tests for SnapshotStore: what Repository relies on (save, get, latest, list),
then the SQLite details underneath (the index.db file, its schema, transactions
and connections).

The SQLite tests open index.db directly with `sqlite3` to look inside it.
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

from tests.helpers import entry, make_snapshot
from timevault import snapshot as snapshot_module
from timevault.errors import AmbiguousIdError, UnsupportedDatabaseError
from timevault.snapshot import Snapshot
from timevault.snapshotstore import SnapshotStore


def test_new_store_is_empty(store: SnapshotStore):
    assert store.list_snapshots() == []
    assert store.latest() is None


class TestSaveAndGet:
    def test_get_by_full_id(self, store: SnapshotStore):
        snapshot = make_snapshot()
        store.save(snapshot)
        assert store.get(snapshot.id) == snapshot

    def test_get_by_prefix(self, store: SnapshotStore):
        snapshot = make_snapshot()
        store.save(snapshot)
        assert store.get(snapshot.id[:8]) == snapshot

    def test_round_trip_keeps_every_field(self, store: SnapshotStore):
        snapshot = make_snapshot(
            {"a.txt": "1" * 64, "sub/b.txt": "2" * 64}, message="m"
        )
        store.save(snapshot)

        loaded = store.get(snapshot.id)

        assert loaded is not None
        assert loaded.id == snapshot.id
        assert loaded.created_at == snapshot.created_at
        assert dict(loaded.entries) == dict(snapshot.entries)
        assert loaded.message == "m"

    @pytest.mark.parametrize(
        "message", [None, "", "multi\nline", "ünïcødé ✓", '"quotes"']
    )
    def test_round_trip_message(self, store: SnapshotStore, message: str | None):
        snapshot = make_snapshot(message=message)
        store.save(snapshot)

        loaded = store.get(snapshot.id)

        assert loaded is not None
        assert loaded.message == message

    def test_round_trip_empty_snapshot(self, store: SnapshotStore):
        snapshot = make_snapshot({})
        store.save(snapshot)

        loaded = store.get(snapshot.id)

        assert loaded is not None
        assert len(loaded.entries) == 0

    def test_round_trip_unusual_paths(self, store: SnapshotStore):
        entries = {
            "with space.txt": "1" * 64,
            "ünï/cødé.txt": "2" * 64,
            ".hidden": "3" * 64,
        }
        snapshot = make_snapshot(entries)
        store.save(snapshot)

        loaded = store.get(snapshot.id)

        assert loaded is not None
        assert dict(loaded.entries) == dict(snapshot.entries)

    def test_round_trip_keeps_metadata(self, store: SnapshotStore):
        # a real-looking mtime (bigger than 32 bits) and non-default permissions
        meta = entry("1" * 64, size=123, mtime_ns=1_766_534_400_123_456_789, mode=0o755)
        snapshot = Snapshot.create({"run.sh": meta})
        store.save(snapshot)

        loaded = store.get(snapshot.id)

        assert loaded is not None
        assert loaded.entries["run.sh"] == meta

    def test_loaded_entries_are_read_only(self, store: SnapshotStore):
        snapshot = make_snapshot()
        store.save(snapshot)

        loaded = store.get(snapshot.id)

        assert loaded is not None
        with pytest.raises(TypeError):
            loaded.entries["x"] = "y"  # pyright: ignore[reportIndexIssue]

    def test_get_unknown_id_returns_none(self, store: SnapshotStore):
        store.save(make_snapshot())
        assert store.get("deadbeef") is None

    def test_get_on_empty_store_returns_none(self, store: SnapshotStore):
        assert store.get("deadbeef") is None

    def test_get_picks_the_right_snapshot(self, store: SnapshotStore):
        first = make_snapshot()
        second = make_snapshot()
        store.save(first)
        store.save(second)

        assert store.get(first.id) == first
        assert store.get(second.id) == second

    def test_saving_twice_keeps_one_copy(self, store: SnapshotStore):
        snapshot = make_snapshot()
        store.save(snapshot)
        store.save(snapshot)
        assert store.list_snapshots() == [snapshot]


def test_ambiguous_prefix_raises(store: SnapshotStore):
    # Search for two snapshots whose ids share a first character.
    by_first_char: dict[str, list[str]] = {}
    for _ in range(40):
        snapshot = make_snapshot()
        store.save(snapshot)
        by_first_char.setdefault(snapshot.id[0], []).append(snapshot.id)

    shared = next(c for c, ids in by_first_char.items() if len(ids) > 1)

    with pytest.raises(AmbiguousIdError):
        _ = store.get(shared)


class TestList:
    def test_sorted_oldest_first_regardless_of_save_order(self, store: SnapshotStore):
        old, mid, new = make_snapshot(), make_snapshot(), make_snapshot()
        for snapshot in (mid, new, old):
            store.save(snapshot)

        assert store.list_snapshots() == [old, mid, new]

    def test_lists_every_snapshot(self, store: SnapshotStore):
        snapshots = [make_snapshot() for _ in range(5)]
        for snapshot in snapshots:
            store.save(snapshot)

        assert len(store.list_snapshots()) == 5

    def test_lists_snapshots_with_no_files(self, store: SnapshotStore):
        empty, full = make_snapshot({}), make_snapshot()
        store.save(empty)
        store.save(full)

        assert store.list_snapshots() == [empty, full]


class TestLatest:
    def test_only_snapshot_is_latest(self, store: SnapshotStore):
        snapshot = make_snapshot()
        store.save(snapshot)
        assert store.latest() == snapshot

    def test_latest_is_the_last_saved(self, store: SnapshotStore):
        for _ in range(3):
            store.save(make_snapshot())

        newest = make_snapshot()
        store.save(newest)

        assert store.latest() == newest


# SQLite details


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "index.db"


@pytest.fixture
def db(store: SnapshotStore, db_path: Path) -> Iterator[sqlite3.Connection]:
    """A separate connection to the store's index.db, for looking inside it."""
    _ = store  # the store has to exist first: it creates the file
    with closing(sqlite3.connect(db_path)) as conn:
        yield conn


def count_rows(db: sqlite3.Connection, table: str) -> int:
    (count,) = cast(tuple[int], db.execute(f"SELECT COUNT(*) FROM {table}").fetchone())
    return count


class TestSchema:
    def test_creates_index_db_on_first_open(self, tmp_path: Path, db_path: Path):
        _ = SnapshotStore(tmp_path)
        assert db_path.is_file()

    def test_creates_every_table(self, db: sqlite3.Connection):
        rows = cast(
            list[tuple[str]],
            db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall(),
        )
        assert {name for (name,) in rows} >= {
            "snapshots",
            "entries",
            "snapshot_entries",
        }

    def test_sets_schema_version(self, db: sqlite3.Connection):
        assert db.execute("PRAGMA user_version").fetchone() == (2,)

    def test_tables_reject_values_of_the_wrong_type(self, db: sqlite3.Connection):
        # STRICT tables: TEXT columns don't silently accept a BLOB
        with pytest.raises(sqlite3.IntegrityError):
            _ = db.execute(
                "INSERT INTO snapshots (id, created_at) VALUES (?, ?)", (b"x", "now")
            )

    def test_opening_twice_keeps_data_and_version(self, tmp_path: Path, db_path: Path):
        snapshot = make_snapshot()
        SnapshotStore(tmp_path).save(snapshot)

        reopened = SnapshotStore(tmp_path)

        assert reopened.list_snapshots() == [snapshot]
        with closing(sqlite3.connect(db_path)) as conn:
            assert conn.execute("PRAGMA user_version").fetchone() == (2,)

    @pytest.mark.parametrize("version", [1, 3])
    def test_refuses_another_schema_version(
        self, tmp_path: Path, db_path: Path, version: int
    ):
        with closing(sqlite3.connect(db_path)) as conn:
            _ = conn.execute(f"PRAGMA user_version = {version}")

        with pytest.raises(UnsupportedDatabaseError) as caught:
            _ = SnapshotStore(tmp_path)

        assert caught.value.version == version
        with closing(sqlite3.connect(db_path)) as conn:  # left as it was
            assert conn.execute("PRAGMA user_version").fetchone() == (version,)
            assert count_rows(conn, "sqlite_master") == 0


class TestSave:
    def test_stores_one_entry_row_per_file(
        self, store: SnapshotStore, db: sqlite3.Connection
    ):
        store.save(make_snapshot({"a.txt": "1" * 64, "sub/b.txt": "2" * 64}))

        assert count_rows(db, "snapshots") == 1
        assert count_rows(db, "entries") == 2
        assert count_rows(db, "snapshot_entries") == 2

    def test_snapshots_share_the_entries_that_did_not_change(
        self, store: SnapshotStore, db: sqlite3.Connection
    ):
        first = make_snapshot({"a.txt": "1" * 64, "b.txt": "2" * 64})
        second = make_snapshot({"a.txt": "1" * 64, "b.txt": "3" * 64})
        store.save(first)
        store.save(second)

        assert count_rows(db, "entries") == 3  # a.txt once, b.txt twice
        assert count_rows(db, "snapshot_entries") == 4
        assert store.list_snapshots() == [first, second]

    def test_same_contents_at_two_paths_are_two_entries(
        self, store: SnapshotStore, db: sqlite3.Connection
    ):
        snapshot = make_snapshot({"a.txt": "1" * 64, "copy.txt": "1" * 64})
        store.save(snapshot)

        assert count_rows(db, "entries") == 2
        assert store.latest() == snapshot

    def test_empty_snapshot_stores_no_entry_rows(
        self, store: SnapshotStore, db: sqlite3.Connection
    ):
        store.save(make_snapshot({}))

        assert count_rows(db, "snapshots") == 1
        assert count_rows(db, "entries") == 0

    def test_failed_save_leaves_no_rows(
        self, store: SnapshotStore, db: sqlite3.Connection
    ):
        # fail at the last step, after the snapshot and entry rows are already written
        with db:
            _ = db.execute("""
                CREATE TRIGGER fail_entries BEFORE INSERT ON snapshot_entries
                BEGIN SELECT RAISE(ABORT, 'simulated failure'); END
            """)

        with pytest.raises(sqlite3.IntegrityError, match="simulated failure"):
            store.save(make_snapshot())

        assert count_rows(db, "snapshots") == 0
        assert count_rows(db, "entries") == 0
        assert count_rows(db, "snapshot_entries") == 0
        assert store.list_snapshots() == []


def test_reopening_sees_saved_snapshots(tmp_path: Path):
    first, second = make_snapshot(message="first"), make_snapshot({}, message="second")
    store = SnapshotStore(tmp_path)
    store.save(first)
    store.save(second)

    reopened = SnapshotStore(tmp_path)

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

    store = SnapshotStore(tmp_path)
    for s in snapshots:
        store.save(s)

    listed = store.list_snapshots()
    assert sorted(s.id for s in listed) == sorted(s.id for s in snapshots)
    assert store.latest() == listed[-1]


def test_closes_every_connection(tmp_path: Path):
    """An unclosed sqlite3 connection raises ResourceWarning when it's garbage collected."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)

        store = SnapshotStore(tmp_path)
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
