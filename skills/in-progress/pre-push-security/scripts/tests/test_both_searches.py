"""Tests of our own search for secrets beside the real Gitleaks."""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import secrets
import string

from app import cli
from app.baseline import BASELINE_FILE
from app.context import Context
from app.gitleaks import search_with_gitleaks
from app.programs import ProgramTimeoutError
from app.secret_search import search_with_own_rules
import pytest
from tests.fake_scanners import block, push, report
from tests.helpers import GitRepository

pytestmark = pytest.mark.usefixtures("no_copy_left")
ALLOW = "gitleaks" + ":allow"


def chosen() -> str:
    """Return a password that a person would choose. Gitleaks does not find it."""
    return f"{secrets.choice(('Summer', 'Montreal', 'Dragon'))}{1000 + secrets.randbelow(9000)}!"


def token() -> str:
    return "ghp_" + "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(36))


@pytest.fixture(autouse=True)
def both(
    gitleaks_program: Path,
    use_program: Callable[[str, Path], None],
    use: Callable[..., None],
    repository: GitRepository,
) -> None:
    use_program("gitleaks", gitleaks_program)
    use(gitleaks=search_with_gitleaks, secrets=search_with_own_rules)
    repository.git("update-ref", "refs/remotes/origin/main", "HEAD")
    repository.git("remote", "add", "origin", "https://host.invalid/x.git")


@pytest.fixture
def check(
    repository: GitRepository, private_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[[], list[tuple[str, int, str]]]:
    """Return a function that scans the disk, then a push of the same commit, and returns what both found."""

    def read(code: int) -> list[tuple[str, int, str]]:
        content = report(private_folder)
        assert content["exit_code"] == code == int(bool(content["findings"]))
        assert not any("spot" in item for item in content["findings"])  # It shows how long the secret is.
        return sorted((item["file"], item["line"], item["tools"][0]) for item in content["findings"])

    def run() -> list[tuple[str, int, str]]:
        on_disk = read(cli.main(["scan"]))
        line = f"refs/heads/x {repository.git('rev-parse', 'HEAD')} refs/heads/x {'0' * 40}"
        assert read(push(monkeypatch, line)) == on_disk
        return on_disk

    return run


def test_ordinary_password_blocks(
    repository: GitRepository, check: Callable[[], object], capsys: pytest.CaptureFixture[str]
) -> None:
    password = chosen()
    repository.commit(
        {"src/b.py": f"x = 1\npassword = '{password}'\n", "web/appsettings.json": f'{{"Password": "{password}"}}'}
    )

    assert check() == [("src/b.py", 2, "secrets"), ("web/appsettings.json", 1, "secrets")]

    output = capsys.readouterr().out
    assert password not in output
    assert "smaller search" not in output


@pytest.mark.parametrize("start", ["", "é = 1; 日本 = ", "\t  "])
def test_same_secret_is_shown_once(repository: GitRepository, check: Callable[[], object], start: str) -> None:
    repository.commit({"b.py": f"{start}github_token = '{token()}'\r\n\r\n{start}github_token = '{token()}'  # b"})

    assert check() == [("b.py", 1, "gitleaks"), ("b.py", 3, "gitleaks")]


def test_private_key_is_shown_once(repository: GitRepository, check: Callable[[], object]) -> None:
    lines = ["".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(64)) for _ in range(8)]
    kind = "RSA PRIVATE" + " KEY-----"
    text = "\n".join(["x", f"-----BEGIN {kind}", *lines, f"-----END {kind}", ""])
    repository.commit({"key.pem": text})

    assert check() == [("key.pem", 2, "gitleaks")]


@pytest.mark.parametrize("space", ["", " "])
def test_other_secret_in_the_same_line_stays(
    repository: GitRepository, check: Callable[[], object], private_folder: Path, space: str
) -> None:
    repository.commit({"b.js": f"a='{token()}';{space}password='{chosen()}';\n"})
    assert check() == [("b.js", 1, "gitleaks"), ("b.js", 1, "secrets")]

    (example,) = [item for item in report(private_folder)["findings"] if item["tools"] == ["gitleaks"]]
    entry = {"fingerprint": example["fingerprint"], "reason": "a", "expires": "2999-01-01", "false_positive": True}
    repository.commit({BASELINE_FILE: json.dumps({"accepted": [entry]})})

    assert check() == [("b.js", 1, "secrets")]


SETTINGS = "[extend]\nuseDefault = true\n"


