"""Tests of the list of files that the AI may review."""

from __future__ import annotations

from collections.abc import Callable
import json
import os
from pathlib import Path

from app import cli
from app.source_files import PYTHON_ENDINGS
import pytest
from tests.fake_scanners import block, crash, push, searcher
from tests.helpers import GitRepository

pytestmark = pytest.mark.usefixtures("installed_tools")


@pytest.fixture
def review(capsys: pytest.CaptureFixture[str]) -> Callable[..., list[str]]:
    """Return a function that scans, then returns the listed files."""

    def run(*options: str) -> list[str]:
        assert cli.main(["scan"]) in {0, 1}
        capsys.readouterr()
        assert cli.main(["review-files", *options]) == 0
        return [line.strip() for line in capsys.readouterr().out.splitlines() if line.startswith("  ")]

    return run


def push_everything(repository: GitRepository, make_repository: Callable[[str], GitRepository]) -> None:
    remote = make_repository("remote")
    remote.git("config", "core.bare", "true")
    repository.git("remote", "add", "origin", str(remote.path))
    repository.git("push", "--quiet", "origin", "main")


@pytest.mark.usefixtures("use")
def test_only_changed_code(
    repository: GitRepository,
    make_repository: Callable[[str], GitRepository],
    review: Callable[..., list[str]],
) -> None:
    repository.commit({"src/old.py": "x = 1\n", "src/edited.py": "x = 1\n", "src/gone.py": "x = 1\n"})
    push_everything(repository, make_repository)
    assert review() == []
    repository.commit({"src/é b.py": "x = 1\n", "b/c.cs": "class C;\n", "tests/test_a.py": "x = 1\n", "x.txt": "x"})
    repository.commit({"src/gone.py": None})
    (repository.path / "src/edited.py").write_text("x = 2\n", encoding="utf-8")
    (repository.path / "src/new.py").write_text("x = 2\n", encoding="utf-8")

    assert review() == ["b/c.cs", "src/edited.py", "src/new.py", "src/é b.py"]
    assert review("--all") == ["b/c.cs", "src/a.py", "src/edited.py", "src/new.py", "src/old.py", "src/é b.py"]


@pytest.mark.usefixtures("use")
def test_repository_without_a_commit(
    make_repository: Callable[[str], GitRepository], monkeypatch: pytest.MonkeyPatch, review: Callable[..., list[str]]
) -> None:
    empty = make_repository("empty")
    monkeypatch.setenv("PRE_PUSH_SECURITY_REPOSITORY", empty.path.as_posix())
    for name in ("added", "other"):
        (empty.path / f"{name}.py").write_text("x = 1\n", encoding="utf-8")
    empty.git("add", "added.py")

    assert review() == ["added.py", "other.py"]


def test_file_with_a_secret_is_not_reviewed(
    repository: GitRepository,
    use: Callable[..., None],
    review: Callable[..., list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    repository.commit({"src/b.py": "planted\n"})
    use(gitleaks=searcher("planted"))

    assert review() == ["src/a.py", "src/b.py"]
    assert cli.main(["review-files"]) == 0
    listed, _, skipped = capsys.readouterr().out.partition("Do not open these")
    assert "src/b.py" not in listed
    assert "src/b.py" in skipped


@pytest.mark.usefixtures("repository", "use")
def test_off_lists_nothing(private_folder: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (private_folder / "settings.json").write_text('{"blocked_tools": [], "ai_review": "off"}', encoding="utf-8")
    assert cli.main(["scan"]) == 0
    capsys.readouterr()

    assert cli.main(["review-files", "--all"]) == 0

    output = capsys.readouterr().out
    assert output.startswith("AI review: off. Do not review")
    assert not any(ending in output for ending in PYTHON_ENDINGS)


@pytest.mark.parametrize("value", ["on", "ask"])
@pytest.mark.usefixtures("repository", "use")
def test_setting_is_shown(private_folder: Path, capsys: pytest.CaptureFixture[str], value: str) -> None:
    (private_folder / "settings.json").write_text(json.dumps({"blocked_tools": [], "ai_review": value}))
    assert cli.main(["scan"]) == 0

    assert cli.main(["review-files"]) == 0
    assert f"AI review: {value}\n" in capsys.readouterr().out


@pytest.mark.parametrize("problem", ["no scan", "failed", "push", "edited"])
def test_needs_a_recent_search_for_secrets(
    repository: GitRepository,
    use: Callable[..., None],
    private_folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    problem: str,
) -> None:
    if problem == "failed":
        use(gitleaks=crash)
    else:
        use()
    if problem == "push":
        assert push(monkeypatch, f"(delete) {'0' * 40} refs/heads/main {'1' * 40}") == 0
    elif problem != "no scan":
        cli.main(["scan"])
    if problem == "edited":
        later = next((private_folder / "reports").iterdir()).stat().st_mtime + 1
        os.utime(repository.path / "src/a.py", (later, later))

    assert cli.main(["review-files"]) == 2


@pytest.mark.usefixtures("repository", "use")
def test_our_own_search_is_enough_where_gitleaks_is_blocked(
    private_folder: Path, review: Callable[..., list[str]]
) -> None:
    block(private_folder, "gitleaks")

    assert review() == ["src/a.py"]
