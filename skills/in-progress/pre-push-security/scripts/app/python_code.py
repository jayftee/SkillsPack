"""Check Python code with Ruff and Bandit."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from pathlib import Path, PurePosixPath
import re
import sys
import tomllib
from typing import Any

from app.context import Context, Result, line_reader, parse_json
from app.files import find_unreadable, name_files, relative_path
from app.findings import Finding, Severity, severity_of
from app.programs import ProgramError
from app.scope import Target
from app.sql import is_executed

RUFF_OPTIONS = ["check", "--select=S", "--output-format=json", "--no-cache"]
# A project can ask Ruff to correct the code, or to skip files even when they are named. A scan does neither.
RUFF_OPTIONS += ["--no-fix", "--no-fix-only", "--no-force-exclude"]
# Otherwise, syntax that is newer than the project's oldest version counts as an error. Bandit reads the same version.
RUFF_OPTIONS += [f"--target-version=py{sys.version_info[0]}{sys.version_info[1]}"]
# Without "--exclude=", Bandit skips every path that contains ".git", such as .github/a.py.
BANDIT_OPTIONS = ["--format=json", "--quiet", "--exclude="]
BANDIT_ENVIRONMENT = {"PYTHONUTF8": "1"}
"""Otherwise it writes the names of files in the code page of Windows."""
SQL_RULE = "B608"
"""SQL built from strings."""
NOT_PYTHON = "not valid Python, so not checked"
LONGEST_COMMAND = 24_000
"""In characters. Windows allows 32,767, with the program and the options."""


def check_with_ruff(context: Context) -> Result:
    """Run Ruff's security rules, with the exceptions that the project makes for some files."""
    target = context.subject.target
    files = _python_files(target)
    settings = _settings_folders(target)
    own = [file for file in files if not settings.isdisjoint(PurePosixPath(file).parents)]
    others = [file for file in files if settings.isdisjoint(PurePosixPath(file).parents)]
    notes = []
    try:
        found, hidden, undecoded = _run_ruff(context, own, [])
    except ProgramError as error:
        # For example, the project requires another version of Ruff. Its exceptions are lost, but nothing is missed.
        found, hidden, undecoded = _run_ruff(context, own, ["--isolated"])
        notes.append(f"the project's Ruff settings could not be used: {' '.join(str(error).split())}")
    # Settings in a folder above the repository, or in the user's folder, must not count.
    more = _run_ruff(context, others, ["--isolated"])
    found, hidden, undecoded = [*found, *more[0]], [*hidden, *more[1]], [*undecoded, *more[2]]

    read_line = line_reader(target.folder)
    findings, invalid, problems = [], set(undecoded), set()
    accepted = [
        item
        for item in hidden
        if _is_named(item, read_line(relative_path(item["filename"], target.folder), item["noqa_row"] or 0))
    ]
    for item in (*found, *accepted):
        file, line = relative_path(item["filename"], target.folder), item["location"]["row"]
        rule = item["code"] or ""
        if re.fullmatch(r"S\d+", rule):
            finding = Finding(
                tools=("ruff",),
                rule=rule,
                severity=severity_of("ruff", item["severity"]),
                file=file,
                line=line,
                message=item["message"],
                advice=f"See {item['url']}",
                code=read_line(file, line),
                accepted_in_code=item in accepted,
            )
            findings.append(finding)
        elif rule == "invalid-syntax":
            invalid.add(file)
        else:
            problems.add(f"Ruff could not check {file}: {item['message']}")
    if hidden:
        notes.append(f"findings hidden by comments such as noqa: {len(hidden)}")
    notebooks = [file for file in target.files if file.lower().endswith(".ipynb")]
    return Result(
        tuple(findings),
        problems=(*find_unreadable(target.folder, files), *sorted(problems)),
        gaps=(*name_files(NOT_PYTHON, sorted(invalid)), *name_files("notebooks are not checked", notebooks)),
        notes=tuple(notes),
    )


def _is_named(item: dict[str, Any], line: str) -> bool:
    """Tell whether the noqa comment names the rule. One without names is often meant for something else, such as style."""
    names = re.search(r"#\s*noqa\s*:\s*([A-Z]+\d+(?:[\s,]+[A-Z]+\d+)*)", line, re.IGNORECASE)
    return names is not None and item["code"] in re.split(r"[\s,]+", names[1].upper())


