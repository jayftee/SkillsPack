"""Tests of what is scanned, with real pushes to local remotes."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import tempfile

from app import scope
from app.errors import ExitCode, SkillError
from app.scope import Language, Project, Push, export_commit, files_on_disk, find_projects, read_push
import pytest
from tests.helpers import GitRepository, make_secret, write_program

ZERO = "0" * 40
HOOK = 'printf "%s\\n" "$1" > "$(git rev-parse --git-dir)/hook-remote"; cat > "$(git rev-parse --git-dir)/hook-input"'


class Pusher:
    """A repository whose hook records what Git sends, so that the tests use Git's real input."""

    def __init__(self, repository: GitRepository, remote: Path) -> None:
        self.repository = repository
        self.remote = remote
        self.git = repository.git
        self.commit = repository.commit
        self.git("init", "--quiet", "--bare", str(remote))
        self.git("remote", "add", "origin", str(remote))
        write_program(repository.path / ".git/hooks/pre-push", HOOK)

    def push(self, *arguments: str, to: str = "origin") -> Push:
        """Return what the hook finds. It runs before the push, so the repository is read in the same state."""
        self.git("push", "--quiet", "--dry-run", to, *arguments)
        folder = self.repository.path / ".git"
        remote, text = ((folder / name).read_text(encoding="utf-8") for name in ("hook-remote", "hook-input"))
        result = read_push(self.repository.path, remote.strip(), text)
        self.git("push", "--quiet", "--no-verify", to, *arguments)
        return result


@pytest.fixture
def pusher(make_repository: Callable[[str], GitRepository], workspace: Path) -> Pusher:
    return Pusher(make_repository("my project"), workspace / "the remote.git")


