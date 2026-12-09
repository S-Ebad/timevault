import os
from pathlib import Path


def fsync_file(path: Path) -> None:
    """Force a file's contents to disk."""
    fd = os.open(path, os.O_RDWR)  # Windows needs write access to flush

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
