"""Tests of "run.sh doctor", using a copy of Git for Windows from which programs can be removed."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import subprocess

import pytest
from tests.helpers import SCRIPTS, UNIX_TOOLS, run_bash, snapshot, write_program

Doctor = Callable[[], subprocess.CompletedProcess[str]]


@pytest.fixture
def programs(workspace: Path) -> Path:
    """Return a folder that holds recent versions of .NET and Node.js, and is the whole PATH."""
    folder = workspace / "programs"
    write_program(folder / "dotnet", r"printf '8.0.100 [C:\\sdk]\n10.0.200 [C:\\sdk]\n'")
    write_program(folder / "node", "echo v24.1.0")
    return folder


@pytest.fixture
def doctor(git_copy: Path, programs: Path) -> Doctor:
    return lambda: run_bash(
        SCRIPTS / "run.sh", "doctor", environment={"PATH": str(programs)}, folder=programs, git_root=git_copy
    )


def states(output: str) -> dict[str, str]:
    """Return the state printed for each prerequisite."""
    titles = ("Git for Windows", *UNIX_TOOLS, ".NET SDK", "Node.js")
    lines = [line for line in output.splitlines() if line and not line.startswith(" ")]
    return {title: line[:8].strip() for title in titles for line in lines if line[9:].startswith(title)}


def test_complete_computer(doctor: Doctor, workspace: Path) -> None:
    before = snapshot(workspace)

    result = doctor()

    assert result.returncode == 0, result.stderr
    assert set(states(result.stdout).values()) == {"found"}
    assert len(states(result.stdout)) == 3 + len(UNIX_TOOLS)
    assert ".NET SDK 10.0.200" in result.stdout
    assert "install:" not in result.stdout
    assert snapshot(workspace) == before


@pytest.mark.parametrize("folder", ["mingw64", "clangarm64"])
def test_other_git_layouts(doctor: Doctor, git_copy: Path, folder: str) -> None:
    (git_copy / "ucrt64").rename(git_copy / folder)

    result = doctor()

    assert result.returncode == 0, result.stdout
    assert f"/{folder}/bin/git" in result.stdout


@pytest.mark.parametrize(
    ("file", "title", "code"),
    [
        ("Git/ucrt64/bin/git.exe", "Git for Windows", 3),
        ("Git/ucrt64/bin/curl.exe", "curl", 3),
        ("Git/usr/bin/sha256sum.exe", "sha256sum", 3),
        ("Git/usr/bin/unzip.exe", "unzip", 3),
        ("programs/dotnet", ".NET SDK", 0),
        ("programs/node", "Node.js", 0),
    ],
)
def test_one_missing(doctor: Doctor, workspace: Path, file: str, title: str, code: int) -> None:
    (workspace / file).unlink()

    result = doctor()

    assert result.returncode == code
    assert {name: state for name, state in states(result.stdout).items() if state != "found"} == {title: "missing"}
    assert result.stdout.count("install:") == 1


@pytest.mark.parametrize(
    ("file", "script", "title", "state", "code"),
    [
        ("Git/ucrt64/bin/git", "echo git version 2.45.0.windows.1", "Git for Windows", "too old", 3),
        ("Git/ucrt64/bin/git", "echo git version 2.60.0", "Git for Windows", "broken", 3),
        ("programs/node", "echo v9.11.2", "Node.js", "too old", 0),
        ("programs/dotnet", "exit 1", ".NET SDK", "broken", 0),
    ],
)
def test_one_unusable(  # noqa: PLR0913, PLR0917
    doctor: Doctor, workspace: Path, file: str, script: str, title: str, state: str, code: int
) -> None:
    (workspace / f"{file}.exe").unlink(missing_ok=True)
    write_program(workspace / file, script)

    result = doctor()

    assert result.returncode == code
    assert states(result.stdout)[title] == state
