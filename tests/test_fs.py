"""Tests for the functions that force files to disk."""

from pathlib import Path

import pytest

from timevault.fs import fsync_file, sync_files

# Windows drops a trailing 0x1A byte when it opens a file in text mode, and text mode
# also translates line endings
CONTENTS = [
    pytest.param(b"", id="empty"),
    pytest.param(b"\x1a", id="only ctrl-z"),
    pytest.param(b"data\x1a", id="ends in ctrl-z"),
    pytest.param(b"da\x1ata", id="ctrl-z in the middle"),
    pytest.param(b"one\ntwo\r\n", id="line endings"),
]


@pytest.mark.parametrize("data", CONTENTS)
def test_fsync_file_keeps_contents(tmp_path: Path, data: bytes):
    path = tmp_path / "file.bin"
    _ = path.write_bytes(data)

    fsync_file(path)

    assert path.read_bytes() == data


def test_sync_files_keeps_contents(tmp_path: Path):
    files = {tmp_path / f"{i}.bin": f"{i}".encode() + b"\x1a" for i in range(20)}
    for path, data in files.items():
        _ = path.write_bytes(data)

    sync_files(tmp_path, files.keys())

    assert {path: path.read_bytes() for path in files} == files


def test_sync_files_accepts_no_files(tmp_path: Path):
    sync_files(tmp_path, [])
