"""Find and start programs. Nothing is ever started by name alone."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
import contextlib
import ctypes
import os
from pathlib import Path
import re
import subprocess

from app.config import load_config
from app.errors import ExitCode, SkillError
from app.redaction import redact_output
from app.settings import Settings, private_folder

ERROR_LINES = 6
STOP_SECONDS = 10
VERSION_ARGUMENT = {"dotnet": "--list-sdks", "node": "--version"}


class ToolBlockedError(SkillError):
    """The tool may not be used on this computer."""

    def __init__(self, name: str) -> None:
        """Name the blocked tool."""
        super().__init__(f"{name} is blocked in settings.json", ExitCode.INCOMPLETE)


class ProgramError(SkillError):
    """A program needed by setup is missing or has failed."""

    def __init__(self, message: str) -> None:
        """Explain the problem."""
        super().__init__(message, ExitCode.SETUP_NEEDED)


class ProgramTimeoutError(SkillError):
    """A program was stopped because it took too long."""

    def __init__(self, name: str) -> None:
        """Name the program."""
        super().__init__(f"{name} took too long", ExitCode.INCOMPLETE)


def run_program(  # noqa: PLR0913, PLR0917
    command: Sequence[str | Path],
    folder: Path,
    environment: Mapping[str, str] | None = None,
    text: str | None = None,
    time_limit: float | None = None,
    encoding: str = "utf-8",
) -> subprocess.CompletedProcess[str]:
    """Run a program by full path and return its result.

    It reads the given text, or nothing: never the input that Git gives to the hook. After the time limit, in seconds, it
    is stopped with every program that it started.
    """
    arguments = [str(part) for part in command]
    process = subprocess.Popen(
        arguments,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding=encoding,
        errors="replace",
        cwd=folder,
        env={**os.environ, **(environment or {})},
    )
    try:
        stdout, stderr = process.communicate(text or "", time_limit)
    except BaseException as error:
        _stop(process)
        if isinstance(error, subprocess.TimeoutExpired):
            raise ProgramTimeoutError(Path(arguments[0]).name) from None
        raise
    return subprocess.CompletedProcess(arguments, process.returncode, stdout, stderr)


def _stop(process: subprocess.Popen[str]) -> None:
    """Stop a program and its children.

    Windows would leave the children running: they would keep the scanned files open, and the output that we wait for.
    """
    taskkill = _system_folder() / "taskkill.exe"
    subprocess.run([taskkill, "/T", "/F", "/PID", str(process.pid)], check=False, capture_output=True)
    process.kill()
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.communicate(timeout=STOP_SECONDS)


def _system_folder() -> Path:
    """Ask Windows for its own folder. An environment variable could name another one."""
    buffer = ctypes.create_unicode_buffer(260)
    ctypes.windll.kernel32.GetSystemDirectoryW(buffer, len(buffer))
    return Path(buffer.value)


def require_success(title: str, result: subprocess.CompletedProcess[str], codes: Collection[int] = (0,)) -> None:
    """Raise an error with the end of the program's output if it did not end with one of these codes."""
    if result.returncode not in codes:
        lines = [line.strip() for line in (result.stderr or result.stdout).splitlines() if line.strip()]
        details = "\n  ".join(lines[-ERROR_LINES:])
        raise ProgramError(f"{title} failed with code {result.returncode}:\n  {details}")


def run_tool(  # noqa: PLR0913, PLR0917
    name: str,
    program: Path,
    arguments: list[str],
    settings: Settings,
    folder: Path,
    environment: Mapping[str, str] | None = None,
    time_limit: float | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a tool and return its result, without secrets.

    This is the only way to start one, so that a blocked tool never starts. If the tool writes its results to a file, read
    it with read_report().
    """
    if name in settings.blocked_tools:
        raise ToolBlockedError(name)
    variables = {**_tool_environment(), **(environment or {})}
    result = run_program([program, *arguments], folder, variables, time_limit=time_limit)
    result.stdout = redact_output(result.stdout)
    result.stderr = redact_output(result.stderr)
    return result


def read_report(file: Path) -> str:
    """Read a file that a tool has written, without secrets."""
    return redact_output(file.read_text(encoding="utf-8-sig", errors="replace"))


def _tool_environment() -> dict[str, str]:
    """Keep the tools quiet, and their own files out of the user's folder."""
    semgrep = private_folder() / "cache/semgrep"
    return {
        "SEMGREP_SEND_METRICS": "off",
        "SEMGREP_ENABLE_VERSION_CHECK": "0",
        "SEMGREP_SETTINGS_FILE": str(semgrep / "settings.yml"),
        "SEMGREP_LOG_FILE": str(semgrep / "semgrep.log"),
        "SEMGREP_VERSION_CACHE_PATH": str(semgrep / "version"),
        "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
        # DevSkim is built for .NET 8 to 10. This lets it run where only a later one is installed.
        "DOTNET_ROLL_FORWARD": "Major",
    }


def find_files(name: str, path: str) -> list[Path]:
    """Return every file with this name in a PATH. Relative folders are skipped: a repository could supply them."""
    folders = [Path(folder.strip('"')) for folder in path.split(os.pathsep)]
    return [file for folder in folders if folder.is_absolute() and (file := folder / name).is_file()]


def original_path() -> str:
    """Return the computer's own PATH. Only the search for .NET and Node.js, and the build of a C# project, use it."""
    return os.environ.get("PRE_PUSH_SECURITY_ORIGINAL_PATH", "")


def find_git_program(name: str) -> Path:
    """Return a program of Git for Windows. run.sh has limited PATH to Git's own folders."""
    for file in find_files(f"{name}.exe", os.environ["PATH"]):
        return file
    raise ProgramError(f"{name} was not found in Git for Windows")


def find_prerequisites(folder: Path) -> dict[str, str]:
    """Return the full paths of .NET and Node.js, leaving out those that are missing or too old."""
    minimums = load_config()["prerequisites"]
    found = {}
    for name, argument in VERSION_ARGUMENT.items():
        for file in find_files(f"{name}.exe", original_path()):
            result = run_program([file, argument], folder)
            versions = [_numbers(version) for version in re.findall(r"^v?(\d+(?:\.\d+)+)", result.stdout, re.MULTILINE)]
            if result.returncode == 0 and max(versions, default=()) >= _numbers(minimums[name]["minimum_version"]):
                found[name] = str(file)
                break
    return found


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))
