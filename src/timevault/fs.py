import ctypes
import os
import sys
from collections.abc import Collection
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# Windows opens files in text mode by default, which can drop a trailing 0x1A byte.
# Other systems have no O_BINARY.
_O_BINARY: int = getattr(os, "O_BINARY", 0)


def _syncfs_linux(folder: Path) -> None:
    """Flush the filesystem holding `folder` (Linux only; Python has no `os.syncfs`)"""
    libc = ctypes.CDLL(None, use_errno=True)
    fd = os.open(folder, os.O_RDONLY)

    try:
        if libc.syncfs(fd) != 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), str(folder))

    finally:
        os.close(fd)


def sync_files(folder: Path, files: Collection[Path]) -> None:
    """Force the contents of `files`, all inside `folder`, to disk."""

    if not files:
        return

    if sys.platform == "linux":
        _syncfs_linux(folder)
        return

    # fallback, fsync_file each one
    with ThreadPoolExecutor(max_workers=8) as pool:
        for _ in pool.map(fsync_file, files):
            pass


def fsync_file(path: Path) -> None:
    """Force a file's contents to disk."""
    fd = os.open(path, os.O_RDWR | _O_BINARY)  # Windows needs write access to flush

    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def fsync_dir(path: Path) -> None:
    """Make renames into `path` survive a crash. No-op on Windows, which can't open directories."""
    if os.name == "nt":
        return

    fd = os.open(path, os.O_RDONLY)

    try:
        os.fsync(fd)
    finally:
        os.close(fd)
