"""Tests of settings.json, read by Bash for the plan and by Python for everything else."""

from __future__ import annotations

import json
from pathlib import Path
import sys

from app import setup
from app.config import load_tools
from app.errors import ExitCode, SkillError
from app.programs import ToolBlockedError, run_tool
from app.settings import AiReview, Settings, load_settings
import pytest
from tests.helpers import SCRIPTS, run_bash, write_program

WORK_EXAMPLE = SCRIPTS / "config/settings.work-example.json"
BLOCKED_AT_WORK = {"gitleaks", "semgrep", "semgrep-rules", "dep-scan", "cdxgen"}


@pytest.fixture
def file(private_folder: Path) -> Path:
    private_folder.mkdir()
    return private_folder / "settings.json"


def planned_tools() -> set[str]:
    """Return the tools that "setup --plan" offers to install."""
    result = run_bash(SCRIPTS / "run.sh", "setup", "--plan")
    assert result.returncode == 0, result.stderr
    offered = result.stdout.partition("Blocked in ")[0]
    return {name for name, tool in load_tools().items() if f"{name} {tool['version']} (" in offered}


def test_without_a_file_nothing_is_blocked(file: Path) -> None:
    assert load_settings(file) == Settings(frozenset(), AiReview.ASK, {})


def test_work_example(file: Path) -> None:
    file.write_bytes(WORK_EXAMPLE.read_bytes())

    settings = load_settings(file)

    assert settings.blocked_tools == BLOCKED_AT_WORK
    assert settings.ai_review is AiReview.ASK
    assert planned_tools() == load_tools().keys() - BLOCKED_AT_WORK


@pytest.mark.parametrize(
    "content",
    [
        b'{"blocked_tools":["semgrep"]}',
        b'\xef\xbb\xbf{\r\n\t"blocked_tools" :\r\n [\r\n "semgrep"\r\n ]\r\n}',
        b'{"projects": {"C:\\\\[x]": {"python": "C:\\\\y"}}, "blocked_tools": [ "semgrep" , "semgrep" ]}',
    ],
)
def test_bash_and_python_agree_on_every_layout(file: Path, content: bytes) -> None:
    file.write_bytes(content)

    assert load_settings(file).blocked_tools == {"semgrep", "semgrep-rules"}
    assert planned_tools() == load_tools().keys() - {"semgrep", "semgrep-rules"}


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b'{"ai_review": "ask"}',
        b'{"blocked_tool": ["semgrep"]}',
        b'{"blocked_tools": "semgrep"}',
        b'{"blocked_tools": ["Semgrep"]}',
        b'{"blocked_tools": ["python"]}',
        b'{"blocked_tools": ["cdxgen"]}',
        b'{"blocked_tools": ["semgrep",]}',
        b'{"blocked_tools": ["semgrep" "bandit"]}',
        b'{"blocked_tools": [semgrep]}',
        b'{"blocked_tools": ["semgrep"], "blocked_tools": []}',
        '{"blocked_tools": ["semgrep"]}'.encode("utf-16"),
    ],
)
def test_unclear_blocked_tools_stop_setup(file: Path, private_folder: Path, content: bytes) -> None:
    file.write_bytes(content)

    with pytest.raises(SkillError, match=r"settings\.json") as error:
        load_settings(file)
    assert error.value.code == ExitCode.SETUP_NEEDED
    for option in ("--plan", "--apply"):
        result = run_bash(SCRIPTS / "run.sh", "setup", option)
        assert result.returncode == 3
        assert "settings.json" in result.stderr
        assert "from:" not in result.stdout
    assert list(private_folder.iterdir()) == [file]


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"ai_reviews": "off"}, "ai_reviews"),
        ({"ai_review": "no"}, "on, ask, off"),
        ({"ai_review": False}, "on, ask, off"),
        ({"projects": []}, "projects"),
        ({"projects": {r"C:\a": r"C:\b"}}, "must be a JSON object"),
        ({"projects": {r"C:\a": {"pyhton": r"C:\b"}}}, "pyhton"),
        ({"projects": {r"C:\a": {"python": "b"}}}, "full paths"),
        ({"projects": {"a": {"python": r"C:\b"}}}, "full paths"),
        ({"projects": {r"C:\a": {"python": r"C:\b"}, "c:/A/": {"python": r"C:\c"}}}, "twice"),
    ],
)
def test_other_mistakes_are_refused(file: Path, extra: dict[str, object], message: str) -> None:
    file.write_text(json.dumps({"blocked_tools": []} | extra), encoding="utf-8")

    with pytest.raises(SkillError, match=message):
        load_settings(file)


def test_environment_of_a_project(file: Path, workspace: Path) -> None:
    project = workspace / "My Project"
    projects = {str(project): {"python": str(workspace / "env")}}
    file.write_text(json.dumps({"blocked_tools": [], "projects": projects}), encoding="utf-8")

    settings = load_settings(file)

    assert settings.environment_of(Path(str(project).upper())) == workspace / "env"
    assert settings.environment_of(workspace / "other") is None


def test_blocked_tools_are_not_downloaded(monkeypatch: pytest.MonkeyPatch) -> None:
    installed: list[str] = []
    kinds = {tool["kind"] for tool in load_tools().values()}

    def pretend(job: setup.Job) -> None:
        job.folder.mkdir(parents=True)
        installed.extend(job.component.tools)

    monkeypatch.setattr(setup, "INSTALLERS", dict.fromkeys(kinds, pretend))
    monkeypatch.setattr(setup, "check_versions", lambda *_: None)

    assert setup.install_tools(load_settings(WORK_EXAMPLE)) == ExitCode.PASSED

    assert set(installed) == load_tools().keys() - BLOCKED_AT_WORK - {"python"}


def test_blocked_tool_is_not_started(workspace: Path) -> None:
    arguments = ["-c", "open('it ran', 'w').close()"]
    settings = load_settings(WORK_EXAMPLE)

    for name in BLOCKED_AT_WORK:
        with pytest.raises(ToolBlockedError, match=name):
            run_tool(name, Path(sys.executable), arguments, settings, workspace)
    assert not (workspace / "it ran").exists()

    assert run_tool("bandit", Path(sys.executable), arguments, settings, workspace).returncode == 0
    assert (workspace / "it ran").exists()


def test_environment_without_allowed_tools_is_not_created(file: Path, private_folder: Path) -> None:
    file.write_text('{"blocked_tools": ["ruff", "bandit", "pip-audit", "semgrep"]}', encoding="utf-8")
    version = load_tools()["python"]["version"]
    write_program(private_folder / "python/tools/python.exe", f"echo {version}")

    result = run_bash(SCRIPTS / "run.sh", "setup", "--plan")
    assert "venv-main" not in result.stdout
    run_bash(SCRIPTS / "run.sh", "setup", "--apply")

    assert not (private_folder / "venv-main").exists()
