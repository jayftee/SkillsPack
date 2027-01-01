"""Download the Semgrep rules without the files that antivirus programs react to.

The rules repository contains a working reverse shell, python-reverse-shell.py, which is used to test a rule. Microsoft
Defender reports it, with reason: https://github.com/semgrep/semgrep-rules/issues/4030. So that file must never reach
this computer, not even inside Git's data:

- Git downloads the list of files first, without any content ("blob:none"), then the content of the wanted files only.
- The result is checked before it is used. If anything else arrived, everything is deleted.
- The .git folder is then deleted. With it, a later Git command could still download the missing files.

Never replace this with a normal clone or a zip file of the repository.
"""

from __future__ import annotations

from pathlib import Path

from app.files import remove_folder
from app.programs import ProgramError, find_git_program, require_success, run_program

WANTED = [f"/{language}/**/*.yaml" for language in ("python", "csharp", "generic")]
UNWANTED = ["*.test.yaml", "*reverse-shell*"]


def download_rules(url: str, commit: str, forbidden_blob: str, folder: Path, work: Path) -> None:
    """Download the rule definitions of one commit into a folder that does not exist yet."""
    folder.mkdir(parents=True)
    # The user's own Git settings stay in use, because a company proxy may need them. These could interfere.
    settings = {
        "core.hooksPath": str(work),
        "core.autocrlf": "false",
        "core.longpaths": "true",
        "core.fsmonitor": "false",
        "gc.auto": "0",
        "maintenance.auto": "false",
    }
    git = [
        str(find_git_program("git")),
        *(part for name, value in settings.items() for part in ("-c", f"{name}={value}")),
    ]

    def run(*arguments: str, lazy_fetch: bool = True) -> str:
        environment = {"GIT_TERMINAL_PROMPT": "0", **({} if lazy_fetch else {"GIT_NO_LAZY_FETCH": "1"})}
        result = run_program([*git, *arguments], folder, environment)
        require_success(f"git {arguments[0]}", result)
        return result.stdout

    run("init", "--quiet", "--template=")
    run("remote", "add", "origin", url)
    run("sparse-checkout", "set", "--no-cone", *WANTED, *(f"!{pattern}" for pattern in UNWANTED))
    run("fetch", "--quiet", "--no-tags", "--depth=1", "--filter=blob:none", "origin", commit)
    run("checkout", "--quiet", "--detach", commit)

    # This lists what is really on the disk. Asking for the file by name could download it.
    objects = run(
        "cat-file", "--batch-all-objects", "--batch-check=%(objectname)", "--unordered", lazy_fetch=False
    ).split()
    if commit not in objects:
        raise ProgramError("Git's data could not be checked, so the rules were deleted")
    if forbidden_blob in objects:
        raise ProgramError("the download contained a file that must not be downloaded, so it was deleted")
    remove_folder(folder / ".git")
    check_files(folder)


def check_files(folder: Path) -> None:
    """Raise an error unless the folder holds rule definitions and nothing else."""
    files = [file for file in folder.rglob("*") if not file.is_dir()]
    wrong = [file.name for file in files if file.suffix != ".yaml" or any(file.match(pattern) for pattern in UNWANTED)]
    if wrong or not files:
        raise ProgramError(f"expected only rule files, but found: {', '.join(wrong[:5]) or 'nothing'}")
