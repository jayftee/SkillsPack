"""Tests of the Git hook, with real pushes to a remote on this computer."""

from __future__ import annotations

from collections.abc import Callable
import json
import os
from pathlib import Path
import shutil
import subprocess

from app import cli, hook
from app.config import load_tools
import pytest
from tests.helpers import GIT_ROOT, SCRIPTS, GitRepository, make_secret, run_bash, write_program

TEMPLATE = SCRIPTS.parent / "files/pre-push"
SHELLS = ("powershell", "pwsh", "git bash", "no console")


@pytest.fixture
def remote(repository: GitRepository, make_repository: Callable[[str], GitRepository]) -> GitRepository:
    """Return the remote named origin, which has nothing yet."""
    remote = make_repository("the remote")
    remote.git("config", "core.bare", "true")
    repository.git("remote", "add", "origin", str(remote.path))
    return remote


@pytest.fixture
def own_checks_only(private_folder: Path, private_python: None) -> None:  # noqa: ARG001
    """Block every tool, so that only our own search for secrets runs."""
    names = [name for name, tool in load_tools().items() if name != "python" and "used_by" not in tool]
    (private_folder / "settings.json").write_text(json.dumps({"blocked_tools": names}), encoding="utf-8")


def hook_of(repository: GitRepository) -> Path:
    return repository.path / ".git/hooks/pre-push"


def push_from(shell: str, folder: Path) -> subprocess.CompletedProcess[str]:
    git = "git push origin main"
    flags = 0
    if shell == "git bash":
        command = [str(GIT_ROOT / "bin/bash.exe"), "-l", "-c", git]
    elif shell == "no console":
        # This is how an editor such as VS Code starts Git.
        command = [str(shutil.which("git")), "push", "origin", "main"]
        flags = subprocess.CREATE_NO_WINDOW
    else:
        program = shutil.which(shell)
        if program is None:
            pytest.skip(f"{shell} is not installed")
        command = [program, "-NoProfile", "-Command", f"{git}; exit $LASTEXITCODE"]
    return subprocess.run(
        command, check=False, capture_output=True, encoding="utf-8", errors="replace", cwd=folder, creationflags=flags
    )


@pytest.mark.usefixtures("own_checks_only")
@pytest.mark.parametrize("shell", SHELLS)
def test_secret_blocks_a_real_push_until_it_is_removed(
    repository: GitRepository, remote: GitRepository, shell: str
) -> None:
    assert run_bash(SCRIPTS / "run.sh", "install-hook", folder=repository.path).returncode == 0
    secret = make_secret()
    repository.commit({"src/b.py": f'password = "{secret}"\n'})

    blocked = push_from(shell, repository.path / "src")

    assert blocked.returncode != 0
    assert "src/b.py:1" in blocked.stderr
    assert secret not in blocked.stdout + blocked.stderr
    assert remote.git("branch", "--list") == ""

    repository.git("reset", "--quiet", "--hard", "HEAD~1")
    fixed = repository.commit({"src/b.py": "x = 2\n"})
    allowed = push_from(shell, repository.path / "src")

    assert allowed.returncode == 0, allowed.stderr
    assert "PASSED WITH GAPS" in allowed.stderr
    assert remote.git("rev-parse", "main") == fixed


def fake_skill(folder: Path, private_folder: Path, code: int = 0) -> Path:
    """Put a program in place of run.sh that records how it was started."""
    record = folder / "record.txt"
    script = f'{{ printf "%s\\n" "$@"; cat; }} > "{record.as_posix()}"; echo checked; exit {code}'
    write_program(folder / "run.sh", script)
    (private_folder / "skill.txt").write_text(f"{(folder / 'run.sh').as_posix()}\n", encoding="utf-8", newline="\n")
    return record


@pytest.mark.usefixtures("installed_tools")
def test_input_and_arguments_are_passed_on_unchanged(
    repository: GitRepository, remote: GitRepository, private_folder: Path, workspace: Path
) -> None:
    assert cli.main(["install-hook"]) == 0
    record = fake_skill(workspace / "a skill é", private_folder)
    commit = repository.git("rev-parse", "HEAD")

    result = push_from("no console", repository.path)

    assert result.returncode == 0, result.stderr
    line = f"refs/heads/main {commit} refs/heads/main {'0' * 40}"
    assert record.read_text(encoding="utf-8") == f"hook\norigin\n{remote.path}\n{line}\n"
    assert "checked" in result.stderr
    assert "checked" not in result.stdout


@pytest.mark.usefixtures("installed_tools", "remote")
@pytest.mark.parametrize("gone", ["skill", "location", "private folder"])
def test_moved_or_removed_skill_blocks_and_says_what_to_do(
    repository: GitRepository, private_folder: Path, workspace: Path, gone: str
) -> None:
    assert cli.main(["install-hook"]) == 0
    fake_skill(workspace / "skill", private_folder)
    if gone == "skill":
        (workspace / "skill").rename(workspace / "moved")
    elif gone == "location":
        (private_folder / "skill.txt").unlink()
    else:
        shutil.rmtree(private_folder)

    result = push_from("no console", repository.path)

    assert result.returncode != 0
    assert "install-hook" in result.stderr
    assert "delete .git/hooks/pre-push" in result.stderr
    assert "No such file" not in result.stderr

    if gone != "private folder":
        assert cli.main(["install-hook"]) == 0
        assert (private_folder / "skill.txt").read_text(encoding="utf-8") == f"{(SCRIPTS / 'run.sh').as_posix()}\n"


