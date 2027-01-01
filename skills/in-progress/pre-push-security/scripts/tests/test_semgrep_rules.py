"""Tests of the Semgrep rules download, from a small local repository with the same traps as the real one."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import json
from pathlib import Path
import shutil

from app import config, semgrep_rules, setup
from app.config import load_tools
from app.errors import ExitCode
from app.settings import Settings
import pytest
from tests.helpers import SCRIPTS, GitRepository

OTHERS = frozenset(load_tools().keys() - {"semgrep-rules", "python"})
WANTED = {"python/lang/eval.yaml", "csharp/sql.yaml", "generic/secrets/key.yaml"}
UNWANTED = {
    "python/lang/eval.py",
    "python/lang/eval.test.yaml",
    "python/lang/python-reverse-shell.py",
    "python/lang/python-reverse-shell.yaml",
    "java/other.yaml",
    "template.yaml",
    "README.md",
}


@dataclass
class Rules:
    """The local repository, and the folder where its rules are installed."""

    repository: GitRepository
    folder: Path

    def install(self) -> ExitCode:
        return setup.install_tools(Settings(OTHERS))


@pytest.fixture
def rules(
    make_repository: Callable[[str], GitRepository],
    workspace: Path,
    private_folder: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Rules:
    repository = make_repository("semgrep rules")
    commit = repository.commit({name: f"harmless content of {name}\n" for name in WANTED | UNWANTED})
    repository.git("config", "uploadpack.allowFilter", "true")
    repository.git("config", "uploadpack.allowAnySHA1InWant", "true")

    folder = workspace / "config"
    shutil.copytree(SCRIPTS / "config", folder)
    content = json.loads((folder / "tools.json").read_text(encoding="utf-8"))
    content["tools"]["semgrep-rules"] |= {
        "url": f"file:///{repository.path.as_posix()}",
        "version": commit,
        "forbidden_blob": repository.git("rev-parse", "HEAD:python/lang/python-reverse-shell.py"),
    }
    (folder / "tools.json").write_text(json.dumps(content), encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_ROOT", folder)
    return Rules(repository, private_folder / "rules/semgrep")


def test_only_rule_definitions_are_kept(rules: Rules) -> None:
    assert rules.install() == ExitCode.PASSED

    files = {file.relative_to(rules.folder).as_posix() for file in rules.folder.rglob("*") if file.is_file()}
    assert files == WANTED
    assert not (rules.folder / ".git").exists()
    state = json.loads((rules.folder.parents[1] / "state.json").read_text(encoding="utf-8"))
    assert state["tools"]["semgrep-rules"]["version"] == rules.repository.git("rev-parse", "HEAD")


def test_flagged_file_in_git_data_is_refused(rules: Rules, capsys: pytest.CaptureFixture[str]) -> None:
    # Such a server sends every file, whatever the client asks for.
    rules.repository.git("config", "uploadpack.allowFilter", "false")

    assert rules.install() == ExitCode.SETUP_NEEDED

    assert not rules.folder.exists()
    output = capsys.readouterr().err
    assert "must not be downloaded" in output
    assert "semgrep cannot be used without it" in output


@pytest.mark.parametrize("pattern", ["/python/**/*.py", "/python/**/*.test.yaml", "/missing/*.yaml"])
def test_anything_but_rules_is_refused(
    rules: Rules, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], pattern: str
) -> None:
    real_check, real_unwanted = semgrep_rules.check_files, semgrep_rules.UNWANTED

    def check(folder: Path) -> None:
        monkeypatch.setattr(semgrep_rules, "UNWANTED", real_unwanted)
        real_check(folder)

    monkeypatch.setattr(semgrep_rules, "WANTED", [pattern])
    monkeypatch.setattr(semgrep_rules, "UNWANTED", ["*reverse-shell*"])
    monkeypatch.setattr(semgrep_rules, "check_files", check)

    assert rules.install() == ExitCode.SETUP_NEEDED

    assert not rules.folder.exists()
    assert "expected only rule files" in capsys.readouterr().err
