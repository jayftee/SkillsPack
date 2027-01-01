"""Search for secrets with Gitleaks."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
import re
import sys
from typing import Any

from app.allowed import CONFIG_FILE, describe_settings, find_settings
from app.config import CONFIG_ROOT
from app.context import CheckError, Context, Result, parse_json
from app.files import find_unreadable
from app.findings import REVOKE_FIRST, Finding, Spot, severity_of
from app.history import LOG_ENVIRONMENT, NEW_PREFIX, find_git_folder, group_commits
from app.redaction import HIDDEN
from app.scope import run_git

FOUND = 10
"""The exit code for "found secrets". The usual one, 1, also means that Gitleaks failed."""
OPTIONS = ["--redact", "--no-banner", "--no-color", "--log-level=error", f"--exit-code={FOUND}"]
OPTIONS += ["--report-format=json", "--report-path=-"]
SPACES = " \t\r"


def search_with_gitleaks(context: Context) -> Result:
    """Search the commits if there are any, or else the files."""
    return _search_commits(context) if context.subject.commits else _search_files(context)


def _search_files(context: Context) -> Result:
    target = context.subject.target
    found = _run(context, ["dir", "."], target.folder)
    # Gitleaks also reads the files that Git ignores. Windows may write a name with other capitals than Git.
    names = {name.casefold(): name for name in target.files}
    found = [
        {**item, "File": names[name]} for item in found if (name := Path(item["File"]).as_posix().casefold()) in names
    ]
    return Result(
        tuple(_read_findings(found, lambda item: _read_file(target.folder / item["File"]))),
        problems=tuple(find_unreadable(target.folder, target.files)),
        notes=tuple(describe_settings(context, [target.folder])),
    )


def _search_commits(context: Context) -> Result:
    subject = context.subject
    git_folder = find_git_folder(subject.repository)
    found: dict[tuple[Any, ...], dict[str, Any]] = {}
    # A push uses the settings that are pushed, not those on disk. If branches have different ones, a secret counts unless
    # all of them allow it.
    with find_settings(context) as folders:
        for folder in folders:
            for arguments in group_commits(subject.repository, subject.commits):
                for item in _run(context, ["git", str(git_folder), f"--log-opts={' '.join(arguments)}"], folder):
                    item["File"] = item["File"].removeprefix(NEW_PREFIX)
                    place = ("Commit", "File", "RuleID", "StartLine", "StartColumn")
                    found[tuple(item[name] for name in place)] = item
        notes = tuple(describe_settings(context, folders))

    def read(item: dict[str, Any]) -> str:
        context.time_left()
        name = f"{item['Commit']}:{item['File']}"
        return run_git(subject.repository, "cat-file", "blob", name, accepted=(0, 128), encoding="latin-1")

    return Result(tuple(_read_findings(found.values(), read)), notes=notes)


def _run(context: Context, arguments: list[str], folder: Path) -> list[dict[str, Any]]:
    """Run Gitleaks in the folder that holds the project's settings, and return what it found.

    When Git fails, Gitleaks still ends with 0 and an empty list. Only its error output shows that it searched nothing.
    """
    own = folder / CONFIG_FILE
    config = own if own.is_file() else CONFIG_ROOT / "gitleaks.toml"
    options = [*OPTIONS, f"--config={config}"]
    result = context.run([*arguments, *options], codes=(0, FOUND), folder=folder, environment=LOG_ENVIRONMENT)
    if errors := result.stderr.strip():
        raise CheckError(f"gitleaks could not search everything: {errors.splitlines()[0]}")
    found: list[dict[str, Any]] = parse_json(result.stdout)
    return found


def _read_file(file: Path) -> str:
    return file.read_text(encoding="latin-1")


def _read_findings(found: Iterable[dict[str, Any]], read: Callable[[dict[str, Any]], str]) -> Iterator[Finding]:
    """Convert what Gitleaks found. "read" returns the content of a file, with one character for each byte.

    The rest of the line is added to the fingerprint. Gitleaks shows only the secret, hidden, for most kinds of token, so
    that accepting one of them would accept every other one that is later added to the same file.
    """
    files: defaultdict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for item in found:
        files[item["Commit"], item["File"]].append(item)
    for (commit, file), items in files.items():
        lines = read(items[0]).split("\n")
        for item in items:
            number = item["StartLine"]
            line = lines[number - 1] if number <= len(lines) else ""
            words = [_find_word(line, other) for other in items if other["StartLine"] == number]
            text = item["Description"] or f"Found by the rule {item['RuleID']}"
            yield Finding(
                tools=("gitleaks",),
                rule=item["RuleID"],
                severity=severity_of("gitleaks"),
                file=file,
                line=number,
                message=f"{text.rstrip('.')}{f', in commit {commit[:8]}' if commit else ''}",
                advice=REVOKE_FIRST,
                code=f"{item['Match']} {_hide_words(line, words)}",
                spot=_find_spot(line, item),
            )


def _find_spot(line: str, item: dict[str, Any]) -> Spot:
    """Return where the secret is, in characters. Gitleaks counts bytes, and sometimes one too many."""
    start, end = (
        len(line[: max(column, 0)].encode("latin-1").decode("utf-8", "replace"))
        for column in (item["StartColumn"] - 2, item["EndColumn"])
    )
    return Spot(item["Commit"], start, end if item["EndLine"] == item["StartLine"] else sys.maxsize)


def _find_word(line: str, item: dict[str, Any]) -> tuple[int, int]:
    """Return where the secret is in the line, with everything that touches it.

    Gitleaks counts one column too many, except in the first line that it reads, which differs between a file and a
    commit. Going on to the next space gives the same result for both.
    """
    start = max(item["StartColumn"] - 2, 0)
    while start < len(line) and line[start] in SPACES:
        start += 1
    while start > 0 and line[start - 1] not in SPACES:
        start -= 1
    end = min(item["EndColumn"], len(line)) if item["EndLine"] == item["StartLine"] else len(line)
    while end > start and line[end - 1] in SPACES:
        end -= 1
    while end < len(line) and line[end] not in SPACES:
        end += 1
    return start, max(start, end)


def _hide_words(line: str, words: Iterable[tuple[int, int]]) -> str:
    """Return the line without these words. They must not count in a fingerprint, which could be used to guess them."""
    hidden = list(line)
    for start, end in words:
        hidden[start:end] = ["\0"] * (end - start)
    return re.sub("\0+", HIDDEN, "".join(hidden)).encode("latin-1").decode("utf-8", "replace")
