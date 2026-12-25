import hashlib
import os
import re
import stat
from collections import defaultdict
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Self
from uuid import uuid4

from timevault import errors
from timevault.entry import FileEntry
from timevault.fs import fsync_dir, fsync_file
from timevault.snapshot import Snapshot
from timevault.snapshotstore import SnapshotStore
from timevault.status import Changes

MiB = 1024 * 1024
_ID_PATTERN = re.compile(r"[0-9a-f]{8,64}")

_VERSION_FILE = "VERSION"
_FORMAT_VERSION = 1


class ObjectProblem(StrEnum):
    """What `Repository.verify` found wrong with an object."""

    MISSING = "missing"  # no object file with that hash
    DAMAGED = "damaged"  # the contents no longer match the hash
    UNREADABLE = "unreadable"  # it exists but couldn't be read (permissions, I/O error)


@dataclass(frozen=True, slots=True)
class BadObject:
    """One object that failed `verify`, and the snapshot paths that use it."""

    problem: ObjectProblem
    paths: tuple[str, ...]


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


def _digest(path: Path) -> str:
    """SHA-256 hex digest of the file at `path`, read in chunks."""
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


class Repository:
    _path: Path
    _objects: Path
    _temp: Path
    _exclude: set[str]  # excluded files/dir

    _snapshot_store: SnapshotStore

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

        _ = marker.write_text(f"{_FORMAT_VERSION}\n", encoding="utf-8")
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
        self._exclude = set()

        self._snapshot_store = SnapshotStore(self._path)

        for folder in (self._objects, self._temp):
            folder.mkdir(exist_ok=True)

    @property
    def path(self) -> Path:
        return self._path

    def _files(
        self, directory: Path, unreadable: list[OSError]
    ) -> Iterator[tuple[str, Path, os.stat_result]]:
        """Yield (relative posix path, source path, lstat result) for every regular
        file to back up.

        Skips excluded names, the repository itself, symlinks and special files
        (FIFOs, sockets, devices). Files that can't even be looked at are added to
        `unreadable` instead. Raises if `directory` is missing or not a folder; being
        a generator, it only checks once the loop starts.
        """

        if not directory.exists():
            raise errors.SourceNotFoundError(directory)

        if not directory.is_dir():
            raise errors.SourceNotADirectoryError(directory)

        directory = directory.resolve()

        for root, dirs, files in directory.walk():
            dirs[:] = [
                d for d in dirs if d not in self._exclude and root / d != self._path
            ]
            prefix = root.relative_to(directory)

            for name in files:
                if name in self._exclude:
                    continue

                src = root / name

                try:
                    st = src.lstat()
                except OSError as e:
                    unreadable.append(e)
                    continue

                if stat.S_ISREG(st.st_mode):
                    yield (prefix / name).as_posix(), src, st

    def _scan(self, directory: Path) -> dict[str, FileEntry]:
        """{path: entry} of what a backup of `directory` would record, storing nothing."""
        manifest: dict[str, FileEntry] = {}
        unreadable: list[OSError] = []

        for rel, src, st in self._files(directory, unreadable):
            try:
                manifest[rel] = FileEntry.from_stat(_digest(src), st)
            except OSError as e:
                unreadable.append(e)

        if unreadable:
            raise errors.UnreadableFilesError(
                f"couldn't read {len(unreadable)} path(s)", unreadable
            )

        return manifest

    def create_snapshot(self, directory: Path, message: str | None = None) -> Snapshot:
        """Back up `directory` and return its snapshot.

        If nothing changed since the latest snapshot, no new snapshot is saved
        (whatever the message) and the latest one is returned instead.
        """
        manifest: dict[str, FileEntry] = {}
        unreadable: list[OSError] = []

        for rel, src, st in self._files(directory, unreadable):
            try:
                manifest[rel] = FileEntry.from_stat(self._store(src), st)
            except OSError as e:
                unreadable.append(e)

        if unreadable:
            raise errors.UnreadableFilesError(
                f"couldn't read {len(unreadable)} path(s)", unreadable
            )

        # make all new object names durable before a snapshot refers to them
        fsync_dir(self._objects)

        latest = self.latest_snapshot()
        if latest is not None and not Changes.between(latest.entries, manifest):
            return latest

        snapshot = Snapshot.create(manifest, message=message)
        self._snapshot_store.save(snapshot)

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

    @staticmethod
    def _is_empty_dir(path: Path) -> bool:
        with os.scandir(path) as it:
            return next(it, None) is None

    def restore(self, snapshot: Snapshot, dest: Path) -> None:
        dest_exists = dest.exists()
        if dest_exists and not dest.is_dir():
            raise errors.DestinationNotADirectoryError(dest)

        if dest_exists and not self._is_empty_dir(dest):
            raise errors.DestinationNotEmptyError(dest)

        created: set[Path] = set()

        for filename, entry in snapshot.entries.items():
            rel = PurePosixPath(filename)

            # paths like "/etc/hosts" or "../../.bashrc" leave the directory and shouldn't be copied.
            # This could be due to corruption or user error
            if rel.is_absolute() or ".." in rel.parts:
                raise errors.UnsafePathError(rel)

            new_dest = dest / rel

            if new_dest.parent not in created:
                new_dest.parent.mkdir(parents=True, exist_ok=True)
                created.add(new_dest.parent)

            self._restore_object(entry, new_dest)

    def _restore_object(self, entry: FileEntry, path: Path) -> None:
        """Copy `entry`'s object to `path` with its mode and mtime, but only if its
        contents still match its hash."""

        key = entry.hash
        tmp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")

        try:
            try:
                digest = copy_and_hash(self._objects / key, tmp)
            except FileNotFoundError as e:
                raise errors.CorruptObjectError(f"object {key} is missing") from e

            if digest != key:
                raise errors.CorruptObjectError(f"object {key} is corrupted")

            # permission bits only; never restore setuid/setgid/sticky
            os.chmod(tmp, entry.mode & 0o777)
            os.utime(tmp, ns=(entry.mtime_ns, entry.mtime_ns))
            _ = tmp.replace(path)

        finally:
            tmp.unlink(missing_ok=True)

    def verify(self, snapshot: Snapshot | None = None) -> dict[str, BadObject]:
        """Map each missing, damaged or unreadable object's hash to what's wrong
        with it and the paths that use it.

        An empty dict means every object checked out.
        """
        snapshots = [snapshot] if snapshot is not None else self.list_snapshots()

        paths_by_key: defaultdict[str, set[str]] = defaultdict(set)
        for s in snapshots:
            for path, entry in s.entries.items():
                paths_by_key[entry.hash].add(path)

        bad: dict[str, BadObject] = {}
        for key in sorted(paths_by_key):
            problem = self._check_object(key)

            if problem is not None:
                bad[key] = BadObject(problem, tuple(sorted(paths_by_key[key])))

        return bad

    def _check_object(self, key: str) -> ObjectProblem | None:
        """What's wrong with object `key`, or None if its contents match its hash."""
        try:
            digest = _digest(self._objects / key)
        except FileNotFoundError:
            return ObjectProblem.MISSING
        except OSError:
            return ObjectProblem.UNREADABLE

        return None if digest == key else ObjectProblem.DAMAGED

    @staticmethod
    def is_valid_id(id: str) -> bool:
        return _ID_PATTERN.fullmatch(id) is not None

    # get a snapshot from an id prefix
    def get_snapshot(self, id: str) -> Snapshot | None:
        if not self.is_valid_id(id):
            raise errors.InvalidIdError(id)

        return self._snapshot_store.get(id)

    def latest_snapshot(self) -> Snapshot | None:
        """Gets the latest snapshot

        Returns Snapshot or None if there are no snapshots"""

        return self._snapshot_store.latest()

    def list_snapshots(self) -> list[Snapshot]:
        return self._snapshot_store.list_snapshots()

    def status(self, directory: Path, snapshot: Snapshot | None = None) -> Changes:
        """What changed in `directory` since `snapshot` (default: the latest).

        Stores nothing. With no snapshots yet, every file counts as added.
        Raises `UnreadableFilesError` if any file can't be read.
        """
        base = snapshot if snapshot is not None else self.latest_snapshot()
        old: Mapping[str, FileEntry] = base.entries if base is not None else {}

        return Changes.between(old, self._scan(directory))

    def exclude(self, *names: str) -> None:
        """Exclude any file or directory with these exact names, at any depth (e.g. ".git")"""
        self._exclude.update(names)
