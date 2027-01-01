"""What the project allows in its Gitleaks settings. Our own search leaves the same things out.

Only what applies to every rule is used: our rules are not those of Gitleaks. Whatever is not understood allows nothing, so
that the secret is reported.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
import re
import tempfile
import tomllib
from typing import Any

from app.context import Context
from app.scope import run_git

CONFIG_FILE = ".gitleaks.toml"
IGNORE_FILE = ".gitleaksignore"
ALLOW_COMMENT = "gitleaks:allow"
IGNORED = re.compile(r"(?:(?P<commit>[0-9a-f]{40,64}):)?(?P<file>.+):[^:]+:(?P<line>\d+)")
"""A line of .gitleaksignore: the commit if there is one, the file, the rule and the line."""


@dataclass(frozen=True)
class Candidate:
    """Something that looks like a secret. It holds the secret itself, so never print or keep it."""

    file: str
    line: int
    commit: str
    value: str = field(repr=False)
    text: str = field(repr=False)
    """The whole line."""


class Allowed:
    """The exceptions of one version of the settings."""

    def __init__(self, folder: Path) -> None:
        """Read the settings in a folder."""
        self.lists = list(_read_lists(folder))
        file = folder / IGNORE_FILE
        lines = file.read_text(encoding="utf-8", errors="replace").splitlines() if file.is_file() else []
        matches = [match for line in lines if (match := IGNORED.fullmatch(line.strip().replace("\\", "/")))]
        self.places = {(match["commit"] or "", match["file"], int(match["line"])) for match in matches}

    def permits(self, found: Candidate) -> bool:
        """Whether the project says that this is not a secret."""
        places = {("", found.file, found.line), (found.commit, found.file, found.line)}
        return (
            ALLOW_COMMENT in found.text or bool(places & self.places) or any(_fits(item, found) for item in self.lists)
        )


def _read_lists(folder: Path) -> Iterator[dict[str, Any]]:
    """Return the lists of exceptions for every rule, with those of the file that the settings add to."""
    file = folder / CONFIG_FILE
    if not file.is_file():
        return
    text = file.read_text(encoding="utf-8", errors="replace")
    texts = [text]
    if (name := _find_extended(text)) and (folder / name).is_file():
        texts.append((folder / name).read_text(encoding="utf-8", errors="replace"))
    for content in texts:
        try:
            settings = tomllib.loads(content)
        except tomllib.TOMLDecodeError:
            continue  # Gitleaks refuses the file, and says why.
        several = settings.get("allowlists", [])
        for item in [settings.get("allowlist"), *(several if isinstance(several, list) else [])]:
            if isinstance(item, dict) and not item.get("targetRules"):
                yield item


def _fits(item: dict[str, Any], found: Candidate) -> bool:
    target = {"": found.value, "secret": found.value, "line": found.text}.get(str(item.get("regexTarget", "")))
    tests: dict[str, Callable[[str], bool]] = {
        "paths": lambda pattern: _matches(pattern, found.file),
        "regexes": lambda pattern: target is not None and _matches(pattern, target),
        "commits": lambda commit: bool(commit) and commit == found.commit,
        "stopwords": lambda word: bool(word) and word.lower() in found.value.lower(),
    }
    results = [
        any(test(value) for value in item[kind] if isinstance(value, str))
        for kind, test in tests.items()
        if isinstance(item.get(kind), list) and item[kind]
    ]
    together = all if str(item.get("condition", "")).upper() in {"AND", "&&"} else any
    return bool(results) and together(results)


def _matches(pattern: str, text: str) -> bool:
    try:
        return bool(pattern) and re.search(pattern, text) is not None
    except re.error:
        return False  # Gitleaks writes a few patterns in another way than Python.


@contextmanager
def find_settings(context: Context) -> Iterator[list[Path]]:
    """Return the folders with the settings that count: several in a push, if its branches have different ones."""
    subject = context.subject
    if not subject.commits or not subject.tips:
        yield [subject.repository if subject.commits else subject.target.folder]
        return
    with tempfile.TemporaryDirectory(prefix="pre-push-") as temporary:
        yield _export_settings(context, Path(temporary))


def _export_settings(context: Context, temporary: Path) -> list[Path]:
    """Write the project's settings, as they are in each pushed branch, to one folder for each different version."""
    repository = context.subject.repository
    versions: list[dict[str, str]] = []
    for tip in context.subject.tips:
        files = {name: text for name in (CONFIG_FILE, IGNORE_FILE) if (text := _read_pushed(repository, tip, name))}
        if CONFIG_FILE in files and (name := _find_extended(files[CONFIG_FILE])):
            files[name] = _read_pushed(repository, tip, name)
        if files not in versions:
            versions.append(files)
    folders = []
    for number, files in enumerate(versions):
        folder = temporary / str(number)
        for name, text in files.items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(text, encoding="utf-8")
        folder.mkdir(exist_ok=True)
        folders.append(folder)
    return folders


def _read_pushed(repository: Path, commit: str, name: str) -> str:
    return run_git(repository, "cat-file", "blob", f"{commit}:{name}", accepted=(0, 128))


def _find_extended(text: str) -> str:
    """Return the other settings file that this one adds to, if it is in the repository."""
    try:
        name = tomllib.loads(text).get("extend", {}).get("path", "")
    except tomllib.TOMLDecodeError, AttributeError:
        return ""  # Gitleaks refuses the file, and says why.
    path = PurePosixPath(str(name).replace("\\", "/"))
    outside = path.is_absolute() or ".." in path.parts or ":" in str(path)
    return "" if outside or not name else str(path)


def _has_allowed_lines(context: Context) -> bool:
    """Whether a comment in the scanned code tells Gitleaks to skip a line."""
    subject = context.subject
    if subject.commits:
        text = "".join(f"{commit}\n" for commit in subject.commits)
        options = ["--no-walk=unsorted", "--stdin", "--text", "--format=%H", f"-G{ALLOW_COMMENT}"]
        return bool(run_git(subject.repository, "log", *options, text=text, time_limit=context.time_left()))
    options = ["--untracked", "--files-with-matches", "--text", "--fixed-strings", "-e", ALLOW_COMMENT]
    return bool(run_git(subject.repository, "grep", *options, accepted=(0, 1), time_limit=context.time_left()))


def describe_settings(context: Context, folders: Iterable[Path]) -> Iterator[str]:
    """Say what the project tells Gitleaks to leave out, and so our own search too."""
    folders = list(folders)
    if names := [name for name in (CONFIG_FILE, IGNORE_FILE) if any((folder / name).is_file() for folder in folders)]:
        yield f"the project's own settings are in use: {' and '.join(names)}"
    if _has_allowed_lines(context):
        yield f'lines with the comment "{ALLOW_COMMENT}" are not checked'
