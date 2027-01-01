"""Shared fixtures.

Every test works in a temporary folder whose path contains a space, and with a temporary private folder.
Generate fake secrets and vulnerable code while a test runs and never write them in a test file: committed
samples would trigger GitHub's secret scanning and this skill's own hook. Never use working malware as a sample.
"""

from __future__ import annotations

import _winapi
from collections.abc import Callable, Iterator
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

from app import integrity, scan, setup
from app.checks import CHECKS
from app.config import load_tools
from app.context import Context, Result
from app.csharp import DOTNET_ENVIRONMENT
from app.errors import ExitCode
from app.settings import Settings
import pytest
from tests.fake_scanners import clean
from tests.helpers import (
    GIT_ROOT,
    PRIVATE_FOLDER_VARIABLE,
    REAL_PRIVATE_FOLDER,
    SCRIPTS,
    UNIX_TOOLS,
    GitRepository,
    snapshot,
)


@pytest.fixture(scope="session", autouse=True)
def real_private_folder_is_untouched() -> Iterator[None]:
    """Fail the run if any test changes the developer's real private folder."""
    before = snapshot(REAL_PRIVATE_FOLDER)
    yield
    assert snapshot(REAL_PRIVATE_FOLDER) == before, f"a test changed {REAL_PRIVATE_FOLDER}"


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """Return a temporary folder whose path contains a space."""
    folder = tmp_path / "with space"
    folder.mkdir()
    return folder


