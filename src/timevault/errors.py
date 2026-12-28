from pathlib import Path, PurePosixPath


class TimevaultError(Exception):
    """An error meant for the user: print the message, no traceback."""


class UnreadableFilesError(ExceptionGroup[OSError]):
    """Some files in the source couldn't be read"""


class AmbiguousIdError(TimevaultError, ValueError):
    """An id prefix matches more than one snapshot"""


class InvalidIdError(TimevaultError, ValueError):
    """A snapshot id isn't 8-64 lowercase hex characters"""

    id: str

    def __init__(self, id: str) -> None:
        super().__init__(f"Invalid snapshot id: {id!r}")
        self.id = id


class InvalidSnapshotError(TimevaultError):
    """A snapshot's contents don't match its id: it was damaged or edited by hand"""

    id: str
    actual_id: str

    def __init__(self, id: str, actual_id: str) -> None:
        reason = "it was damaged or edited by hand"
        super().__init__(
            f"Snapshot {id[:8]} doesn't match its contents (they hash to {actual_id[:8]}): {reason}"
        )
        self.id = id
        self.actual_id = actual_id


class DestinationNotADirectoryError(TimevaultError, NotADirectoryError):
    """A snapshot can't be restored into a path that isn't a directory"""

    path: Path

    def __init__(self, path: Path) -> None:
        super().__init__(f"Cannot restore into {path}: it is not a directory")
        self.path = path


class DestinationNotEmptyError(TimevaultError):
    """A snapshot can't be restored into a non-empty directory"""

    path: Path

    def __init__(self, path: Path) -> None:
        super().__init__(f"Cannot restore into {path}: it is not empty")
        self.path = path


class UnsafePathError(TimevaultError, ValueError):
    """A snapshot entry would be restored outside the destination"""

    path: PurePosixPath

    def __init__(self, path: PurePosixPath) -> None:
        super().__init__(f"Unsafe path in snapshot: {path!r}")
        self.path = path


class RepositoryNotFoundError(TimevaultError, FileNotFoundError):
    """No repository exists at the given path"""

    path: Path

    def __init__(self, path: Path) -> None:
        super().__init__(f"No repository at {path}")
        self.path = path


class RepositoryNotEmptyError(TimevaultError, FileExistsError):
    """A repository can't be initialized at a path that holds other files"""

    path: Path

    def __init__(self, path: Path) -> None:
        super().__init__(f"Cannot initialize a repository at {path}: it is not empty")
        self.path = path


class RepositoryExistsError(TimevaultError, FileExistsError):
    """A repository already exists at the given path"""

    path: Path

    def __init__(self, path: Path) -> None:
        super().__init__(f"A repository already exists at {path}")
        self.path = path


class SourceNotFoundError(TimevaultError, FileNotFoundError):
    """The folder to back up doesn't exist"""

    path: Path

    def __init__(self, path: Path) -> None:
        super().__init__(f"Cannot back up {path}: it doesn't exist")
        self.path = path


class SourceNotADirectoryError(TimevaultError, NotADirectoryError):
    """The path to back up isn't a directory"""

    path: Path

    def __init__(self, path: Path) -> None:
        super().__init__(f"Cannot back up {path}: it is not a directory")
        self.path = path


class CorruptObjectError(TimevaultError, Exception):
    """An object in the repository is missing or its contents don't match its hash."""


class UnsupportedDatabaseError(TimevaultError):
    """The repository's index.db uses a layout this version of timevault can't read"""

    version: int
    supported: int

    def __init__(self, version: int, supported: int) -> None:
        super().__init__(
            f"Unsupported database version {version} (this timevault needs {supported}): create a new repository"
        )

        self.version = version
        self.supported = supported
