"""Tests of the search for secrets with the real Gitleaks."""

from __future__ import annotations

from collections.abc import Callable
import ctypes
import json
import os
from pathlib import Path
import secrets
import string
from typing import Any

from app import cli
from app.baseline import BASELINE_FILE
from app.gitleaks import search_with_gitleaks
import pytest
from tests.fake_scanners import push, report
from tests.helpers import GitRepository

pytestmark = [pytest.mark.network, pytest.mark.usefixtures("no_copy_left")]

ZERO = "0" * 40
ALLOW_DOCS = "[extend]\nuseDefault = true\n[[allowlists]]\npaths = ['docs/']\n"


def make_key() -> str:
    """Return characters that are random enough for Gitleaks."""
    return "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(36))


def make_token() -> str:
    """Return a fake GitHub token."""
    return f"ghp_{make_key()}"


@pytest.fixture(autouse=True)
def real_gitleaks(
    gitleaks_program: Path,
    use_program: Callable[[str, Path], None],
    use: Callable[..., None],
    repository: GitRepository,
) -> None:
    """Scan with Gitleaks only. The repository already has a clean commit."""
    use_program("gitleaks", gitleaks_program)
    use(gitleaks=search_with_gitleaks)
    repository.git("update-ref", "refs/remotes/origin/main", "HEAD")
    repository.git("remote", "add", "origin", "https://host.invalid/x.git")


@pytest.fixture
def push_all(repository: GitRepository, monkeypatch: pytest.MonkeyPatch) -> Callable[..., int]:
    """Return a function that checks a push of these branches to new branches."""

    def start(*names: str) -> int:
        tips = [(name, repository.git("rev-parse", name)) for name in names or ("HEAD",)]
        return push(monkeypatch, *(f"refs/heads/{name} {tip} refs/heads/{name} {ZERO}" for name, tip in tips))

    return start


def found(private_folder: Path) -> list[tuple[str, int]]:
    return sorted((finding["file"], finding["line"]) for finding in report(private_folder)["findings"])


def notes(private_folder: Path) -> str:
    return " ".join(note for check in report(private_folder)["checks"] for note in check["notes"])


