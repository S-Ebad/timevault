import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Self, TypedDict, override

from timevault import errors
from timevault.entry import FileEntry, FileEntryData


class SnapshotData(TypedDict):
    id: str
    created_at: str
    entries: Mapping[str, FileEntryData]
    message: str | None


@dataclass(frozen=True, slots=True)
class Snapshot:
    """A point-in-time view of a directory: which path held which file, and its metadata."""

    id: str
    created_at: datetime
    # relative posix path -> what was there (content hash, size, mtime, mode)
    entries: Mapping[str, FileEntry] = field(hash=False)
    message: str | None

    @classmethod
    def create(
        cls,
        entries: Mapping[str, FileEntry],
        message: str | None = None,
        *,
        created_at: datetime | None = None,
    ) -> Self:
        """Make a new snapshot with its computed id, stamped with `created_at`
        (default: the current time)."""

        if created_at is None:
            created_at = datetime.now(UTC)

        entries = MappingProxyType(dict(entries))  # read-only copy

        return cls(
            cls._create_id(entries, created_at, message), created_at, entries, message
        )

    @classmethod
    def from_data(cls, data: SnapshotData) -> Self:
        created_at = datetime.fromisoformat(data["created_at"])
        entries = MappingProxyType(
            {p: FileEntry.from_data(e) for p, e in data["entries"].items()}
        )

        id = cls._create_id(entries, created_at, data["message"])
        if id != data["id"]:
            raise errors.InvalidSnapshotError(data["id"], id)

        return cls(data["id"], created_at, entries, data["message"])

    # creates a SHA-256 hash of entries + created_at + (optionally) message
    @staticmethod
    def _create_id(
        entries: Mapping[str, FileEntry], created_at: datetime, message: str | None
    ) -> str:
        h = hashlib.sha256()

        def update(value: str):
            data: bytes = value.encode("utf-8")
            h.update(len(data).to_bytes(8, "big"))
            h.update(data)

        update(created_at.isoformat())
        update(str(len(entries)))

        for path, entry in sorted(entries.items()):
            update(path)
            update(entry.hash)
            update(str(entry.size))
            update(str(entry.mtime_ns))
            update(str(entry.mode))

        if message is not None:
            update(message)

        return h.hexdigest()

    def to_data(self) -> SnapshotData:
        return {
            "id": self.id,
            "created_at": self.created_at.isoformat(),
            "entries": {p: e.to_data() for p, e in self.entries.items()},
            "message": self.message,
        }

    @override
    def __str__(self) -> str:
        when = self.created_at.astimezone().strftime("%Y-%m-%d %H:%M")
        count = len(self.entries)
        noun = "file" if count == 1 else "files"

        return f"{self.id[:8]}  {when}  {count:>5} {noun:<5}  {self.message or '(no message)'}"

    @override
    def __repr__(self):
        return (
            f"Snapshot(id={self.id[:8]!r}, "
            f"created_at={self.created_at.isoformat()!r}, "
            f"message={self.message!r}, "
            f"entries=<{len(self.entries)} files>)"
        )
