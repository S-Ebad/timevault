"""Tests for Repository: creating/opening, backup, restore, verify and lookups."""

import hashlib
import os
import stat
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tests.helpers import entry, read_tree
from timevault import errors
from timevault.badobject import BadObject, ObjectProblem
from timevault.repository import MiB, Repository, copy_and_hash
from timevault.snapshot import Snapshot

# chmod can't make a file unreadable for root, and Windows ignores it
needs_permissions = pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="needs a non-root POSIX user to make files unreadable",
)


skip_on_windows = pytest.mark.skipif(
    sys.platform == "win32", reason="Windows ignores chmod"
)


def mode(path: Path) -> int:
    """The permission bits of `path`, e.g. 0o644."""
    return stat.S_IMODE(path.stat().st_mode)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def edit_keeping_mtime(path: Path) -> None:
    """Change a file's contents but not its size or mtime, like an edit that lands
    within the same timestamp tick."""
    st = path.stat()
    _ = path.write_bytes(path.read_bytes().swapcase())
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))


def age(path: Path) -> None:
    """Set a file's mtime to an hour ago, so its size and mtime are trusted."""
    hour_ago = time.time_ns() - 3600 * 1_000_000_000
    os.utime(path, ns=(hour_ago, hour_ago))


def damage(path: Path) -> None:
    """Overwrite a stored object with different contents."""
    path.chmod(0o644)
    _ = path.write_bytes(b"damaged")


class TestCopyAndHash:
    @pytest.mark.parametrize(
        "size",
        [0, 1, MiB - 1, MiB, MiB + 1, 3 * MiB],
        ids=[
            "empty",
            "1 byte",
            "just under buffer",
            "exactly buffer",
            "just over buffer",
            "several buffers",
        ],
    )
    def test_copies_and_hashes(self, tmp_path: Path, size: int):
        data = os.urandom(size)
        src, dst = tmp_path / "src", tmp_path / "dst"
        _ = src.write_bytes(data)

        digest = copy_and_hash(src, dst)

        assert digest == sha256(data)
        assert dst.read_bytes() == data

    def test_overwrites_destination(self, tmp_path: Path):
        src, dst = tmp_path / "src", tmp_path / "dst"
        _ = src.write_bytes(b"new")
        _ = dst.write_bytes(b"old and longer")

        _ = copy_and_hash(src, dst)

        assert dst.read_bytes() == b"new"

    def test_missing_source_raises(self, tmp_path: Path):
        with pytest.raises(FileNotFoundError):
            _ = copy_and_hash(tmp_path / "missing", tmp_path / "dst")


class TestCreate:
    def test_new_folder(self, tmp_path: Path):
        repo = Repository.create(tmp_path / "repo")

        assert repo.path == (tmp_path / "repo").resolve()
        assert (tmp_path / "repo" / "VERSION").read_text(encoding="utf-8") == "1\n"

    def test_existing_empty_folder(self, tmp_path: Path):
        (tmp_path / "repo").mkdir()
        _ = Repository.create(tmp_path / "repo")
        assert (tmp_path / "repo" / "VERSION").is_file()

    def test_creates_layout(self, tmp_path: Path):
        _ = Repository.create(tmp_path / "repo")
        for folder in ("objects", "tmp"):
            assert (tmp_path / "repo" / folder).is_dir()
        assert (tmp_path / "repo" / "index.db").is_file()

    def test_twice_raises(self, tmp_path: Path):
        _ = Repository.create(tmp_path / "repo")
        with pytest.raises(errors.RepositoryExistsError):
            _ = Repository.create(tmp_path / "repo")

    def test_non_empty_folder_raises(self, tmp_path: Path):
        (tmp_path / "repo").mkdir()
        _ = (tmp_path / "repo" / "notes.txt").write_text("mine", encoding="utf-8")

        with pytest.raises(errors.RepositoryNotEmptyError):
            _ = Repository.create(tmp_path / "repo")

        assert (tmp_path / "repo" / "notes.txt").read_text(
            encoding="utf-8"
        ) == "mine"  # untouched

    def test_on_a_file_raises(self, tmp_path: Path):
        _ = (tmp_path / "repo").write_text("a file", encoding="utf-8")
        with pytest.raises(errors.RepositoryNotEmptyError):
            _ = Repository.create(tmp_path / "repo")


