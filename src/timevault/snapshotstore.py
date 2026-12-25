import sqlite3
from collections.abc import Generator, Iterable
from contextlib import closing
from itertools import groupby
from pathlib import Path
from typing import NamedTuple, cast

from timevault import errors
from timevault.entry import FileEntryData
from timevault.snapshot import Snapshot

type RawJoinedRow = tuple[
    str, str, str | None, str | None, str | None, int | None, int | None, int | None
]
type RawSnapshotRow = tuple[str, str, str | None]


class SnapshotRow(NamedTuple):
    id: str
    created_at: str
    message: str | None


class JoinedRow(NamedTuple):
    id: str
    created_at: str
    message: str | None

    # the entry columns are nullable: a snapshot with no files joins to one row of NULLs
    path: str | None
    hash: str | None
    size: int | None
    mtime_ns: int | None
    mode: int | None

    @property
    def entry(self) -> tuple[str, FileEntryData] | None:
        """This row's file, or None for a snapshot with no files (the LEFT JOIN gives NULLs)"""
        if (
            self.path is None
            or self.hash is None
            or self.size is None
            or self.mtime_ns is None
            or self.mode is None
        ):
            return None

        return self.path, FileEntryData(
            hash=self.hash, size=self.size, mtime_ns=self.mtime_ns, mode=self.mode
        )

    @property
    def snapshot(self) -> SnapshotRow:
        return SnapshotRow(self.id, self.created_at, self.message)


