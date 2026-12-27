"""Time timevault on a real folder: cold backup, unchanged backup, status, verify.

    uv run python bench/backup.py ~/Projects --runs 5

Every run uses a new repository in a temporary folder under `--work-dir`, deleted
afterwards. Put the work dir on the disk you want to measure: on tmpfs (often
`/tmp`) fsync is nearly free, so cold backups look far faster than they are.

It runs the real command in a new process each time, so results include Python's
startup, and the script keeps working when the internal API changes. Unix only:
CPU time and peak memory come from `os.wait4`.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from statistics import median
from typing import Annotated, NamedTuple

import cyclopts

DEFAULT_WORK_DIR = Path.home() / ".cache" / "timevault-bench"

type Excludes = Annotated[tuple[str, ...], cyclopts.Parameter(name=["--exclude", "-e"])]
type Runs = Annotated[
    int, cyclopts.Parameter(validator=cyclopts.validators.Number(gte=1))
]


class Sample(NamedTuple):
    """What one command cost."""

    real: float  # seconds
    user: float
    sys: float
    peak_mib: float


def timevault(*args: str | Path) -> tuple[Sample, str]:
    """Run one timevault command and return its cost and output. Exits if it fails."""
    command = [sys.executable, "-m", "timevault", *map(str, args)]

    # a file, not a pipe: nothing has to read it while the command runs
    with tempfile.TemporaryFile("w+", encoding="utf-8") as output:
        start = time.perf_counter()
        process = subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT)
        _, wait_status, usage = os.wait4(process.pid, 0)
        real = time.perf_counter() - start

        # wait4 already collected the process, so tell Popen how it ended
        process.returncode = os.waitstatus_to_exitcode(wait_status)

        _ = output.seek(0)
        text = output.read()

    if process.returncode != 0:
        sys.exit(f"`timevault {args[0]}` failed ({process.returncode}):\n{text}")

    # ru_maxrss is in bytes on macOS and KiB elsewhere
    per_mib = 1024 * 1024 if sys.platform == "darwin" else 1024
    return Sample(real, usage.ru_utime, usage.ru_stime, usage.ru_maxrss / per_mib), text


def one_run(source: Path, repo: Path, options: list[str]) -> dict[str, Sample]:
    """Time each command once, against a new repository at `repo`."""
    _ = timevault("init", "--repo", repo)
    os.sync()  # don't charge the backup for writes left over from earlier work

    cold, _ = timevault("backup", source, "--repo", repo, *options)
    os.sync()

    unchanged, text = timevault("backup", source, "--repo", repo, *options)
    if not text.startswith("No changes"):
        print("  warning: the source changed during this run", file=sys.stderr)

    status, _ = timevault("status", source, "--repo", repo, *options)
    verify, _ = timevault("verify", "--repo", repo)

    return {
        "cold backup": cold,
        "unchanged backup": unchanged,
        "status": status,
        "verify": verify,
    }


def print_table(samples: dict[str, list[Sample]]) -> None:
    """Print medians as a Markdown table."""
    print("| Command | real (median) | real (range) | user | sys | peak memory |")
    print("|---|---|---|---|---|---|")

    for name, runs in samples.items():
        real = [s.real for s in runs]
        print(
            f"| {name} | {median(real):.2f} s | {min(real):.2f}-{max(real):.2f} s "
            + f"| {median(s.user for s in runs):.2f} s "
            + f"| {median(s.sys for s in runs):.2f} s "
            + f"| {median(s.peak_mib for s in runs):.0f} MiB |"
        )


def main(
    source: Path,
    /,
    *,
    runs: Runs = 3,
    exclude: Excludes = (),
    work_dir: Path = DEFAULT_WORK_DIR,
) -> None:
    """Benchmark timevault on SOURCE.

    Parameters
    ----------
    source
        Folder to back up. It is only read, never changed.
    runs
        How many times to repeat everything. The table shows medians.
    exclude
        File or folder name to skip, passed on to timevault. Repeatable.
    work_dir
        Where to put the temporary repositories. Must be outside SOURCE.
    """
    source = source.resolve()
    work_dir = work_dir.resolve()

    if not source.is_dir():
        sys.exit(f"not a folder: {source}")

    if work_dir.is_relative_to(source):
        sys.exit(f"--work-dir must be outside the source: {work_dir}")

    work_dir.mkdir(parents=True, exist_ok=True)
    options = [f"--exclude={name}" for name in exclude]
    samples: defaultdict[str, list[Sample]] = defaultdict(list)

    # only ever delete this new folder, never a path the user gave
    temp = Path(tempfile.mkdtemp(prefix="run-", dir=work_dir))
    try:
        # read every file once, so the first run doesn't pay for a cold page cache
        print("warming the page cache...", file=sys.stderr)
        warm_repo = temp / "warm"
        _ = timevault("init", "--repo", warm_repo)
        _ = timevault("status", source, "--repo", warm_repo, *options)

        for i in range(1, runs + 1):
            repo = temp / f"repo-{i}"
            results = one_run(source, repo, options)

            for name, sample in results.items():
                samples[name].append(sample)

            times = ", ".join(f"{name} {s.real:.2f} s" for name, s in results.items())
            print(f"run {i}/{runs}: {times}", file=sys.stderr)
            shutil.rmtree(repo)
    finally:
        shutil.rmtree(temp, ignore_errors=True)

    print_table(samples)


if __name__ == "__main__":
    cyclopts.run(main)