class TestOpen:
    def test_existing_repo(self, repo: Repository):
        assert Repository(repo.path).path == repo.path

    def test_missing_folder_raises(self, tmp_path: Path):
        with pytest.raises(errors.RepositoryNotFoundError):
            _ = Repository(tmp_path / "nope")

    def test_folder_without_version_raises(self, tmp_path: Path):
        with pytest.raises(errors.RepositoryNotFoundError):
            _ = Repository(tmp_path)

    def test_recreates_missing_folders(self, repo: Repository):
        for folder in ("objects", "tmp"):
            (repo.path / folder).rmdir()

        _ = Repository(repo.path)

        for folder in ("objects", "tmp"):
            assert (repo.path / folder).is_dir()


class TestBackup:
    def test_records_every_file(self, repo: Repository, source: Path):
        snapshot = repo.backup(source).snapshot
        assert set(snapshot.entries) == set(read_tree(source))

    def test_entries_point_at_content_hashes(self, repo: Repository, source: Path):
        snapshot = repo.backup(source).snapshot
        for path, e in snapshot.entries.items():
            assert e.hash == sha256((source / path).read_bytes())

    def test_objects_hold_file_contents(self, repo: Repository, source: Path):
        snapshot = repo.backup(source).snapshot
        for path, e in snapshot.entries.items():
            assert (repo.path / "objects" / e.hash).read_bytes() == (
                source / path
            ).read_bytes()

    def test_paths_are_relative_posix(self, repo: Repository, source: Path):
        snapshot = repo.backup(source).snapshot
        assert "sub/deeper/c.txt" in snapshot.entries
        assert all(not p.startswith("/") and "\\" not in p for p in snapshot.entries)

    def test_identical_files_share_one_object(self, repo: Repository, source: Path):
        snapshot = repo.backup(source).snapshot

        assert (
            snapshot.entries["dup1.txt"].hash == snapshot.entries["sub/dup2.txt"].hash
        )
        assert len(list((repo.path / "objects").iterdir())) == len(
            {e.hash for e in snapshot.entries.values()}
        )

    def test_unchanged_backup_stores_no_new_objects(
        self, repo: Repository, source: Path
    ):
        _ = repo.backup(source)
        before = set((repo.path / "objects").iterdir())

        _ = repo.backup(source)

        assert set((repo.path / "objects").iterdir()) == before

    def test_unchanged_backup_saves_no_snapshot(self, repo: Repository, source: Path):
        first = repo.backup(source)
        second = repo.backup(source, message="ignored")

        assert first.saved
        assert not second.saved
        assert second.snapshot == first.snapshot
        assert repo.list_snapshots() == [first.snapshot]

    def test_first_backup_of_an_empty_folder_is_saved(
        self, repo: Repository, tmp_path: Path
    ):
        (tmp_path / "empty").mkdir()
        result = repo.backup(tmp_path / "empty")

        assert result.saved
        assert repo.list_snapshots() == [result.snapshot]

    @pytest.mark.parametrize("change", ["add", "edit", "remove"])
    def test_any_change_saves_a_snapshot(
        self, repo: Repository, source: Path, change: str
    ):
        first = repo.backup(source).snapshot
        match change:
            case "add":
                _ = (source / "new.txt").write_text("new\n", encoding="utf-8")
            case "edit":
                _ = (source / "a.txt").write_text("edited\n", encoding="utf-8")
            case _:
                (source / "a.txt").unlink()

        second = repo.backup(source)

        assert second.saved
        assert second.snapshot != first
        assert repo.list_snapshots() == [first, second.snapshot]

    @skip_on_windows
    def test_new_permissions_save_a_snapshot(self, repo: Repository, source: Path):
        first = repo.backup(source).snapshot
        (source / "a.txt").chmod(0o755)

        second = repo.backup(source).snapshot

        assert second.entries["a.txt"].mode == 0o755
        assert repo.list_snapshots() == [first, second]

    def test_new_mtime_alone_saves_nothing(self, repo: Repository, source: Path):
        first = repo.backup(source).snapshot
        os.utime(source / "a.txt", ns=(0, 0))

        assert repo.backup(source).snapshot == first
        assert repo.list_snapshots() == [first]

    def test_entries_record_size_mtime_and_permissions(
        self, repo: Repository, source: Path
    ):
        st = (source / "a.txt").stat()
        e = repo.backup(source).snapshot.entries["a.txt"]

        assert (e.size, e.mtime_ns, e.mode) == (
            st.st_size,
            st.st_mtime_ns,
            stat.S_IMODE(st.st_mode),
        )

    def test_changed_file_gets_new_object(self, repo: Repository, source: Path):
        first = repo.backup(source).snapshot
        _ = (source / "a.txt").write_text("changed\n", encoding="utf-8")

        second = repo.backup(source).snapshot

        assert first.entries["a.txt"].hash != second.entries["a.txt"].hash
        assert first.entries["sub/b.txt"].hash == second.entries["sub/b.txt"].hash

    def test_message_is_kept(self, repo: Repository, source: Path):
        assert repo.backup(source, message="nightly").snapshot.message == "nightly"

    def test_empty_folder(self, repo: Repository, tmp_path: Path):
        (tmp_path / "empty").mkdir()
        assert len(repo.backup(tmp_path / "empty").snapshot.entries) == 0

    def test_empty_folders_are_not_recorded(self, repo: Repository, source: Path):
        (source / "nothing_here").mkdir()
        snapshot = repo.backup(source).snapshot
        assert not any(p.startswith("nothing_here") for p in snapshot.entries)

    def test_unusual_file_names(self, repo: Repository, tmp_path: Path):
        src = tmp_path / "src"
        src.mkdir()
        names = ["with space.txt", "ünïcødé.txt", ".hidden", "no_extension"]
        for name in names:
            _ = (src / name).write_text(name, encoding="utf-8")

        assert set(repo.backup(src).snapshot.entries) == set(names)

    def test_becomes_latest(self, repo: Repository, source: Path):
        snapshot = repo.backup(source).snapshot
        assert repo.latest_snapshot() == snapshot

    def test_leaves_no_temp_files(self, repo: Repository, source: Path):
        _ = repo.backup(source)
        assert list((repo.path / "tmp").iterdir()) == []

    def test_missing_source_raises(self, repo: Repository, tmp_path: Path):
        with pytest.raises(errors.SourceNotFoundError):
            _ = repo.backup(tmp_path / "missing")

    def test_file_as_source_raises(self, repo: Repository, tmp_path: Path):
        _ = (tmp_path / "file.txt").write_text("x", encoding="utf-8")
        with pytest.raises(errors.SourceNotADirectoryError):
            _ = repo.backup(tmp_path / "file.txt")

    def test_failed_backup_saves_no_snapshot(self, repo: Repository, tmp_path: Path):
        with pytest.raises(errors.SourceNotFoundError):
            _ = repo.backup(tmp_path / "missing")
        assert repo.list_snapshots() == []

    def test_skips_the_repository_itself(self, tmp_path: Path):
        # backing up a folder that contains its own repository must not back up the repository
        _ = (tmp_path / "file.txt").write_text("x", encoding="utf-8")
        repo = Repository.create(tmp_path / ".repo")

        snapshot = repo.backup(tmp_path).snapshot

        assert set(snapshot.entries) == {"file.txt"}

    @pytest.mark.skipif(
        sys.platform == "win32", reason="symlinks need extra rights on Windows"
    )
    def test_skips_symlinks(self, repo: Repository, source: Path):
        (source / "link.txt").symlink_to(source / "a.txt")
        (source / "link_dir").symlink_to(source / "sub", target_is_directory=True)

        snapshot = repo.backup(source).snapshot

        assert "link.txt" not in snapshot.entries
        assert not any(p.startswith("link_dir") for p in snapshot.entries)

    @needs_permissions
    def test_unreadable_files_are_all_reported(self, repo: Repository, source: Path):
        for name in ("a.txt", "sub/b.txt"):
            (source / name).chmod(0)

        try:
            with pytest.raises(errors.UnreadableFilesError) as caught:
                _ = repo.backup(source)
        finally:
            for name in ("a.txt", "sub/b.txt"):
                (source / name).chmod(0o644)  # so pytest can delete tmp_path

        assert len(caught.value.exceptions) == 2
        assert repo.list_snapshots() == []  # no partial snapshot

    @needs_permissions
    def test_unreadable_folder_is_reported(self, repo: Repository, source: Path):
        # before, the walk skipped it silently and its files were just missing
        (source / "sub").chmod(0)

        try:
            with pytest.raises(errors.UnreadableFilesError) as caught:
                _ = repo.backup(source)
        finally:
            (source / "sub").chmod(0o755)  # so pytest can delete tmp_path

        [error] = caught.value.exceptions
        assert isinstance(error, PermissionError)
        filename: object = error.filename  # pyright: ignore[reportAny]
        assert filename == str(source / "sub")
        assert repo.list_snapshots() == []  # no partial snapshot

    @needs_permissions
    def test_excluded_unreadable_folder_is_not_reported(
        self, repo: Repository, source: Path
    ):
        # excluded folders are never opened, so they can't fail
        repo.exclude("sub")
        (source / "sub").chmod(0)

        try:
            snapshot = repo.backup(source).snapshot
        finally:
            (source / "sub").chmod(0o755)

        assert not any(p.startswith("sub/") for p in snapshot.entries)


