import hashlib
import shutil
from pathlib import Path
from uuid import uuid4

from timevault.snapshot import Snapshot


def digest(path: Path) -> str:
    h = hashlib.sha256()

    with path.open("rb") as file:

        while chunk := file.read(1048576):
            h.update(chunk)

    return h.hexdigest()


class AmbiguousIdError(ValueError):
    """An id prefix matches more than one snapshot"""


class Repository:
    repository: Path
    objects: Path
    temp: Path

    snapshots: Path

    dir: Path
    exclude: list[str]  # excluded files/dir

    def __init__(self, directory: Path, repo_name: str | None = None):
        """Initialize a repository in that directory"""

        if not directory.is_dir():
            raise NotADirectoryError

        self.repository = directory / (repo_name or ".repository")
        self.objects = self.repository / "objects"
        self.temp = self.repository / "tmp"
        self.snapshots = self.repository / "snapshots"

        self.dir = directory
        self.exclude = [self.repository.name]

        self.repository.mkdir(exist_ok=True)
        self.objects.mkdir(exist_ok=True)
        self.temp.mkdir(exist_ok=True)
        self.snapshots.mkdir(exist_ok=True)

    def create_snapshot(self, message: str | None = None) -> Snapshot:
        """Creates and returns a snapshot. It backs up the snapshot before returning it"""
        manifest: dict[str, str] = {}

        for src in self.dir.rglob("*"):
            if src.is_dir() or self._is_excluded(src) or src.is_symlink():
                continue

            key = digest(src)
            target = self.objects / key

            if not target.exists():

                dst = self.temp / uuid4().hex

                try:
                    _ = shutil.copyfile(src, dst)
                    _ = dst.replace(target)

                finally:
                    dst.unlink(missing_ok=True)

            manifest[src.relative_to(self.dir).as_posix()] = key

        snapshot = Snapshot(manifest, message=message)
        _ = snapshot.save(self.snapshots, self.temp)

        return snapshot

    def restore(self, snapshot: Snapshot, dest: Path) -> None:
        if dest.exists() and not dest.is_dir():
            raise NotADirectoryError

        dest.mkdir(exist_ok=True, parents=True)  # dumps everything to a directory

        for filename, hash in snapshot.entries.items():
            path = dest / filename
            src = self.objects / hash

            path.parent.mkdir(parents=True, exist_ok=True)
            _ = shutil.copyfile(src, path)

    # get a snapshot from an id prefix
    def get_snapshot(self, id: str) -> Snapshot | None:
        if len(id) < 8:
            raise ValueError("id must be at least 8 characters")

        snapshots = [
            snapshot for snapshot in self.list_snapshots() if snapshot.id.startswith(id)
        ]

        if len(snapshots) > 1:
            raise AmbiguousIdError(f"id '{id}' matches {len(snapshots)} snapshots")

        if snapshots:
            return snapshots[0]
        else:
            return None

    def list_snapshots(self) -> list[Snapshot]:
        snapshots: list[Snapshot] = []

        for p in self.snapshots.iterdir():
            snapshot = Snapshot.load(p)
            snapshots.append(snapshot)

        return sorted(snapshots, key=lambda snapshot: snapshot.created_at)

    def _is_excluded(self, path: Path) -> bool:
        if not path.is_relative_to(self.dir):
            return False

        return any(p in path.relative_to(self.dir).parts for p in self.exclude)

    def add_exclude(self, path: str):
        """Add a relative path to exclude from snapshots"""
        self.exclude.append(path)

    def add_excludes(self, paths: list[str]):
        """Add relative paths to exclude from snapshots"""
        self.exclude.extend(paths)
