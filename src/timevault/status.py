from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Self

from timevault.entry import FileEntry


class Change(StrEnum):
    """How one path differs between an older and a newer `{path: entry}` map."""

    ADDED = "added"  # only in the newer one
    CHANGED = "changed"  # in both, with different contents
    REMOVED = "removed"  # only in the older one

    @property
    def symbol(self) -> str:
        """One ASCII character for listings, git-style."""
        return {"added": "+", "changed": "~", "removed": "-"}[self.value]


@dataclass(frozen=True, slots=True)
class Changes:
    """Which paths were added, changed or removed between two `{path: entry}` maps.

    A moved file shows up as removed at its old path and added at its new one.
    Falsy when nothing differs.
    """

    added: frozenset[str]
    changed: frozenset[str]
    removed: frozenset[str]

    # Outermost folders holding added files and nothing from the old map,
    # e.g. {"build"} for a new build/ folder. Lets listings show "build/" once
    # instead of every file in it, like git does for untracked folders.
    new_dirs: frozenset[str] = field(default=frozenset())

    @classmethod
    def between(
        cls, old: Mapping[str, FileEntry], new: Mapping[str, FileEntry]
    ) -> Self:
        """Compare two {path: entry} maps. A file only counts as changed if its
        contents or permissions differ (see `FileEntry.same_contents`)."""
        added = new.keys() - old.keys()
        known_dirs = {d for path in old for d in _parent_dirs(path)}

        return cls(
            added=frozenset(added),
            removed=frozenset(old.keys() - new.keys()),
            changed=frozenset(
                p for p in old.keys() & new.keys() if not old[p].same_contents(new[p])
            ),
            new_dirs=frozenset(
                d for path in added if (d := _outermost_new_dir(path, known_dirs))
            ),
        )

    def __bool__(self) -> bool:
        return bool(self.added or self.changed or self.removed)

    def of(self, change: Change) -> frozenset[str]:
        """The paths that changed in this way."""
        match change:
            case Change.ADDED:
                return self.added
            case Change.CHANGED:
                return self.changed
            case Change.REMOVED:
                return self.removed

    def by_path(self, *, collapse_new_dirs: bool = False) -> list[tuple[str, Change]]:
        """Every changed path with how it changed, sorted by path.

        With `collapse_new_dirs`, each folder in `new_dirs` is listed once as
        "folder/" (with a trailing slash) instead of every added file in it.
        """
        entries = [(p, Change.CHANGED) for p in self.changed]
        entries += [(p, Change.REMOVED) for p in self.removed]

        if collapse_new_dirs:
            entries += [(f"{d}/", Change.ADDED) for d in self.new_dirs]
            entries += [
                (p, Change.ADDED)
                for p in self.added
                if not any(d in self.new_dirs for d in _parent_dirs(p))
            ]
        else:
            entries += [(p, Change.ADDED) for p in self.added]

        return sorted(entries)


def _parent_dirs(path: str) -> list[str]:
    """The folders above a posix path, outermost first: "a/b/c.txt" -> ["a", "a/b"]."""
    parts = path.split("/")[:-1]
    return ["/".join(parts[: i + 1]) for i in range(len(parts))]


def _outermost_new_dir(path: str, known_dirs: Collection[str]) -> str | None:
    """The outermost folder above `path` that isn't in `known_dirs`, or None."""
    return next((d for d in _parent_dirs(path) if d not in known_dirs), None)
