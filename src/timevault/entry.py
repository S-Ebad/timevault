import os
import stat
from dataclasses import dataclass
from typing import Self, TypedDict


class FileEntryData(TypedDict):
    hash: str
    size: int
    mtime_ns: int
    mode: int


@dataclass(frozen=True, slots=True)
class FileEntry:
    """What a snapshot records about one file (its path is the key in `entries`)"""

    hash: str  # SHA-256 of the contents, the object's name in objects/
    size: int  # bytes
    mtime_ns: int  # last modified, nanoseconds since the epoch
    mode: int  # permission bits only, e.g. 0o644

    @classmethod
    def from_data(cls, data: FileEntryData) -> Self:
        return cls(data["hash"], data["size"], data["mtime_ns"], data["mode"])

    def to_data(self) -> FileEntryData:
        return FileEntryData(
            hash=self.hash, size=self.size, mtime_ns=self.mtime_ns, mode=self.mode
        )

    @classmethod
    def from_stat(cls, hash: str, st: os.stat_result) -> Self:
        """The entry for a file with contents `hash` and `lstat` result `st`"""
        return cls(hash, st.st_size, st.st_mtime_ns, stat.S_IMODE(st.st_mode))

    def same_contents(self, other: "FileEntry") -> bool:
        """Same bytes and permissions. A different mtime alone isn't a change."""
        return (self.hash, self.mode) == (other.hash, other.mode)

    def unchanged_since(self, st: os.stat_result) -> bool:
        """Whether a file with `lstat` result `st` still has this size and mtime.

        That only means the same contents if the file wasn't modified too close to the
        backup that recorded this entry: see `Repository._reusable`.
        """
        return (self.size, self.mtime_ns) == (st.st_size, st.st_mtime_ns)
