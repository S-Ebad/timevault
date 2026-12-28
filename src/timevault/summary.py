"""What `timevault list` shows about a snapshot: one line, without its files.

A `Snapshot` holds an entry for every file it contains. Loading one means reading all
of them from the database and recomputing its id, which is slow when all you want
is a line like this:

    b877b7f2  2026-12-27 19:17  17206 files  nightly

A `SnapshotSummary` holds only what that line needs. The database counts the files
itself, so listing 100 snapshots of 17,000 files takes 0.25 s instead of 11 s.

Which one to use:

- `Repository.summaries()` to show or choose snapshots
- `Repository.get_snapshot(id)` or `latest_snapshot()` to work with a snapshot's files

    for summary in repo.summaries():
        print(summary)
"""

from dataclasses import dataclass
from datetime import datetime
from typing import override


@dataclass(frozen=True, slots=True)
class SnapshotSummary:
    """A snapshot's id, date, message and file count, but not its files.

    The id isn't checked against the contents: only loading the `Snapshot` does that.
    So a snapshot that was damaged or edited by hand still shows up in a listing, and
    `Repository.verify` is what reports it.
    """

    id: str
    created_at: datetime
    message: str | None
    file_count: int

    @override
    def __str__(self) -> str:
        """One line for listings. `Snapshot` uses it too, so both look the same."""
        when = self.created_at.astimezone().strftime("%Y-%m-%d %H:%M")
        noun = "file" if self.file_count == 1 else "files"

        return f"{self.id[:8]}  {when}  {self.file_count:>5} {noun:<5}  {self.message or '(no message)'}"