@pytest.fixture(autouse=True)
def private_folder(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the skill at a temporary private folder."""
    folder = workspace / "private folder"
    monkeypatch.setenv(PRIVATE_FOLDER_VARIABLE, str(folder))
    return folder


@pytest.fixture
def make_repository(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[str], GitRepository]:
    """Return a function that creates an empty Git repository on branch main."""
    settings = workspace / "gitconfig"
    settings.write_text("[user]\n\tname = Test\n\temail = test@example.invalid\n[init]\n\tdefaultBranch = main\n")
    for variable in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(variable)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(settings))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")

    def make(name: str = "my project") -> GitRepository:
        repository = GitRepository(workspace / name)
        repository.path.mkdir()
        repository.git("init", "--quiet")
        return repository

    return make


@pytest.fixture(scope="session")
def original_git(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Copy the parts of Git for Windows that run.sh needs."""
    copy = tmp_path_factory.mktemp("git") / "with space"
    source = next(
        folder for name in ("ucrt64", "mingw64", "clangarm64") if (folder := GIT_ROOT / name / "bin").is_dir()
    )
    for folder, target in ((source, copy / "ucrt64/bin"), (GIT_ROOT / "usr/bin", copy / "usr/bin")):
        target.mkdir(parents=True)
        programs = [folder / f"{name}.exe" for name in ("bash", "git", *UNIX_TOOLS)]
        for file in [*folder.glob("*.dll"), *filter(Path.exists, programs)]:
            shutil.copy(file, target)
    return copy


@pytest.fixture
def git_copy(original_git: Path, workspace: Path) -> Path:
    """Return a copy of Git that a test may damage. Hard links make it quick."""
    return shutil.copytree(original_git, workspace / "Git", copy_function=os.link)


@pytest.fixture
def repository(make_repository: Callable[[str], GitRepository], monkeypatch: pytest.MonkeyPatch) -> GitRepository:
    """Return the repository that "scan" and "hook" look at."""
    repository = make_repository("my project")
    repository.commit({"src/a.py": "x = 1\n"})
    monkeypatch.setenv("PRE_PUSH_SECURITY_REPOSITORY", repository.path.as_posix())
    return repository


@pytest.fixture
def no_copy_left(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Check that no copy of the code is left behind."""
    folder = workspace / "temporary files"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    yield folder
    assert list(folder.iterdir()) == []


@pytest.fixture
def installed_tools(private_folder: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Pretend that every tool is installed. Each one is really Python."""
    private_folder.mkdir(exist_ok=True)

    def pretend(job: setup.Job) -> None:
        job.folder.mkdir(parents=True)
        (job.folder / "a file").touch()

    kinds = {tool["kind"] for tool in load_tools().values()}
    monkeypatch.setattr(setup, "INSTALLERS", dict.fromkeys(kinds, pretend))
    monkeypatch.setattr(setup, "check_versions", lambda *_: None)
    monkeypatch.setattr(setup, "find_prerequisites", lambda _: dict.fromkeys(("dotnet", "node"), sys.executable))
    assert setup.install_tools(Settings()) == ExitCode.PASSED
    file = private_folder / "state.json"
    state = json.loads(file.read_text(encoding="utf-8"))
    for tool in state["tools"].values():
        tool["path"] = sys.executable
    file.write_text(json.dumps(state), encoding="utf-8")
    return private_folder


@pytest.fixture
def use(
    installed_tools: Path,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., None]:
    """Return a function that gives checks an adapter. The other checks find nothing."""

    def change(**adapters: Callable[[Context], Result]) -> None:
        known = {name.replace("_", "-"): adapter for name, adapter in adapters.items()}
        assert known.keys() <= {check.name for check in CHECKS}
        monkeypatch.setattr(scan, "CHECKS", [replace(c, adapter=known.get(c.name, clean)) for c in CHECKS])

    change()
    return change


@pytest.fixture
def private_python(private_folder: Path) -> None:
    """Make the development Python look like the private one."""
    (private_folder / "python").mkdir(parents=True, exist_ok=True)
    _winapi.CreateJunction(sys.base_prefix, str(private_folder / "python/tools"))
    integrity.record(private_folder / "python", private_folder / "manifests/python.json")


@pytest.fixture(scope="session")
def gitleaks_program() -> Path:
    """Return the real Gitleaks. It is downloaded once, and kept with the development tools."""
    tool = load_tools()["gitleaks"]
    folder = SCRIPTS.parents[3] / ".dev/gitleaks" / tool["version"]
    program: Path = folder / tool["executable"]
    if not program.is_file():
        folder.mkdir(parents=True, exist_ok=True)
        archive = folder / "download.zip"
        setup.download(tool["url"], archive)
        assert hashlib.sha256(archive.read_bytes()).hexdigest() == tool["sha256"]
        with zipfile.ZipFile(archive) as content:
            content.extract(program.name, folder)
        archive.unlink()
    return program


@pytest.fixture
def use_program(installed_tools: Path) -> Callable[[str, Path], None]:
    """Return a function that gives a tool its real program, instead of Python."""

    def change(name: str, program: Path) -> None:
        file = installed_tools / "state.json"
        state = json.loads(file.read_text(encoding="utf-8"))
        state["tools"][name]["path"] = str(program)
        file.write_text(json.dumps(state), encoding="utf-8")

    return change


@pytest.fixture(scope="session")
def python_tools() -> Path:
    """Return the folder with the real Ruff, Bandit, pip-audit and Semgrep."""
    environment = SCRIPTS.parents[3] / ".dev/venv-main"
    for name in ("ruff", "bandit", "pip-audit", "semgrep"):
        tool = load_tools()[name]
        installed = environment / f"Lib/site-packages/{tool['package'].replace('-', '_')}-{tool['version']}.dist-info"
        assert installed.is_dir(), f"{name} {tool['version']} is missing: pyproject.toml says how to install it"
    return environment / "Scripts"


@pytest.fixture(scope="session")
def checked_tools() -> Path:
    """Return a private folder with the real DevSkim and Semgrep rules. They are kept with the development tools.

    The skill's own setup installs them, so the flagged file of the Semgrep rules is never downloaded here either.
    """
    folder = SCRIPTS.parents[3] / ".dev/tools"
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(PRIVATE_FOLDER_VARIABLE, str(folder))
        patch.setenv("PRE_PUSH_SECURITY_ORIGINAL_PATH", os.environ["PATH"])
        others = load_tools().keys() - {"devskim", "semgrep-rules", "python"}
        assert setup.install_tools(Settings(frozenset(others))) == ExitCode.PASSED
    return folder


@pytest.fixture(scope="session")
def depscan_tools() -> Path:
    """Return a private folder with the real dep-scan and cdxgen. Its database is kept there too."""
    folder = SCRIPTS.parents[3] / ".dev/depscan"
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(PRIVATE_FOLDER_VARIABLE, str(folder))
        patch.setenv("PRE_PUSH_SECURITY_ORIGINAL_PATH", os.environ["PATH"])
        others = load_tools().keys() - {"dep-scan", "cdxgen", "python"}
        assert setup.install_tools(Settings(frozenset(others))) == ExitCode.PASSED
    (folder / "cache/dep-scan/vdb").mkdir(parents=True, exist_ok=True)
    return folder


@pytest.fixture
def dotnet(installed_tools: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., str]:
    """Return a function that runs the real .NET in a folder. The checks use it too, with a package folder of its own."""
    program = shutil.which("dotnet")
    assert program is not None
    monkeypatch.setenv("NUGET_PACKAGES", str(SCRIPTS.parents[3] / ".dev/nuget"))
    for name, value in DOTNET_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    file = installed_tools / "state.json"
    state = json.loads(file.read_text(encoding="utf-8"))
    state["programs"]["dotnet"] = program
    file.write_text(json.dumps(state), encoding="utf-8")

    def run(folder: Path, *arguments: str) -> str:
        result = subprocess.run([program, *arguments], check=False, capture_output=True, encoding="utf-8", cwd=folder)
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout.strip()

    return run