class SnapshotStore:
    """Where a repository keeps its snapshots: a SQLite database, `index.db`.

    `Repository` only calls `save`, `get`, `latest` and `list_snapshots`, so this
    is the only place that knows snapshots live in SQLite. A store only deals
    with snapshots; file contents (objects) are stored by `Repository` itself.

    Ids passed in are already validated (8-64 lowercase hex) by the caller, so
    the store doesn't check them again.

    Each method opens its own connection and closes it when done, so there is
    nothing for the caller to close.
    """

    _db_path: Path

    def __init__(self, root: Path) -> None:
        """Open `root/index.db`, creating its tables and indexes if they don't exist yet."""

        self._db_path = root / "index.db"

        with self._connect() as conn, conn:
            version: int = cast(int, conn.execute("PRAGMA user_version").fetchone()[0])

            if version == 0:
                _ = conn.execute("PRAGMA user_version = 1")

            _ = conn.execute("""
            CREATE TABLE IF NOT EXISTS snapshots (
                id         TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                message    TEXT
            ) STRICT
            """)

            _ = conn.execute("""
            CREATE TABLE IF NOT EXISTS entries (
                snapshot_id TEXT    NOT NULL REFERENCES snapshots (id) ON DELETE CASCADE,
                path        TEXT    NOT NULL,
                hash        TEXT    NOT NULL,
                size        INTEGER NOT NULL,
                mtime_ns    INTEGER NOT NULL,
                mode        INTEGER NOT NULL,
                PRIMARY KEY (snapshot_id, path)
            ) STRICT
            """)

            _ = conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_snapshots_created ON snapshots (created_at, id)"
            )

            _ = conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_entries_hash ON entries (hash)"
            )

    def _connect(self) -> closing[sqlite3.Connection]:
        """Open a new connection to the database with foreign keys enforced."""

        conn = sqlite3.connect(self._db_path)
        _ = conn.execute("PRAGMA foreign_keys = ON")

        return closing(conn)

    def save(self, snapshot: Snapshot) -> None:
        """Store `snapshot`, with all its entries, in one transaction.

        All or nothing: after a crash the snapshot is either fully saved or not
        there at all, never half-written. Once this returns, it is on disk.
        Saving a snapshot that is already stored keeps one copy.
        """

        with self._connect() as conn, conn:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO snapshots (id, created_at, message) VALUES (?, ?, ?)",
                (snapshot.id, snapshot.created_at.isoformat(), snapshot.message),
            )

            if cursor.rowcount == 0:
                return  # already saved: the id is a hash of the contents, so it's identical

            _ = conn.executemany(
                "INSERT INTO entries (snapshot_id, path, hash, size, mtime_ns, mode) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    (
                        snapshot.id,
                        path,
                        entry.hash,
                        entry.size,
                        entry.mtime_ns,
                        entry.mode,
                    )
                    for path, entry in snapshot.entries.items()
                ),
            )

    def _snapshot_with_fetched_entries(
        self, conn: sqlite3.Connection, row: SnapshotRow
    ) -> Snapshot:
        """Query the entries of the snapshot in `row` and return the complete `Snapshot`.

        Costs one extra query, so use it for a single snapshot. To read many snapshots,
        fetch their entries together and call `_snapshot_from_row` for each.
        """

        rows = cast(
            list[tuple[str, str, int, int, int]],
            conn.execute(
                "SELECT path, hash, size, mtime_ns, mode FROM entries WHERE snapshot_id = ?",
                (row.id,),
            ).fetchall(),
        )

        return self._snapshot_from_row(
            row,
            (
                (path, FileEntryData(hash=h, size=size, mtime_ns=mtime, mode=mode))
                for path, h, size, mtime, mode in rows
            ),
        )

    def _snapshot_from_row(
        self, row: SnapshotRow, entries: Iterable[tuple[str, FileEntryData]]
    ) -> Snapshot:
        """Turn a `snapshots` row and its `(path, entry data)` pairs into a `Snapshot`.

        Runs no queries. Raises `InvalidSnapshotError` if the stored id doesn't match
        the snapshot's contents.
        """

        id, created_at, message = row
        return Snapshot.from_data(
            {
                "id": id,
                "created_at": created_at,
                "entries": dict(entries),
                "message": message,
            }
        )

    def get(self, id: str) -> Snapshot | None:
        """Return the snapshot whose id starts with `id` (a prefix or a full id),
        or `None` if there isn't one.

        Raises `AmbiguousIdError` if more than one snapshot matches.
        """

        with self._connect() as conn:
            rows = cast(
                list[RawSnapshotRow],
                conn.execute(
                    "SELECT id, created_at, message FROM snapshots WHERE id GLOB ? LIMIT 2",
                    (f"{id}*",),
                ).fetchall(),
            )

            if len(rows) > 1:
                raise errors.AmbiguousIdError(
                    f"id '{id}' matches more than one snapshot"
                )

            return (
                None
                if not rows
                else self._snapshot_with_fetched_entries(conn, SnapshotRow(*rows[0]))
            )

    def latest(self) -> Snapshot | None:
        """Return the newest snapshot (by `created_at`), or `None` if there are none.

        Ties are broken by id, the same way `list_snapshots` orders them, so this
        is always the last snapshot `list_snapshots` returns.
        """

        with self._connect() as conn:
            row = cast(
                RawSnapshotRow | None,
                conn.execute(
                    "SELECT id, created_at, message FROM snapshots ORDER BY created_at DESC, id DESC LIMIT 1"
                ).fetchone(),
            )

            return (
                None
                if row is None
                else self._snapshot_with_fetched_entries(conn, SnapshotRow(*row))
            )

    def iter_snapshots(self) -> Generator[Snapshot]:
        """Yield the snapshots with their entries, oldest first, from a single query.

        Unlike `list_snapshots`, it reads rows as the caller asks for them, so only one
        snapshot's entries are held in memory at a time. The connection stays open
        until the loop finishes or the generator is closed. If you stop early, wrap the
        generator in `contextlib.closing` to close the connection right away.

        Nothing calls it yet: `Repository` still uses `list_snapshots`.
        """

        with self._connect() as conn:
            cursor = conn.execute("""
                SELECT
                    s.id,
                    s.created_at,
                    s.message,
                    e.path,
                    e.hash,
                    e.size,
                    e.mtime_ns,
                    e.mode
                FROM snapshots AS s
                LEFT JOIN entries AS e ON e.snapshot_id = s.id
                ORDER BY s.created_at, s.id
            """)

            rows = (JoinedRow(*row) for row in cast(Iterable[RawJoinedRow], cursor))

            for snapshot, group in groupby(rows, key=lambda r: r.snapshot):
                yield self._snapshot_from_row(
                    snapshot,
                    (e for r in group if (e := r.entry) is not None),
                )

    def list_snapshots(self) -> list[Snapshot]:
        """Return every snapshot with its entries, oldest first (by `created_at`,
        then id), using a single query."""
        return list(self.iter_snapshots())
