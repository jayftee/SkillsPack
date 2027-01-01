"""Decide what to scan: the commits of a push, a clean copy of a pushed commit, or the files on disk."""

from __future__ import annotations

from collections.abc import Collection, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath
import tempfile

from app.errors import ExitCode, SkillError
from app.files import remove_folder
from app.programs import find_git_program, run_program

GIT_SETTINGS = {
    "core.quotePath": "false",
    "core.longpaths": "true",
    "core.fsmonitor": "false",
}


@dataclass(frozen=True)
class Push:
    """What a push adds to the remote."""

    commits: tuple[str, ...]
    """Every new commit, to search for secrets. A secret that a later commit deletes is still pushed."""
    tips: tuple[str, ...]
    """The last new commit of each branch or tag. Their files are scanned."""


@dataclass(frozen=True)
class Target:
    """Files to scan. A scanner may meet others in the folder, such as a virtual environment: ignore those."""

    folder: Path
    files: tuple[str, ...]
    """Relative to the folder, with forward slashes."""


class Language(StrEnum):
    """The languages that have checks of their own."""

    PYTHON = "python"
    CSHARP = "csharp"


@dataclass(frozen=True, order=True)
class Project:
    """A Python or C# project."""

    language: Language
    folder: str
    """Relative to the scanned folder. The top folder is "."."""
    file: str = ""
    """The project file, such as pyproject.toml. Empty if there is only code."""


def run_git(  # noqa: PLR0913
    repository: Path,
    *arguments: str,
    settings: Sequence[str] = (),
    environment: dict[str, str] | None = None,
    text: str | None = None,
    accepted: Sequence[int] = (0,),
    encoding: str = "utf-8",
    time_limit: float | None = None,
) -> str:
    """Run a Git command that changes nothing in the repository. Unless it succeeds, the scan is incomplete."""
    options = [*(f"{name}={value}" for name, value in GIT_SETTINGS.items()), *settings]
    command: list[str | Path] = [
        find_git_program("git"),
        *(part for option in options for part in ("-c", option)),
        *arguments,
    ]
    # Git can show other content in place of a commit ("git replace"), but it pushes the real one.
    variables = {"GIT_NO_REPLACE_OBJECTS": "1", "GIT_TERMINAL_PROMPT": "0", **(environment or {})}
    result = run_program(command, repository, variables, text, time_limit, encoding)
    if result.returncode not in accepted:
        problem = result.stderr.strip() or f"code {result.returncode}"
        raise SkillError(f"git {arguments[0]} failed in {repository}: {problem}", ExitCode.INCOMPLETE)
    return result.stdout


def read_push(repository: Path, remote: str, text: str) -> Push:
    """Read what Git gives to the pre-push hook: one line for each branch or tag, and the name of the remote.

    New commits are those that the remote does not have, as far as this computer knows. In doubt, for example when pushing
    to an address instead of a named remote, more commits are scanned rather than fewer.
    """
    updates = [_read_update(line) for line in text.splitlines() if line.strip()]
    pushed = {local: name for name, local, _ in updates if not _is_zero(local)}
    if not pushed:
        return Push((), ())
    commits = _find_commits(repository, [*pushed, *(old for _, _, old in updates if not _is_zero(old))])
    for local, name in pushed.items():
        if local not in commits:
            raise SkillError(f"{name} does not point to a commit, so it cannot be scanned", ExitCode.INCOMPLETE)

    tips = dict.fromkeys(commits[local] for local in pushed)
    known = {commits[old] for _, _, old in updates if old in commits}
    lines = [*tips, *(f"^{commit}" for commit in known)]
    arguments = ["--not", f"--remotes={remote}"] if remote in run_git(repository, "remote").splitlines() else []
    output = run_git(repository, "rev-list", "--stdin", *arguments, text="\n".join(lines) + "\n")
    new = dict.fromkeys(output.split())
    return Push(tuple(new), tuple(tip for tip in tips if tip in new))


def list_history(repository: Path) -> tuple[str, ...]:
    """Return every commit that a branch, a tag or a stash leads to."""
    return tuple(run_git(repository, "rev-list", "--all").split())


def _read_update(line: str) -> tuple[str, str, str]:
    """Return the local name, the local object and the remote object. The local name may contain spaces."""
    parts = line.rsplit(" ", 3)
    if len(parts) != 4:  # noqa: PLR2004
        raise SkillError("the input of the hook is not what Git sends", ExitCode.INCOMPLETE)
    return parts[0], parts[1], parts[3]


def _is_zero(name: str) -> bool:
    """Git writes zeros for a branch that does not exist: a new one on the remote, or a deleted one here."""
    return not name.strip("0")