def _run_ruff(
    context: Context, files: list[str], options: list[str]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Return what Ruff found, what comments hide from it, and the files that are not in UTF-8."""
    found: list[dict[str, Any]] = []
    hidden: list[dict[str, Any]] = []
    undecoded: list[str] = []
    for group in _group_files(files):
        for extra in ([], ["--ignore-noqa"]):
            result = context.run([*RUFF_OPTIONS, *options, *extra, *group], codes=(0, 1))
            items = parse_json(result.stdout)
            if extra:
                hidden += [item for item in items if item not in found]
                continue
            found += items
            # Ruff only warns when it cannot read a file. find_unreadable() reports those that cannot be opened.
            skipped = re.findall(r"^warning: Failed to lint (.+): .*UTF-8", result.stderr, re.MULTILINE)
            undecoded += [relative_path(name, context.subject.target.folder) for name in skipped]
    return found, hidden, undecoded


def check_with_bandit(context: Context) -> Result:
    """Run Bandit on everything but tests, where "assert" and invented passwords are normal."""
    target = context.subject.target
    files = [file for file in _python_files(target) if not is_test(file)]
    read_line = line_reader(target.folder)
    findings, invalid, problems = [], [], []
    hidden = 0
    for group in _group_files(files):
        result = context.run([*BANDIT_OPTIONS, *group], codes=(0, 1), environment=BANDIT_ENVIRONMENT)
        content = parse_json(result.stdout)
        # When one of its rules fails, Bandit goes on without it. Only its error output shows that.
        if errors := re.findall(r"\tERROR\t(.*)", result.stderr):
            problems.append(f"Bandit could not check everything: {errors[0]}")
        for item in content["errors"]:
            file = relative_path(item["filename"], target.folder)
            if item["reason"].startswith("syntax error"):
                invalid.append(file)
            else:
                problems.append(f"Bandit could not check {file}: {item['reason']}")
        totals = content["metrics"]["_totals"]
        hidden += totals["nosec"] + totals["skipped_tests"]
        for item in content["results"]:
            file, line = relative_path(item["filename"], target.folder), item["line_number"]
            first, last = min(item["line_range"], default=line), max(item["line_range"], default=line)
            severity = severity_of("bandit", item["issue_severity"])
            # Bandit calls it medium. In C#, the same problem is high.
            if item["test_id"] == SQL_RULE and is_executed((target.folder / file).read_bytes(), first, last):
                severity = Severity.HIGH
            finding = Finding(
                tools=("bandit",),
                rule=item["test_id"],
                severity=severity,
                file=file,
                line=line,
                lines=(first, last),
                message=item["issue_text"],
                advice=f"See {item['more_info']}",
                code=read_line(file, line),
            )
            findings.append(finding)
    notes = (f"findings hidden by nosec comments: {hidden}",) if hidden else ()
    return Result(tuple(findings), tuple(problems), tuple(name_files(NOT_PYTHON, invalid)), notes)


def is_test(file: str) -> bool:
    """Whether a file or a folder belongs to the tests of a project."""
    path = PurePosixPath(file.lower())
    return not {"test", "tests"}.isdisjoint(path.parts) or any(
        path.match(pattern) for pattern in ("test_*.py", "*_test.py", "conftest.py")
    )


def _python_files(target: Target) -> list[str]:
    """Return the Python files, without those of a virtual environment, which are not the project's own code."""
    in_environment = is_environment(target.files)
    return [
        file for file in target.files if file.lower().endswith((".py", ".pyw", ".pyi")) and not in_environment(file)
    ]


def is_environment(files: Iterable[str]) -> Callable[[str], bool]:
    """Return a function that tells whether a file belongs to one of the virtual environments among these files."""
    environments = {PurePosixPath(file).parent for file in files if file.endswith("pyvenv.cfg")}
    return lambda file: not environments.isdisjoint(PurePosixPath(file).parents)


def _settings_folders(target: Target) -> set[PurePosixPath]:
    """Return the folders with settings for Ruff. They apply to everything below."""
    folders = set()
    for file in target.files:
        path = PurePosixPath(file)
        if path.name in {"ruff.toml", ".ruff.toml"} or (
            path.name == "pyproject.toml" and _has_ruff_section(target.folder / file)
        ):
            folders.add(path.parent)
    return folders


def _has_ruff_section(file: Path) -> bool:
    try:
        return "ruff" in tomllib.loads(file.read_text(encoding="utf-8")).get("tool", {})
    except OSError, ValueError, AttributeError, TypeError:
        return True  # Ruff refuses the file, and says why.


def _group_files(files: Iterable[str]) -> Iterator[list[str]]:
    """Split the files over several commands if needed. Without files, there is no command: Ruff would check them all."""
    group: list[str] = []
    length = 0
    for file in files:
        name = f"./{file}"  # A name may start with "-" or "@".
        if group and length + len(name) > LONGEST_COMMAND:
            yield group
            group, length = [], 0
        group.append(name)
        length += len(name) + 3  # quotes and a space
    if group:
        yield group
