"""Tests of the choice to run dep-scan, or to show its last results again."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path

from app import cli
from app.baseline import BASELINE_FILE
from app.context import Context, Result
from app.findings import Finding, Severity
from app.last_run import DEPENDENCY_FILES, only_when_needed
import pytest
from tests.fake_scanners import push, report
from tests.helpers import GitRepository

pytestmark = pytest.mark.usefixtures("no_copy_left")

PINNED = "a==1\n"
ZERO = "0" * 40


class Tool:
    """A scanner that counts its runs."""

    def __init__(self) -> None:
        self.runs = 0
        self.result = Result()

    def __call__(self, _: Context) -> Result:
        self.runs += 1
        return self.result


@pytest.fixture
def tool(use: Callable[..., None], repository: GitRepository) -> Tool:
    repository.commit({"requirements.txt": PINNED})
    tool = Tool()

    def adapter(context: Context) -> Result:
        return tool(context)

    use(dep_scan=only_when_needed(adapter))
    return tool


def vulnerability(severity: Severity = Severity.HIGH) -> Finding:
    return Finding(tools=("dep-scan",), rule="CVE-1 a", severity=severity, file="requirements.txt", message="old")


def saved(private_folder: Path) -> Path:
    (file,) = (private_folder / "cache/dep-scan/results").iterdir()
    return file


def change_date(private_folder: Path, age: timedelta) -> None:
    file = saved(private_folder)
    content = json.loads(file.read_text(encoding="utf-8"))
    content["finished"] = (datetime.now(UTC) - age).isoformat()
    file.write_text(json.dumps(content), encoding="utf-8")


def test_unchanged(tool: Tool, repository: GitRepository, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["scan"]) == 0
    assert "the results of" not in capsys.readouterr().out

    repository.commit({"src/a.py": "x = 2\n"})
    assert cli.main(["scan"]) == 0

    assert tool.runs == 1
    assert "the dependencies did not change, so these are the results of" in capsys.readouterr().out


@pytest.mark.parametrize(
    "name",
    [
        *("pyproject.toml", "requirements.txt", "docs/requirements-dev.txt", "uv.lock", "a/b.csproj", "global.json"),
        *("Directory.Packages.props", "packages.config", "packages.lock.json"),
    ],
)
def test_changed(tool: Tool, repository: GitRepository, name: str) -> None:
    assert cli.main(["scan"]) == 0
    repository.commit({name: "# changed\n"})

    assert cli.main(["scan"]) == 0
    assert cli.main(["scan"]) == 0

    assert tool.runs == 2


@pytest.mark.parametrize("name", ["a.py", "README.md", "package.json", "requirements.md", "my-global.json"])
def test_other_files_do_not_count(name: str) -> None:
    assert not DEPENDENCY_FILES.search(name)


@pytest.mark.parametrize(("age", "runs"), [(6.9, 1), (7.1, 2), (-1, 2)])
@pytest.mark.usefixtures("repository")
def test_expired(tool: Tool, private_folder: Path, age: float, runs: int) -> None:
    assert cli.main(["scan"]) == 0
    change_date(private_folder, timedelta(days=age))

    assert cli.main(["scan"]) == 0

    assert tool.runs == runs


def test_forced(tool: Tool) -> None:
    for arguments in (["scan"], ["scan", "--deep"], ["scan", "--deep"]):
        assert cli.main(arguments) == 0

    assert tool.runs == 3


def test_failed(tool: Tool, private_folder: Path) -> None:
    assert cli.main(["scan"]) == 0
    tool.result = Result(problems=("it broke",))

    # A run that failed must not leave the older results behind.
    assert cli.main(["scan", "--deep"]) == 2
    assert cli.main(["scan"]) == 2
    assert tool.runs == 3
    assert list((private_folder / "cache/dep-scan/results").iterdir()) == []

    tool.result = Result()
    assert cli.main(["scan"]) == 0
    assert cli.main(["scan"]) == 0
    assert tool.runs == 4


def test_second_push_is_blocked_too(
    tool: Tool, repository: GitRepository, private_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool.result = Result((vulnerability(),), gaps=("a gap",), notes=("a note",))
    line = f"refs/heads/main {repository.git('rev-parse', 'HEAD')} refs/heads/main {ZERO}"

    assert push(monkeypatch, line) == 1
    first = report(private_folder)
    assert push(monkeypatch, line) == 1

    assert tool.runs == 1
    assert report(private_folder)["findings"] == first["findings"]
    assert report(private_folder)["gaps"] == ["dep-scan: a gap"]


def test_accepted_finding_is_not_unused(tool: Tool, repository: GitRepository, private_folder: Path) -> None:
    tool.result = Result((vulnerability(),))
    entry = {"fingerprint": vulnerability().fingerprint, "reason": "not reached", "expires": "2999-01-01"}
    repository.commit({BASELINE_FILE: json.dumps({"accepted": [entry]})})

    for _ in range(2):
        assert cli.main(["scan"]) == 0
        content = report(private_folder)
        assert (len(content["accepted"]), content["unused_entries"]) == (1, [])
    assert tool.runs == 1


@pytest.mark.parametrize("content", ["", "[]", "{}", '{"finished": 1}'])
def test_damaged_results_are_not_used(tool: Tool, private_folder: Path, content: str) -> None:
    assert cli.main(["scan"]) == 0
    saved(private_folder).write_text(content, encoding="utf-8")

    assert cli.main(["scan"]) == 0

    assert tool.runs == 2


def test_upgraded_package_counts_as_a_change(tool: Tool, repository: GitRepository, workspace: Path) -> None:
    """Otherwise, a push would still be blocked after the problem is solved."""
    repository.commit({"pyproject.toml": ""})
    folder = workspace / "environment/Lib/site-packages"
    (folder / "a-1.dist-info").mkdir(parents=True)
    assert cli.main(["set-python", str(workspace / "environment"), str(repository.path)]) == 0
    tool.result = Result((vulnerability(),))
    assert cli.main(["scan"]) == 1
    assert cli.main(["scan"]) == 1
    assert tool.runs == 1

    (folder / "a-1.dist-info").rename(folder / "a-2.dist-info")
    tool.result = Result()

    assert cli.main(["scan"]) == 0


@pytest.mark.parametrize("folder", [".", "sub"])
def test_another_environment_counts_as_a_change(
    tool: Tool, repository: GitRepository, workspace: Path, folder: str
) -> None:
    repository.commit({f"{folder}/pyproject.toml": ""})
    assert cli.main(["scan"]) == 0
    environment = workspace / "environment"
    (environment / "Lib/site-packages").mkdir(parents=True)
    assert cli.main(["set-python", str(environment), str(repository.path)]) == 0

    assert cli.main(["scan"]) == 0

    assert tool.runs == 2
