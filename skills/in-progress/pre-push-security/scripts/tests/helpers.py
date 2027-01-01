"""Helpers shared by the tests."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import secrets
import shutil
import subprocess

PRIVATE_FOLDER_VARIABLE = "PRE_PUSH_SECURITY_HOME"
REAL_PRIVATE_FOLDER = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "pre-push-security"
SCRIPTS = Path(__file__).resolve().parent.parent
UNIX_TOOLS = ("curl", "sha256sum", "unzip", "mkdir", "mv", "rm")


def find_git_root() -> Path:
    """Return the folder where Git for Windows is installed."""
    executable = shutil.which("git")
    assert executable is not None
    output = subprocess.run([executable, "--exec-path"], check=True, capture_output=True, encoding="utf-8").stdout
    return Path(output.strip()).parents[2]


GIT_ROOT = find_git_root()


@dataclass(frozen=True)
class GitRepository:
    """A temporary Git repository that ignores the developer's own Git settings."""

    path: Path

    def git(self, *arguments: str) -> str:
        """Run a Git command in the repository and return its output."""
        executable = shutil.which("git")
        assert executable is not None
        command = [executable, "-C", str(self.path), *arguments]
        return subprocess.run(command, check=True, capture_output=True, encoding="utf-8").stdout.strip()

    def commit(self, files: dict[str, str | None], message: str = "test") -> str:
        """Write the files (None deletes one), commit them and return the commit's SHA."""
        for name, content in files.items():
            file = self.path / name
            if content is None:
                file.unlink()
            else:
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(content, encoding="utf-8", newline="\n")
        self.git("add", "--all")
        self.git("commit", "--quiet", "--message", message)
        return self.git("rev-parse", "HEAD")


def snapshot(folder: Path) -> set[tuple[str, int]]:
    """List a folder's files with their modification times. Empty if the folder does not exist."""
    return {(str(file), file.stat().st_mtime_ns) for file in folder.rglob("*") if file.is_file()}


def write_program(file: Path, script: str) -> None:
    """Write a small Bash program, to stand in for a real one."""
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(f"#!/bin/bash\n{script}\n", encoding="utf-8", newline="\n")


def run_bash(
    script: Path,
    *arguments: str,
    environment: dict[str, str] | None = None,
    folder: Path | None = None,
    text: str = "",
    git_root: Path = GIT_ROOT,
) -> subprocess.CompletedProcess[str]:
    """Run a script with Git's own Bash, adding to the current environment."""
    command = [str(git_root / "usr/bin/bash.exe"), str(script), *arguments]
    return subprocess.run(
        command,
        check=False,
        capture_output=True,
        encoding="utf-8",
        cwd=folder,
        env=os.environ | (environment or {}),
        input=text,
    )


def make_secret() -> str:
    """Return a new fake password. Never write one in a test file."""
    return f"Xy{secrets.token_hex(8)}"
