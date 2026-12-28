import hashlib
import os
import re
import stat
from collections import defaultdict
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Self
from uuid import uuid4

from timevault import errors
from timevault.badobject import BadObject, ObjectProblem
from timevault.entry import FileEntry
from timevault.fs import fsync_dir, fsync_file, sync_files
from timevault.snapshot import Snapshot
from timevault.snapshotstore import SnapshotStore
from timevault.status import Changes
from timevault.summary import SnapshotSummary

MiB = 1024 * 1024
_ID_PATTERN = re.compile(r"[0-9a-f]{8,64}")

_VERSION_FILE = "VERSION"
_FORMAT_VERSION = 1

# A file modified this close to the start of a backup is read again next time. It has to
# be longer than one tick of the file timestamps (up to 10 ms on Linux). It doesn't fully
# cover FAT, which can round to 2 seconds.
_MTIME_MARGIN = timedelta(seconds=1)

# Shared by every call, because allocating 1 MiB per file is slow. This means
# copy_and_hash must be single-threaded
_copy_buffer = memoryview(bytearray(MiB))


@dataclass(frozen=True, slots=True)
class BackupResult:
    snapshot: Snapshot  # the new one, or the latest if nothing changed
    saved: bool  # False: nothing changed, so no new snapshot was saved


def copy_and_hash(src: Path, dst: Path) -> str:
    """Copy `src` to `dst` and return the SHA-256 hex digest of its contents.

    Reads and writes in chunks, so large files aren't loaded into memory.
    `dst` is created or overwritten. It is not fsynced, so the caller must
    sync it before relying on it after a crash.
    """

    h = hashlib.sha256()

    with src.open("rb") as src_file, dst.open("wb") as dst_file:
        # re use 1MiB buffer rather than allocating a new 1MiB bytes object
        while n := src_file.readinto(_copy_buffer):
            chunk = _copy_buffer[:n]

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
        (FIFOs, sockets, devices). Files and folders that can't be read are added to
        `unreadable` instead, so the caller can refuse to save an incomplete snapshot. Raises if `directory` is missing or not a folder; being
        a generator, it only checks once the loop starts.
        """

        if not directory.exists():
            raise errors.SourceNotFoundError(directory)

        if not directory.is_dir():
            raise errors.SourceNotADirectoryError(directory)

        directory = directory.resolve()

        for root, dirs, files in directory.walk(on_error=unreadable.append):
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

    @staticmethod
    def _reusable(snapshot: Snapshot | None) -> dict[str, FileEntry]:
        """The entries of `snapshot` whose hash can be reused if size and mtime match.

        Leaves out files modified just before or during that backup. File timestamps
        are coarse, so such a file could have been edited again right after it was read
        and still have the same mtime. git does the same ("racy git").
        """
        if snapshot is None:
            return {}

        cutoff = snapshot.created_at - _MTIME_MARGIN
        cutoff_ns = int(cutoff.timestamp() * 1_000_000_000)

        return {p: e for p, e in snapshot.entries.items() if e.mtime_ns < cutoff_ns}

    def _scan(
        self,
        directory: Path,
        hash_file: Callable[[Path], str],
        known: Mapping[str, FileEntry],
    ) -> dict[str, FileEntry]:
        """{path: entry} for every file in `directory`.

        Files whose size and mtime match their entry in `known` reuse its hash; the
        rest go through `hash_file`.
        """

        manifest: dict[str, FileEntry] = {}
        unreadable: list[OSError] = []

        for rel, src, st in self._files(directory, unreadable):
            prev = known.get(rel)

            try:
                if prev is not None and prev.unchanged_since(st):
                    key = prev.hash
                else:
                    key = hash_file(src)

                manifest[rel] = FileEntry.from_stat(key, st)
            except OSError as e:
                unreadable.append(e)

        if unreadable:
            raise errors.UnreadableFilesError(
                f"couldn't read {len(unreadable)} path(s)", unreadable
            )

        return manifest

    def backup(self, directory: Path, message: str | None = None) -> BackupResult:
        """Back up `directory`. If nothing changed since the latest snapshot, none is
        saved and the result holds the latest one, with `saved=False`."""
        # taken before any file is read: `_reusable` relies on it
        started_at = datetime.now(UTC)
        latest = self.latest_snapshot()

        # only reuse a hash if its object is still there, so a missing one is stored again
        stored = set(os.listdir(self._objects))
        known = {
            path: e for path, e in self._reusable(latest).items() if e.hash in stored
        }

        pending: dict[str, Path] = {}

        try:
            manifest = self._scan(
                directory, partial(self._store, pending=pending), known
            )
            self._publish(pending)

        finally:
            for tmp in pending.values():
                tmp.unlink(missing_ok=True)  # only still there if something failed

        if latest is not None and not Changes.between(latest.entries, manifest):
            return BackupResult(latest, saved=False)

        snapshot = Snapshot.create(manifest, message=message, created_at=started_at)
        self._snapshot_store.save(snapshot)

        return BackupResult(snapshot, saved=True)

    def _publish(self, pending: Mapping[str, Path]) -> None:
        """Move the `pending` objects into `objects/`, once their contents are on disk.

        The order matters: later backups trust whatever is in objects/, so a file
        must never appear there before a crash can no longer damage it."""

        sync_files(self._temp, pending.values())

        for key, tmp in pending.items():
            _ = tmp.replace(self._objects / key)

        # make all new object names durable before a snapshot refers to them
        fsync_dir(self._objects)

    def _store(self, src: Path, pending: dict[str, Path]) -> str:
        """Copy src into the object store and return its content hash"""
        tmp = self._temp / uuid4().hex

        try:
            key = copy_and_hash(src, tmp)

            if key not in pending and not (self._objects / key).exists():
                pending[key] = tmp

            else:
                tmp.unlink()

        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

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
        snapshots: Iterable[Snapshot] = (
            (snapshot,) if snapshot is not None else self.iter_snapshots()
        )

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

    def iter_snapshots(self) -> Generator[Snapshot]:
        return self._snapshot_store.iter_snapshots()

    def list_snapshots(self) -> list[Snapshot]:
        return self._snapshot_store.list_snapshots()

    def summaries(self) -> list[SnapshotSummary]:
        """Every snapshot's id, date, message, and file count, oldest first."""
        return self._snapshot_store.summaries()

    def status(self, directory: Path, snapshot: Snapshot | None = None) -> Changes:
        """What changed in `directory` since `snapshot` (default: the latest).

        Stores nothing. With no snapshots yet, every file counts as added.
        Raises `UnreadableFilesError` if any file can't be read.
        """
        base = snapshot if snapshot is not None else self.latest_snapshot()
        old: Mapping[str, FileEntry] = base.entries if base is not None else {}

        manifest = self._scan(directory, _digest, self._reusable(base))
        return Changes.between(old, manifest)

    def exclude(self, *names: str) -> None:
        """Exclude any file or directory with these exact names, at any depth (e.g. ".git")"""
        self._exclude.update(names)