def test_secrets_on_disk_are_found_and_never_shown(
    repository: GitRepository, private_folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    token, password = make_token(), make_key()
    repository.commit({".gitignore": ".env\n", "docs/é à.md": f"Hello\n\n  {token}\n"})
    (repository.path / ".env").write_text(f"TOKEN={make_token()}\n", encoding="utf-8")
    (repository.path / "new file.py").write_text(f'api_key = "{password}"\n', encoding="utf-8")

    assert cli.main(["scan"]) == 1

    assert found(private_folder) == [("docs/é à.md", 3), ("new file.py", 1)]
    output = "".join(capsys.readouterr())
    assert "Revoke this secret first" in output
    for secret in (token, password):
        assert secret not in output
        for file in private_folder.rglob("*"):
            assert not file.is_file() or secret.encode() not in file.read_bytes()


def test_clean_code_passes(private_folder: Path, push_all: Callable[..., int], repository: GitRepository) -> None:
    assert cli.main(["scan"]) == 0
    assert cli.main(["scan", "--history"]) == 0
    repository.commit({"b.py": "import hashlib\n"})
    assert push_all() == 0
    assert notes(private_folder) == ""


def test_secret_deleted_by_a_later_commit_is_found(
    repository: GitRepository, private_folder: Path, push_all: Callable[..., int], capsys: pytest.CaptureFixture[str]
) -> None:
    token = make_token()
    bad = repository.commit({"src/old é.py": f"x = 1\ntoken = '{token}'\n"}, message=f"Use {token} in src")
    repository.commit({"src/old é.py": None})

    assert cli.main(["scan"]) == 0
    assert cli.main(["scan", "--history"]) == 1
    assert found(private_folder) == [("src/old é.py", 2)]
    assert push_all() == 1

    assert found(private_folder) == [("src/old é.py", 2)]
    output = "".join(capsys.readouterr())
    assert f"in commit {bad[:8]}" in output
    assert token not in output
    assert token not in json.dumps(report(private_folder))


def test_already_pushed_secret_is_not_searched_again(repository: GitRepository, push_all: Callable[..., int]) -> None:
    repository.commit({"a.py": f"token = '{make_token()}'\n"})
    repository.git("update-ref", "refs/remotes/origin/main", "HEAD")
    repository.commit({"b.py": "x = 1\n"})

    assert push_all() == 0


@pytest.mark.parametrize("kind", ["clean", "conflict", "octopus"])
def test_secret_added_while_merging_is_found(
    repository: GitRepository, private_folder: Path, push_all: Callable[..., int], kind: str
) -> None:
    branches = ["one", "two"] if kind == "octopus" else ["one"]
    for name in branches:
        repository.git("checkout", "--quiet", "-b", name, "main")
        repository.commit({("src/a.py" if kind == "conflict" else f"{name}.py"): f"x = '{name}'\n"})
    repository.git("checkout", "--quiet", "main")
    repository.commit({("src/a.py" if kind == "conflict" else "main.py"): "x = 'main'\n"})
    if kind == "conflict":
        with pytest.raises(Exception, match="merge"):
            repository.git("merge", *branches)
    else:
        repository.git("merge", "--no-commit", "--no-ff", *branches)
    commit = repository.commit({"src/a.py": f"token = '{make_token()}'\n"})
    assert len(repository.git("rev-parse", f"{commit}^@").split()) == len(branches) + 1

    assert push_all("main") == 1

    assert found(private_folder) == [("src/a.py", 1)]


def test_settings_of_git_cannot_hide_a_secret(
    repository: GitRepository, workspace: Path, private_folder: Path, push_all: Callable[..., int]
) -> None:
    settings = "[diff]\nnoprefix = true\nrelative = true\n[color]\nui = always\n[format]\npretty = oneline\n"
    settings += "[log]\nshowRoot = false\nshowSignature = true\n[core]\nquotePath = true\n"
    with (workspace / "gitconfig").open("a", encoding="utf-8") as file:
        file.write(settings)
    repository.git("checkout", "--quiet", "--orphan", "other")
    repository.commit({".gitattributes": "*.py -diff\n", "é.py": f"token = '{make_token()}'\n"})
    (repository.path / ".git/info/attributes").write_text("*.py binary\n", encoding="utf-8")

    assert push_all("other") == 1

    assert found(private_folder) == [("é.py", 1)]


def test_worktree(
    repository: GitRepository, workspace: Path, push_all: Callable[..., int], monkeypatch: pytest.MonkeyPatch
) -> None:
    repository.git("worktree", "add", "--quiet", "-b", "other", str(workspace / "other tree"))
    other = GitRepository(workspace / "other tree")
    other.commit({"b.py": f"token = '{make_token()}'\n"})
    monkeypatch.setenv("PRE_PUSH_SECURITY_REPOSITORY", other.path.as_posix())

    assert cli.main(["scan"]) == 1
    assert push_all("other") == 1


@pytest.mark.parametrize("kind", ["config", "extended config", "ignore"])
def test_own_settings_are_used_and_shown(
    repository: GitRepository, private_folder: Path, push_all: Callable[..., int], kind: str
) -> None:
    file = ".gitleaksignore" if kind == "ignore" else ".gitleaks.toml"
    versions: dict[str, dict[str, str | None]] = {
        "config": {file: ALLOW_DOCS},
        "extended config": {file: "[extend]\npath = 'tools/base.toml'\n", "tools/base.toml": ALLOW_DOCS},
        "ignore": {file: "docs/a.md:github-pat:1\n"},
    }
    settings = versions[kind]
    repository.commit({"docs/a.md": f"{make_token()}\n"})

    assert cli.main(["scan"]) == 1
    assert push_all() == 1

    # Settings that are not pushed do not count for a push.
    for name, text in settings.items():
        (repository.path / name).parent.mkdir(exist_ok=True)
        (repository.path / name).write_text(text or "", encoding="utf-8")
    assert cli.main(["scan"]) == 0
    assert file in notes(private_folder)
    assert push_all() == 1

    repository.commit(settings)
    assert push_all() == 0
    assert file in notes(private_folder)


def test_secret_counts_unless_every_branch_allows_it(repository: GitRepository, push_all: Callable[..., int]) -> None:
    repository.commit({"docs/a.md": f"{make_token()}\n"})
    repository.git("branch", "strict")
    repository.commit({".gitleaks.toml": ALLOW_DOCS})

    assert push_all("main") == 0
    assert push_all("main", "strict") == 1


def test_settings_of_the_computer_are_not_used(
    repository: GitRepository, workspace: Path, monkeypatch: pytest.MonkeyPatch, push_all: Callable[..., int]
) -> None:
    (workspace / "other.toml").write_text(ALLOW_DOCS, encoding="utf-8")
    monkeypatch.setenv("GITLEAKS_CONFIG", str(workspace / "other.toml"))
    repository.commit({"docs/a.md": f"{make_token()}\n"})

    assert cli.main(["scan"]) == 1
    assert push_all() == 1


def test_allow_comments_are_shown(
    repository: GitRepository, private_folder: Path, push_all: Callable[..., int]
) -> None:
    comment = "gitleaks" + ":allow"
    repository.commit({"a.py": f"token = '{make_token()}'  # {comment}\n"})

    assert cli.main(["scan"]) == 0
    assert comment in notes(private_folder)
    assert push_all() == 0
    assert comment in notes(private_folder)


def test_invalid_settings_are_never_a_pass(repository: GitRepository, push_all: Callable[..., int]) -> None:
    repository.commit({".gitleaks.toml": "[[[\n"})

    assert cli.main(["scan"]) == 2
    assert push_all() == 2


def test_failure_of_git_is_never_a_pass(
    repository: GitRepository, private_folder: Path, push_all: Callable[..., int]
) -> None:
    """Gitleaks ends with 0 and an empty list when Git fails."""
    repository.commit({"b.py": "x = 2\n"})
    name = repository.git("rev-parse", "HEAD:b.py")
    file = repository.path / ".git/objects" / name[:2] / name[2:]
    file.chmod(0o600)
    file.unlink()

    assert push_all() == 2

    assert any("could not search everything" in problem for problem in report(private_folder)["did_not_run"])


def test_crash_is_never_a_pass(
    use_program: Callable[[str, Path], None],
    private_folder: Path,
    push_all: Callable[..., int],
    repository: GitRepository,
) -> None:
    repository.commit({"b.py": "x = 2\n"})
    use_program("gitleaks", Path(os.environ["SYSTEMROOT"]) / "System32/where.exe")

    assert cli.main(["scan"]) == 2
    assert push_all() == 2
    assert any("gitleaks failed" in problem for problem in report(private_folder)["did_not_run"])


def test_locked_file_is_never_a_pass(repository: GitRepository, private_folder: Path) -> None:
    repository.commit({"locked.py": "x = 1\n"})
    kernel = ctypes.windll.kernel32
    kernel.CreateFileW.restype = ctypes.c_void_p
    handle = kernel.CreateFileW(str(repository.path / "locked.py"), 0x80000000, 0, None, 3, 0, None)
    try:
        assert cli.main(["scan"]) == 2
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))

    assert report(private_folder)["did_not_run"] == ["gitleaks: files that could not be read (1): locked.py"]


