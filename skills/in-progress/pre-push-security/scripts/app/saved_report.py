"""Write a report for people to read, in the folder "artifacts" of their project.

The facts come from the latest scan, so that the AI cannot lose or change any. It only adds the explanations.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator
from datetime import datetime
import json
from pathlib import Path
import re
from typing import Any

from app.errors import ExitCode, SkillError
from app.plain_words import explain, is_package, topic_of
from app.report import one_line, report_file
from app.scope import run_git

TO_WRITE = "_To be written._"
FOLDER = "artifacts"
FILE = f"{FOLDER}/security/pre-push-security.md"
IGNORED = f"{FOLDER}/"
"""The line for .gitignore."""
LONGEST_MESSAGE = 1000
ABOUT = {
    "gitleaks": "secrets",
    "secrets": "secrets, our own search",
    "ruff": "Python code",
    "bandit": "Python code",
    "semgrep": "Python and C# code",
    "devskim": "Python and C# code",
    "dotnet-analyzers": "C# code",
    "pip-audit": "Python packages",
    "nuget": "C# packages",
    "dep-scan": "packages, and whether the code uses them",
}
PLAIN_LINK = re.compile(r"https://[\w./#-]+")
RESULTS = {
    "passed": "Passed",
    "findings": "Not passed: some findings must be fixed",
    "incomplete": "Incomplete: some checks did not run, so this is not a pass",
}


def save_report(repository: Path, folder: Path) -> None:
    """Write the latest scan as Markdown in the folder where the user is, and print where.

    It replaces the report of an earlier scan. One of the same scan is kept, because it may be filled in.
    """
    source = report_file(repository)
    if not source.exists():
        raise SkillError('there is no result to save yet. Run "scan" first', ExitCode.INCOMPLETE)
    report: dict[str, Any] = json.loads(source.read_text(encoding="utf-8"))
    finished = f"{datetime.fromisoformat(report['finished']).astimezone():%Y-%m-%d %H:%M:%S}"
    file = folder / FILE
    if file.exists() and f"- **Scanned:** {finished}," in file.read_text(encoding="utf-8", errors="replace"):
        print(f"This scan was saved before, and the file was not changed: {file}")
        return
    text = "\n".join(_write(repository, report, finished))
    try:
        # First, so that Git never sees the report.
        message = _keep_out_of_git(folder, file)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(f"{text}\n", encoding="utf-8", errors="replace", newline="\n")
    except OSError as error:
        raise SkillError(f"the report could not be written to {file}: {error.strerror}") from None
    print(f"Saved: {file}")
    if message:
        print(message)
    if count := text.count(TO_WRITE):
        print(f'Parts to fill in, marked "{TO_WRITE}": {count}')


def _keep_out_of_git(folder: Path, file: Path) -> str:
    """Make Git ignore the report if the folder has a .gitignore. Return what to tell the user, if there is anything."""
    if _is_ignored(folder, file):
        return ""
    settings = folder / ".gitignore"
    # Files that Git already has in that folder are there on purpose.
    if settings.is_file() and not settings.is_symlink() and not run_git(folder, "ls-files", "--", FOLDER).strip():
        before = settings.read_bytes()
        end = b"\r\n" if b"\r\n" in before else b"\n"
        start = end if before and not before.endswith(b"\n") else b""
        settings.write_bytes(before + start + IGNORED.encode() + end)
        if _is_ignored(folder, file):
            return f'Changed: "{IGNORED}" was added to {settings}, so that Git ignores the report'
        settings.write_bytes(before)
    return (
        f"WARNING: Git does not ignore this report, so it could be committed. It lists the weaknesses of the project. "
        f'Add "{IGNORED}" to the .gitignore that the project uses'
    )


def _is_ignored(folder: Path, file: Path) -> bool:
    """Ask Git, which also reads the .gitignore files of the folders above."""
    return bool(run_git(folder, "check-ignore", "--", file.relative_to(folder).as_posix(), accepted=(0, 1)).strip())


def _write(repository: Path, report: dict[str, Any], finished: str) -> Iterator[str]:
    result = RESULTS[report["result"]]
    if report["result"] == "passed" and report["gaps"]:
        result += ", with gaps"
    what = "the commits of a push" if report["command"] == "hook" else "the files on disk"
    if report["command"] != "hook":
        what += " and every commit" if report.get("history") else ". Earlier commits were not searched for secrets"
    yield f"# Security report: {_text(repository.name)}"
    yield f"\n- **Scanned:** {finished}, {what}\n- **Result:** {result}\n- **Folder:** {_code(str(repository))}"

    blocking = [finding for finding in report["findings"] if finding["blocks"]]
    others = [finding for finding in report["findings"] if not finding["blocks"]]
    yield f"\n## Must be fixed ({len(blocking)})"
    for number, group in enumerate(_group(blocking), 1):
        yield from _facts(group, f"{number}. ")
        yield f"- **Why it matters here:** {TO_WRITE}"
        yield f"- **What the fix looks like:** {TO_WRITE}"
        yield "- **Status:** open"
    yield f"\n## Does not block a push ({len(others)})"
    for group in _group(others):
        yield from _facts(group)
        yield "- **Status:** open"
    yield f"\n## AI review\n\n{TO_WRITE}"
    yield from _list("Accepted by the project", (_accepted(finding) for finding in report["accepted"]))
    in_comments = (f"{_code(_place(item))}: {_text(item['message'])}" for item in report.get("accepted_in_code", ()))
    yield from _list("Accepted by a noqa comment in the code", in_comments)
    yield from _list("Should have been checked, and was not", map(_text, report["did_not_run"]))
    yield from _list("Not checked on this computer", map(_text, report["gaps"]))
    yield from _list("What was checked", map(_describe_check, report["checks"]))
    notes = (f"{check['name']}: {note}" for check in report["checks"] for note in check["notes"])
    yield from _list("Notes of the tools", dict.fromkeys(map(_text, notes)))


def _describe_check(check: dict[str, Any]) -> str:
    reason = f": {_text(check['reason'])}" if check["reason"] else ""
    about = f", {ABOUT[check['name']]}" if check["name"] in ABOUT else ""
    return f"**{_text(check['name'])}**{about}: {_text(check['status'])}{reason}"


def _group(findings: Iterable[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Put together what has the same explanation.

    What blocks is fixed in one file at a time, except a package. The rest is only a list to look at.
    """
    groups = defaultdict(list)
    for finding in findings:
        plain = explain(finding)
        by_file = finding["blocks"] and not is_package(finding)
        groups[plain.title if plain else topic_of(finding), finding["file"] if by_file else ""].append(finding)
    return list(groups.values())