class TestUnchangedFiles:
    """Files whose size and mtime match the snapshot aren't read again, unless they
    were modified too close to that backup for the mtime to be trusted."""

    def test_old_file_is_not_read_again(self, repo: Repository, source: Path):
        age(source / "a.txt")
        _ = repo.backup(source)
        edit_keeping_mtime(source / "a.txt")

        # the edit goes unnoticed, which shows that neither of them read the file
        assert not repo.status(source)
        assert not repo.backup(source).saved

    def test_recently_modified_file_is_read_again(self, repo: Repository, source: Path):
        os.utime(source / "a.txt")
        _ = repo.backup(source)
        edit_keeping_mtime(source / "a.txt")

        assert repo.status(source).changed == {"a.txt"}
        result = repo.backup(source)
        assert result.saved
        assert result.snapshot.entries["a.txt"].hash == sha256(b"HELLO\n")

    def test_new_mtime_is_read_again(self, repo: Repository, source: Path):
        age(source / "a.txt")
        _ = repo.backup(source)
        _ = (source / "a.txt").write_bytes(b"HELLO\n")  # same size

        assert repo.status(source).changed == {"a.txt"}
        assert repo.backup(source).saved

    def test_missing_object_is_stored_again(self, repo: Repository, source: Path):
        age(source / "a.txt")
        key = repo.backup(source).snapshot.entries["a.txt"].hash
        (repo.path / "objects" / key).unlink()

        assert not repo.backup(source).saved
        assert repo.verify() == {}

    def test_snapshot_is_dated_before_its_files_are_read(
        self, repo: Repository, source: Path, monkeypatch: pytest.MonkeyPatch
    ):
        # a date from the end of a long backup would make files edited during it look old
        walked: list[datetime] = []
        walk = Path.walk

        def spy(self: Path, *args: Any, **kwargs: Any):  # pyright: ignore[reportExplicitAny, reportAny]
            walked.append(datetime.now(UTC))
            return walk(self, *args, **kwargs)  # pyright: ignore[reportAny]

        monkeypatch.setattr(Path, "walk", spy)

        assert repo.backup(source).snapshot.created_at <= walked[0]


