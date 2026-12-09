import hashlib
import stat
from pathlib import Path, PurePosixPath
from typing import Self
from uuid import uuid4

from timevault.errors import AmbiguousIdError, CorruptObjectError
from timevault.fs import fsync_dir, fsync_file
from timevault.snapshot import Snapshot

MiB = 1024 * 1024


def copy_and_hash(src: Path, dst: Path) -> str:
    """Copy `src` to `dst` and return the SHA-256 hex digest of its contents.

    Reads and writes in chunks, so large files aren't loaded into memory.
    `dst` is created or overwritten. It is not fsynced, so the caller must
    sync it before relying on it after a crash.
    """

    h = hashlib.sha256()
    buf = bytearray(MiB)
    view = memoryview(buf)

    with src.open("rb") as src_file, dst.open("wb") as dst_file:
        # re use 1MiB buffer rather than allocating a new 1MiB bytes object
        while n := src_file.readinto(buf):
            chunk = view[:n]

            _ = dst_file.write(chunk)
            h.update(chunk)

    return h.hexdigest()


class Repository:
    _path: Path
    _objects: Path
    _temp: Path
    _snapshots: Path
    _exclude: set[str]  # excluded files/dir

    @classmethod
    def create(cls, path: Path) -> Self:
        """Create a repository at `path` and open it"""
        path.mkdir(exist_ok=True)

        repo = cls(path)
        for folder in (repo._objects, repo._temp, repo._snapshots):
            folder.mkdir(exist_ok=True)

        return repo

    def __init__(self, path: Path):
        """Open an existing repository"""
        if not path.is_dir():
            raise FileNotFoundError(f"No repository at {path}")

        self._path = path.resolve()
        self._objects = self._path / "objects"
        self._temp = self._path / "tmp"
        self._snapshots = self._path / "snapshots"
        self._exclude = set()

    @property
    def path(self) -> Path:
        return self._path

    def create_snapshot(self, directory: Path, message: str | None = None) -> Snapshot:
        """Creates and returns a snapshot. It backs up the snapshot before returning it"""
        directory = directory.resolve()
        manifest: dict[str, str] = {}

        errors: list[OSError] = []

        for root, dirs, files in directory.walk():
            dirs[:] = [
                d for d in dirs if d not in self._exclude and root / d != self._path
            ]

            prefix = root.relative_to(directory)

            for name in files:
                if name in self._exclude:  # excluded
                    continue

                src = root / name

                try:
                    st = src.lstat()

                    if not stat.S_ISREG(st.st_mode):
                        # skips symlinks, FIFOs, sockets, devices
                        continue

                    manifest[(prefix / name).as_posix()] = self._store(src)
                except OSError as e:
                    errors.append(e)

        if errors:
            raise ExceptionGroup(f"couldn't read {len(errors)} path(s)", errors)

        # make all new object names durable before a snapshot refers to them
        fsync_dir(self._objects)

        snapshot = Snapshot.create(manifest, message=message)
        snapshot.save(self._snapshots, self._temp)
        return snapshot

    def _store(self, src: Path) -> str:
        """Copy src into the object store and return its content hash"""
        dst = self._temp / uuid4().hex

        try:
            key = copy_and_hash(src, dst)
            target = self._objects / key
            if not target.exists():
                fsync_file(dst)
                _ = dst.replace(target)

        finally:
            dst.unlink(missing_ok=True)

        return key

    def restore(self, snapshot: Snapshot, dest: Path) -> None:
        if dest.exists() and not dest.is_dir():
            raise NotADirectoryError(f"{dest} is not a directory")

        created: set[Path] = set()

        for filename, key in snapshot.entries.items():
            rel = PurePosixPath(filename)

            # paths like "/etc/hosts" or "../../.bashrc" leave the directory and shouldn't be copied.
            # This could be due to corruption or user error
            if rel.is_absolute() or ".." in rel.parts:
                raise ValueError(f"Unsafe path in snapshot: {filename!r}")

            path = dest / rel

            if path.parent not in created:

                path.parent.mkdir(parents=True, exist_ok=True)
                created.add(path.parent)

            self._restore_object(key, path)

    def _restore_object(self, key: str, path: Path) -> None:
        """Copy object `key` to `path`, but only if its contents still match its hash."""
        tmp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        try:
            if copy_and_hash(self._objects / key, tmp) != key:
                raise CorruptObjectError(f"object {key} is corrupt")

            _ = tmp.replace(path)

        finally:
            tmp.unlink(missing_ok=True)

    def verify(self, snapshot: Snapshot | None = None) -> list[str]:
        """Return the hashes of missing or damaged objects in `snapshot` (or all snapshots)."""
        snapshots = [snapshot] if snapshot else self.list_snapshots()
        keys = {key for s in snapshots for key in s.entries.values()}

        bad: list[str] = []
        for key in sorted(keys):

            try:
                with (self._objects / key).open("rb") as f:

                    if hashlib.file_digest(f, "sha256").hexdigest() != key:
                        bad.append(key)

            except FileNotFoundError:
                bad.append(key)

        return bad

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

        for p in self._snapshots.iterdir():
            snapshot = Snapshot.load(p)
            snapshots.append(snapshot)

        return sorted(snapshots, key=lambda snapshot: snapshot.created_at)

    def exclude(self, *names: str) -> None:
        """Exclude any file or directory with these exact names, at any depth (e.g. ".git")"""
        self._exclude.update(names)
