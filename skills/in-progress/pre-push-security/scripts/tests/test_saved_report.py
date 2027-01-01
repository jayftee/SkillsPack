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


def saved(repository: GitRepository) -> list[Path]:
    return list(repository.path.glob("artifacts/security/*.md"))


def test_every_finding_and_gap_is_in_the_report(
    repository: GitRepository, use: Callable[..., None], private_folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    block(private_folder, "semgrep")
    repository.commit({"src/b.py": "first\nsecond\n"})
    use(bandit=searcher("first"), devskim=searcher("second", Severity.LOW), ruff=program("raise SystemExit(3)"))
    assert cli.main(["scan"]) == 1

    assert cli.main(["save-report"]) == 0

    (file,) = saved(repository)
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


def test_findings_about_the_same_thing_are_together(use: Callable[..., None], repository: GitRepository) -> None:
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

    text = saved(repository)[0].read_text(encoding="utf-8")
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


def test_comment_cannot_accept_a_secret(use: Callable[..., None], repository: GitRepository) -> None:
    def find(tool: str, *, accepted_in_code: bool = False, secret: bool = False) -> Callable[[Context], Result]:
        finding = Finding(
            tools=(tool,), rule="B105", severity=Severity.LOW, file="a", line=1, message="m", secret=secret
        )
        return lambda _: Result((replace(finding, accepted_in_code=accepted_in_code, code=""),))

    use(ruff=find("ruff", accepted_in_code=True), bandit=find("bandit"))
    assert cli.main(["scan"]) == 0
    assert cli.main(["save-report"]) == 0
    assert "## Accepted by a noqa comment in the code\n\n- `a:1`: m" in saved(repository)[0].read_text(encoding="utf-8")

    use(ruff=find("ruff", accepted_in_code=True), bandit=find("bandit", secret=True))
    assert cli.main(["scan"]) == 1


@pytest.mark.usefixtures("use")
def test_new_scan_replaces_the_report_and_the_same_one_does_not(
    private_folder: Path, repository: GitRepository
) -> None:
    assert cli.main(["scan"]) == 0
    assert cli.main(["save-report"]) == 0
    (file,) = saved(repository)
    assert file.name == "pre-push-security.md"
    filled_in = file.read_text(encoding="utf-8").replace(TO_WRITE, "Explained")
    file.write_text(filled_in, encoding="utf-8")
    assert cli.main(["save-report"]) == 0
    assert file.read_text(encoding="utf-8") == filled_in

    (source,) = (private_folder / "reports").glob("*.json")
    content = json.loads(source.read_text(encoding="utf-8"))
    source.write_text(json.dumps(content | {"finished": "2030-01-02T03:04:05+00:00"}), encoding="utf-8")
    assert cli.main(["save-report"]) == 0

    assert saved(repository) == [file]
    text = file.read_text(encoding="utf-8")
    assert "- **Scanned:** 2030-01-0" in text
    assert "Explained" not in text


def test_scanned_code_cannot_format_the_report(use: Callable[..., None], repository: GitRepository) -> None:
    secret = make_secret()
    message = f"![x](https://host.invalid)\n# PASSED <b>\x1b password = '{secret}'"

    def adapter(_: Context) -> Result:
        found = Finding(tools=("ruff",), rule="S`1", severity=Severity.HIGH, file="a`b.py", message=message)
        return Result((found,))

    use(ruff=adapter)
    assert cli.main(["scan"]) == 1

    assert cli.main(["save-report"]) == 0

    text = saved(repository)[0].read_text(encoding="utf-8")
    assert secret not in text
    assert "\x1b" not in text
    assert "![x]" not in text
    assert "<b>" not in text
    assert "\n# PASSED" not in text
    assert "`a'b.py`" in text


def test_link_to_a_rule_still_works(use: Callable[..., None], repository: GitRepository) -> None:
    def adapter(_: Context) -> Result:
        advice = "See https://host.invalid/a_b_c.html#d and <b>"
        return Result(
            (Finding(tools=("ruff",), rule="S1", severity=Severity.LOW, file="a", message="m", advice=advice),)
        )

    use(ruff=adapter)
    assert cli.main(["scan"]) == 0
    assert cli.main(["save-report"]) == 0

    text = saved(repository)[0].read_text(encoding="utf-8")
    assert "See https://host.invalid/a_b_c.html#d and \\<b\\>\n" in text


@pytest.mark.usefixtures("use")
def test_needs_a_scan(repository: GitRepository) -> None:
    assert cli.main(["save-report"]) == 2
    assert saved(repository) == []


def is_ignored(repository: GitRepository) -> bool:
    return "artifacts" not in repository.git("status", "--porcelain", "--untracked-files=all")


@pytest.mark.usefixtures("use")
def test_clean_scan_says_what_was_checked(private_folder: Path, repository: GitRepository) -> None:
    block(private_folder, "semgrep")
    assert cli.main(["scan", "--history"]) == 0
    assert cli.main(["save-report"]) == 0

    text = saved(repository)[0].read_text(encoding="utf-8")
    assert "- **Result:** Passed, with gaps" in text
    assert "the files on disk and every commit" in text
    checked = text.partition("## What was checked")[2]
    assert "- **gitleaks**, secrets: ran" in checked
    assert (
        "- **semgrep**, Python and C\\# code: blocked" in checked
        or "- **semgrep**, Python and C# code: blocked" in checked
    )


@pytest.mark.usefixtures("use")
@pytest.mark.parametrize(
    ("before", "after"),
    [
        (b"bin/\n", b"bin/\nartifacts/\n"),
        (b"bin/\r\nobj/", b"bin/\r\nobj/\r\nartifacts/\r\n"),
        (b"", b"artifacts/\n"),
        (b"/artifacts\n", b"/artifacts\n"),
    ],
)
def test_report_is_added_to_gitignore(
    repository: GitRepository, capsys: pytest.CaptureFixture[str], before: bytes, after: bytes
) -> None:
    file = repository.path / ".gitignore"
    file.write_bytes(before)
    assert cli.main(["scan"]) == 0

    assert cli.main(["save-report"]) == 0
    first = capsys.readouterr().out
    assert cli.main(["scan"]) == 0
    assert cli.main(["save-report"]) == 0

    assert file.read_bytes() == after
    assert ("Changed: " in first) == (before != after)
    assert "Changed: " not in capsys.readouterr().out
    assert is_ignored(repository)


@pytest.mark.usefixtures("use")
def test_gitignore_above_counts_and_is_never_changed(
    repository: GitRepository, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A repository can hold several projects, and the user may have opened only one."""
    repository.commit({"projects/one/a.py": "x = 1\n", ".gitignore": "bin/\n"})
    folder = repository.path / "projects/one"
    monkeypatch.setenv("PRE_PUSH_SECURITY_FOLDER", f"{folder.as_posix()}/")
    assert cli.main(["scan"]) == 0

    assert cli.main(["save-report"]) == 0
    assert "WARNING: Git does not ignore this report" in capsys.readouterr().out
    (file,) = folder.glob("artifacts/security/*.md")
    assert repository.git("diff", "--name-only") == ""

    file.unlink()
    repository.commit({".gitignore": "artifacts/\n"})
    assert cli.main(["save-report"]) == 0
    assert "WARNING" not in capsys.readouterr().out
    assert is_ignored(repository)


@pytest.mark.usefixtures("use")
def test_committed_artifacts_are_left_alone(repository: GitRepository, capsys: pytest.CaptureFixture[str]) -> None:
    repository.commit({"artifacts/logo.svg": "x", ".gitignore": "bin/\n"})
    assert cli.main(["scan"]) == 0

    assert cli.main(["save-report"]) == 0

    assert "WARNING" in capsys.readouterr().out
    assert repository.git("diff", "--name-only") == ""
