"""Tests of how the Python code installs the tools, without downloading anything."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import zipfile

from app import config, setup
from app.config import load_tools
from app.errors import ExitCode
from app.programs import ProgramError, find_files, require_success
from app.settings import Settings
from app.state import Condition, check_installation
import pytest
from tests.helpers import SCRIPTS

OTHERS = frozenset(load_tools().keys() - {"gitleaks", "python"})


@pytest.fixture
def archive(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Serve this archive instead of downloading Gitleaks, and pin its checksum."""
    file = workspace / "download.zip"
    with zipfile.ZipFile(file, "w") as content:
        content.writestr("gitleaks.exe", "not a real program")
    folder = workspace / "config"
    shutil.copytree(SCRIPTS / "config", folder)
    text = (folder / "tools.json").read_text(encoding="utf-8")
    pinned = json.loads(text)["tools"]["gitleaks"]["sha256"]
    checksum = hashlib.sha256(file.read_bytes()).hexdigest()
    (folder / "tools.json").write_text(text.replace(pinned, checksum), encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_ROOT", folder)
    monkeypatch.setattr(setup, "download", lambda _, target: shutil.copy(file, target))
    monkeypatch.setattr(setup, "check_versions", lambda *_: None)
    return file


@pytest.mark.usefixtures("archive")
def test_archive_is_installed_once(private_folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    private_folder.mkdir()
    assert setup.install_tools(Settings(OTHERS)) == ExitCode.PASSED

    monkeypatch.setattr(setup, "download", lambda *_: pytest.fail("downloaded again"))
    assert setup.install_tools(Settings(OTHERS)) == ExitCode.PASSED

    record = json.loads((private_folder / "state.json").read_text(encoding="utf-8"))["tools"]["gitleaks"]
    assert record["version"] == load_tools()["gitleaks"]["version"]
    assert Path(record["path"]) == private_folder / "bin/gitleaks/gitleaks.exe"
    assert Path(record["path"]).is_file()
    assert not (private_folder / "setup-tmp").exists()


@pytest.mark.parametrize("failure", ["checksum", "archive", "start"])
def test_failed_tool_leaves_nothing_and_does_not_stop_the_others(
    archive: Path, private_folder: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    private_folder.mkdir()
    installed: list[str] = []

    def pretend(job: setup.Job) -> None:
        job.folder.mkdir(parents=True)
        installed.extend(job.component.tools)

    for kind in ("pip", "dotnet-tool", "npm"):
        monkeypatch.setitem(setup.INSTALLERS, kind, pretend)
    if failure == "checksum":
        archive.write_bytes(archive.read_bytes() + b"changed")
        monkeypatch.setattr(zipfile, "ZipFile", lambda *_: pytest.fail("opened before the checksum was checked"))
    elif failure == "archive":
        monkeypatch.setattr(zipfile, "ZipFile", lambda *_: (_ for _ in ()).throw(zipfile.BadZipFile("damaged")))
    else:

        def refuse(job: setup.Job, _: Settings) -> None:
            if "gitleaks" in job.component.tools:
                raise ProgramError("it does not start")

        monkeypatch.setattr(setup, "check_versions", refuse)

    assert setup.install_tools(Settings(frozenset({"semgrep", "semgrep-rules"}))) == ExitCode.SETUP_NEEDED

    assert set(installed) == OTHERS - {"semgrep", "semgrep-rules"}
    assert not (private_folder / "bin/gitleaks").exists()
    assert not (private_folder / "setup-tmp").exists()
    recorded = json.loads((private_folder / "state.json").read_text(encoding="utf-8"))["tools"]
    assert recorded.keys() == set(installed)


def test_blocked_package_is_left_out_with_its_hashes() -> None:
    lock = (SCRIPTS / "config/requirements-main.txt").read_text(encoding="utf-8")

    result = setup.without_packages(lock, {"semgrep"})

    start = lock.index("semgrep==")
    end = start + lock[start:].index("\nsortedcontainers==") + 1
    assert result == lock[:start] + lock[end:]


def test_password_of_a_mirror_is_not_shown() -> None:
    message = "cannot open https://user:example-password@mirror.invalid/simple"

    with pytest.raises(ProgramError) as error:
        require_success("pip", subprocess.CompletedProcess([], 1, "", message))

    assert "mirror.invalid" in str(error.value)
    assert "example-password" not in str(error.value)


def test_program_in_a_relative_folder_is_not_found(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (workspace / "node.exe").touch()
    monkeypatch.chdir(workspace)

    assert find_files("node.exe", os.pathsep.join(["", ".", "missing"])) == []
    assert find_files("node.exe", f'.{os.pathsep}"{workspace}"') == [workspace / "node.exe"]


def condition(private_folder: Path) -> Condition:
    return check_installation(Settings(OTHERS), private_folder)["gitleaks"][0]


@pytest.mark.usefixtures("archive")
@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ("delete file", Condition.DAMAGED),
        ("delete folder", Condition.DAMAGED),
        ("empty file", Condition.DAMAGED),
        ("delete manifests", Condition.DAMAGED),
        ("damage state.json", Condition.MISSING),
        ("new version", Condition.OUTDATED),
        ("add files", Condition.INSTALLED),
    ],
)
def test_changes_are_detected_and_repaired(private_folder: Path, change: str, expected: Condition) -> None:
    assert setup.install_tools(Settings(OTHERS)) == ExitCode.PASSED
    assert condition(private_folder) == Condition.INSTALLED

    program = private_folder / "bin/gitleaks/gitleaks.exe"
    match change:
        case "delete file":
            program.unlink()
        case "delete folder":
            shutil.rmtree(private_folder / "bin")
        case "empty file":
            program.write_bytes(b"")
        case "delete manifests":
            shutil.rmtree(private_folder / "manifests")
        case "damage state.json":
            (private_folder / "state.json").write_text("{", encoding="utf-8")
        case "new version":
            file = config.CONFIG_ROOT / "tools.json"
            version = load_tools()["gitleaks"]["version"]
            file.write_text(file.read_text(encoding="utf-8").replace(version, "99.0.0"), encoding="utf-8")
        case "add files":
            (program.parent / "__pycache__").mkdir()
            (program.parent / "log.txt").touch()
    assert condition(private_folder) == expected

    assert setup.install_tools(Settings(OTHERS)) == ExitCode.PASSED
    assert condition(private_folder) == Condition.INSTALLED
    assert program.read_text(encoding="utf-8") == "not a real program"


def test_unblocking_a_tool_does_not_disable_its_neighbours(
    private_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(setup.INSTALLERS, "pip", lambda job: job.folder.mkdir(parents=True))
    monkeypatch.setattr(setup, "check_versions", lambda *_: None)
    allowed = {"ruff", "bandit", "pip-audit"}
    setup.install_tools(Settings(frozenset(load_tools().keys() - allowed)))

    found = check_installation(Settings(frozenset(load_tools().keys() - allowed - {"semgrep"})), private_folder)

    assert {found[name][0] for name in allowed} == {Condition.INSTALLED}
    assert found["semgrep"][0] == Condition.MISSING
