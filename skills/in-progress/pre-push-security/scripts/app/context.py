"""What the adapter of each scanner receives and returns.

An adapter starts one scanner, reads its output and returns findings. It never decides whether the scan passes. If
anything prevents it from giving a complete answer, it raises an error or adds a problem to its result.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from functools import cache
import json
from pathlib import Path
import subprocess
import time
from typing import Any

from app.errors import ExitCode, SkillError
from app.findings import Finding
from app.programs import ProgramTimeoutError, require_success, run_tool
from app.scope import Language, Project, Target
from app.settings import Settings
from app.state import State


class CheckError(SkillError):
    """A check could not give an answer, so the scan is incomplete."""

    def __init__(self, message: str) -> None:
        """Explain the problem."""
        super().__init__(message, ExitCode.INCOMPLETE)


@dataclass(frozen=True)
class Subject:
    """What one group of checks looks at."""

    repository: Path
    target: Target
    """The files to scan. Empty when only the commits matter."""
    projects: tuple[Project, ...] = ()
    commits: tuple[str, ...] = ()
    """The commits to scan: the new ones of a push, or the whole history. Empty when scanning files."""
    tips: tuple[str, ...] = ()
    """In a push, the last commit of each branch, or of the one whose files are scanned. Empty when scanning the disk."""

    @property
    def languages(self) -> set[Language]:
        """The languages found."""
        return {project.language for project in self.projects}


@dataclass(frozen=True)
class Result:
    """What an adapter returns."""

    findings: tuple[Finding, ...] = ()
    problems: tuple[str, ...] = ()
    """Parts that should have been checked and were not, such as a project that does not build. Never a pass."""
    gaps: tuple[str, ...] = ()
    """Parts that cannot be checked, such as a private package. The scan can pass, "with gaps"."""
    notes: tuple[str, ...] = ()
    """Anything else to tell the user."""


def join_results(results: Iterable[Result]) -> Result:
    """Put the results of several projects together."""
    results = tuple(results)
    return Result(
        tuple(finding for result in results for finding in result.findings),
        tuple(problem for result in results for problem in result.problems),
        tuple(gap for result in results for gap in result.gaps),
        tuple(note for result in results for note in result.notes),
    )


@dataclass(frozen=True)
class Context:
    """What an adapter needs to know, and the way to start its tool."""

    check: str
    subject: Subject
    settings: Settings
    state: State
    deadline: float
    """In the time of time.monotonic()."""
    deep: bool = False
    """Run everything, even what does not seem needed."""

    def time_left(self) -> float:
        """Return the seconds left. An adapter that works without a program must call this regularly."""
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise ProgramTimeoutError(self.check)
        return left

    def run(
        self,
        arguments: list[str],
        *,
        codes: Collection[int] = (0,),
        program: Path | None = None,
        folder: Path | None = None,
        environment: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Run the check's tool, in the scanned folder unless told otherwise.

        "codes" are the exit codes of a tool that worked, including the one that means "found problems". Any other code is
        a failure. Some tools also use that code when they crash, so read the results with parse_json().
        """
        program = program or Path(self.state.tools[self.check]["path"])
        folder = folder or self.subject.target.folder
        result = run_tool(self.check, program, arguments, self.settings, folder, environment, self.time_left())
        require_success(self.check, result, codes)
        return result


def parse_json(text: str) -> Any:
    """Read a tool's results. A tool that crashed has written none, or only a part."""
    try:
        return json.loads(text)
    except ValueError:
        raise CheckError("its results are missing or not valid, so it probably crashed") from None


def line_reader(folder: Path) -> Callable[[str, int], str]:
    """Return a function that gives a line of a file."""

    @cache
    def read(file: str) -> list[str]:
        try:
            return (folder / file).read_text(encoding="utf-8-sig", errors="replace").split("\n")
        except OSError:
            raise CheckError(f"{file} can no longer be read") from None

    def read_line(file: str, number: int) -> str:
        lines = read(file)
        return lines[number - 1] if 0 < number <= len(lines) else ""

    return read_line
