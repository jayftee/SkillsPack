"""Start the program. run.sh runs this folder with "python -I -B"."""

import io
from pathlib import Path
import sys
import traceback

FAILED = 4


def describe(error: Exception) -> str:
    """Say what failed and where. The text of an error may hold a secret, so only the file of a file error is shown."""
    frames = traceback.extract_tb(error.__traceback__)
    place = f" at {Path(frames[-1].filename).name}:{frames[-1].lineno}" if frames else ""
    details = f": {error.strerror}: {error.filename}" if isinstance(error, OSError) else ""
    return f"{type(error).__name__}{place}{details}"


def start() -> int:
    """Run the program. Python's own exit code for a crash is 1, which would be read as "findings"."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    for stream in (sys.stdout, sys.stderr):
        # Otherwise a character that the console's code page lacks, in a file name for example, would be an error.
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    try:
        from app.cli import main  # noqa: PLC0415

        return main(sys.argv[1:])
    except Exception as error:
        print(f"pre-push-security: unexpected error: {describe(error)}", file=sys.stderr)
        return FAILED


if __name__ == "__main__":
    sys.exit(start())
