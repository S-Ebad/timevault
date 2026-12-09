import sys
from pathlib import Path
from typing import Annotated

import cyclopts

from timevault.errors import RepositoryExistsError
from timevault.repository import Repository

app = cyclopts.App()
DEFAULT_REPO = Path(".repo")

type RepoPath = Annotated[
    Path, cyclopts.Parameter(name=["--repo", "-r"], env_var="TIMEVAULT_REPO")
]


@app.command
def init(*, repo_dir: RepoPath = DEFAULT_REPO) -> None:
    if repo_dir.exists():
        # an already initialized repository will throw an error for now
        raise RepositoryExistsError(repo_dir)

    repo = Repository.create(repo_dir)
    print(f"Repository initialized at {repo.path}")


@app.command
def backup(
    src: Path = Path("."),  # pyright: ignore[reportCallInDefaultInitializer]
    *,
    message: Annotated[str | None, cyclopts.Parameter(name=["--message", "-m"])] = None,
    repo_dir: RepoPath = DEFAULT_REPO,
) -> None:
    repo = Repository(repo_dir)
    snapshot = repo.create_snapshot(
        src,
        message=message,
    )
    print(f"Created snapshot {snapshot.id[:8]}")


@app.command(name="list")
def list_snapshots(*, repo_dir: RepoPath = DEFAULT_REPO) -> None:
    repo = Repository(repo_dir)

    snapshots = repo.list_snapshots()

    if not snapshots:

        print("No snapshots")
    else:

        for snapshot in snapshots:
            # for now, it uses snapshot's __repr__
            # will change soon
            print(repr(snapshot))


@app.command
def restore(id: str, dest: Path, /, *, repo_dir: RepoPath = DEFAULT_REPO) -> None:
    repo = Repository(repo_dir)

    snapshot = repo.get_snapshot(id)
    if snapshot is None:
        print(f"No snapshot with id: {id}")

        sys.exit(1)
    else:
        repo.restore(snapshot, dest)
