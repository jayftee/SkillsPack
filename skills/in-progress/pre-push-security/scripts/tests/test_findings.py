"""Tests of the common form of a finding."""

from __future__ import annotations

import ctypes
import json
from pathlib import Path
from typing import Any

from app.config import load_tools
from app.files import relative_path
from app.findings import SEVERITIES, Finding, Severity, merge_findings, severity_of
import pytest
from tests.helpers import make_secret


def finding(**changes: Any) -> Finding:
    values: dict[str, Any] = {
        "tools": ("bandit",),
        "rule": "B324",
        "severity": Severity.HIGH,
        "file": "src/a.py",
        "line": 3,
        "message": "Weak hash",
        "code": "return md5(x)",
    }
    return Finding(**values | changes)


def test_every_scanner_has_severities() -> None:
    not_scanners = {"python", "semgrep-rules", "cdxgen"}
    assert load_tools().keys() - not_scanners <= SEVERITIES.keys()


@pytest.mark.parametrize(
    ("tool", "word", "expected"),
    [
        ("bandit", "LOW", Severity.LOW),
        ("devskim", "ManualReview", Severity.LOW),
        ("semgrep", "WARNING", Severity.MEDIUM),
        ("nuget", "Moderate", Severity.MEDIUM),
        ("dotnet-analyzers", "warning", Severity.HIGH),
        ("dep-scan", "critical", Severity.CRITICAL),
        ("gitleaks", "", Severity.CRITICAL),
        ("pip-audit", "", Severity.HIGH),
        ("semgrep", "a new word", Severity.HIGH),
    ],
)
def test_severity(tool: str, word: str, expected: Severity) -> None:
    assert severity_of(tool, word) is expected


def test_matching_ruff_and_bandit_rules_are_merged() -> None:
    ruff = finding(tools=("ruff",), rule="S324", severity=Severity.MEDIUM, advice="Use SHA-256")

    for order in ([ruff, finding()], [finding(), ruff], [ruff, finding(), ruff]):
        (merged,) = merge_findings(order)
        assert merged.tools == ("bandit", "ruff")
        assert merged.severity is Severity.HIGH
        assert merged.rule == "B324"
        assert merged.advice == "Use SHA-256"
        # An accepted finding must still match if one of the two tools is blocked.
        assert merged.fingerprint == finding().fingerprint == ruff.fingerprint


def test_a_statement_of_several_lines_is_reported_once() -> None:
    def ruff(line: int) -> Finding:
        return finding(tools=("ruff",), rule="S324", severity=Severity.MEDIUM, line=line)

    (merged,) = merge_findings([ruff(3), finding(line=5, lines=(3, 6))])
    assert (merged.tools, merged.line) == (("bandit", "ruff"), 5)

    # Two problems in one statement stay apart, and so does a problem after it.
    statement = [finding(line=4, lines=(3, 6)), finding(line=5, lines=(3, 6))]
    assert [item.line for item in merge_findings([ruff(4), ruff(3), ruff(7), *statement])] == [4, 5, 7]


@pytest.mark.parametrize(
    "other", [{"line": 4}, {"file": "src/b.py"}, {"rule": "B311"}, {"tools": ("x",), "rule": "S324"}]
)
def test_different_findings_are_kept_apart(other: dict[str, Any]) -> None:
    merged = merge_findings([finding(), finding(**other)])

    assert len({item.fingerprint for item in merged}) == 2


def test_most_serious_first() -> None:
    low, high = finding(severity=Severity.LOW, line=1), finding(line=9, code="other")

    assert merge_findings([low, high]) == [high, low]


def test_fingerprint_survives_a_move_but_not_a_change() -> None:
    original = finding()

    assert finding(line=30, code="    return  md5(x)\n").fingerprint == original.fingerprint
    assert finding(code="return md5(y)").fingerprint != original.fingerprint


def test_identical_lines_have_their_own_stable_fingerprints() -> None:
    first, second = merge_findings([finding(line=9), finding(line=3)])
    moved = merge_findings([finding(line=5), finding(line=11)])

    assert first.line == 3
    assert first.fingerprint != second.fingerprint
    assert [item.fingerprint for item in moved] == [first.fingerprint, second.fingerprint]


def test_fingerprint_does_not_depend_on_the_secret() -> None:
    lines = [f'password = "{make_secret()}"' for _ in range(2)]

    assert len({finding(code=line).fingerprint for line in lines}) == 1


def test_paths_are_long_and_relative(workspace: Path) -> None:
    file = workspace / "a longer folder name/src/with space.py"
    file.parent.mkdir(parents=True)
    file.touch()
    buffer = ctypes.create_unicode_buffer(1000)
    assert ctypes.windll.kernel32.GetShortPathNameW(str(file), buffer, len(buffer))
    folder = workspace / "a longer folder name"
    reported = [str(file), buffer.value, file.as_uri(), r"src\with space.py", "src/with space.py", str(file).upper()]

    for path in reported:
        assert relative_path(path, folder) == "src/with space.py"
    assert relative_path(str(workspace / "other.py"), folder) == (workspace.resolve() / "other.py").as_posix()
    assert json.dumps(relative_path("deleted.py", folder)) == '"deleted.py"'
