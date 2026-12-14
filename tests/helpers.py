"""Small helpers shared by test files (fixtures live in conftest.py)."""

from pathlib import Path

from timevault.snapshot import Snapshot


def read_tree(root: Path) -> dict[str, bytes]:
    """Every file under `root` as {relative posix path: contents}, for comparing folders."""
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file()
    }


def make_snapshot(
    entries: dict[str, str] | None = None,
    *,
    message: str | None = None,
) -> Snapshot:
    """A real snapshot from `Snapshot.create`, so its id is valid.

    `created_at` is the current time, so snapshots made one after another are in
    order: to get an older and a newer one, create the older one first.
    """
    entries = entries if entries is not None else {"a.txt": "0" * 64}
    return Snapshot.create(entries, message=message)