def accept(repository: GitRepository, private_folder: Path) -> None:
    """Accept everything that was found as a false positive."""
    entries: list[dict[str, Any]] = [
        {"fingerprint": item["fingerprint"], "reason": "a token, an api key", "expires": "2999-01-01"}
        for item in report(private_folder)["findings"]
    ]
    content = {"accepted": [{**entry, "false_positive": True} for entry in entries]}
    (repository.path / BASELINE_FILE).write_text(json.dumps(content, indent=2), encoding="utf-8")


@pytest.mark.parametrize("line", ["{}", "  é = '{}'  # à", "key: {} {}", '\tapi_key = "{}" ;', "url?token={}&b=c d"])
def test_false_positive_is_accepted_everywhere(
    repository: GitRepository, private_folder: Path, push_all: Callable[..., int], line: str
) -> None:
    """The fingerprint is the same on disk, in a push and after a move, and does not depend on the secret."""
    text = line.replace("{}", "{0}").format(make_token())
    repository.commit({"a.md": f"{text}\n"})
    assert cli.main(["scan"]) == 1
    accept(repository, private_folder)
    repository.commit({})

    assert push_all() == 0
    assert cli.main(["scan"]) == 0
    moved = line.replace("{}", "{0}").format(make_token())
    repository.commit({"a.md": f"\r\n\r\n{moved}\r\n"})
    assert cli.main(["scan"]) == 0


def test_accepting_one_token_does_not_accept_a_later_one(
    repository: GitRepository, private_folder: Path, push_all: Callable[..., int]
) -> None:
    repository.commit({"a.md": f"Example: {make_token()}\n"})
    assert cli.main(["scan"]) == 1
    accept(repository, private_folder)
    repository.commit({})
    assert push_all() == 0
    repository.git("update-ref", "refs/remotes/origin/main", "HEAD")

    repository.commit({"a.md": f"Example: {make_token()}\nReal: {make_token()}\n"})

    assert push_all() == 1
