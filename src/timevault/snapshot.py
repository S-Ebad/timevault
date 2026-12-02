import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Self, TypedDict, cast

# Zero-padded, largest unit first: sorting ids as text sorts them by time.
ID_FORMAT = "%Y-%m-%d_%H-%M-%S-%f"


class SnapshotData(TypedDict):
    id: str
    created_at: str
    entries: dict[str, str]


class Snapshot:
    """A point-in-time view of a directory: which path held which object."""

    id: str
    created_at: datetime
    entries: dict[str, str]  # relative posix path -> object hash

    def __init__(
        self,
        entries: dict[str, str],
        created_at: datetime | None = None,
        id: str | None = None,
    ):

        self.created_at = created_at or datetime.now(UTC)
        self.id = id or self.created_at.strftime(ID_FORMAT)
        self.entries = entries

    def save(self, directory: Path) -> Path:
        """Write the snapshot to `directory/<id>.json` and return its path."""
        path = directory / f"{self.id}.json"
        tmp = path.with_suffix(".tmp")

        data: SnapshotData = {
            "id": self.id,
            "created_at": self.created_at.isoformat(),
            "entries": self.entries,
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
        )
