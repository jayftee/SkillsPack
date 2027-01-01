"""Choose the files for the scanners that check Python and C# together, DevSkim and Semgrep."""

from __future__ import annotations

from codecs import BOM_UTF16_BE, BOM_UTF16_LE
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from app.context import Subject
from app.csharp import is_test_project
from app.files import name_files
from app.python_code import is_environment, is_test
from app.scope import Language

PYTHON_ENDINGS = (".py", ".pyw", ".pyi")
CSHARP_ENDINGS = (".cs", ".csx", ".cshtml", ".razor")
LANGUAGE_ENDINGS = {".pyw": ".py", ".pyi": ".py", ".csx": ".cs"}
"""Both scanners skip these files, or some of their rules, without a word."""


@dataclass(frozen=True)
class Sources:
    """The files of a project, without tests and virtual environments."""

    code: tuple[str, ...]
    """Python and C# files."""
    others: tuple[str, ...]
    notes: tuple[str, ...]


def choose_files(subject: Subject) -> Sources:
    """Leave out tests, where weak code and invented passwords are normal, as Bandit and the .NET analyzers do."""
    files = subject.target.files
    in_environment = is_environment(files)
    owners: dict[PurePosixPath, list[str]] = {}
    for project in subject.projects:
        if project.language is Language.CSHARP and project.file:
            owners.setdefault(PurePosixPath(project.folder), []).append(project.file)

    def belongs_to_tests(file: str) -> bool:
        path = PurePosixPath(file)
        if path.suffix.lower() in CSHARP_ENDINGS:
            owner = next((owners[folder] for folder in path.parents if folder in owners), [])
            # Only the folders count: a class may well be called "SpeedTest".
            return is_test_project(str(path.parent / "x")) or (bool(owner) and all(map(is_test_project, owner)))
        return is_test(file)

    code: list[str] = []
    others: list[str] = []
    tests: list[str] = []
    for file in files:
        if in_environment(file):
            continue
        is_code = file.lower().endswith(PYTHON_ENDINGS + CSHARP_ENDINGS)
        if belongs_to_tests(file):
            tests += [file] if is_code else []
        else:
            (code if is_code else others).append(file)
    return Sources(tuple(code), tuple(others), tuple(name_files("files of tests are not checked", tests)))


def copy_code(source: Path, files: Iterable[str], folder: Path) -> tuple[dict[str, str], list[str]]:
    """Copy code to a new folder, where every file has a number for a name, so that nothing in its path matters.

    Both scanners skip some folders, and Semgrep also what a project names in .semgrepignore. Returns the original name of
    each copy, and the files that could not be read.
    """
    folder.mkdir()
    names: dict[str, str] = {}
    unreadable = []
    for number, file in enumerate(files):
        ending = PurePosixPath(file).suffix.lower()
        name = f"{number}{LANGUAGE_ENDINGS.get(ending, ending)}"
        try:
            content = (source / file).read_bytes()
        except OSError:
            unreadable.append(file)
            continue
        if content.startswith((BOM_UTF16_LE, BOM_UTF16_BE)):
            # Visual Studio can write C# files like this. Semgrep does not understand them.
            content = content.decode("utf-16", errors="replace").encode()
        (folder / name).write_bytes(content)
        names[name] = file
    return names, unreadable
