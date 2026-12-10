import hashlib
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Self, TypedDict, cast, override

from timevault.fs import fsync_dir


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
    def load(cls, path: Path) -> Self:
        """Read a snapshot previously written by `save`."""
        data: SnapshotData = cast(SnapshotData, json.loads(path.read_text()))

        return cls(
            entries=MappingProxyType(data["entries"]),
            created_at=datetime.fromisoformat(data["created_at"]),
            id=data["id"],
            message=data["message"],
        )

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

    def save(self, directory: Path, tmp_dir: Path) -> None:
        """Write the snapshot to `directory/<id>.json`"""
        path = directory / f"{self.id}.json"
        tmp = tmp_dir / f"{self.id}.tmp"

        data: SnapshotData = {
            "id": self.id,
            "created_at": self.created_at.isoformat(),
            "entries": dict(self.entries),  # MappingProxyType isn't JSON-serializable
            "message": self.message,
        }

        with tmp.open("w", encoding="utf-8") as file:
            json.dump(data, file, separators=(",", ":"))
            file.flush()
            os.fsync(file.fileno())

        _ = tmp.replace(path)  # atomic: never leaves a half-written snapshot
        fsync_dir(directory)

    def data(self) -> SnapshotData:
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
