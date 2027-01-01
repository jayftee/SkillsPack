"""Tests of run.sh. A small probe replaces the Python code and reports what reached it."""

from __future__ import annotations

import _winapi
from collections.abc import Callable
import json
import os
from pathlib import Path
import shutil
import subprocess
from typing import Any

import pytest
from tests.helpers import GIT_ROOT, SCRIPTS, GitRepository, run_bash, write_program

PROBE = """\
import json, os, shutil, sys
if sys.argv[1:2] == ["exit"]:
    sys.exit(int(sys.argv[2]))
print(json.dumps({
    "arguments": sys.argv[1:],
    "environment": dict(os.environ),
    "isolated": sys.flags.isolated,
    "input": "" if sys.stdin.isatty() else sys.stdin.read(),
    "programs": {name: shutil.which(name) for name in ("sed", "curl", "git", "python")},
}))
"""


@pytest.fixture
def skill(workspace: Path) -> Path:
    """Return a copy of the skill whose Python code is the probe."""
    folder = workspace / "the skill"
    (folder / "scripts/app").mkdir(parents=True)
    shutil.copy(SCRIPTS / "run.sh", folder / "scripts")
    shutil.copytree(SCRIPTS / "config", folder / "scripts/config")
    shutil.copy(SCRIPTS / "app/integrity.py", folder / "scripts/app")
    (folder / "scripts/app/__main__.py").write_text(PROBE, encoding="utf-8")
    return folder


def probe(skill: Path, *arguments: str, **options: Any) -> dict[str, Any]:
    result = run_bash(skill / "scripts/run.sh", *arguments, **options)
    assert result.returncode == 0, result.stderr
    report: dict[str, Any] = json.loads(result.stdout)
    return report


@pytest.mark.usefixtures("private_python")
def test_fake_programs_in_path_are_not_used(skill: Path, workspace: Path) -> None:
    fakes = workspace / "fakes"
    marker = workspace / "a fake ran"
    for name in ("sed", "curl", "python", "git"):
        write_program(fakes / name, f"echo {name} >> '{marker.as_posix()}'")
        (fakes / f"{name}.cmd").write_text(f'@echo {name} >> "{marker}"\n', encoding="utf-8")
    path = f"{fakes};{os.environ['PATH']}"
    environment = {"PATH": path}
    subprocess.run([GIT_ROOT / "usr/bin/bash.exe", "-c", "git"], env=os.environ | environment, check=True)
    assert marker.exists(), "the fakes do not work, so this test would prove nothing"
    marker.unlink()

    report = probe(skill, environment=environment)

    assert not marker.exists()
    programs = report["programs"]
    assert programs["python"] is None
    for name in ("sed", "curl", "git"):
        assert Path(programs[name]).is_relative_to(GIT_ROOT)
    assert str(fakes) in report["environment"]["PRE_PUSH_SECURITY_ORIGINAL_PATH"]


@pytest.mark.usefixtures("private_python")
def test_only_wanted_settings_reach_python(skill: Path, workspace: Path) -> None:
    injected = workspace / "injected.sh"
    injected.write_text("export NODE_OPTIONS=injected\ncurl() { echo fake; }\nexport -f curl\n", encoding="utf-8")
    kept = {"HTTPS_PROXY": "http://proxy.invalid:8080", "PIP_INDEX_URL": "https://mirror.invalid/simple"}
    cleared = {
        "BASH_ENV": str(injected),
        "ENV": str(injected),
        "PYTHONPATH": str(workspace),
        "PYTHONHOME": str(workspace),
        "PYTHONSTARTUP": str(injected),
        "GIT_EXEC_PATH": str(workspace),
    }

    report = probe(skill, environment=kept | cleared)

    environment = report["environment"]
    assert report["isolated"] == 1
    assert kept.items() <= environment.items()
    assert not (cleared.keys() | {"NODE_OPTIONS"}) & environment.keys()
    assert not [name for name in environment if name.startswith("BASH_FUNC")]


@pytest.mark.usefixtures("private_python")
@pytest.mark.parametrize("kind", ["symbolic link", "junction"])
def test_starts_through_a_link(skill: Path, workspace: Path, kind: str) -> None:
    link = workspace / "project/.claude/skills/pre-push-security"
    link.parent.mkdir(parents=True)
    if kind == "junction":
        _winapi.CreateJunction(str(skill), str(link))
    else:
        try:
            link.symlink_to(skill, target_is_directory=True)
        except OSError:
            pytest.skip("creating symbolic links needs Developer Mode or an administrator")

    assert probe(link)["arguments"] == []


@pytest.mark.usefixtures("private_python")
def test_hook_input_arguments_and_repository_are_passed_on(
    skill: Path, workspace: Path, make_repository: Callable[[str], GitRepository]
) -> None:
    repository = make_repository("my project")
    arguments = ["hook", "origin", "git@host.invalid:/a/b.git", "/p:x=y", "with space"]
    line = "refs/heads/main 1111 refs/heads/main 0000\n"

    environment = {"GIT_DIR": ".git", "GIT_INDEX_FILE": str(workspace / "other index")}
    report = probe(skill, *arguments, environment=environment, folder=repository.path, text=line)

    assert report["arguments"] == arguments
    assert report["input"] == line
    assert Path(report["environment"]["PRE_PUSH_SECURITY_REPOSITORY"]) == repository.path.resolve()
    assert not {"GIT_DIR", "GIT_INDEX_FILE"} & report["environment"].keys()


@pytest.mark.usefixtures("private_python")
@pytest.mark.parametrize(
    ("started_in", "prefix", "expected"), [(".", "a b/c/", "a b/c"), (".", "", "."), ("a b/c", None, "a b/c")]
)
def test_folder_of_the_user_is_passed_on(
    skill: Path, make_repository: Callable[[str], GitRepository], started_in: str, prefix: str | None, expected: str
) -> None:
    """A Git alias always starts at the top, and gives the folder in GIT_PREFIX."""
    repository = make_repository("my project")
    (repository.path / "a b/c").mkdir(parents=True)
    environment = {} if prefix is None else {"GIT_PREFIX": prefix}

    report = probe(skill, environment=environment, folder=repository.path / started_in)

    assert Path(report["environment"]["PRE_PUSH_SECURITY_FOLDER"]) == (repository.path / expected).resolve()


@pytest.mark.usefixtures("private_python")
@pytest.mark.parametrize(("code", "expected"), [(0, 0), (1, 1), (2, 2), (77, 4)])
def test_exit_code_of_python_is_kept_or_becomes_4(skill: Path, code: int, expected: int) -> None:
    assert run_bash(skill / "scripts/run.sh", "exit", str(code)).returncode == expected


def test_missing_private_python_asks_for_setup(skill: Path) -> None:
    result = run_bash(skill / "scripts/run.sh", "scan")

    assert result.returncode == 3
    assert "setup is needed" in result.stderr


def test_refuses_wsl(skill: Path) -> None:
    result = run_bash(skill / "scripts/run.sh", environment={"WSL_DISTRO_NAME": "Ubuntu"})

    assert result.returncode == 3
    assert "WSL" in result.stderr
