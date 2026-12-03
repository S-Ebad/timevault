import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Self, TypedDict, cast, override


class SnapshotData(TypedDict):
    id: str
    created_at: str
    entries: dict[str, str]
    message: str | None


class Snapshot:
    """A point-in-time view of a directory: which path held which object."""

    id: str
    created_at: datetime
    entries: dict[str, str]  # relative posix path -> object hash
    message: str | None

    def __init__(
        self,
        entries: dict[str, str],
        message: str | None = None,
        created_at: datetime | None = None,
        id: str | None = None,
    ):

        self.created_at = created_at or datetime.now(UTC)
        self.entries = entries
        self.message = message
        self.id = id or self._create_id(self.entries, self.created_at, self.message)

    # creates a SHA-256 hash of entries + created_at + (optionally) message
    @staticmethod
    def _create_id(
        entries: dict[str, str], created_at: datetime, message: str | None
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

    def save(self, directory: Path, tmp_dir: Path) -> Path:
        """Write the snapshot to `directory/<id>.json` and return its path."""
        path = directory / f"{self.id}.json"
        tmp = tmp_dir / f"{self.id}.tmp"

        data: SnapshotData = {
            "id": self.id,
            "created_at": self.created_at.isoformat(),
            "entries": self.entries,
            "message": self.message,
        }

        _ = tmp.write_text(json.dumps(data, indent=4))
        _ = tmp.replace(path)  # atomic: never leaves a half-written snapshot

        return path

    @classmethod
    def load(cls, path: Path) -> Self:
        """Read a snapshot previously written by `save`."""
        data: SnapshotData = cast(SnapshotData, json.loads(path.read_text()))

        return cls(
            entries=data["entries"],
            created_at=datetime.fromisoformat(data["created_at"]),
            id=data["id"],
            message=data["message"],
        )

    @override
    def __repr__(self):
        return f"Snapshot(id={self.id[:8]}, created_at={self.created_at.date()}, message={f"\"{self.message}\"" if self.message else None}, entries={{...}})"
