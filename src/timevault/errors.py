from pathlib import Path


class AmbiguousIdError(ValueError):
    """An id prefix matches more than one snapshot"""


class RepositoryExistsError(FileExistsError):
    """A repository can't be initialized because its path already exists"""

    path: Path

    def __init__(self, path: Path) -> None:
        super().__init__(f"Cannot initialize a repository at {path}: it already exists")
        self.path = path


class CorruptObjectError(Exception):
    """An object in the repository is missing or its contents don't match its hash."""
