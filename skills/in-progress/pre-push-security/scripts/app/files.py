"""Work with files and folders."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path
import re
import shutil
import stat

SHOWN_FILES = 5


def relative_path(path: str, folder: Path) -> str:
    """Return the path that a tool reported, relative to the scanned folder and with forward slashes.

    Both are converted to long names first: Windows may write "John Doe Smith" as JOHNDO~1. A file outside the folder keeps
    its full path.
    """
    file = Path.from_uri(path) if path.startswith("file:") else Path(path)
    file, folder = (folder / file).resolve(), folder.resolve()
    return (file.relative_to(folder) if file.is_relative_to(folder) else file).as_posix()


def find_unreadable(folder: Path, files: Iterable[str]) -> Iterator[str]:
    """Say which files cannot be opened, for example because of an antivirus. A scanner may skip them silently."""
    names = []
    for name in files:
        try:
            (folder / name).open("rb").close()
        except OSError:
            names.append(name)
    yield from name_files("files that could not be read", names)


def name_files(title: str, names: Sequence[str]) -> Iterator[str]:
    """Describe a list of files in one line, if there are any."""
    if names:
        more = ", ..." if len(names) > SHOWN_FILES else ""
        yield f"{title} ({len(names)}): {', '.join(names[:SHOWN_FILES])}{more}"


def remove_folder(folder: Path) -> None:
    """Delete a folder if it exists, including read-only files such as Git's."""

    def make_writable(function: Callable[[str], object], path: str, error: BaseException) -> None:
        if not isinstance(error, PermissionError):
            raise error
        Path(path).chmod(stat.S_IWRITE)
        function(path)

    if folder.exists():
        # The prefix allows paths of more than 260 characters, which a repository may contain.
        prefix = "\\\\?\\" if re.match(r"[A-Za-z]:\\", str(folder)) else ""
        shutil.rmtree(f"{prefix}{folder}", onexc=make_writable)
