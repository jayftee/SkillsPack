"""Check Python and C# code with Semgrep. It uses the downloaded rules only, and sends nothing out."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path, PurePosixPath
import shutil
import tempfile
from typing import Any

from app.context import CheckError, Context, Result, line_reader, parse_json
from app.files import name_files, relative_path
from app.findings import Finding, Severity, severity_of
from app.programs import read_report
from app.scope import Language
from app.source_files import choose_files, copy_code

OPTIONS = ["--metrics=off", "--disable-version-check", "--json", "--quiet", "--no-autofix"]
# The copy holds only what must be scanned.
OPTIONS += ["--no-git-ignore", "--max-target-bytes=0"]
# In seconds, for one rule on one file. Without a threshold, one slow rule does not make Semgrep give up on the file.
OPTIONS += ["--timeout=30", "--timeout-threshold=0"]
CODES = (0, 2, 7)
"""2 and 7 also mean that some rules could not be used. The results then name them, and the others were used."""
ENVIRONMENT = {
    # Otherwise it damages the names of files with accents.
    "PYTHONUTF8": "1",
    "SEMGREP_BASELINE_COMMIT": "",
    "SEMGREP_RULES": "",
    "SEMGREP_APP_TOKEN": "",
}
RULE_FOLDERS = {Language.PYTHON: "python", Language.CSHARP: "csharp"}
NOT_USED = {"secrets"}
"""Folders of generic rules that are left out: Gitleaks, or our own search, looks for secrets with the project's exceptions."""
OTHER_TOPICS = {"best-practice", "caching", "compatibility", "correctness", "maintainability", "performance"}
"""Categories of rules that are not about security."""
LARGEST_OTHER_FILE = 1_000_000
"""In bytes, for files that are not code. It is Semgrep's own limit."""
PARTIAL = {"PartialParsing", "Syntax error", "Lexical error", "Other syntax error"}
SLOW = {"Timeout", "Out of memory", "Stack overflow", "Fixpoint timeout"}


def check_with_semgrep(context: Context) -> Result:
    """Run Semgrep on a copy of the files.

    The project's .semgrepignore files are not copied, because Semgrep would skip what they name without a word.
    """
    target = context.subject.target
    sources = choose_files(context.subject)
    with tempfile.TemporaryDirectory(prefix="pre-push-") as temporary:
        work = Path(temporary).resolve()
        folder = work / "files"
        folder.mkdir()
        # Some rules look at the name or the folder of a file that is not code, such as a Dockerfile.
        names, unreadable = copy_code(target.folder, sources.code, folder / "code")
        names = {f"code/{copy}": file for copy, file in names.items()}
        others, more = _copy_others(target.folder, sources.others, folder)
        names |= others
        unreadable += more
        if names:
            content, hidden = _run(context, folder, work / "results.sarif")
            findings = tuple(_read_findings(content, folder, names))
            problems, gaps = _read_errors(content, folder, names)
        else:
            findings, problems, gaps, hidden = (), [], [], 0
    return Result(
        findings,
        problems=(*name_files("files that could not be read", unreadable), *problems),
        gaps=tuple(gaps),
        notes=(*sources.notes, *([f"findings hidden by nosem comments: {hidden}"] if hidden else [])),
    )


def _copy_others(source: Path, files: tuple[str, ...], folder: Path) -> tuple[dict[str, str], list[str]]:
    names: dict[str, str] = {}
    unreadable = []
    for file in files:
        if PurePosixPath(file).name in {".semgrepignore", ".gitignore"}:
            continue
        copy = f"other/{file}"
        try:
            if (source / file).stat().st_size > LARGEST_OTHER_FILE:
                continue
            (folder / copy).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / file, folder / copy)
        except OSError:
            unreadable.append(file)
        else:
            names[copy] = file
    return names, unreadable


def _run(context: Context, folder: Path, sarif: Path) -> tuple[dict[str, Any], int]:
    """Return the results, and how many findings are hidden by comments. Only the SARIF file tells the latter."""
    rules = Path(context.state.tools["semgrep-rules"]["path"])
    configs = [RULE_FOLDERS[language] for language in sorted(context.subject.languages)]
    configs += sorted(f"generic/{item.name}" for item in (rules / "generic").glob("*") if item.name not in NOT_USED)
    if missing := [config for config in configs if not (rules / config).exists()]:
        raise CheckError(f"rules are missing: {', '.join(missing)}")
    arguments = ["scan", *OPTIONS, f"--sarif-output={sarif}", *(f"--config={config}" for config in configs)]
    # Semgrep puts the path of the rules in their names. Started inside their folder, it gives the same names everywhere.
    # Never use --no-rewrite-rule-ids: when two rules have the same short name, it silently drops one of them.
    result = context.run([*arguments, str(folder)], codes=CODES, folder=rules, environment=ENVIRONMENT)
    content = parse_json(result.stdout)
    if result.returncode and not content["errors"]:
        raise CheckError(f"it ended with code {result.returncode}, and gave no reason")
    hidden = 0
    if sarif.is_file():
        report = parse_json(read_report(sarif))["runs"][0]
        hidden = sum(bool(item.get("suppressions")) for item in report["results"])
    return content, hidden


def _read_findings(content: dict[str, Any], folder: Path, names: dict[str, str]) -> Iterator[Finding]:
    read_line = line_reader(folder)
    for item in content["results"]:
        extra = item["extra"]
        details = extra["metadata"]
        if details.get("category") in OTHER_TOPICS:
            continue
        copy, line = relative_path(item["path"], folder), item["start"]["line"]
        severity = severity_of("semgrep", extra["severity"])
        if details.get("confidence") == "LOW":
            # These rules ask for a review. They cannot tell whether there is a problem.
            severity = min(severity, Severity.MEDIUM)
        links = [link for link in details.get("references", []) if isinstance(link, str)]
        yield Finding(
            tools=("semgrep",),
            rule=item["check_id"],
            severity=severity,
            file=names[copy],
            line=line,
            lines=(line, item["end"]["line"]),
            message=" ".join(extra["message"].split()),
            advice=f"See {links[0]}" if links else "",
            code=read_line(copy, line),
        )


def _read_errors(content: dict[str, Any], folder: Path, names: dict[str, str]) -> tuple[list[str], list[str]]:
    """Return what makes the scan incomplete, such as a rule that failed to load, and the files that were hard to read."""
    problems: list[str] = []
    partial: dict[str, None] = {}
    slow: dict[str, None] = {}
    for error in content["errors"]:
        kind = error["type"][0] if isinstance(error["type"], list) else error["type"]
        file = names.get(relative_path(error["path"], folder), "") if error.get("path") else ""
        if file and kind in PARTIAL:
            partial[file] = None
        elif file and kind in SLOW:
            slow[file] = None
        else:
            rule = f" {error['rule_id']}" if error.get("rule_id") else ""
            problems.append(f"{kind}{rule}: {' '.join(error['message'].split())}")
    gaps = [
        *name_files("not fully understood, so only partly checked", list(partial)),
        *name_files("some rules took too long, and were stopped", list(slow)),
    ]
    return problems, gaps
