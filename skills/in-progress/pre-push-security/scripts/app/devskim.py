"""Check Python and C# code with DevSkim, and with our own rules about leaks in logs and error messages."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from pathlib import Path
import re
import tempfile
from typing import Any

from app.config import CONFIG_ROOT
from app.context import CheckError, Context, Result, line_reader, parse_json
from app.files import name_files
from app.findings import Finding, Severity, severity_of
from app.programs import read_report
from app.source_files import choose_files, copy_code

TURNED_OFF = {
    # Not about security.
    "DS176209": "TODO and similar comments",
    "DS162092": "any mention of localhost",
    "DS184626": "controllers that do not derive from Controller",
    "DS600100": "a date format that confuses months and minutes",
    # These ask not to name any TLS version, even 1.3. Other rules report the outdated versions.
    **dict.fromkeys(
        (
            *("DS112835", "DS112836", "DS112837", "DS112839", "DS440000", "DS440001", "DS440010", "DS440011"),
            *("DS440012", "DS440013", "DS440014", "DS440015", "DS440016", "DS440017", "DS440020", "DS440070"),
            *("DS440071", "DS440072", "DS440075", "DS440080", "DS440100"),
        ),
        "any TLS version or elliptic curve in the code",
    ),
}
"""Rules that are not used, and what they report."""

MENTIONS = {
    "DS106863",  # DES
    "DS117838",  # a long hexadecimal number after a word such as "key"
    "DS126858",  # MD5 and SHA-1
    "DS148264",  # the numbers 18273 and 32969
    "DS169125",  # old TLS versions
    "DS169126",
    "DS169128",
    "DS173237",  # a long hexadecimal number
    "DS187371",  # ECB
    "DS197836",  # a hash and the word "time" on the same line
    "DS205001",  # --extra-index-url
}
"""Rules that react to a word, not to its use. They never block: the other tools report the real use as high."""

SECRET_RULES = {"DS173238", "DS173239", "DS173240"}
"""Private keys, access tokens and Azure storage keys."""


def check_with_devskim(context: Context) -> Result:
    """Run DevSkim on a copy of the code. It skips every folder named "bin", and can only be given one folder."""
    sources = choose_files(context.subject)
    with tempfile.TemporaryDirectory(prefix="pre-push-") as temporary:
        work = Path(temporary).resolve()
        folder = work / "files"
        names, unreadable = copy_code(context.subject.target.folder, sources.code, folder)
        problems = tuple(name_files("files that could not be read", unreadable))
        if not names:
            return Result(problems=problems, notes=sources.notes)
        report, warnings = _run(context, folder, work / "results.sarif", [])
        everything, _ = _run(context, folder, work / "everything.sarif", ["--disable-supression"])
        findings = tuple(_read_findings(report, folder, names))

    hidden = len(everything["results"]) - len(report["results"])
    return Result(
        findings,
        problems=(*problems, *warnings),
        notes=(*sources.notes, *([f"findings hidden by DevSkim comments: {hidden}"] if hidden > 0 else [])),
    )


def _run(context: Context, folder: Path, output: Path, options: Sequence[str]) -> tuple[dict[str, Any], list[str]]:
    """Return the results, and what DevSkim complained about while it went on."""
    rules = sorted(str(file) for file in (CONFIG_ROOT / "devskim-rules").glob("*.json"))
    if not rules:
        raise CheckError("our own DevSkim rules are missing")
    arguments = ["analyze", "--source-code", str(folder), "--output-file", str(output), "--file-format", "sarif"]
    arguments += ["-r", ",".join(rules), "--ignore-rule-ids", ",".join(TURNED_OFF), "--console-verbosity", "Warning"]
    dotnet = context.state.programs.get("dotnet", "")
    result = context.run([*arguments, *options], environment={"DOTNET_ROOT": str(Path(dotnet).parent)})
    content = parse_json(read_report(output) if output.is_file() else "")["runs"][0]
    complaints = re.findall(r"^\[[\d:]+ (?:WRN|ERR|FTL)\] (.*)", f"{result.stdout}\n{result.stderr}", re.MULTILINE)
    return content, [f"DevSkim could not check everything: {complaints[0]}"] if complaints else []


def _read_findings(report: dict[str, Any], folder: Path, names: dict[str, str]) -> Iterator[Finding]:
    read_line = line_reader(folder)
    rules = {rule["id"]: rule for rule in report["tool"]["driver"].get("rules", [])}
    for item in report["results"]:
        place = item["locations"][0]["physicalLocation"]
        copy, line = place["artifactLocation"]["uri"], place["region"]["startLine"]
        name = item["ruleId"]
        severity = severity_of("devskim", item["properties"]["DevSkimSeverity"])
        help_text = rules[name].get("help", {}).get("text", "")
        link = "" if name.startswith("LEAK") else f"See {rules[name].get('helpUri', '')}"
        yield Finding(
            tools=("devskim",),
            rule=name,
            severity=min(severity, Severity.MEDIUM) if name in MENTIONS else severity,
            file=names[copy],
            line=line,
            message=item["message"]["text"],
            advice=f"{help_text} {link}".strip(),
            secret=name in SECRET_RULES,
            code=read_line(copy, line),
        )
