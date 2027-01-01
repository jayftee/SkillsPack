"""Tests of "run.sh uninstall" and of the repair options, which must work without a usable Python."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.helpers import SCRIPTS, run_bash, snapshot

CREATED = (
    "python/tools/python.exe",
    "bin/gitleaks/gitleaks.exe",
    "venv-main/x",
    "node/x",
    "settings.json",
    "state.json",
    "skill.txt",
    "reports/my project/a report.md",
)


@pytest.fixture
def installed(private_folder: Path, workspace: Path) -> Path:
    """Return a private folder with one file of each kind, used by the hooks of two repositories."""
    for name in CREATED:
        (private_folder / name).parent.mkdir(parents=True, exist_ok=True)
        (private_folder / name).touch()
    repository = workspace / "my project"
    repository.mkdir()
    (private_folder / "hooks.txt").write_text(f"{repository}\n{workspace / 'deleted project'}\n", encoding="utf-8")
    return private_folder


def test_plan_lists_repositories_and_changes_nothing(installed: Path, workspace: Path) -> None:
    before = snapshot(workspace)

    result = run_bash(SCRIPTS / "run.sh", "uninstall", "--plan")

    assert result.returncode == 0, result.stderr
    assert f"  {workspace / 'my project'}\n" in result.stdout
    assert "deleted project" not in result.stdout
    assert "settings.json" in result.stdout
    assert "reports that you saved" in result.stdout
    assert snapshot(workspace) == before
    assert installed.exists()


def test_everything_is_removed(installed: Path, workspace: Path) -> None:
    result = run_bash(SCRIPTS / "run.sh", "uninstall", "--apply")

    assert result.returncode == 0, result.stderr
    assert result.stdout.index("my project") < result.stdout.index("Uninstalled")
    assert not installed.exists()
    assert (workspace / "my project").exists()
    assert "Nothing is installed" in run_bash(SCRIPTS / "run.sh", "uninstall", "--apply").stdout


def test_files_of_others_are_kept(installed: Path) -> None:
    (installed / "my notes.txt").touch()

    result = run_bash(SCRIPTS / "run.sh", "uninstall", "--apply")

    assert result.returncode == 0, result.stderr
    assert [file.name for file in installed.iterdir()] == ["my notes.txt"]


def test_unrelated_folder_is_refused(private_folder: Path) -> None:
    (private_folder / "bin").mkdir(parents=True)

    assert run_bash(SCRIPTS / "run.sh", "uninstall", "--apply").returncode == 4
    assert (private_folder / "bin").exists()


@pytest.mark.parametrize("arguments", [(), ("--aply",), ("--apply", "extra")])
def test_wrong_options_delete_nothing(installed: Path, arguments: tuple[str, ...]) -> None:
    assert run_bash(SCRIPTS / "run.sh", "uninstall", *arguments).returncode == 4
    assert (installed / "state.json").exists()


@pytest.mark.parametrize("option", ["--repair", "--update"])
def test_repair_does_not_install_without_a_plan(private_folder: Path, option: str) -> None:
    result = run_bash(SCRIPTS / "run.sh", "setup", option)

    assert result.returncode == 3
    assert "setup --plan" in result.stderr
    assert not private_folder.exists()
