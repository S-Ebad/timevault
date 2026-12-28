"""End-to-end tests for the command line: output and exit codes.

Each test runs `timevault ...` through `main()`, the same entry point the
installed command uses, so error handling is covered too.
"""

import io
import os
import sqlite3
import sys
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.helpers import read_tree
from timevault.__main__ import main
from timevault.repository import Repository


@dataclass
class Result:
    code: int
    out: str
    err: str


class Cli:
    """Runs `timevault <args>` in-process and returns its exit code and output."""

    _monkeypatch: pytest.MonkeyPatch
    _capsys: pytest.CaptureFixture[str]

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ):
        self._monkeypatch = monkeypatch
        self._capsys = capsys

    def __call__(self, *args: str | Path) -> Result:
        self._monkeypatch.setattr(sys, "argv", ["timevault", *map(str, args)])
        try:
            main()
            code = 0
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 1

        captured = self._capsys.readouterr()
        return Result(code, captured.out, captured.err)

    def backup(self, source: Path, repo_dir: Path, *extra: str) -> str:
        """Back up `source` and return the new snapshot's short id."""
        result = self("backup", source, "-r", repo_dir, *extra)
        assert result.code == 0, result.err
        assert result.out.startswith("Created snapshot "), result.out
        return result.out.split()[-1]


