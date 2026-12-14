import os
from datetime import datetime
from operator import attrgetter
from pathlib import Path
from types import MappingProxyType
from typing import cast

import orjson

from timevault import errors
from timevault.fs import fsync_dir
from timevault.snapshot import Snapshot, SnapshotData


class JsonSnapshotStore:
    """Snapshots as snapshots/<id>.json, plus a LATEST file holding the newest id."""

    _snapshots: Path  # .repo/snapshots
    _temp: Path  # .repo/temp
    _latest: Path  # .repo/LATEST

    def __init__(self, root: Path, temp: Path) -> None:
        self._snapshots = root / "snapshots"
        self._temp = temp
        self._latest = root / "LATEST"

        self._snapshots.mkdir(exist_ok=True)

    def save(self, snapshot: Snapshot) -> None:
        path = self._snapshots / f"{snapshot.id}.json"
        tmp = self._temp / f"{snapshot.id}.tmp"

        data = snapshot.to_data()

        with tmp.open("wb") as file:
            _ = file.write(orjson.dumps(data, option=orjson.OPT_INDENT_2))
            file.flush()

            os.fsync(file.fileno())

        _ = tmp.replace(path)
        fsync_dir(self._snapshots)

        self._set_latest(snapshot.id)

    def get(self, id: str) -> Snapshot | None:
        matches = [p for p in self._snapshots.iterdir() if p.name.startswith(id)]
        if len(matches) > 1:
            raise errors.AmbiguousIdError(f"id '{id}' matches {len(matches)} snapshots")

        match = matches[0] if matches else None
        if match is None:
            return None

        return self._load(match)

    def latest(self) -> Snapshot | None:
        """Gets the latest snapshot

        Returns the Snapshot or None if there are no snapshots"""
        try:
            snapshot_id = self._latest.read_text().strip()

            return self._load(self._snapshots / f"{snapshot_id}.json")

        except FileNotFoundError:
            return self._rebuild_latest()

    def list_snapshots(self) -> list[Snapshot]:
        return sorted(
            map(self._load, self._snapshots.iterdir()), key=attrgetter("created_at")
        )

    @staticmethod
    def _load(path: Path) -> Snapshot:
        data: SnapshotData = cast(SnapshotData, orjson.loads(path.read_text()))

        return Snapshot(
            id=data["id"],
            created_at=datetime.fromisoformat(data["created_at"]),
            entries=MappingProxyType(data["entries"]),
            message=data["message"],
        )

    def _set_latest(self, snapshot_id: str) -> None:
        tmp = self._temp / "LATEST.tmp"

        with tmp.open("w") as f:
            _ = f.write(snapshot_id)
            f.flush()
            os.fsync(f.fileno())

        _ = tmp.replace(self._latest)
        fsync_dir(self._latest.parent)

    def _rebuild_latest(self) -> Snapshot | None:
        """Slow path for repos created before LATEST existed."""
        latest = max(
            map(self._load, self._snapshots.iterdir()),
            key=attrgetter("created_at"),
            default=None,
        )

        if latest is not None:
            self._set_latest(latest.id)
        else:
            # a repo with no snapshots and a stale LATEST will always call "_rebuild_latest".
            # So get rid of the stale LATEST
            self._latest.unlink(missing_ok=True)

        return latest
