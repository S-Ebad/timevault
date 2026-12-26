from dataclasses import dataclass
from enum import StrEnum


class ObjectProblem(StrEnum):
    """What `Repository.verify` found wrong with an object."""

    MISSING = "missing"  # no object file with that hash
    DAMAGED = "damaged"  # the contents no longer match the hash
    UNREADABLE = "unreadable"  # it exists but couldn't be read (permissions, I/O error)

    @property
    def symbol(self) -> str:
        """One character for listings. ASCII on purpose: some terminals (e.g. Windows
        with redirected output) can't print other symbols."""
        return {
            "missing": "?",
            "damaged": "!",
            "unreadable": "~",
        }[self.value]


@dataclass(frozen=True, slots=True)
class BadObject:
    """One object that failed `verify`, and the snapshot paths that use it."""

    problem: ObjectProblem
    paths: tuple[str, ...]