@pytest.fixture
def cli(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Cli:
    return Cli(monkeypatch, capsys)


@pytest.fixture
def repo_dir(tmp_path: Path, cli: Cli) -> Path:
    """The path of an initialised repository, for `-r`."""
    path = tmp_path / "repo"
    assert cli("init", "-r", path).code == 0
    return path


def object_key(repo_dir: Path, id: str, path: str) -> str:
    """The object a snapshot stores `path` in, looked up through the public API
    (hashing the file ourselves would break wherever its bytes differ, e.g. CRLF)."""
    snapshot = Repository(repo_dir).get_snapshot(id)
    assert snapshot is not None
    return snapshot.entries[path].hash


class TestInit:
    def test_creates_repo(self, cli: Cli, tmp_path: Path):
        result = cli("init", "-r", tmp_path / "repo")

        assert result.code == 0
        assert "Repository initialized at" in result.out
        assert (tmp_path / "repo" / "VERSION").is_file()

    def test_twice_fails(self, cli: Cli, repo_dir: Path):
        result = cli("init", "-r", repo_dir)

        assert result.code == 1
        assert "already exists" in result.err

    def test_non_empty_folder_fails(self, cli: Cli, tmp_path: Path):
        _ = (tmp_path / "file.txt").write_text("x", encoding="utf-8")
        result = cli("init", "-r", tmp_path)

        assert result.code == 1
        assert "not empty" in result.err

    def test_repo_from_environment(
        self, cli: Cli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("TIMEVAULT_REPO", str(tmp_path / "env_repo"))

        assert cli("init").code == 0
        assert (tmp_path / "env_repo" / "VERSION").is_file()

    def test_default_repo_is_dot_repo(
        self, cli: Cli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.delenv("TIMEVAULT_REPO", raising=False)
        monkeypatch.chdir(tmp_path)

        assert cli("init").code == 0
        assert (tmp_path / ".repo" / "VERSION").is_file()


class TestBackup:
    def test_prints_short_id(self, cli: Cli, repo_dir: Path, source: Path):
        result = cli("backup", source, "-r", repo_dir)

        assert result.code == 0
        assert result.out.startswith("Created snapshot ")
        assert len(result.out.split()[-1]) == 8

    def test_unchanged_saves_nothing(self, cli: Cli, repo_dir: Path, source: Path):
        id = cli.backup(source, repo_dir)

        result = cli("backup", source, "-r", repo_dir, "-m", "again")

        assert result.code == 0
        assert result.out == f"No changes since latest snapshot {id}, nothing saved\n"
        assert len(cli("list", "-r", repo_dir).out.splitlines()) == 1

    def test_message(self, cli: Cli, repo_dir: Path, source: Path):
        _ = cli.backup(source, repo_dir, "-m", "nightly")
        assert "nightly" in cli("list", "-r", repo_dir).out

    def test_exclude_short_and_long(
        self, cli: Cli, repo_dir: Path, source: Path, tmp_path: Path
    ):
        _ = cli.backup(source, repo_dir, "-e", ".git", "--exclude", "sub")
        _ = cli("restore", "latest", tmp_path / "out", "-r", repo_dir)

        assert set(read_tree(tmp_path / "out")) == {"a.txt", "empty.txt", "dup1.txt"}

    def test_missing_source_fails(self, cli: Cli, repo_dir: Path, tmp_path: Path):
        result = cli("backup", tmp_path / "missing", "-r", repo_dir)

        assert result.code == 1
        assert "doesn't exist" in result.err

    def test_without_repo_fails(self, cli: Cli, source: Path, tmp_path: Path):
        result = cli("backup", source, "-r", tmp_path / "no_repo")

        assert result.code == 1
        assert "No repository" in result.err

    @pytest.mark.skipif(
        sys.platform == "win32" or os.geteuid() == 0,
        reason="needs a non-root POSIX user to make folders unreadable",
    )
    def test_unreadable_folder_fails(self, cli: Cli, repo_dir: Path, source: Path):
        (source / "sub").chmod(0)
        try:
            result = cli("backup", source, "-r", repo_dir)
        finally:
            (source / "sub").chmod(0o755)

        assert result.code == 1
        assert "couldn't read 1 path(s)" in result.err
        assert str(source / "sub") in result.err
        assert cli("list", "-r", repo_dir).code == 1  # "No snapshots"


class TestList:
    def test_empty_repo(self, cli: Cli, repo_dir: Path):
        result = cli("list", "-r", repo_dir)

        assert result.code == 1
        assert "No snapshots" in result.err

    def test_one_line_per_snapshot_oldest_first(
        self, cli: Cli, repo_dir: Path, source: Path
    ):
        first = cli.backup(source, repo_dir, "-m", "first")
        _ = (source / "a.txt").write_text("changed\n", encoding="utf-8")
        second = cli.backup(source, repo_dir, "-m", "second")

        lines = cli("list", "-r", repo_dir).out.splitlines()

        assert [line.split()[0] for line in lines] == [first, second]

    def test_shows_no_message(self, cli: Cli, repo_dir: Path, source: Path):
        _ = cli.backup(source, repo_dir)
        assert "(no message)" in cli("list", "-r", repo_dir).out

    def test_snapshot_edited_by_hand(self, cli: Cli, repo_dir: Path, source: Path):
        id = cli.backup(source, repo_dir, "-m", "original")
        with closing(sqlite3.connect(repo_dir / "index.db")) as db, db:
            _ = db.execute("UPDATE snapshots SET message = 'edited'")

        result = cli("verify", "-r", repo_dir)

        assert result.code == 1
        assert f"Snapshot {id} doesn't match its contents" in result.err
        assert "Traceback" not in result.err


class TestStatus:
    def test_no_snapshots_shows_new_folders_once(
        self, cli: Cli, repo_dir: Path, source: Path
    ):
        result = cli("status", source, "-r", repo_dir, "-e", ".git")

        assert result.code == 0
        assert result.out.splitlines() == [
            "+ a.txt",
            "+ dup1.txt",
            "+ empty.txt",
            "+ sub/",
            "6 added",  # still counts files, not lines
        ]

    def test_new_folder_inside_a_known_one(
        self, cli: Cli, repo_dir: Path, source: Path
    ):
        _ = cli.backup(source, repo_dir)
        (source / "sub" / "new" / "deeper").mkdir(parents=True)
        _ = (source / "sub" / "new" / "x.txt").write_text("x", encoding="utf-8")
        _ = (source / "sub" / "new" / "deeper" / "y.txt").write_text(
            "y", encoding="utf-8"
        )
        _ = (source / "sub" / "z.txt").write_text("z", encoding="utf-8")

        result = cli("status", source, "-r", repo_dir)

        assert result.out.splitlines() == [
            "+ sub/new/",
            "+ sub/z.txt",
            "3 added",
        ]

    def test_removed_folder_lists_every_file(
        self, cli: Cli, repo_dir: Path, source: Path
    ):
        _ = cli.backup(source, repo_dir)
        (source / "sub" / "deeper" / "c.txt").unlink()
        (source / "sub" / "deeper").rmdir()

        result = cli("status", source, "-r", repo_dir)

        assert result.out.splitlines() == ["- sub/deeper/c.txt", "1 removed"]

    def test_clean(self, cli: Cli, repo_dir: Path, source: Path):
        _ = cli.backup(source, repo_dir)

        result = cli("status", source, "-r", repo_dir)

        assert result.code == 0
        assert result.out == "No changes\n"

    def test_each_kind_of_change_sorted_by_path(
        self, cli: Cli, repo_dir: Path, source: Path
    ):
        _ = cli.backup(source, repo_dir)
        _ = (source / "a.txt").write_text("changed\n", encoding="utf-8")
        _ = (source / "new.txt").write_text("new\n", encoding="utf-8")
        (source / "sub" / "b.txt").unlink()

        result = cli("status", source, "-r", repo_dir)

        assert result.code == 0
        assert result.out.splitlines() == [
            "~ a.txt",
            "+ new.txt",
            "- sub/b.txt",
            "1 added, 1 changed, 1 removed",
        ]

    def test_stores_nothing(self, cli: Cli, repo_dir: Path, source: Path):
        _ = cli("status", source, "-r", repo_dir)

        assert list((repo_dir / "objects").iterdir()) == []
        assert cli("list", "-r", repo_dir).code == 1  # "No snapshots"

    def test_missing_source_fails(self, cli: Cli, repo_dir: Path, tmp_path: Path):
        result = cli("status", tmp_path / "missing", "-r", repo_dir)

        assert result.code == 1
        assert "doesn't exist" in result.err


class TestDiff:
    def test_each_kind_of_change(self, cli: Cli, repo_dir: Path, source: Path):
        old = cli.backup(source, repo_dir)
        _ = (source / "a.txt").write_text("edited\n", encoding="utf-8")
        _ = (source / "new.txt").write_text("new\n", encoding="utf-8")
        (source / "empty.txt").unlink()
        new = cli.backup(source, repo_dir)

        result = cli("diff", old, new, "-r", repo_dir)

        assert result.code == 0
        assert result.out.splitlines() == [
            "~ a.txt",
            "- empty.txt",
            "+ new.txt",
            "1 added, 1 changed, 1 removed",
        ]

    def test_reversed_order_swaps_added_and_removed(
        self, cli: Cli, repo_dir: Path, source: Path
    ):
        old = cli.backup(source, repo_dir)
        _ = (source / "new.txt").write_text("new\n", encoding="utf-8")
        new = cli.backup(source, repo_dir)

        assert cli("diff", new, old, "-r", repo_dir).out.splitlines() == [
            "- new.txt",
            "1 removed",
        ]

    def test_same_snapshot_has_no_changes(self, cli: Cli, repo_dir: Path, source: Path):
        id = cli.backup(source, repo_dir)
        result = cli("diff", id, id, "-r", repo_dir)

        assert result.code == 0
        assert result.out == "No changes\n"

    def test_new_folder_lists_every_file(self, cli: Cli, repo_dir: Path, source: Path):
        # unlike status, diff doesn't collapse new folders into "+ new/"
        old = cli.backup(source, repo_dir)
        (source / "new").mkdir()
        _ = (source / "new" / "x.txt").write_text("x", encoding="utf-8")
        _ = (source / "new" / "y.txt").write_text("y", encoding="utf-8")
        new = cli.backup(source, repo_dir)

        assert cli("diff", old, new, "-r", repo_dir).out.splitlines() == [
            "+ new/x.txt",
            "+ new/y.txt",
            "2 added",
        ]

    def test_latest(self, cli: Cli, repo_dir: Path, source: Path):
        old = cli.backup(source, repo_dir)
        _ = (source / "a.txt").write_text("edited\n", encoding="utf-8")
        _ = cli.backup(source, repo_dir)

        assert cli("diff", old, "latest", "-r", repo_dir).out.splitlines() == [
            "~ a.txt",
            "1 changed",
        ]
        assert cli("diff", "latest", old, "-r", repo_dir).out.splitlines() == [
            "~ a.txt",
            "1 changed",
        ]

    def test_unknown_id(self, cli: Cli, repo_dir: Path, source: Path):
        id = cli.backup(source, repo_dir)
        result = cli("diff", id, "deadbeef", "-r", repo_dir)

        assert result.code == 1
        assert "No snapshot with id: deadbeef" in result.err

    def test_latest_of_empty_repo(self, cli: Cli, repo_dir: Path):
        result = cli("diff", "latest", "latest", "-r", repo_dir)

        assert result.code == 1
        assert "No snapshots" in result.err

    def test_invalid_id_rejected_by_parser(self, cli: Cli, repo_dir: Path):
        result = cli("diff", "XYZ", "latest", "-r", repo_dir)

        assert result.code != 0
        assert "8-64 lowercase hex" in result.out + result.err


class TestRestore:
    def test_by_id(self, cli: Cli, repo_dir: Path, source: Path, tmp_path: Path):
        id = cli.backup(source, repo_dir)

        result = cli("restore", id, tmp_path / "out", "-r", repo_dir)

        assert result.code == 0
        assert f"Restored snapshot {id}" in result.out
        assert read_tree(tmp_path / "out") == read_tree(source)

    def test_older_snapshot_by_id(
        self, cli: Cli, repo_dir: Path, source: Path, tmp_path: Path
    ):
        first = cli.backup(source, repo_dir)
        _ = (source / "a.txt").write_text("changed\n", encoding="utf-8")
        _ = cli.backup(source, repo_dir)

        _ = cli("restore", first, tmp_path / "out", "-r", repo_dir)

        assert (tmp_path / "out" / "a.txt").read_text(encoding="utf-8") == "hello\n"

    def test_latest(self, cli: Cli, repo_dir: Path, source: Path, tmp_path: Path):
        _ = cli.backup(source, repo_dir)
        _ = (source / "a.txt").write_text("changed\n", encoding="utf-8")
        second = cli.backup(source, repo_dir)

        result = cli("restore", "latest", tmp_path / "out", "-r", repo_dir)

        assert result.code == 0
        assert f"Restored snapshot {second}" in result.out
        assert (tmp_path / "out" / "a.txt").read_text(encoding="utf-8") == "changed\n"

    def test_latest_of_empty_repo(self, cli: Cli, repo_dir: Path, tmp_path: Path):
        result = cli("restore", "latest", tmp_path / "out", "-r", repo_dir)

        assert result.code == 1
        assert "No snapshots" in result.err

    def test_unknown_id(self, cli: Cli, repo_dir: Path, tmp_path: Path):
        result = cli("restore", "deadbeef", tmp_path / "out", "-r", repo_dir)

        assert result.code == 1
        assert "No snapshot with id: deadbeef" in result.err

    def test_invalid_id_rejected_by_parser(
        self, cli: Cli, repo_dir: Path, tmp_path: Path
    ):
        result = cli("restore", "XYZ", tmp_path / "out", "-r", repo_dir)

        assert result.code != 0
        assert "8-64 lowercase hex" in result.out + result.err
        assert not (tmp_path / "out").exists()

    def test_into_a_file(self, cli: Cli, repo_dir: Path, source: Path, tmp_path: Path):
        id = cli.backup(source, repo_dir)
        _ = (tmp_path / "out").write_text("a file", encoding="utf-8")

        result = cli("restore", id, tmp_path / "out", "-r", repo_dir)

        assert result.code == 1
        assert "not a directory" in result.err

    def test_into_a_non_empty_folder(
        self, cli: Cli, repo_dir: Path, source: Path, tmp_path: Path
    ):
        id = cli.backup(source, repo_dir)
        (tmp_path / "out").mkdir()
        _ = (tmp_path / "out" / "mine.txt").write_text("keep me", encoding="utf-8")

        result = cli("restore", id, tmp_path / "out", "-r", repo_dir)

        assert result.code == 1
        assert "not empty" in result.err
        assert (tmp_path / "out" / "mine.txt").read_text(encoding="utf-8") == "keep me"

    def test_latest_into_a_non_empty_folder(
        self, cli: Cli, repo_dir: Path, source: Path, tmp_path: Path
    ):
        _ = cli.backup(source, repo_dir)
        (tmp_path / "out").mkdir()
        _ = (tmp_path / "out" / "mine.txt").write_text("keep me", encoding="utf-8")

        result = cli("restore", "latest", tmp_path / "out", "-r", repo_dir)

        assert result.code == 1
        assert "not empty" in result.err

    def test_damaged_object(
        self, cli: Cli, repo_dir: Path, source: Path, tmp_path: Path
    ):
        id = cli.backup(source, repo_dir)
        for obj in (repo_dir / "objects").iterdir():
            obj.chmod(0o644)
            _ = obj.write_bytes(b"damaged")

        result = cli("restore", id, tmp_path / "out", "-r", repo_dir)

        assert result.code == 1
        assert "corrupt" in result.err


class TestVerify:
    def test_all_ok(self, cli: Cli, repo_dir: Path, source: Path):
        _ = cli.backup(source, repo_dir)
        result = cli("verify", "-r", repo_dir)

        assert result.code == 0
        assert "Verified all snapshots: all objects OK" in result.out

    def test_one_snapshot_ok(self, cli: Cli, repo_dir: Path, source: Path):
        id = cli.backup(source, repo_dir)
        result = cli("verify", id, "-r", repo_dir)

        assert result.code == 0
        assert f"Verified snapshot {id}" in result.out

    def test_latest(self, cli: Cli, repo_dir: Path, source: Path):
        id = cli.backup(source, repo_dir)
        result = cli("verify", "latest", "-r", repo_dir)

        assert result.code == 0
        assert f"Verified snapshot {id}" in result.out

    def test_latest_of_empty_repo(self, cli: Cli, repo_dir: Path):
        result = cli("verify", "latest", "-r", repo_dir)

        assert result.code == 1
        assert "No snapshots" in result.err

    def test_missing_object(self, cli: Cli, repo_dir: Path, source: Path):
        id = cli.backup(source, repo_dir)
        key = object_key(repo_dir, id, "a.txt")
        (repo_dir / "objects" / key).unlink()

        result = cli("verify", "-r", repo_dir)

        assert result.code == 1
        assert "Verified all snapshots: 1 missing object(s)" in result.err
        assert f"  ? a.txt  (object {key[:8]})" in result.err
        assert "(? missing)" in result.err

    def test_damaged_object(self, cli: Cli, repo_dir: Path, source: Path):
        id = cli.backup(source, repo_dir)
        key = object_key(repo_dir, id, "a.txt")
        _ = (repo_dir / "objects" / key).write_bytes(b"damaged")

        result = cli("verify", "-r", repo_dir)

        assert result.code == 1
        assert "Verified all snapshots: 1 damaged object(s)" in result.err
        assert f"  ! a.txt  (object {key[:8]})" in result.err
        assert "(! damaged)" in result.err

    def test_missing_and_damaged_together(self, cli: Cli, repo_dir: Path, source: Path):
        id = cli.backup(source, repo_dir)
        damaged = object_key(repo_dir, id, "a.txt")
        missing = object_key(repo_dir, id, "sub/b.txt")
        _ = (repo_dir / "objects" / damaged).write_bytes(b"damaged")
        (repo_dir / "objects" / missing).unlink()

        result = cli("verify", "-r", repo_dir)

        assert "1 missing, 1 damaged object(s)" in result.err
        assert "  ! a.txt" in result.err
        assert "  ? sub/b.txt" in result.err
        assert "(? missing  ! damaged)" in result.err

    def test_every_path_of_a_shared_object(
        self, cli: Cli, repo_dir: Path, source: Path
    ):
        id = cli.backup(source, repo_dir)
        key = object_key(repo_dir, id, "dup1.txt")  # also used by sub/dup2.txt
        (repo_dir / "objects" / key).unlink()

        result = cli("verify", "-r", repo_dir)

        assert "1 missing object(s)" in result.err  # counted once per object
        assert "  ? dup1.txt" in result.err
        assert "  ? sub/dup2.txt" in result.err

    def test_unknown_id(self, cli: Cli, repo_dir: Path):
        result = cli("verify", "deadbeef", "-r", repo_dir)

        assert result.code == 1
        assert "No snapshot with id: deadbeef" in result.err

    def test_invalid_id_rejected_by_parser(self, cli: Cli, repo_dir: Path):
        result = cli("verify", "XYZ", "-r", repo_dir)

        assert result.code != 0
        assert "8-64 lowercase hex" in result.out + result.err


class TestEncoding:
    def test_unicode_output_on_a_legacy_encoding(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        source: Path,
        cli: Cli,
    ):
        # Windows sends redirected output through cp1252, which can't encode "✓"
        repo = tmp_path / "repo"
        assert cli("init", "-r", repo).code == 0
        _ = cli.backup(source, repo, "-m", "ünïcødé ✓")

        raw = io.BytesIO()
        stdout = io.TextIOWrapper(raw, encoding="cp1252")
        monkeypatch.setattr(sys, "stdout", stdout)
        monkeypatch.setattr(sys, "argv", ["timevault", "list", "-r", str(repo)])
        try:
            main()
        except SystemExit as e:
            assert e.code in (None, 0)
        stdout.flush()

        assert "ünïcødé ✓" in raw.getvalue().decode("utf-8")


class TestUnexpectedOSError:
    """OS errors we don't translate ourselves print one line instead of a traceback."""

    @staticmethod
    def fail_init(monkeypatch: pytest.MonkeyPatch, error: OSError) -> None:
        def create(_path: Path) -> Repository:
            raise error

        monkeypatch.setattr(Repository, "create", create)

    def test_reason_and_path(
        self, cli: Cli, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        self.fail_init(monkeypatch, PermissionError(13, "Permission denied", "locked"))

        result = cli("init", "-r", tmp_path / "repo")

        assert result.code == 1
        assert result.err == "error: Permission denied: locked\n"

    def test_without_a_path(
        self, cli: Cli, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        self.fail_init(monkeypatch, OSError(28, "No space left on device"))

        result = cli("init", "-r", tmp_path / "repo")

        assert result.code == 1
        assert result.err == "error: No space left on device\n"

    def test_two_paths(self, cli: Cli, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        self.fail_init(
            monkeypatch,
            OSError(18, "Invalid cross-device link", "a", None, "b"),  # 4th: winerror
        )

        result = cli("init", "-r", tmp_path / "repo")

        assert result.err == "error: Invalid cross-device link: a -> b\n"

    def test_real_error_from_the_filesystem(self, cli: Cli, tmp_path: Path):
        result = cli("init", "-r", tmp_path / "no" / "such" / "parent")

        assert result.code == 1
        assert result.err.startswith("error: ")
        assert "Traceback" not in result.err
