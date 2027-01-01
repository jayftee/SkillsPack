"""Decide the result of a scan, show a short summary and write the full report."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
from typing import Any

from app.baseline import BASELINE_FILE
from app.errors import ExitCode
from app.findings import Finding, Severity
from app.redaction import redact
from app.scan import Outcome, Scan, Status
from app.settings import private_folder, project_key

SHOWN_FINDINGS = 20
LONGEST_TEXT = 300


def blocks(finding: Finding) -> bool:
    """Whether a finding must be fixed before the push."""
    return finding.secret or finding.severity >= Severity.HIGH


def find_problems(scan: Scan) -> list[str]:
    """List what should have been checked and was not."""
    return _describe(scan.outcomes, Status.FAILED, "problems")


def find_gaps(scan: Scan) -> list[str]:
    """List what is not checked on this computer, or cannot be. This does not prevent a pass."""
    return _describe(scan.outcomes, Status.BLOCKED, "gaps")


def _describe(outcomes: Iterable[Outcome], status: Status, details: str) -> list[str]:
    lines = []
    for outcome in outcomes:
        reasons = [outcome.reason] if outcome.status is status else []
        # Only the reason is redacted: after the name "secrets", its first word would look like a secret.
        lines += [f"{outcome.check}: {redact(reason)}" for reason in (*reasons, *getattr(outcome.result, details))]
    # Two branches in one push usually have the same problems.
    return list(dict.fromkeys(lines))


def decide(scan: Scan) -> ExitCode:
    """Return the exit code. Findings come first, because there is something to fix. The summary shows both."""
    if any(blocks(finding) for finding in scan.findings):
        return ExitCode.FINDINGS
    return ExitCode.INCOMPLETE if find_problems(scan) else ExitCode.PASSED


def report_file(repository: Path) -> Path:
    """Return where the latest report of a repository is kept."""
    digest = hashlib.sha256(project_key(repository).encode()).hexdigest()[:8]
    return private_folder() / "reports" / f"{repository.name}-{digest}.json"


def write_report(repository: Path, command: str, scan: Scan, *, history: bool = False) -> Path:
    """Write the full report in one step."""
    code = decide(scan)
    content: dict[str, Any] = {
        "repository": str(repository),
        "command": command,
        "history": history,
        "finished": datetime.now(UTC).isoformat(timespec="seconds"),
        "result": code.name.lower(),
        "exit_code": int(code),
        "did_not_run": find_problems(scan),
        "gaps": find_gaps(scan),
        "findings": [_finding(finding) for finding in scan.findings],
        "accepted": [
            {**_finding(finding), "blocks": False, "reason": redact(entry.reason), "expires": str(entry.expires)}
            for finding, entry in scan.accepted
        ],
        "accepted_in_code": [{**_finding(finding), "blocks": False} for finding in scan.accepted_in_code],
        "not_accepted": scan.objections,
        "unused_entries": [entry.fingerprint for entry in scan.unused],
        "checks": [
            {
                "name": outcome.check,
                "status": outcome.status,
                "reason": redact(outcome.reason),
                "seconds": round(outcome.seconds, 1),
                "notes": [redact(note) for note in outcome.result.notes],
            }
            for outcome in scan.outcomes
        ],
    }
    file = report_file(repository)
    file.parent.mkdir(parents=True, exist_ok=True)
    draft = file.with_suffix(".tmp")
    draft.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", errors="replace")
    draft.replace(file)
    return file


def _finding(finding: Finding) -> dict[str, Any]:
    return {
        "severity": finding.severity.name.lower(),
        "blocks": blocks(finding),
        "secret": finding.secret,
        "file": finding.file,
        "line": finding.line,
        "rule": finding.rule,
        "topic": finding.shared_rule,
        "tools": finding.tools,
        "message": finding.message,
        "advice": finding.advice,
        "usage": finding.usage,
        "fingerprint": finding.fingerprint,
    }


def print_summary(scan: Scan, file: Path) -> None:
    """Show what matters. Everything else is in the report."""
    problems, gaps = find_problems(scan), find_gaps(scan)
    print(f"\n{_headline(scan, problems, gaps)}")
    for finding in scan.findings[:SHOWN_FINDINGS]:
        place = f"{finding.file}:{finding.line}" if finding.line else finding.file
        usage = f" ({finding.usage})" if finding.usage else ""
        source = f"{', '.join(finding.tools)} {finding.rule}"
        _print_line(f"  {finding.severity.name:<8} ", f"{place}  {finding.message}{usage} [{source}]")
        if finding.advice and blocks(finding):
            _print_line(" " * 11, finding.advice)
    if len(scan.findings) > SHOWN_FINDINGS:
        print(f"  and {len(scan.findings) - SHOWN_FINDINGS} more in the report")
    # An AI assistant reads this summary before it decides what to open, so the rule must be here too.
    with_secrets = dict.fromkeys(finding.file for finding in scan.findings if finding.secret)
    _print_list(
        "AI ASSISTANTS MUST NOT OPEN THESE FILES, even with permission to read the code. They hold a secret:",
        with_secrets,
    )
    notes = [f"{outcome.check}: {redact(note)}" for outcome in scan.outcomes for note in outcome.result.notes]
    unneeded = [
        f"{outcome.check}: {outcome.reason}" for outcome in scan.outcomes if outcome.status is Status.NOT_NEEDED
    ]
    _print_list("Did not run, although needed:", problems)
    _print_list("Gaps, not checked:", gaps)
    _print_list("Not needed here:", dict.fromkeys(unneeded))
    _print_list("Notes:", dict.fromkeys(notes))
    print(f"Accepted findings: {len(scan.accepted)}")
    in_code = (f"{item.file}:{item.line}  {item.message} [{', '.join(item.tools)}]" for item in scan.accepted_in_code)
    _print_list("Accepted by a noqa comment in the code:", in_code)
    _print_list("Not accepted any more, or never:", scan.objections)
    unused = [f'{entry.fingerprint} ("{redact(entry.reason)}")' for entry in scan.unused]
    _print_list(f"These entries of {BASELINE_FILE} match nothing. Remove them:", unused)
    print(f"Full report: {file}")


def _headline(scan: Scan, problems: list[str], gaps: list[str]) -> str:
    match decide(scan):
        case ExitCode.FINDINGS:
            count = sum(blocks(finding) for finding in scan.findings)
            also = ", and some checks did not run" if problems else ""
            return f"NOT PASSED: {count} {'finding' if count == 1 else 'findings'} must be fixed{also}."
        case ExitCode.INCOMPLETE:
            return "INCOMPLETE: some checks did not run, so this is not a pass."
        case _:
            return "PASSED WITH GAPS: some checks are not done here." if gaps else "PASSED."


def _print_list(title: str, lines: Iterable[str]) -> None:
    if lines := list(lines):
        print(title)
        for line in lines:
            _print_line("  ", line)


def _print_line(start: str, text: str) -> None:
    print(f"{start}{one_line(text, LONGEST_TEXT)}")


def one_line(text: str, longest: int) -> str:
    """Return text that may come from the scanned code on one line, without codes that control the terminal."""
    text = "".join(character if character.isprintable() else " " for character in text)
    text = " ".join(text.split())
    return text if len(text) <= longest else f"{text[:longest]}..."
