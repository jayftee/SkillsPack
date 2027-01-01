"""Add Git's pre-push hook to a repository, and remove it."""

from __future__ import annotations

from pathlib import Path

from app.errors import SkillError
from app.scope import run_git

SKILL = Path(__file__).resolve().parents[2]
TEMPLATE = SKILL / "files/pre-push"
HEADER_LINES = 2
"""The first lines of the template, which tell our hook from others."""


def install_hook(repository: Path, private: Path) -> None:
    """Add the hook, unless there is already another one."""
    hook = _find_hook(repository)
    _check_folder(hook, repository)
    if _exists(hook):
        _require_ours(hook)
    # The hook finds the skill through this file, so installing again is enough after the skill was moved.
    _write(private / "skill.txt", [(SKILL / "scripts/run.sh").as_posix()])
    # This comes before the hook itself: if it fails, "uninstall" must not miss a hook that works.
    _write(private / "hooks.txt", [*_other_repositories(hook, private), str(repository.resolve())])
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_bytes(TEMPLATE.read_bytes())
    print(f"Every push from {repository} will be checked first, by {hook}")
    if _next(hook).exists():
        print(f"If the check passes, {_next(hook)} runs too.")
    if hook.is_relative_to(repository.resolve()) and not hook.is_relative_to(_git_folder(repository)):
        print("This file is among the files of your project. If you commit it, everyone else needs the skill to push.")


def remove_hook(repository: Path, private: Path) -> None:
    """Remove the hook. Another one that was combined with it gets its own name back."""
    hook = _find_hook(repository)
    if _exists(hook):
        _check_folder(hook, repository)
        _require_ours(hook)
        hook.unlink()
        if _next(hook).exists():
            _next(hook).rename(hook)
            print(f"{_next(hook).name} is named {hook.name} again.")
        print(f"Pushes from {repository} are no longer checked.")
    else:
        print(f"There is no pre-push hook in {hook.parent}")
    if (private / "hooks.txt").exists():
        _write(private / "hooks.txt", _other_repositories(hook, private))


def _find_hook(repository: Path) -> Path:
    """Return the file that Git runs, which depends on core.hooksPath. Linked worktrees share one."""
    folder = run_git(repository, "rev-parse", "--git-path", "hooks").rstrip("\n")
    return (repository / folder).resolve() / "pre-push"


def _git_folder(repository: Path) -> Path:
    return (repository / run_git(repository, "rev-parse", "--git-common-dir").rstrip("\n")).resolve()


def _next(hook: Path) -> Path:
    return hook.with_name("pre-push.next")


def _exists(hook: Path) -> bool:
    return hook.exists() or hook.is_symlink()


def _check_folder(hook: Path, repository: Path) -> None:
    """Refuse a folder outside the repository: the hook would run in every repository that uses it."""
    own = _git_folder(repository)
    if not any(hook.is_relative_to(folder) for folder in (own, repository.resolve())):
        raise SkillError(
            f"Git takes the hooks of this repository from {hook.parent}, which other repositories may use too, so "
            "nothing was changed. To give this repository a folder of its own, run the command below. The hooks in the "
            f'shared folder then no longer run here.\n  git config core.hooksPath "{(own / "hooks").as_posix()}"'
        )


def _require_ours(hook: Path) -> None:
    """Refuse to replace or delete a hook that is not exactly ours."""
    content, template = (file.read_bytes() if file.is_file() else b"" for file in (hook, TEMPLATE))
    if content == template:
        return
    if content.splitlines()[:HEADER_LINES] == template.splitlines()[:HEADER_LINES]:
        raise SkillError(
            f"{hook} is an older version of this hook, or was edited, so it was not changed. Save your own lines if "
            "there are any, delete the file, then run this again."
        )
    if _next(hook).exists():
        raise SkillError(f"{hook} and {_next(hook)} are both other hooks, so nothing was changed. Combine them first.")
    raise SkillError(
        f"{hook} is another hook, so it was not changed. To use both, rename it to {_next(hook).name}, then run "
        '"run.sh install-hook". It will run after each check that passes, with the same input.'
    )


def _other_repositories(hook: Path, private: Path) -> list[str]:
    """Return the lines of hooks.txt, except those of the repository that uses this hook."""
    file = private / "hooks.txt"
    lines = file.read_text(encoding="utf-8").splitlines() if file.exists() else []
    return [line for line in lines if line and not _uses(Path(line), hook)]


def _uses(repository: Path, hook: Path) -> bool:
    try:
        return repository.is_dir() and _find_hook(repository) == hook
    except SkillError:
        # It is no longer a repository. "uninstall" skips it if it is gone.
        return False


def _write(file: Path, lines: list[str]) -> None:
    """Write the file in one step, so that an interruption cannot damage it."""
    draft = file.with_suffix(".tmp")
    draft.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8", newline="\n")
    draft.replace(file)