@pytest.mark.usefixtures("installed_tools", "remote")
@pytest.mark.parametrize(("code", "other_code"), [(0, 0), (0, 1), (1, 0)])
def test_combined_with_another_hook(  # noqa: PLR0913, PLR0917
    repository: GitRepository,
    private_folder: Path,
    workspace: Path,
    capsys: pytest.CaptureFixture[str],
    code: int,
    other_code: int,
) -> None:
    other = workspace / "other.txt"
    write_program(hook_of(repository), f'{{ echo "$1"; cat; }} > "{other.as_posix()}"; exit {other_code}')
    content = hook_of(repository).read_bytes()

    assert cli.main(["install-hook"]) == 4
    assert "pre-push.next" in capsys.readouterr().err
    assert hook_of(repository).read_bytes() == content
    assert not (private_folder / "hooks.txt").exists()

    # What the message says to do.
    hook_of(repository).rename(repository.path / ".git/hooks/pre-push.next")
    assert cli.main(["install-hook"]) == 0
    record = fake_skill(workspace / "skill", private_folder, code)
    result = push_from("no console", repository.path)

    assert (result.returncode == 0) == (code == other_code == 0)
    assert other.exists() == (code == 0)
    if code == 0:
        assert other.read_text().splitlines()[1:] == record.read_text().splitlines()[3:]

    assert cli.main(["remove-hook"]) == 0
    assert hook_of(repository).read_bytes() == content
    assert not (repository.path / ".git/hooks/pre-push.next").exists()


@pytest.mark.usefixtures("installed_tools")
def test_hooks_txt_follows_the_hooks(
    repository: GitRepository,
    make_repository: Callable[[str], GitRepository],
    private_folder: Path,
    workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    file = private_folder / "hooks.txt"
    other = make_repository("other é")
    worktree = workspace / "worktree"
    repository.git("worktree", "add", "--quiet", str(worktree))

    def change(command: str, folder: Path) -> None:
        monkeypatch.setenv("PRE_PUSH_SECURITY_REPOSITORY", folder.as_posix())
        assert cli.main([command]) == 0

    def lines() -> list[str]:
        return file.read_text(encoding="utf-8").splitlines()

    change("remove-hook", repository.path)
    assert not file.exists()
    change("install-hook", repository.path)
    change("install-hook", repository.path)
    assert lines() == [str(repository.path)]
    change("install-hook", other.path)
    assert lines() == [str(repository.path), str(other.path)]

    # Linked worktrees share their hooks.
    change("install-hook", worktree)
    assert lines() == [str(other.path), str(worktree)]
    change("remove-hook", repository.path)
    assert lines() == [str(other.path)]
    assert not hook_of(repository).exists()
    assert hook_of(other).read_bytes() == TEMPLATE.read_bytes()


@pytest.mark.usefixtures("installed_tools", "remote")
def test_hooks_path_in_the_project(
    repository: GitRepository, private_folder: Path, workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repository.git("config", "core.hooksPath", "my hooks")

    assert cli.main(["install-hook"]) == 0

    assert "If you commit it" in capsys.readouterr().out
    assert (repository.path / "my hooks/pre-push").exists()
    assert not hook_of(repository).exists()
    fake_skill(workspace / "skill", private_folder, 1)
    assert push_from("no console", repository.path / "src").returncode != 0


@pytest.mark.usefixtures("installed_tools")
def test_shared_hooks_path_is_not_changed(
    repository: GitRepository, private_folder: Path, workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    shared = workspace / "shared"
    shared.mkdir()
    repository.git("config", "--global", "core.hooksPath", shared.as_posix())

    assert cli.main(["install-hook"]) == 4

    command = capsys.readouterr().err.splitlines()[-1].strip()
    assert list(shared.iterdir()) == []
    assert not (private_folder / "hooks.txt").exists()
    shutil.copy(TEMPLATE, shared / "pre-push")
    assert cli.main(["remove-hook"]) == 4
    assert (shared / "pre-push").exists()

    # What the message says to do.
    run_bash_command = [str(GIT_ROOT / "bin/bash.exe"), "-c", command]
    subprocess.run(run_bash_command, check=True, cwd=repository.path, env=os.environ)
    assert cli.main(["install-hook"]) == 0
    assert hook_of(repository).exists()


@pytest.mark.usefixtures("installed_tools")
@pytest.mark.parametrize("command", ["install-hook", "remove-hook"])
def test_edited_hook_is_kept(repository: GitRepository, command: str, capsys: pytest.CaptureFixture[str]) -> None:
    edited = TEMPLATE.read_bytes() + b"echo mine\n"
    hook_of(repository).parent.mkdir(exist_ok=True)
    hook_of(repository).write_bytes(edited)

    assert cli.main([command]) == 4

    assert "was edited" in capsys.readouterr().err
    assert hook_of(repository).read_bytes() == edited


@pytest.mark.usefixtures("installed_tools")
def test_hook_is_not_added_unless_it_is_recorded(repository: GitRepository, private_folder: Path) -> None:
    (private_folder / "hooks.tmp").mkdir()

    with pytest.raises(OSError, match=r"hooks\.tmp"):
        cli.main(["install-hook"])

    assert not hook_of(repository).exists()


@pytest.mark.usefixtures("installed_tools")
def test_outside_a_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRE_PUSH_SECURITY_REPOSITORY", "")

    assert cli.main(["install-hook"]) == 4


def test_template_has_unix_line_endings() -> None:
    assert b"\r" not in hook.TEMPLATE.read_bytes()