class TestExclude:
    def test_excludes_a_folder(self, repo: Repository, source: Path):
        repo.exclude(".git")
        snapshot = repo.backup(source).snapshot
        assert not any(p.startswith(".git/") for p in snapshot.entries)

    def test_excludes_a_file(self, repo: Repository, source: Path):
        repo.exclude("a.txt")
        assert "a.txt" not in repo.backup(source).snapshot.entries

    def test_excludes_at_any_depth(self, repo: Repository, source: Path):
        repo.exclude("c.txt", "deeper")
        _ = (source / "c.txt").write_text("top", encoding="utf-8")

        snapshot = repo.backup(source).snapshot

        assert "c.txt" not in snapshot.entries
        assert not any("deeper" in p for p in snapshot.entries)

    def test_several_names(self, repo: Repository, source: Path):
        repo.exclude(".git", "sub")
        snapshot = repo.backup(source).snapshot
        assert set(snapshot.entries) == {"a.txt", "empty.txt", "dup1.txt"}

    def test_needs_an_exact_name(self, repo: Repository, source: Path):
        repo.exclude("a", ".tx", "*.txt", "sub/b.txt")  # none of these is a whole name
        snapshot = repo.backup(source).snapshot
        assert set(snapshot.entries) == set(read_tree(source))

    def test_is_case_sensitive(self, repo: Repository, source: Path):
        repo.exclude("A.TXT")
        assert "a.txt" in repo.backup(source).snapshot.entries

    def test_name_not_present_is_harmless(self, repo: Repository, source: Path):
        repo.exclude("does-not-exist")
        assert set(repo.backup(source).snapshot.entries) == set(read_tree(source))


