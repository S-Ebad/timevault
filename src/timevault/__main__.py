import io
import sys

from timevault.cli import app
from timevault.errors import TimevaultError, UnreadableFilesError


def _use_utf8_output() -> None:
    """Print UTF-8 even where the default is a legacy encoding (e.g. Windows with
    output redirected to a file or pipe), so messages and paths never fail to print."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            _ = stream.reconfigure(encoding="utf-8")


def main():
    _use_utf8_output()

    try:
        app()
    except TimevaultError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)

    except UnreadableFilesError as e:
        print(f"error: {e.message}", file=sys.stderr)
        for err in e.exceptions:
            print(f"  {err}", file=sys.stderr)

        sys.exit(1)


if __name__ == "__main__":
    main()
