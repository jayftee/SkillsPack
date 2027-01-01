"""What the checks of C# projects have in common. Both read the working folder, because only that one is restored."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import re

from app.context import Context
from app.files import name_files
from app.scope import Language, run_git

DOTNET_ENVIRONMENT = {
    "DOTNET_CLI_UI_LANGUAGE": "en",
    "DOTNET_NOLOGO": "1",
    "DOTNET_SKIP_FIRST_TIME_EXPERIENCE": "1",
    "DOTNET_GENERATE_ASPNET_CERTIFICATE": "false",
    "DOTNET_CLI_WORKLOAD_UPDATE_NOTIFY_DISABLE": "1",
    # Programs that stay after the command would keep its output open, and the temporary files in use.
    "DOTNET_CLI_USE_MSBUILD_SERVER": "0",
    "MSBUILDDISABLENODEREUSE": "1",
}
TEST_NAME = re.compile(r"(^|[._-])(unit|integration)?tests?$", re.IGNORECASE)
TEST_ENDING = re.compile(r"[a-z0-9]Tests?$")
"""As in MyAppTests, but not in Contest."""


@dataclass(frozen=True)
class Projects:
    """The project files to check."""

    groups: dict[Path, list[str]]
    """By the folder to start .NET in, because the nearest global.json chooses the SDK."""
    problems: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()


def is_test_project(file: str) -> bool:
    """Whether a project file belongs to tests, because of its name or a folder above it."""
    path = PurePosixPath(file)
    return any(TEST_NAME.search(name) or TEST_ENDING.search(name) for name in (*path.parts[:-1], path.stem))


def find_csharp_projects(context: Context) -> Projects:
    """Return the projects to check, without those for tests."""
    repository = context.subject.repository
    files = [item.file for item in context.subject.projects if item.language is Language.CSHARP and item.file]
    tests = [file for file in files if is_test_project(file)]
    wanted = [file for file in files if file not in tests]
    missing = [file for file in wanted if not (repository / file).is_file()]
    groups = defaultdict(list)
    for file in wanted:
        if file not in missing:
            groups[_sdk_folder(repository, file)].append(file)
    return Projects(
        dict(groups),
        tuple(name_files("not in the working folder, so not checked. Check out the pushed branch", missing)),
        tuple(name_files("projects for tests are not checked", tests)),
    )


def _sdk_folder(repository: Path, file: str) -> Path:
    folders = (repository / parent for parent in PurePosixPath(file).parents)
    return next((folder for folder in folders if (folder / "global.json").is_file()), repository)


def find_differences(context: Context, pattern: re.Pattern[str]) -> Iterator[str]:
    """In a push, say which files with such a name are not the same in the working folder as in the pushed commit."""
    repository = context.subject.repository
    environment = {"GIT_OPTIONAL_LOCKS": "0"}
    names: set[str] = set()
    for tip in context.subject.tips:
        changed = ["diff", "--name-only", "--no-renames", "--no-ext-diff", "-z", tip, "--"]
        new = ["ls-files", "--others", "--exclude-standard", "-z"]
        for arguments in (changed, new):
            names.update(run_git(repository, *arguments, environment=environment).split("\0"))
    different = sorted(name for name in names if pattern.search(name))
    yield from name_files("checked as in the working folder, which differs from the pushed commit", different)