class TestStatus:
    def test_empty_repo_counts_every_file_as_added(
        self, repo: Repository, source: Path
    ):
        changes = repo.status(source)

        assert changes.added == set(read_tree(source))
        assert not changes.changed
        assert not changes.removed

    def test_no_changes_after_backup(self, repo: Repository, source: Path):
        _ = repo.backup(source)
        assert not repo.status(source)

    def test_each_kind_of_change(self, repo: Repository, source: Path):
        _ = repo.backup(source)
        _ = (source / "a.txt").write_text("changed\n", encoding="utf-8")
        _ = (source / "new.txt").write_text("new\n", encoding="utf-8")
        (source / "sub" / "b.txt").unlink()

        changes = repo.status(source)

        assert changes.added == {"new.txt"}
        assert changes.changed == {"a.txt"}
        assert changes.removed == {"sub/b.txt"}

    def test_moved_file_is_removed_and_added(self, repo: Repository, source: Path):
        _ = repo.backup(source)
        _ = (source / "a.txt").rename(source / "sub" / "a.txt")

        changes = repo.status(source)

        assert changes.removed == {"a.txt"}
        assert changes.added == {"sub/a.txt"}

    def test_against_an_older_snapshot(self, repo: Repository, source: Path):
        first = repo.backup(source).snapshot
        _ = (source / "new.txt").write_text("new\n", encoding="utf-8")
        _ = repo.backup(source)

        assert not repo.status(source)
        assert repo.status(source, first).added == {"new.txt"}

    def test_honours_excludes(self, repo: Repository, source: Path):
        repo.exclude(".git")
        _ = repo.backup(source)
        _ = (source / ".git" / "index").write_text("x", encoding="utf-8")

        assert not repo.status(source)

    def test_stores_nothing(self, repo: Repository, source: Path):
        _ = repo.status(source)

        assert list((repo.path / "objects").iterdir()) == []
        assert repo.list_snapshots() == []

    def test_missing_source_raises(self, repo: Repository, tmp_path: Path):
        with pytest.raises(errors.SourceNotFoundError):
            _ = repo.status(tmp_path / "missing")

    @needs_permissions
    def test_unreadable_file_raises(self, repo: Repository, source: Path):
        (source / "a.txt").chmod(0)
        try:
            with pytest.raises(errors.UnreadableFilesError):
                _ = repo.status(source)
        finally:
            (source / "a.txt").chmod(0o644)

    @needs_permissions
    def test_unreadable_folder_raises(self, repo: Repository, source: Path):
        (source / "sub").chmod(0)
        try:
            with pytest.raises(errors.UnreadableFilesError):
                _ = repo.status(source)
        finally:
            (source / "sub").chmod(0o755)

    def test_backup_saves_nothing_when_status_is_clean(
        self, repo: Repository, source: Path
    ):
        first = repo.backup(source).snapshot
        assert not repo.status(source)

        assert repo.backup(source).snapshot == first
        assert repo.list_snapshots() == [first]


