"""Shared fixtures. pytest finds this file by name and makes every fixture here
available to every test file, without importing it."""

from pathlib import Path

import pytest

from timevault.databasestore import SqliteSnapshotStore
from timevault.repository import Repository
from timevault.snapshotstore import SnapshotStore


@pytest.fixture
def store(tmp_path: Path) -> SnapshotStore:
    """An empty snapshot store."""
    return SqliteSnapshotStore(tmp_path)


@pytest.fixture
def repo(tmp_path: Path) -> Repository:
    """A freshly created, empty repository."""
    return Repository.create(tmp_path / "repo")


@pytest.fixture
def source(tmp_path: Path) -> Path:
    """A small folder to back up: nested folders, duplicate contents, an empty
    file and a `.git` folder to exclude."""
    root = tmp_path / "source"
    files = {
        "a.txt": "hello\n",
        "empty.txt": "",
        "dup1.txt": "same\n",
        "sub/b.txt": "world\n",
        "sub/dup2.txt": "same\n",
        "sub/deeper/c.txt": "deep\n",
        ".git/HEAD": "ref: refs/heads/main\n",
    }
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        # newline="" writes "\n" as is: on Windows text mode would turn it into "\r\n",
        # so the same fixture would have different bytes (and hashes) per OS
        _ = path.write_text(content, encoding="utf-8", newline="")

    return root