def _find_commits(repository: Path, names: Sequence[str]) -> dict[str, str]:
    """Return the commit that each object leads to, such as the one behind a tag. Objects not found are left out."""
    text = "".join(f"{name}^{{commit}}\n" for name in names)
    lines = run_git(repository, "cat-file", "--batch-check=%(objectname)", text=text).splitlines()
    return {name: line for name, line in zip(names, lines, strict=True) if not line.endswith("missing")}


@contextmanager
def export_commit(repository: Path, commit: str) -> Iterator[Target]:
    """Copy the files of a commit to a temporary folder, which is always deleted afterwards."""
    work = Path(tempfile.mkdtemp(prefix="pre-push-")).resolve()
    try:
        folder = work / "files"
        folder.mkdir()
        _copy_files(repository, commit, folder, work / "index")
        yield Target(folder, _list_files(repository, commit, folder))
    finally:
        try:
            remove_folder(work)
        except OSError as error:
            message = f"the temporary copy of your code could not be deleted. Delete it yourself: {work}"
            raise SkillError(message, ExitCode.INCOMPLETE) from error


def _copy_files(repository: Path, commit: str, folder: Path, index: Path) -> None:
    """Write the files exactly as they are pushed.

    "git archive" would leave out the files marked "export-ignore", although they are pushed. Filters are turned off,
    because they run programs and change the content. The repository's own index is not touched.
    """
    names = run_git(repository, "config", "--name-only", "--get-regexp", r"^filter\.", accepted=(0, 1)).splitlines()
    filters = {name.rpartition(".")[0] for name in names}
    settings = [f"{name}.{key}" for name in sorted(filters) for key in ("smudge=", "process=", "required=false")]
    settings += ["core.autocrlf=false", "core.symlinks=false", f"core.hooksPath={folder}"]
    environment = {"GIT_INDEX_FILE": str(index)}
    run_git(repository, "read-tree", commit, settings=settings, environment=environment)
    arguments = ["checkout-index", "--all", f"--prefix={folder.as_posix()}/"]
    run_git(repository, *arguments, settings=settings, environment=environment)


def _list_files(repository: Path, commit: str, folder: Path) -> tuple[str, ...]:
    """List the files of a commit, without submodules, and check that each one was written."""
    entries = run_git(repository, "ls-tree", "-r", "-z", "--full-tree", commit).split("\0")
    files = []
    for entry in filter(None, entries):
        details, _, name = entry.partition("\t")
        if details.split()[1] == "blob":
            files.append(name)
    if missing := [name for name in files if not (folder / name).is_file()]:
        names = ", ".join(missing[:5])
        message = f"{len(missing)} pushed files could not be copied for scanning. An antivirus may block them: {names}"
        raise SkillError(message, ExitCode.INCOMPLETE)
    return tuple(files)


def files_on_disk(repository: Path) -> Target:
    """List the files on disk, including uncommitted and new ones, but not those that Git ignores."""
    names = run_git(repository, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0")
    return Target(repository, tuple(sorted({name for name in names if name and (repository / name).is_file()})))


def find_projects(files: Sequence[str]) -> list[Project]:
    """Find every Python and C# project. Code that belongs to none of them counts as one project, at the top."""
    paths = [PurePosixPath(file) for file in files]
    packages = {path for path in paths if path.name == "__init__.py"}
    python: dict[PurePosixPath, str] = {}
    for name in ("pyproject.toml", "setup.py"):
        for path in paths:
            # Inside a package, setup.py is an ordinary module.
            if path.name.lower() == name and (name != "setup.py" or path.parent / "__init__.py" not in packages):
                python.setdefault(path.parent, str(path))
    # A requirements file often belongs to a project above it, as in docs/requirements.txt.
    for path in sorted(paths, key=lambda path: (len(path.parts), path)):
        if path.match("requirements*.txt", case_sensitive=False) and not _inside(path, python):
            python[path.parent] = str(path)
    csharp = [path for path in paths if path.suffix.lower() == ".csproj"]

    projects = [Project(Language.PYTHON, str(folder), file) for folder, file in python.items()]
    projects += [Project(Language.CSHARP, str(path.parent), str(path)) for path in csharp]
    if any(path.suffix.lower() in {".py", ".pyw"} and not _inside(path, python) for path in paths):
        projects.append(Project(Language.PYTHON, "."))
    if any(path.suffix.lower() == ".cs" and not _inside(path, {path.parent for path in csharp}) for path in paths):
        projects.append(Project(Language.CSHARP, "."))
    return sorted(projects)


def _inside(path: PurePosixPath, folders: Collection[PurePosixPath]) -> bool:
    return any(parent in folders for parent in path.parents)