class TestRestore:
    def test_round_trip(self, repo: Repository, source: Path, tmp_path: Path):
        snapshot = repo.backup(source).snapshot

        repo.restore(snapshot, tmp_path / "out")

        assert read_tree(tmp_path / "out") == read_tree(source)

    def test_file_ending_in_ctrl_z(
        self, repo: Repository, source: Path, tmp_path: Path
    ):
        """Windows used to drop the last byte of the stored copy."""
        _ = (source / "ctrl-z.bin").write_bytes(b"data\x1a")

        snapshot = repo.backup(source).snapshot
        assert repo.verify() == {}

        repo.restore(snapshot, tmp_path / "out")
        assert (tmp_path / "out/ctrl-z.bin").read_bytes() == b"data\x1a"

    def test_keeps_modification_times(
        self, repo: Repository, source: Path, tmp_path: Path
    ):
        os.utime(source / "a.txt", ns=(0, 1_000_000_000))  # 1970, so it can't be "now"

        repo.restore(repo.backup(source).snapshot, tmp_path / "out")

        for path in read_tree(source):
            original, restored = source / path, tmp_path / "out" / path
            assert restored.stat().st_mtime_ns == original.stat().st_mtime_ns

    @skip_on_windows
    def test_keeps_permissions(self, repo: Repository, source: Path, tmp_path: Path):
        (source / "a.txt").chmod(0o755)
        (source / "sub/b.txt").chmod(0o600)

        repo.restore(repo.backup(source).snapshot, tmp_path / "out")

        assert mode(tmp_path / "out/a.txt") == 0o755
        assert mode(tmp_path / "out/sub/b.txt") == 0o600

    @skip_on_windows
    def test_read_only_file(self, repo: Repository, source: Path, tmp_path: Path):
        # the mode must be set after the contents are written, or the write fails
        (source / "a.txt").chmod(0o444)

        repo.restore(repo.backup(source).snapshot, tmp_path / "out")

        assert (tmp_path / "out/a.txt").read_text(encoding="utf-8") == "hello\n"
        assert mode(tmp_path / "out/a.txt") == 0o444

    @skip_on_windows
    def test_duplicates_keep_their_own_permissions(
        self, repo: Repository, source: Path, tmp_path: Path
    ):
        # same contents, so one shared object, but the metadata belongs to each path
        (source / "dup1.txt").chmod(0o644)
        (source / "sub/dup2.txt").chmod(0o755)

        repo.restore(repo.backup(source).snapshot, tmp_path / "out")

        assert mode(tmp_path / "out/dup1.txt") == 0o644
        assert mode(tmp_path / "out/sub/dup2.txt") == 0o755

    @skip_on_windows
    def test_setuid_setgid_and_sticky_are_not_restored(
        self, repo: Repository, source: Path, tmp_path: Path
    ):
        key = repo.backup(source).snapshot.entries["a.txt"].hash
        snapshot = Snapshot.create({"a.txt": entry(key, mode=0o7755)})

        repo.restore(snapshot, tmp_path / "out")

        assert mode(tmp_path / "out/a.txt") == 0o755

    def test_older_snapshot(self, repo: Repository, source: Path, tmp_path: Path):
        first = repo.backup(source).snapshot
        _ = (source / "a.txt").write_text("changed\n", encoding="utf-8")
        _ = repo.backup(source)

        repo.restore(first, tmp_path / "out")

        assert (tmp_path / "out" / "a.txt").read_text(encoding="utf-8") == "hello\n"

    def test_large_file(self, repo: Repository, tmp_path: Path):
        src = tmp_path / "src"
        src.mkdir()
        data = os.urandom(2 * MiB + 123)
        _ = (src / "big.bin").write_bytes(data)

        repo.restore(repo.backup(src).snapshot, tmp_path / "out")

        assert (tmp_path / "out" / "big.bin").read_bytes() == data

    def test_leaves_no_temp_files(self, repo: Repository, source: Path, tmp_path: Path):
        repo.restore(repo.backup(source).snapshot, tmp_path / "out")
        assert not any(p.name.endswith(".tmp") for p in (tmp_path / "out").rglob("*"))

    def test_into_a_file_raises(self, repo: Repository, source: Path, tmp_path: Path):
        _ = (tmp_path / "out").write_text("a file", encoding="utf-8")
        with pytest.raises(errors.DestinationNotADirectoryError):
            repo.restore(repo.backup(source).snapshot, tmp_path / "out")

    def test_into_existing_empty_folder(
        self, repo: Repository, source: Path, tmp_path: Path
    ):
        (tmp_path / "out").mkdir()

        repo.restore(repo.backup(source).snapshot, tmp_path / "out")

        assert read_tree(tmp_path / "out") == read_tree(source)

    def test_into_non_empty_folder_raises(
        self, repo: Repository, source: Path, tmp_path: Path
    ):
        out = tmp_path / "out"
        out.mkdir()
        _ = (out / "a.txt").write_text("mine", encoding="utf-8")

        with pytest.raises(errors.DestinationNotEmptyError):
            repo.restore(repo.backup(source).snapshot, out)

        assert read_tree(out) == {"a.txt": b"mine"}  # nothing written or overwritten

    def test_folder_with_only_a_hidden_file_is_not_empty(
        self, repo: Repository, source: Path, tmp_path: Path
    ):
        out = tmp_path / "out"
        out.mkdir()
        _ = (out / ".hidden").write_text("", encoding="utf-8")

        with pytest.raises(errors.DestinationNotEmptyError):
            repo.restore(repo.backup(source).snapshot, out)

    def test_folder_with_only_an_empty_folder_is_not_empty(
        self, repo: Repository, source: Path, tmp_path: Path
    ):
        (tmp_path / "out" / "sub").mkdir(parents=True)

        with pytest.raises(errors.DestinationNotEmptyError):
            repo.restore(repo.backup(source).snapshot, tmp_path / "out")

    def test_damaged_object_leaves_no_temp_files(
        self, repo: Repository, source: Path, tmp_path: Path
    ):
        snapshot = repo.backup(source).snapshot
        damage(repo.path / "objects" / snapshot.entries["a.txt"].hash)

        with pytest.raises(errors.CorruptObjectError):
            repo.restore(snapshot, tmp_path / "out")

        assert not any(p.name.endswith(".tmp") for p in (tmp_path / "out").rglob("*"))

    def test_damaged_object_raises(
        self, repo: Repository, source: Path, tmp_path: Path
    ):
        snapshot = repo.backup(source).snapshot
        damage(repo.path / "objects" / snapshot.entries["a.txt"].hash)

        with pytest.raises(errors.CorruptObjectError):
            repo.restore(snapshot, tmp_path / "out")

    def test_missing_object_raises_corrupt(
        self, repo: Repository, source: Path, tmp_path: Path
    ):
        snapshot = repo.backup(source).snapshot
        (repo.path / "objects" / snapshot.entries["a.txt"].hash).unlink()

        with pytest.raises(errors.CorruptObjectError):
            repo.restore(snapshot, tmp_path / "out")

    @pytest.mark.parametrize(
        "bad_path", ["../escape.txt", "sub/../../escape.txt", "/etc/escape.txt"]
    )
    def test_unsafe_paths_raise(self, repo: Repository, tmp_path: Path, bad_path: str):
        snapshot = Snapshot.create({bad_path: entry()})

        with pytest.raises(errors.UnsafePathError):
            repo.restore(snapshot, tmp_path / "out")

        assert not (tmp_path / "escape.txt").exists()


