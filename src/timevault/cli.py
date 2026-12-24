import sys
from collections import Counter
from pathlib import Path
from typing import Annotated

import cyclopts

from timevault.repository import ObjectProblem, Repository
from timevault.snapshot import Snapshot
from timevault.status import Change

app = cyclopts.App()
DEFAULT_REPO = Path(".repo")

restore_app = cyclopts.App(name="restore", help="Restore a snapshot into a directory.")
_ = app.command(restore_app)


def _validate_id(_type: type, value: str | None) -> None:
    if value is not None and not Repository.is_valid_id(value):
        raise ValueError("must be 8-64 lowercase hex characters")


type RepoPath = Annotated[
    Path, cyclopts.Parameter(name=["--repo", "-r"], env_var="TIMEVAULT_REPO")
]
type SnapshotId = Annotated[str, cyclopts.Parameter(validator=_validate_id)]
type SnapshotMessage = Annotated[str, cyclopts.Parameter(name=["--message", "-m"])]
type Excludes = Annotated[tuple[str, ...], cyclopts.Parameter(name=["--exclude", "-e"])]


@app.command
def init(repo_dir: RepoPath = DEFAULT_REPO) -> None:
    repo = Repository.create(repo_dir)
    print(f"Repository initialized at {repo.path}")


@app.command
def backup(
    src: Path = Path("."),  # pyright: ignore[reportCallInDefaultInitializer]
    *,
    message: SnapshotMessage | None = None,
    exclude: Excludes = (),
    repo_dir: RepoPath = DEFAULT_REPO,
) -> None:
    repo = Repository(repo_dir)
    repo.exclude(*exclude)

    previous = repo.latest_snapshot()
    snapshot = repo.create_snapshot(src, message=message)

    if previous is not None and snapshot.id == previous.id:
        print(f"No changes since snapshot {snapshot.id[:8]}, nothing saved")
    else:
        print(f"Created snapshot {snapshot.id[:8]}")


@app.command(name="list")
def list_snapshots(*, repo_dir: RepoPath = DEFAULT_REPO) -> None:
    repo = Repository(repo_dir)
    snapshots = repo.list_snapshots()

    if not snapshots:
        print("No snapshots", file=sys.stderr)
        sys.exit(1)
    else:
        for snapshot in snapshots:
            print(snapshot)


# ASCII on purpose: some terminals (e.g. Windows with redirected output) can't print other symbols
_PROBLEM_SYMBOLS = {
    ObjectProblem.DAMAGED: "!",
    ObjectProblem.MISSING: "?",
    ObjectProblem.UNREADABLE: "~",
}


@app.command
def verify(id: SnapshotId | None = None, *, repo_dir: RepoPath = DEFAULT_REPO) -> None:
    repo = Repository(repo_dir)

    snapshot = None
    if id is not None:
        snapshot = repo.get_snapshot(id)

        if snapshot is None:
            print(f"No snapshot with id: {id}", file=sys.stderr)
            sys.exit(1)

    target = f"snapshot {snapshot.id[:8]}" if snapshot is not None else "all snapshots"
    bad = repo.verify(snapshot)

    if not bad:
        print(f"Verified {target}: all objects OK")
        return

    counts = Counter(b.problem for b in bad.values())
    summary = ", ".join(f"{counts[p]} {p}" for p in ObjectProblem if counts[p])
    print(f"Verified {target}: {summary} object(s)", file=sys.stderr)

    for key, b in bad.items():
        for path in b.paths:
            print(
                f"  {_PROBLEM_SYMBOLS[b.problem]} {path}  (object {key[:8]})",
                file=sys.stderr,
            )

    legend = "  ".join(f"{_PROBLEM_SYMBOLS[p]} {p}" for p in ObjectProblem if counts[p])
    print(f"  ({legend})", file=sys.stderr)
    sys.exit(1)


@app.command
def status(
    src: Path = Path("."),  # pyright: ignore[reportCallInDefaultInitializer]
    *,
    exclude: Excludes = (),
    repo_dir: RepoPath = DEFAULT_REPO,
) -> None:
    """Show what a backup of SRC would record since the latest snapshot."""
    repo = Repository(repo_dir)
    repo.exclude(*exclude)

    changes = repo.status(src)

    if not changes:
        print("No changes")
        return

    for path, change in changes.by_path(collapse_new_dirs=True):
        print(f"{change.symbol} {path}")

    print(", ".join(f"{len(changes.of(c))} {c}" for c in Change if changes.of(c)))


def _restore(repo: Repository, snapshot: Snapshot, dest: Path) -> None:
    repo.restore(snapshot, dest)
    count = len(snapshot.entries)
    files = f"{count} file(s)"

    print(f"Restored snapshot {snapshot.id[:8]} ({files} to {dest})")


@restore_app.default
def restore(id: str, dest: Path, /, *, repo_dir: RepoPath = DEFAULT_REPO) -> None:
    repo = Repository(repo_dir)
    snapshot = repo.get_snapshot(id)

    if snapshot is None:
        print(f"No snapshot with id: {id}", file=sys.stderr)
        sys.exit(1)

    _restore(repo, snapshot, dest)


@restore_app.command(name="latest")
def restore_latest(dest: Path, /, *, repo_dir: RepoPath = DEFAULT_REPO) -> None:
    repo = Repository(repo_dir)
    snapshot = repo.latest_snapshot()

    if snapshot is None:
        print("No snapshots", file=sys.stderr)
        sys.exit(1)

    _restore(repo, snapshot, dest)