@pytest.fixture(autouse=True)
def temporary_folder(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = workspace / "temporary files"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


def test_deleted_but_uncommitted_secret_is_still_found(pusher: Pusher) -> None:
    secret = make_secret()
    pusher.commit({"src/settings.py": f'password = "{secret}"\n', "README.md": "Hello\n"})
    (pusher.repository.path / "src/settings.py").unlink()

    push = pusher.push("main")

    assert "src/settings.py" not in files_on_disk(pusher.repository.path).files
    (tip,) = push.tips
    with export_commit(pusher.repository.path, tip) as target:
        assert "src/settings.py" in target.files
        assert secret in (target.folder / "src/settings.py").read_text(encoding="utf-8")


def test_secret_deleted_by_a_later_commit_is_in_the_pushed_commits(pusher: Pusher) -> None:
    first = pusher.commit({"a.py": f'password = "{make_secret()}"\n'})
    second = pusher.commit({"a.py": None, "b.py": "\n"})

    assert pusher.push("main") == Push((second, first), (second,))


def test_only_new_commits_of_an_existing_branch(pusher: Pusher) -> None:
    pusher.commit({"a.py": "1\n"})
    pusher.push("main")
    second = pusher.commit({"a.py": "2\n"})
    third = pusher.commit({"a.py": "3\n"})

    assert pusher.push("main") == Push((third, second), (third,))


def test_new_branch_leaves_out_what_the_remote_has(pusher: Pusher) -> None:
    pusher.commit({"a.py": "1\n"})
    pusher.push("main")
    pusher.git("switch", "--quiet", "--create", "feature")
    new = pusher.commit({"a.py": "2\n"})

    assert pusher.push("feature") == Push((new,), (new,))
    pusher.git("branch", "same")
    assert pusher.push("same") == Push((), ())


def test_several_branches_at_once(pusher: Pusher) -> None:
    base = pusher.commit({"a.py": "1\n"})
    pusher.git("switch", "--quiet", "--create", "feature")
    feature = pusher.commit({"b.py": "2\n"})
    pusher.git("switch", "--quiet", "main")
    main = pusher.commit({"c.py": "3\n"})

    push = pusher.push("--all")

    assert set(push.commits) == {base, feature, main}
    assert len(push.commits) == 3
    assert set(push.tips) == {feature, main}


def test_tags(pusher: Pusher) -> None:
    first = pusher.commit({"a.py": "1\n"})
    pusher.push("main")
    pusher.git("tag", "old")
    assert pusher.push("old") == Push((), ())

    second = pusher.commit({"a.py": "2\n"})
    pusher.git("tag", "--annotate", "new", "--message", "test")
    assert pusher.push("new") == Push((second,), (second,))

    pusher.git("tag", "--annotate", "--force", "new", "--message", "moved back", first)
    assert pusher.push("--force", "new") == Push((), ())


def test_tag_of_something_else_is_not_ignored(pusher: Pusher) -> None:
    pusher.commit({"a.py": "1\n"})
    pusher.git("tag", "file", "HEAD:a.py")

    with pytest.raises(SkillError, match="refs/tags/file") as error:
        pusher.push("file")
    assert error.value.code == ExitCode.INCOMPLETE


def test_force_push(pusher: Pusher) -> None:
    pusher.commit({"a.py": "1\n"})
    pusher.push("main")
    pusher.git("commit", "--quiet", "--amend", "--message", "changed")
    amended = pusher.git("rev-parse", "HEAD")

    assert pusher.push("--force", "main") == Push((amended,), (amended,))


def test_force_push_over_commits_that_are_not_here(pusher: Pusher, workspace: Path) -> None:
    first = pusher.commit({"a.py": "1\n"})
    pusher.push("main")
    pusher.git("clone", "--quiet", str(pusher.remote), str(workspace / "other"))
    other = GitRepository(workspace / "other")
    other.commit({"b.py": "theirs\n"})
    other.git("push", "--quiet")
    ours = pusher.commit({"a.py": "2\n"})

    push = pusher.push("--force", "main")

    assert push == Push((ours,), (ours,))
    assert first not in push.commits


def test_deleted_branches(pusher: Pusher) -> None:
    pusher.commit({"a.py": "1\n"})
    pusher.git("branch", "old")
    pusher.push("--all")
    assert pusher.push("--delete", "old") == Push((), ())

    pusher.push("old")
    new = pusher.commit({"a.py": "2\n"})
    assert pusher.push("main", ":old") == Push((new,), (new,))


def test_other_remote_gets_everything(pusher: Pusher, workspace: Path) -> None:
    first = pusher.commit({"a.py": "1\n"})
    pusher.push("main")
    for name in ("second.git", "third.git"):
        pusher.git("init", "--quiet", "--bare", str(workspace / name))
    pusher.git("remote", "add", "second", str(workspace / "second.git"))

    assert pusher.push("main", to="second").commits == (first,)
    assert pusher.push("main", to=str(workspace / "third.git")).commits == (first,)


def test_replaced_commit_does_not_hide_the_real_one(pusher: Pusher) -> None:
    real = pusher.commit({"a.py": "real\n"})
    pusher.commit({"a.py": "harmless\n"})
    pusher.git("replace", real, "HEAD")
    pusher.git("reset", "--quiet", "--hard", real)

    with export_commit(pusher.repository.path, pusher.push("main").tips[0]) as target:
        assert (target.folder / "a.py").read_text(encoding="utf-8") == "real\n"


@pytest.mark.parametrize("text", ["", "\n"])
def test_nothing_to_push(pusher: Pusher, text: str) -> None:
    assert read_push(pusher.repository.path, "origin", text) == Push((), ())


def test_input_that_git_would_not_send_is_refused(pusher: Pusher) -> None:
    head = pusher.commit({"a.py": "1\n"})

    for text in ("refs/heads/main", f"refs/heads/main {'1' * 40} refs/heads/main {ZERO}"):
        with pytest.raises(SkillError) as error:
            read_push(pusher.repository.path, "origin", text)
        assert error.value.code == ExitCode.INCOMPLETE
    line = f"HEAD^{{/with space}} {head} refs/heads/main {ZERO}\n"
    assert read_push(pusher.repository.path, "origin", line).tips == (head,)


def test_copy_holds_exactly_what_is_pushed(pusher: Pusher, workspace: Path) -> None:
    repository, marker = pusher.repository.path, workspace / "a program ran"
    command = f"touch '{marker.as_posix()}'; cat"
    attributes = "*.txt filter=test\nhidden.txt export-ignore\n*.sub export-subst\n"
    long_name = "/".join(["a" * 50] * 6) + "/long.py"
    pusher.git("config", "core.longpaths", "true")
    pusher.commit({".gitattributes": attributes, "hidden.txt": "1\n2\n", "é à.py": "x\n", "b.sub": "$Format:%H$\n"})
    # Path.write_text needs a prefix for a path this long if the computer does not allow them.
    pusher.commit({long_name: "x\n"})
    for key, value in {"filter.test.smudge": command, "filter.test.required": "true", "core.autocrlf": "true"}.items():
        pusher.git("config", key, value)
    write_program(repository / ".git/hooks/post-index-change", command)
    (repository / "hidden.txt").write_text("changed on disk", encoding="utf-8")
    (repository / "new.py").touch()
    index = (repository / ".git/index").read_bytes()

    with export_commit(repository, pusher.git("rev-parse", "HEAD")) as target:
        assert set(target.files) == {".gitattributes", "hidden.txt", "é à.py", "b.sub", long_name}
        assert (target.folder / "hidden.txt").read_bytes() == b"1\n2\n"
        assert (target.folder / "b.sub").read_bytes() == b"$Format:%H$\n"
        found = {file.relative_to(target.folder).as_posix() for file in target.folder.rglob("*") if file.is_file()}
        assert found == set(target.files)
    assert not marker.exists()
    assert (repository / ".git/index").read_bytes() == index


def test_copy_is_always_deleted(pusher: Pusher, temporary_folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    head = pusher.commit({"a.py": "1\n"})

    def stop(error: type[BaseException]) -> None:
        with export_commit(pusher.repository.path, head) as target:
            (target.folder / "a.py").chmod(0o400)
            raise error

    for error in (ValueError, KeyboardInterrupt):
        with pytest.raises(error):
            stop(error)
        assert not list(temporary_folder.iterdir())
    with pytest.raises(SkillError), export_commit(pusher.repository.path, "1" * 40):
        pytest.fail("an unknown commit was exported")
    assert not list(temporary_folder.iterdir())

    def refuse(_: Path) -> None:
        raise PermissionError("in use")

    monkeypatch.setattr(scope, "remove_folder", refuse)
    with pytest.raises(SkillError, match="Delete it yourself"), export_commit(pusher.repository.path, head):
        pass


def test_file_removed_by_an_antivirus_is_reported(pusher: Pusher, monkeypatch: pytest.MonkeyPatch) -> None:
    head = pusher.commit({"a.py": "1\n", "b.py": "2\n"})
    copy = scope._copy_files

    def quarantine(repository: Path, commit: str, folder: Path, index: Path) -> None:
        copy(repository, commit, folder, index)
        (folder / "b.py").unlink()

    monkeypatch.setattr(scope, "_copy_files", quarantine)
    with pytest.raises(SkillError, match=r"b\.py") as error, export_commit(pusher.repository.path, head):
        pytest.fail("the scan would have missed a file")
    assert error.value.code == ExitCode.INCOMPLETE


def test_names_that_differ_only_by_case_are_not_lost(pusher: Pusher) -> None:
    blob = pusher.git("rev-parse", pusher.commit({"a.py": "1\n"}) + ":a.py")
    pusher.git("-c", "core.ignoreCase=false", "update-index", "--add", "--cacheinfo", f"100644,{blob},A.py")
    pusher.git("commit", "--quiet", "--message", "test")

    with pytest.raises(SkillError) as error, export_commit(pusher.repository.path, "HEAD"):
        pytest.fail("one of the two files was lost")
    assert error.value.code == ExitCode.INCOMPLETE


def test_files_on_disk(pusher: Pusher) -> None:
    repository = pusher.repository.path
    pusher.commit({".gitignore": ".venv/\n", "a.py": "1\n", "deleted.py": "1\n", "with space/é.cs": "\n"})
    (repository / "a.py").write_text("changed", encoding="utf-8")
    (repository / "deleted.py").unlink()
    (repository / "new.py").touch()
    (repository / ".venv").mkdir()
    (repository / ".venv/ignored.py").touch()

    target = files_on_disk(repository)

    assert target.folder == repository
    assert target.files == (".gitignore", "a.py", "new.py", "with space/é.cs")


PYTHON, CSHARP = Language.PYTHON, Language.CSHARP


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        (["README.md"], []),
        (["tool.py"], [Project(PYTHON, ".")]),
        (["src/Program.cs"], [Project(CSHARP, ".")]),
        (["setup.py", "pyproject.toml", "src/a.py"], [Project(PYTHON, ".", "pyproject.toml")]),
        (["pyproject.toml", "docs/requirements.txt"], [Project(PYTHON, ".", "pyproject.toml")]),
        (["Requirements-dev.txt", "a/b.py"], [Project(PYTHON, ".", "Requirements-dev.txt")]),
        (
            ["api/pyproject.toml", "jobs/requirements.txt", "jobs/x/requirements.txt", "tools/a.py"],
            [
                Project(PYTHON, "."),
                Project(PYTHON, "api", "api/pyproject.toml"),
                Project(PYTHON, "jobs", "jobs/requirements.txt"),
            ],
        ),
        (
            ["App.sln", "src/App/App.csproj", "src/App/A.cs", "src/Lib/Lib.csproj", "py/setup.py", "py/a.py"],
            [
                Project(CSHARP, "src/App", "src/App/App.csproj"),
                Project(CSHARP, "src/Lib", "src/Lib/Lib.csproj"),
                Project(PYTHON, "py", "py/setup.py"),
            ],
        ),
    ],
)
def test_projects(files: list[str], expected: list[Project]) -> None:
    assert find_projects(files) == expected


def test_module_named_setup_is_not_a_project() -> None:
    files = ["pyproject.toml", "app/__init__.py", "app/setup.py", "old/setup.py"]

    assert [project.file for project in find_projects(files)] == ["pyproject.toml", "old/setup.py"]