@pytest.mark.parametrize(
    "files",
    [
        {".gitleaks.toml": f"{SETTINGS}[[allowlists]]\npaths = ['^docs/']\n"},
        {".gitleaks.toml": f"{SETTINGS}[allowlist]\nregexes = ['^(Summer|Montreal|Dragon)']\n"},
        {".gitleaks.toml": f"{SETTINGS}[[allowlists]]\nregexTarget = 'line'\nregexes = ['password = ']\n"},
        {".gitleaks.toml": f"{SETTINGS}[[allowlists]]\nstopwords = ['summer', 'montreal', 'dragon']\n"},
        {
            ".gitleaks.toml": "[extend]\npath = 'more.toml'\n",
            "more.toml": f"{SETTINGS}[[allowlists]]\npaths = ['docs/']\n",
        },
        {".gitleaksignore": "# a comment\ndocs/a.py:generic-api-key:1\n"},
    ],
)
@pytest.mark.parametrize("alone", [False, True])
def test_what_the_project_allows_is_left_out(  # noqa: PLR0913, PLR0917
    repository: GitRepository,
    check: Callable[[], object],
    private_folder: Path,
    capsys: pytest.CaptureFixture[str],
    files: dict[str, str],
    alone: bool,
) -> None:
    repository.commit({"docs/a.py": f"password = '{chosen()}'\n"})
    if alone:
        block(private_folder, "gitleaks")
    assert check() == [("docs/a.py", 1, "secrets")]

    repository.commit(dict(files))
    capsys.readouterr()

    assert check() == []
    assert capsys.readouterr().out.count("the project's own settings are in use") == 2


@pytest.mark.parametrize(
    "item",
    [
        "paths = ['other/']",
        "condition = 'AND'\npaths = ['docs/']\nregexes = ['something else']",
        "targetRules = ['github-pat']\npaths = ['docs/']",
        "regexTarget = 'match'\nregexes = ['.']",
        "regexes = ['']",
    ],
)
def test_what_is_not_clearly_allowed_is_reported(
    repository: GitRepository, check: Callable[[], object], item: str
) -> None:
    text = f"{SETTINGS}[[allowlists]]\n{item}\n"
    repository.commit({"docs/a.py": f"password = '{chosen()}'\n", ".gitleaks.toml": text})

    assert ("docs/a.py", 1, "secrets") in check()  # type: ignore[operator]


def test_allow_comment(repository: GitRepository, check: Callable[[], object]) -> None:
    repository.commit({"a.py": f"password = '{chosen()}'  # {ALLOW}\npassword = '{chosen()}'\n"})

    assert check() == [("a.py", 2, "secrets")]


def test_password_counts_unless_every_branch_allows_it(
    repository: GitRepository, private_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository.commit({"docs/a.py": f"password = '{chosen()}'\n"})
    repository.git("branch", "other")
    repository.commit({".gitleaks.toml": f"{SETTINGS}[[allowlists]]\npaths = ['docs/']\n"})

    def push_branches(*names: str) -> int:
        tips = [(name, repository.git("rev-parse", name)) for name in names]
        return push(monkeypatch, *(f"refs/heads/{name} {tip} refs/heads/{name} {'0' * 40}" for name, tip in tips))

    assert push_branches("main") == 0
    assert push_branches("main", "other") == 1
    assert [item["file"] for item in report(private_folder)["findings"]] == ["docs/a.py"]


def test_invented_passwords_in_tests(
    repository: GitRepository, check: Callable[[], object], private_folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    line = f"password = '{chosen()}'\n"
    address = f"url = 'postgres://me:{chosen()}@host/db'\n"
    repository.commit({"tests/a.py": line, "App.Tests/B.cs": line, "SpeedTest.cs": line, "tests/c.py": address})

    assert check() == [("SpeedTest.cs", 1, "secrets"), ("tests/c.py", 1, "secrets")]
    assert "AI assistants must ask before they open these files of tests" in capsys.readouterr().out

    block(private_folder, "gitleaks")
    assert len(check()) == 4  # type: ignore[arg-type]


@pytest.mark.parametrize("alone", [False, True])
def test_taking_too_long_is_a_gap_only_beside_gitleaks(
    monkeypatch: pytest.MonkeyPatch, private_folder: Path, capsys: pytest.CaptureFixture[str], alone: bool
) -> None:
    def stop(context: Context) -> None:
        raise ProgramTimeoutError(context.check)

    monkeypatch.setattr("app.secret_search._read_parts", stop)
    if alone:
        block(private_folder, "gitleaks")

    assert cli.main(["scan"]) == (2 if alone else 0)
    assert ("took too long and was stopped" in capsys.readouterr().out) != alone
