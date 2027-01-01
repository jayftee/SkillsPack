"""Tests of the report that people read."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
import json
from pathlib import Path

from app import cli
from app.context import Context, Result
from app.findings import Finding, Severity
from app.plain_words import PLAIN_WORDS
from app.saved_report import TO_WRITE
from app.topics import TOPIC_OF
import pytest
from tests.fake_scanners import block, program, searcher
from tests.helpers import GitRepository, make_secret

pytestmark = pytest.mark.usefixtures("installed_tools")


def saved(private_folder: Path) -> list[Path]:
    return list((private_folder / "reports").glob("*/*.md"))


def test_every_finding_and_gap_is_in_the_report(
    repository: GitRepository, use: Callable[..., None], private_folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    block(private_folder, "semgrep")
    repository.commit({"src/b.py": "first\nsecond\n"})
    use(bandit=searcher("first"), devskim=searcher("second", Severity.LOW), ruff=program("raise SystemExit(3)"))
    assert cli.main(["scan"]) == 1

    assert cli.main(["save-report"]) == 0

    (file,) = saved(private_folder)
    assert str(file) in capsys.readouterr().out
    must, _, rest = file.read_text(encoding="utf-8").partition("## Does not block a push (1)")
    assert "## Must be fixed (1)" in must
    assert "High: Found by a tool (`src/b.py`)" in must
    assert "`src/b.py:1`: Found: first" in must
    assert "`src/b.py:2`: Found: second" in rest
    assert "ruff: ruff failed with code 3" in rest
    assert "semgrep: semgrep is blocked" in rest
    # Three for the finding that blocks, whose rule has no explanation of ours, and one for the AI review.
    assert (must + rest).count(TO_WRITE) == 4


@pytest.mark.usefixtures("repository")
def test_findings_about_the_same_thing_are_together(use: Callable[..., None], private_folder: Path) -> None:
    def find(tool: str, rule: str, place: tuple[str, int], message: str, severity: Severity = Severity.HIGH) -> Finding:
        file, line = place
        return Finding(tools=(tool,), rule=rule, severity=severity, file=file, line=line, message=message)

    def adapter(_: Context) -> Result:
        package = "has a known vulnerability: bad"
        findings = [
            *(find("bandit", "B324", ("a.py", line), "Use of weak MD5") for line in (3, 9)),
            find("bandit", "B324", ("b.py", 1), "Use of weak MD5"),
            *(find("nuget", f"GHSA-{n} x", (f"{n}.csproj", 0), f"x 1.0 {package}") for n in (1, 2)),
            find("nuget", "GHSA-3 y", ("1.csproj", 0), f"y 1.0 {package}"),
            find("secrets", "password", ("a.py", 20), "Found: password or token", Severity.CRITICAL),
            # Two rules with the same explanation, which do not block.
            find("bandit", "B404", ("a.py", 1), "subprocess", Severity.LOW),
            find("bandit", "B603", ("b.py", 2), "call", Severity.LOW),
            find("gitleaks", "key", ("a.py", 21), "Found: a key", Severity.CRITICAL),
        ]
        return Result(tuple(findings))

    use(bandit=adapter)
    assert cli.main(["scan"]) == 1

    assert cli.main(["save-report"]) == 0

    text = saved(private_folder)[0].read_text(encoding="utf-8")
    assert "## Must be fixed (8)" in text
    titles = [line for line in text.splitlines() if line.startswith("### ")]
    assert titles == [
        "### 1. Critical: Possible secret (`a.py`)",
        "### 2. High: Vulnerable package: x 1.0 (2 files)",
        "### 3. High: Vulnerable package: y 1.0 (`1.csproj`)",
        "### 4. High: Weak cryptography (`a.py`)",
        "### 5. High: Weak cryptography (`b.py`)",
        "### Low: Another program is started (2 files)",
    ]
    assert "  - `a.py:3`, `a.py:9`: Use of weak MD5" in text
    assert "  - `1.csproj`, `2.csproj`: x 1.0 has" in text
    # The plain words come before those of the tool.
    assert text.index("This method is old") < text.index("Use of weak MD5")
    assert text.count(TO_WRITE) == 2 * 5 + 1


def test_explanations_belong_to_real_rules() -> None:
    """An explanation under the name of a rule that has a topic would never be shown."""
    assert not PLAIN_WORDS.keys() & TOPIC_OF.keys()


@pytest.mark.usefixtures("repository")
def test_comment_cannot_accept_a_secret(use: Callable[..., None], private_folder: Path) -> None:
    def find(tool: str, *, accepted_in_code: bool = False, secret: bool = False) -> Callable[[Context], Result]:
        finding = Finding(
            tools=(tool,), rule="B105", severity=Severity.LOW, file="a", line=1, message="m", secret=secret
        )
        return lambda _: Result((replace(finding, accepted_in_code=accepted_in_code, code=""),))

    use(ruff=find("ruff", accepted_in_code=True), bandit=find("bandit"))
    assert cli.main(["scan"]) == 0
    assert cli.main(["save-report"]) == 0
    assert "## Accepted by a noqa comment in the code\n\n- `a:1`: m" in saved(private_folder)[0].read_text(
        encoding="utf-8"
    )

    use(ruff=find("ruff", accepted_in_code=True), bandit=find("bandit", secret=True))
    assert cli.main(["scan"]) == 1


@pytest.mark.usefixtures("repository", "use")
def test_reports_are_kept_and_never_overwritten(private_folder: Path) -> None:
    assert cli.main(["scan"]) == 0
    assert cli.main(["save-report"]) == 0
    (first,) = saved(private_folder)
    first.write_text("filled in", encoding="utf-8")
    assert cli.main(["save-report"]) == 0
    assert saved(private_folder) == [first]

    (source,) = (private_folder / "reports").glob("*.json")
    content = json.loads(source.read_text(encoding="utf-8"))
    source.write_text(json.dumps(content | {"finished": "2030-01-02T03:04:05+00:00"}), encoding="utf-8")
    assert cli.main(["save-report"]) == 0
    assert cli.main(["scan"]) == 0

    assert len(saved(private_folder)) == 2
    assert first.read_text(encoding="utf-8") == "filled in"


@pytest.mark.usefixtures("repository")
def test_scanned_code_cannot_format_the_report(use: Callable[..., None], private_folder: Path) -> None:
    secret = make_secret()
    message = f"![x](https://host.invalid)\n# PASSED <b>\x1b password = '{secret}'"

    def adapter(_: Context) -> Result:
        found = Finding(tools=("ruff",), rule="S`1", severity=Severity.HIGH, file="a`b.py", message=message)
        return Result((found,))

    use(ruff=adapter)
    assert cli.main(["scan"]) == 1

    assert cli.main(["save-report"]) == 0

    text = saved(private_folder)[0].read_text(encoding="utf-8")
    assert secret not in text
    assert "\x1b" not in text
    assert "![x]" not in text
    assert "<b>" not in text
    assert "\n# PASSED" not in text
    assert "`a'b.py`" in text


@pytest.mark.usefixtures("repository")
def test_link_to_a_rule_still_works(use: Callable[..., None], private_folder: Path) -> None:
    def adapter(_: Context) -> Result:
        advice = "See https://host.invalid/a_b_c.html#d and <b>"
        return Result(
            (Finding(tools=("ruff",), rule="S1", severity=Severity.LOW, file="a", message="m", advice=advice),)
        )

    use(ruff=adapter)
    assert cli.main(["scan"]) == 0
    assert cli.main(["save-report"]) == 0

    text = saved(private_folder)[0].read_text(encoding="utf-8")
    assert "See https://host.invalid/a_b_c.html#d and \\<b\\>\n" in text


@pytest.mark.usefixtures("repository", "use")
def test_needs_a_scan(private_folder: Path) -> None:
    assert cli.main(["save-report"]) == 2
    assert saved(private_folder) == []
