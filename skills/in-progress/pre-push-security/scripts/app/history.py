"""Read the changes that commits make, whatever the settings of Git and of the repository are.

A user's settings can change what "git log" shows, or hide everything from the program that reads it. So each setting
that matters is given here, and commits are read from inside the .git folder, where .gitattributes does not apply.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import batched
from pathlib import Path
import re
import tempfile

from app.context import CheckError, Context
from app.scope import run_git

NEW_PREFIX = "pre-push-new/"
"""What Git writes before a file name. Gitleaks fails to remove it after a merge conflict, so it must be recognisable."""
GROUP_SIZE = 400
"""How many commits fit on a Windows command line, even with the longer names of SHA-256 repositories."""
MOST_PARENTS = 2
NOT_UNDERSTOOD = "the output of git log could not be understood"

LOG_OPTIONS = (
    "--no-walk=unsorted",
    "--text",  # or a file marked "-diff" or "binary" would be left out
    "--no-ext-diff",
    "--no-textconv",
    "--src-prefix=pre-push-old/",
    f"--dst-prefix={NEW_PREFIX}",
)
_SETTINGS = {
    "color.ui": "false",
    "core.quotePath": "false",
    "diff.noprefix": "false",
    "diff.mnemonicPrefix": "false",
    "diff.relative": "false",
    "format.pretty": "medium",
    "log.showRoot": "true",
    "log.showSignature": "false",
    "safe.bareRepository": "all",
}
LOG_ENVIRONMENT = {
    "GIT_NO_REPLACE_OBJECTS": "1",
    "GIT_CONFIG_COUNT": str(len(_SETTINGS)),
    **{f"GIT_CONFIG_KEY_{number}": name for number, name in enumerate(_SETTINGS)},
    **{f"GIT_CONFIG_VALUE_{number}": value for number, value in enumerate(_SETTINGS.values())},
}


def find_git_folder(repository: Path) -> Path:
    """Return the .git folder, which is elsewhere for a worktree."""
    return Path(run_git(repository, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())


def group_commits(repository: Path, commits: Sequence[str]) -> Iterator[list[str]]:
    """Return the arguments of "git log" for a few commits at a time.

    "git log" shows nothing for a merge unless told to. "remerge" shows what was changed by hand while merging, but only
    with two parents. Other merges are compared with each parent, which can also show what was already pushed.
    """
    text = "".join(f"{commit}\n" for commit in commits)
    lines = run_git(repository, "rev-list", "--no-walk=unsorted", "--parents", "--stdin", text=text).splitlines()
    ordinary: list[str] = []
    large: list[str] = []
    for line in lines:
        commit, *parents = line.split()
        (large if len(parents) > MOST_PARENTS else ordinary).append(commit)
    for mode, group in (("remerge", ordinary), ("separate", large)):
        for part in batched(group, GROUP_SIZE, strict=False):
            yield [*LOG_OPTIONS, f"--diff-merges={mode}", *part]


@dataclass(frozen=True)
class Addition:
    """Lines that a commit adds, one after the other."""

    commit: str
    file: str
    line: int
    """The number of the first one."""
    content: bytes


def read_additions(context: Context) -> Iterator[Addition]:
    """Return everything that the commits add.

    Git writes to a file, which is read a little at a time: a whole history may not fit in memory.
    """
    subject = context.subject
    folder = find_git_folder(subject.repository)
    with tempfile.TemporaryDirectory(prefix="pre-push-") as temporary:
        output = Path(temporary) / "log"
        for arguments in group_commits(subject.repository, subject.commits):
            options = ["--unified=0", f"--output={output}", "--format=commit %H"]
            limit = context.time_left()
            run_git(folder, "log", *options, *arguments, environment=LOG_ENVIRONMENT, time_limit=limit)
            yield from _read_log(output)


def _read_log(file: Path) -> Iterator[Addition]:
    """Read the output of "git log"."""
    commit = name = ""
    with file.open("rb") as lines:
        for line in lines:
            if line.startswith(b"commit "):
                commit = line.split()[1].decode()
            elif line.startswith(b"+++ "):
                # Git adds a tab after a name with spaces, and quotes around one with special characters.
                name = line[4:].decode("utf-8", "replace").rstrip("\r\n\t").strip('"').removeprefix(NEW_PREFIX)
            elif line.startswith(b"@@ "):
                start, added = _read_hunk(line, lines)
                if added:
                    yield Addition(commit, name, start, added)


def _read_hunk(header: bytes, lines: Iterator[bytes]) -> tuple[int, bytes]:
    """Return the number of the first added line, and the added lines.

    Code can look like any other line of the output, so the lines are counted, as the header says.
    """
    hunk = re.match(rb"@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", header)
    if not hunk:
        raise CheckError(NOT_UNDERSTOOD)
    removed, start, added = (int(number or 1) for number in hunk.groups())
    found = []
    while removed or added:
        line = next(lines, b"")
        if line.startswith(b"-"):
            removed -= 1
        elif line.startswith(b"+"):
            added -= 1
            found.append(line[1:])
        elif not line.startswith(b"\\"):  # "\ No newline at end of file"
            raise CheckError(NOT_UNDERSTOOD)
    return start, b"".join(found)
