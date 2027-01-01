"""Tests of .security-baseline.json, where a project accepts known findings."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
import json
from pathlib import Path
from typing import Any

from app import cli
from app.baseline import BASELINE_FILE
from app.context import Context, Result
from app.findings import Finding, Severity
import pytest
from tests.fake_scanners import block, push, report, searcher
from tests.helpers import GitRepository

pytestmark = pytest.mark.usefixtures("installed_tools", "no_copy_left")

TODAY = date.today()
TOMORROW, YESTERDAY = TODAY + timedelta(1), TODAY - timedelta(1)
ZERO = "0" * 40
BAD = "x = 1\neval(x)\n"


def entry(fingerprint: str, expires: date = TOMORROW, **changes: Any) -> dict[str, Any]:
    return {"fingerprint": fingerprint, "reason": "Only used by a test", "expires": str(expires)} | changes


def write(repository: GitRepository, *entries: dict[str, Any]) -> None:
    (repository.path / BASELINE_FILE).write_text(json.dumps({"accepted": entries}), encoding="utf-8")


@pytest.fixture
def fingerprint(repository: GitRepository, use: Callable[..., None], private_folder: Path) -> str:
    """Plant a problem that blocks, and return its fingerprint as the user would find it: in the report."""
    repository.commit({"src/a.py": BAD})
    use(bandit=searcher("eval"))
    assert cli.main(["scan"]) == 1
    (found,) = report(private_folder)["findings"]
    return str(found["fingerprint"])


@pytest.mark.parametrize("expires", [TODAY, TOMORROW])
def test_accepted_finding_does_not_block(
    repository: GitRepository,
    fingerprint: str,
    private_folder: Path,
    capsys: pytest.CaptureFixture[str],
    expires: date,
) -> None:
    write(repository, entry(fingerprint, expires))

    assert cli.main(["scan"]) == 0

    assert "Accepted findings: 1\n" in capsys.readouterr().out
    content = report(private_folder)
    assert content["findings"] == []
    (accepted,) = content["accepted"]
    assert (accepted["reason"], accepted["expires"]) == ("Only used by a test", str(expires))
    assert accepted["file"] == "src/a.py"


@pytest.mark.usefixtures("fingerprint")
def test_number_of_accepted_findings_is_always_shown(capsys: pytest.CaptureFixture[str]) -> None:
    capsys.readouterr()

    assert cli.main(["scan"]) == 1
    assert "Accepted findings: 0\n" in capsys.readouterr().out


def test_moved_code_still_matches_and_changed_code_does_not(repository: GitRepository, fingerprint: str) -> None:
    write(repository, entry(fingerprint))
    file = repository.path / "src/a.py"

    file.write_text("# new\n\n\ndef f(x):\n    eval(x)\n", encoding="utf-8")
    assert cli.main(["scan"]) == 0

    file.write_text("x = 1\neval(x + y)\n", encoding="utf-8")
    assert cli.main(["scan"]) == 1


def test_second_identical_line_is_not_accepted(repository: GitRepository, fingerprint: str) -> None:
    write(repository, entry(fingerprint))
    (repository.path / "src/a.py").write_text(BAD + "eval(x)\n", encoding="utf-8")

    assert cli.main(["scan"]) == 1


def test_expired_entry_blocks_again(
    repository: GitRepository, fingerprint: str, capsys: pytest.CaptureFixture[str]
) -> None:
    write(repository, entry(fingerprint, YESTERDAY))

    assert cli.main(["scan"]) == 1

    output = capsys.readouterr().out
    assert f"accepted until {YESTERDAY}, which has passed" in output
    assert "Accepted findings: 0\n" in output


def test_unused_entry_is_reported(
    repository: GitRepository, fingerprint: str, private_folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(repository, entry(fingerprint), entry("0" * 32, reason="Fixed since"))

    assert cli.main(["scan"]) == 0

    assert f'Remove them:\n  {"0" * 32} ("Fixed since")\n' in capsys.readouterr().out
    assert report(private_folder)["unused_entries"] == ["0" * 32]


@pytest.mark.usefixtures("fingerprint")
def test_entry_of_a_check_that_did_not_run_is_not_called_unused(
    repository: GitRepository, private_folder: Path
) -> None:
    write(repository, entry("0" * 32))
    block(private_folder, "semgrep")

    assert cli.main(["scan"]) == 1

    assert report(private_folder)["unused_entries"] == []


@pytest.mark.parametrize("kind", ["tool", "flag"])
def test_secret_is_refused_unless_it_is_a_false_positive(
    repository: GitRepository,
    use: Callable[..., None],
    private_folder: Path,
    capsys: pytest.CaptureFixture[str],
    kind: str,
) -> None:
    def find(context: Context) -> Result:
        flagged = {"severity": Severity.LOW, "secret": True} if kind == "flag" else {"severity": Severity.CRITICAL}
        return Result((Finding(tools=(context.check,), rule="key", file="a.py", message="A key", **flagged),))

    if kind == "tool":
        use(gitleaks=find)
    else:
        use(devskim=find)
    assert cli.main(["scan"]) == 1
    (found,) = report(private_folder)["findings"]

    write(repository, entry(found["fingerprint"]))
    assert cli.main(["scan"]) == 1
    assert "a secret cannot be accepted: revoke it" in capsys.readouterr().out

    write(repository, entry(found["fingerprint"], false_positive=True))
    assert cli.main(["scan"]) == 0

    write(repository, entry(found["fingerprint"], YESTERDAY, false_positive=True))
    assert cli.main(["scan"]) == 1


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("", "not valid"),
        ("[]", "must be a JSON object"),
        ("{}", "must be a list"),
        ('{"accept": []}', "unknown names: accept"),
        ('{"accepted": [], "accepted": []}', "appears twice"),
        ({"reason": None}, "needs a reason"),
        ({"reason": "  "}, "needs a reason"),
        ({"fingerprint": "abc"}, "copy the fingerprint"),
        ({"expires": "never"}, "must be a date"),
        ({"expires": "20990131"}, "must be a date"),
        ({"expires": 2099}, "must be a date"),
        ({"false_positive": "yes"}, "true or false"),
        ({"note": "x"}, "unknown names: note"),
        ({"reason": ...}, "entry 1 needs: reason"),
        ({"expires": ...}, "entry 1 needs: expires"),
    ],
)
@pytest.mark.usefixtures("use")
def test_invalid_file_is_never_a_pass(
    repository: GitRepository, private_folder: Path, content: str | dict[str, Any], message: str
) -> None:
    if isinstance(content, str):
        (repository.path / BASELINE_FILE).write_text(content, encoding="utf-8")
    else:
        item = entry("0" * 32) | content
        write(repository, {name: value for name, value in item.items() if value is not ...})

    assert cli.main(["scan"]) == 2

    (problem,) = report(private_folder)["did_not_run"]
    assert problem.startswith(BASELINE_FILE)
    assert message in problem


def test_same_entry_twice_is_refused(repository: GitRepository, fingerprint: str, private_folder: Path) -> None:
    write(repository, entry(fingerprint), entry(fingerprint))

    assert cli.main(["scan"]) == 1
    assert "same fingerprint" in report(private_folder)["did_not_run"][0]


def test_push_uses_the_committed_file(
    repository: GitRepository, fingerprint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(repository, entry(fingerprint))
    before = repository.git("rev-parse", "HEAD")
    assert push(monkeypatch, f"refs/heads/main {before} refs/heads/main {ZERO}") == 1

    after = repository.commit({"README.md": "Commits the baseline too\n"})
    (repository.path / BASELINE_FILE).unlink()
    assert push(monkeypatch, f"refs/heads/main {after} refs/heads/main {ZERO}") == 0


def test_finding_must_be_accepted_on_every_pushed_branch(
    repository: GitRepository, fingerprint: str, monkeypatch: pytest.MonkeyPatch, private_folder: Path
) -> None:
    first = repository.git("rev-parse", "HEAD")
    write(repository, entry(fingerprint))
    second = repository.commit({"README.md": "x\n"})

    for tips in ((first, second), (second, first)):
        lines = [f"refs/heads/{tip[:5]} {tip} refs/heads/{tip[:5]} {ZERO}" for tip in tips]
        assert push(monkeypatch, *lines) == 1
        assert report(private_folder)["accepted"] == []


def test_false_positive_in_the_commits_of_a_push(
    repository: GitRepository, use: Callable[..., None], monkeypatch: pytest.MonkeyPatch, private_folder: Path
) -> None:
    def find(context: Context) -> Result:
        if "key.txt" not in repository.git("show", "--name-only", "--format=", *context.subject.commits):
            return Result()
        return Result(
            (Finding(tools=(context.check,), rule="key", severity=Severity.CRITICAL, file="key.txt", message="A key"),)
        )

    use(gitleaks=find)
    old = repository.git("rev-parse", "HEAD")
    bad = repository.commit({"key.txt": "an example\n"})
    assert push(monkeypatch, f"refs/heads/main {bad} refs/heads/main {old}") == 1
    (found,) = report(private_folder)["findings"]

    write(repository, entry(found["fingerprint"], false_positive=True))
    accepted = repository.commit({"README.md": "x\n"})
    assert push(monkeypatch, f"refs/heads/main {accepted} refs/heads/main {old}") == 0
    assert len(report(private_folder)["accepted"]) == 1

    # The next push does not look at the old commit, so the entry matches nothing but must stay.
    later = repository.commit({"README.md": "y\n"})
    assert push(monkeypatch, f"refs/heads/main {later} refs/heads/main {accepted}") == 0
    assert report(private_folder)["unused_entries"] == []