class TestVerify:
    def test_healthy_repo(self, repo: Repository, source: Path):
        _ = repo.backup(source)
        assert repo.verify() == {}

    def test_empty_repo(self, repo: Repository):
        assert repo.verify() == {}

    def test_damaged_object(self, repo: Repository, source: Path):
        snapshot = repo.backup(source).snapshot
        key = snapshot.entries["a.txt"].hash
        damage(repo.path / "objects" / key)

        assert repo.verify() == {key: BadObject(ObjectProblem.DAMAGED, ("a.txt",))}

    def test_missing_object(self, repo: Repository, source: Path):
        snapshot = repo.backup(source).snapshot
        key = snapshot.entries["a.txt"].hash
        (repo.path / "objects" / key).unlink()

        assert repo.verify() == {key: BadObject(ObjectProblem.MISSING, ("a.txt",))}

    def test_shared_object_lists_every_path_sorted(
        self, repo: Repository, source: Path
    ):
        snapshot = repo.backup(source).snapshot
        key = snapshot.entries["dup1.txt"].hash
        damage(repo.path / "objects" / key)

        assert repo.verify()[key].paths == ("dup1.txt", "sub/dup2.txt")

    def test_one_snapshot_only(self, repo: Repository, source: Path):
        old = repo.backup(source).snapshot
        _ = (source / "a.txt").write_text("changed\n", encoding="utf-8")
        new = repo.backup(source).snapshot
        damage(
            repo.path / "objects" / old.entries["a.txt"].hash
        )  # used only by the old snapshot

        assert repo.verify(new) == {}
        assert old.entries["a.txt"].hash in repo.verify(old)

    @needs_permissions
    def test_unreadable_object(self, repo: Repository, source: Path):
        snapshot = repo.backup(source).snapshot
        path = repo.path / "objects" / snapshot.entries["a.txt"].hash
        path.chmod(0)

        try:
            bad = repo.verify()
        finally:
            path.chmod(0o644)

        assert bad[snapshot.entries["a.txt"].hash].problem == ObjectProblem.UNREADABLE

    def test_object_replaced_by_a_folder_is_unreadable(
        self, repo: Repository, source: Path
    ):
        snapshot = repo.backup(source).snapshot
        path = repo.path / "objects" / snapshot.entries["a.txt"].hash
        path.unlink()
        path.mkdir()

        assert (
            repo.verify()[snapshot.entries["a.txt"].hash].problem
            == ObjectProblem.UNREADABLE
        )

    def test_empty_object_file_is_damaged(self, repo: Repository, source: Path):
        snapshot = repo.backup(source).snapshot
        key = snapshot.entries["a.txt"].hash
        _ = (repo.path / "objects" / key).write_bytes(b"")

        assert repo.verify()[key].problem == ObjectProblem.DAMAGED

    def test_reports_each_problem_separately(self, repo: Repository, source: Path):
        snapshot = repo.backup(source).snapshot
        damaged, missing = (
            snapshot.entries["a.txt"].hash,
            snapshot.entries["sub/b.txt"].hash,
        )
        damage(repo.path / "objects" / damaged)
        (repo.path / "objects" / missing).unlink()

        bad = repo.verify()

        assert {key: b.problem for key, b in bad.items()} == {
            damaged: ObjectProblem.DAMAGED,
            missing: ObjectProblem.MISSING,
        }


