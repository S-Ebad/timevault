import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Self, TypedDict, override

from timevault import errors


class SnapshotData(TypedDict):
    id: str
    created_at: str
    entries: Mapping[str, str]
    message: str | None


@dataclass(frozen=True, slots=True)
class Snapshot:
    """A point-in-time view of a directory: which path held which object."""

    id: str
    created_at: datetime
    entries: Mapping[str, str] = field(hash=False)  # relative posix path -> object hash
    message: str | None

    @classmethod
    def create(cls, entries: Mapping[str, str], message: str | None = None) -> Self:
        """Make a new snapshot, stamped with the current time and its computed id."""

        created_at = datetime.now(UTC)
        entries = MappingProxyType(dict(entries))  # read-only copy

        return cls(
            cls._create_id(entries, created_at, message), created_at, entries, message
        )

    @classmethod
    def from_data(cls, data: SnapshotData) -> Self:
        created_at = datetime.fromisoformat(data["created_at"])
        entries = MappingProxyType(dict(data["entries"]))

        id = cls._create_id(entries, created_at, data["message"])
        if id != data["id"]:
            raise errors.InvalidSnapshotError(data["id"], id)

        return cls(data["id"], created_at, entries, data["message"])

    # creates a SHA-256 hash of entries + created_at + (optionally) message
    @staticmethod
    def _create_id(
        entries: Mapping[str, str], created_at: datetime, message: str | None
    ) -> str:
        h = hashlib.sha256()

        def update(value: str):
            data: bytes = value.encode("utf-8")
            h.update(len(data).to_bytes(8, "big"))
            h.update(data)

        update(created_at.isoformat())
        update(str(len(entries)))

        for key, value in sorted(entries.items()):
            update(key)
            update(value)

        if message is not None:
            update(message)

        return h.hexdigest()

    def to_data(self) -> SnapshotData:
        return {
            "id": self.id,
            "created_at": self.created_at.isoformat(),
            "entries": dict(self.entries),
            "message": self.message,
        }

    @override
    def __str__(self) -> str:
        when = self.created_at.astimezone().strftime("%Y-%m-%d %H:%M")
        count = len(self.entries)
        files = f"{count} file" if count == 1 else f"{count} files"

        return f"{self.id[:8]}  {when}  {files:>11}  {self.message or '(no message)'}"

    @override
    def __repr__(self):
        return (
            f"Snapshot(id={self.id[:8]!r}, "
            f"created_at={self.created_at.isoformat()!r}, "
            f"message={self.message!r}, "
            f"entries=<{len(self.entries)} files>)"
        )
