import hashlib
import os
import re
import stat
from collections import defaultdict
from operator import attrgetter
from pathlib import Path, PurePosixPath
from typing import Self
from uuid import uuid4

from timevault import errors
from timevault.fs import fsync_dir, fsync_file
from timevault.snapshot import Snapshot

MiB = 1024 * 1024
_ID_PATTERN = re.compile(r"[0-9a-f]{8,64}")

_VERSION_FILE = "VERSION"
_FORMAT_VERSION = 1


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

    _latest: Path  # HEAD

    @staticmethod
    def _is_repo(path: Path) -> bool:
        return (path / _VERSION_FILE).is_file()

    @classmethod
    def create(cls, path: Path) -> Self:
        """Create a repository at `path` and open it"""
        if cls._is_repo(path):
            raise errors.RepositoryExistsError(path)

        if path.exists() and (not path.is_dir() or any(path.iterdir())):
            raise errors.RepositoryNotEmptyError(path)

        path.mkdir(exist_ok=True)
        marker = path / _VERSION_FILE

        _ = marker.write_text(f"{_FORMAT_VERSION}\n")
        fsync_file(marker)
        fsync_dir(path)

        return cls(path)

    def __init__(self, path: Path):
        """Open an existing repository"""
        if not self._is_repo(path):
            raise errors.RepositoryNotFoundError(path)

        self._path = path.resolve()
        self._objects = self._path / "objects"
        self._temp = self._path / "tmp"
        self._snapshots = self._path / "snapshots"
        self._latest = self._path / "LATEST"
        self._exclude = set()

        for folder in (self._objects, self._temp, self._snapshots):
            folder.mkdir(exist_ok=True)

    @property
    def path(self) -> Path:
        return self._path

    def create_snapshot(self, directory: Path, message: str | None = None) -> Snapshot:
        """Creates and returns a snapshot. It backs up the snapshot before returning it"""
        if not directory.exists():
            raise errors.SourceNotFoundError(directory)

        if not directory.is_dir():
            raise errors.SourceNotADirectoryError(directory)

        directory = directory.resolve()
        manifest: dict[str, str] = {}

        unreadable_errors: list[OSError] = []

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
                    unreadable_errors.append(e)

        if unreadable_errors:
            raise errors.UnreadableFilesError(
                f"couldn't read {len(unreadable_errors)} path(s)", unreadable_errors
            )

        # make all new object names durable before a snapshot refers to them
        fsync_dir(self._objects)

        snapshot = Snapshot.create(manifest, message=message)
        snapshot.save(self._snapshots, self._temp)

        self._set_latest(snapshot.id)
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
            raise errors.DestinationNotADirectoryError(dest)

        created: set[Path] = set()

        for filename, key in snapshot.entries.items():
            rel = PurePosixPath(filename)

            # paths like "/etc/hosts" or "../../.bashrc" leave the directory and shouldn't be copied.
            # This could be due to corruption or user error
            if rel.is_absolute() or ".." in rel.parts:
                raise errors.UnsafePathError(rel)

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
                raise errors.CorruptObjectError(f"object {key} is corrupt")

            _ = tmp.replace(path)

        finally:
            tmp.unlink(missing_ok=True)

    def _set_latest(self, snapshot_id: str) -> None:
        tmp = self._temp / "LATEST.tmp"

        with tmp.open("w") as f:
            _ = f.write(snapshot_id)
            f.flush()
            os.fsync(f.fileno())

        _ = tmp.replace(self._latest)
        fsync_dir(self._path)

    def _rebuild_latest(self) -> Snapshot | None:
        """Slow path for repos created before LATEST existed."""
        latest = max(
            map(Snapshot.load, self._snapshots.iterdir()),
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

    def verify(self, snapshot: Snapshot | None = None) -> dict[str, list[str]]:
        """Map each missing or damaged object's hash to the paths that use it.

        An empty dict means every object checked out.
        """
        snapshots = [snapshot] if snapshot is not None else self.list_snapshots()

        users: defaultdict[str, set[str]] = defaultdict(set)
        for s in snapshots:
            for path, key in s.entries.items():
                users[key].add(path)

        bad: dict[str, list[str]] = {}
        for key in sorted(users):
            try:
                with (self._objects / key).open("rb") as f:
                    ok = hashlib.file_digest(f, "sha256").hexdigest() == key

            except OSError:
                ok = False

            if not ok:
                bad[key] = sorted(users[key])

        return bad

    @staticmethod
    def is_valid_id(id: str) -> bool:
        return _ID_PATTERN.fullmatch(id) is not None

    # get a snapshot from an id prefix
    def get_snapshot(self, id: str) -> Snapshot | None:
        if not self.is_valid_id(id):
            raise errors.InvalidIdError(id)

        matches = [p for p in self._snapshots.iterdir() if p.name.startswith(id)]
        if len(matches) > 1:
            raise errors.AmbiguousIdError(f"id '{id}' matches {len(matches)} snapshots")

        return Snapshot.load(matches[0]) if matches else None

    def latest_snapshot(self) -> Snapshot | None:
        """Gets the latest snapshot

        Returns Snapshot or None if there are no snapshots"""
        try:
            snapshot_id = self._latest.read_text().strip()

            return Snapshot.load(
                self._snapshots / f"{snapshot_id}.json"
            )  # if it is stale, it'll throw FileNotFoundError, then _rebuild_latest will be called
        except FileNotFoundError:
            return self._rebuild_latest()

    def list_snapshots(self) -> list[Snapshot]:
        return sorted(
            map(Snapshot.load, self._snapshots.iterdir()),
            key=attrgetter("created_at"),
        )

    def exclude(self, *names: str) -> None:
        """Exclude any file or directory with these exact names, at any depth (e.g. ".git")"""
        self._exclude.update(names)