class TestIsValidId:
    @pytest.mark.parametrize("id", ["a" * 8, "0123abcd", "f" * 64])
    def test_valid(self, id: str):
        assert Repository.is_valid_id(id)

    @pytest.mark.parametrize(
        "id",
        [
            "",
            "a" * 7,
            "a" * 65,
            "ABCDEF12",
            "abcdefg1",
            "abcd 1234",
            " abcdef12",
            "abcdef12\n",
            "../../etc",
        ],
        ids=[
            "empty",
            "too short",
            "too long",
            "uppercase",
            "not hex",
            "space",
            "leading space",
            "newline",
            "path",
        ],
    )
    def test_invalid(self, id: str):
        assert not Repository.is_valid_id(id)


class TestLookups:
    def test_get_by_prefix(self, repo: Repository, source: Path):
        snapshot = repo.backup(source).snapshot
        assert repo.get_snapshot(snapshot.id[:8]) == snapshot

    def test_get_by_full_id(self, repo: Repository, source: Path):
        snapshot = repo.backup(source).snapshot
        assert repo.get_snapshot(snapshot.id) == snapshot

    def test_get_unknown_returns_none(self, repo: Repository):
        assert repo.get_snapshot("deadbeef") is None

    @pytest.mark.parametrize("id", ["short", "ABCDEF12", "../../etc/passwd"])
    def test_get_invalid_id_raises(self, repo: Repository, id: str):
        with pytest.raises(errors.InvalidIdError):
            _ = repo.get_snapshot(id)

    def test_latest_of_empty_repo(self, repo: Repository):
        assert repo.latest_snapshot() is None

    def test_latest_is_newest(self, repo: Repository, source: Path):
        _ = repo.backup(source)
        _ = (source / "a.txt").write_text("changed\n", encoding="utf-8")
        newest = repo.backup(source).snapshot
        assert repo.latest_snapshot() == newest

    def test_list_empty(self, repo: Repository):
        assert repo.list_snapshots() == []

    def test_list_oldest_first(self, repo: Repository, source: Path):
        snapshots: list[Snapshot] = []
        for i in range(3):
            _ = (source / "a.txt").write_text(f"version {i}\n", encoding="utf-8")
            snapshots.append(repo.backup(source).snapshot)

        assert repo.list_snapshots() == snapshots

    def test_reopened_repo_sees_snapshots(self, repo: Repository, source: Path):
        snapshot = repo.backup(source).snapshot
        assert Repository(repo.path).latest_snapshot() == snapshot
