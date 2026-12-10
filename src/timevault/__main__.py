import sys

from timevault.cli import app
from timevault.errors import TimevaultError, UnreadableFilesError


def main():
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