def _facts(group: list[dict[str, Any]], number: str = "") -> Iterator[str]:
    """Describe a group of findings: first in plain words, then in those of the tools."""
    first = group[0]  # the most serious one
    plain = explain(first)
    files = {finding["file"] for finding in group}
    title = _text(plain.title) if plain else "Found by a tool"
    title += f" ({_code(first['file'])})" if len(files) == 1 else f" ({len(files)} files)"
    yield f"\n### {number}{first['severity'].capitalize()}: {title}\n"
    if plain or first["blocks"]:
        yield f"- **In plain words:** {plain.text if plain else TO_WRITE}"
    places = defaultdict(list)
    for finding in group:
        places[finding["message"]].append(_code(_place(finding)))
    yield "- **Where, and what the tool says:**"
    for message, names in places.items():
        yield f"  - {', '.join(dict.fromkeys(names))}: {_text(message)}"
    for usage in dict.fromkeys(finding["usage"] for finding in group if finding["usage"]):
        yield f"- **Used by the code:** {_text(usage)}"
    for advice in dict.fromkeys(finding["advice"] for finding in group if finding["advice"]):
        words = one_line(advice, LONGEST_MESSAGE).split(" ")
        # Escaping the address of a rule's page would break the link.
        text = " ".join(word if PLAIN_LINK.fullmatch(word) else _text(word) for word in words)
        yield f"- **Advice of the tool:** {text}"
    tools = sorted({tool for finding in group for tool in finding["tools"]})
    rules = dict.fromkeys(_code(finding["rule"]) for finding in group)
    yield f"- **Found by:** {', '.join(tools)}, {'rule' if len(rules) == 1 else 'rules'} {', '.join(rules)}"


def _accepted(finding: dict[str, Any]) -> str:
    return (
        f"{_code(_place(finding))}: {_text(finding['message'])} Reason: {_text(finding['reason'])} "
        f"(until {finding['expires']})"
    )


def _list(title: str, lines: Iterable[str]) -> Iterator[str]:
    if found := list(lines):
        yield f"\n## {title}\n"
        yield from (f"- {line}" for line in found)


def _place(finding: dict[str, Any]) -> str:
    return f"{finding['file']}:{finding['line']}" if finding["line"] else str(finding["file"])


def _text(text: str) -> str:
    """Write text that may come from the scanned code, so that it cannot add links, images or titles."""
    return re.sub(r"([\\`*_\[\]<>#|!])", r"\\\1", one_line(text, LONGEST_MESSAGE))


def _code(text: str) -> str:
    return f"`{one_line(text, LONGEST_MESSAGE).replace('`', "'")}`"
