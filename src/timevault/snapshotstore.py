from typing import Protocol

from timevault.snapshot import Snapshot


class SnapshotStore(Protocol):
    """Where a repository keeps its snapshots.

    `Repository` only talks to this interface, so it never knows whether
    snapshots live in JSON files or in a database. Every implementation
    (e.g. `JsonStore`, `SqliteStore`) must behave the same way from the
    outside. A store only deals with snapshots; file contents (objects)
    are stored by `Repository` itself.

    Ids passed in are already validated (8-64 lowercase hex) by the caller,
    so stores don't need to check them again.
    """

    def save(self, snapshot: Snapshot) -> None:
        """Store `snapshot` and make it the latest one.

        All or nothing: after a crash the snapshot is either fully saved or
        not there at all, never half-written. Once this returns, the snapshot
        is on disk.
        """
        ...

    def get(self, id: str) -> Snapshot | None:
        """Find the snapshot whose id starts with `id` (a prefix or a full id).

        Returns None if nothing matches. Raises `AmbiguousIdError` if more
        than one snapshot matches.
        """
        ...

    def latest(self) -> Snapshot | None:
        """Return the most recently saved snapshot, or None if there are none."""
        ...

    def list_snapshots(self) -> list[Snapshot]:
        """Return every snapshot, oldest first (sorted by `created_at`)."""
        ...
