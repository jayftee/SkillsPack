"""Tests of our own search for secrets, alone as where Gitleaks is blocked. test_both_searches.py has the rest."""

from __future__ import annotations

from collections.abc import Callable
import ctypes
import hashlib
import json
from pathlib import Path
import secrets
import string
import time
import uuid

from app import cli
from app.context import CheckError
from app.errors import SkillError
from app.history import Addition, _read_log
from app.secret_search import BLOCK_SIZE, RULES, find_secrets_in, search_with_own_rules
import pytest
from tests.fake_scanners import block, push, report
from tests.helpers import GitRepository

ZERO = "0" * 40
ALPHABET = string.ascii_letters + string.digits
BASE32 = string.ascii_uppercase + "234567"


def key(length: int, characters: str = ALPHABET) -> str:
    """Return random characters. Every fake secret is made while the tests run."""
    return "".join(secrets.choice(characters) for _ in range(length))


def password() -> str:
    """Return a password that is not made of letters only."""
    return f"{key(6)}7!{key(6)}"


def private_key(kind: str = "RSA ", end: str = "\n") -> str:
    lines = [f"-----BEGIN {kind}PRIVATE KEY-----", *(key(64) for _ in range(12)), f"-----END {kind}PRIVATE KEY-----"]
    return end.join(lines)


SAMPLES: dict[str, list[Callable[[], tuple[str, str]]]] = {
    "private-key": [
        lambda: ((k := private_key()), k[40:100]),
        lambda: ((k := private_key("OPENSSH ")), k[40:100]),
        lambda: ((k := private_key("", "\\n")), k[40:80]),
        lambda: ((k := private_key("ENCRYPTED ", "\r\n    ")), k[50:90]),
    ],
    "aws-access-key": [lambda: (f"id = {(k := 'AKIA' + key(16, BASE32))}", k)],
    "aws-secret-key": [
        lambda: (f"aws_secret_access_key = {(k := key(40))}", k),
        lambda: (f'"AwsSecretKey": "{(k := key(40))}"', k),
    ],
    "azure-key": [
        lambda: (f"DefaultEndpointsProtocol=https;AccountName=a;AccountKey={(k := key(86))}==;", k),
        lambda: (f"Endpoint=sb://a.invalid/;SharedAccessKeyName=b;SharedAccessKey={(k := key(43))}=", k),
    ],
    "azure-client-secret": [lambda: (f"x = '{(k := key(3) + '8Q~' + key(34))}'", k)],
    "azure-sas": [lambda: (f"https://a.invalid/b?sv=2024&sig={(k := key(43))}%3D&se=1", k)],
    "google-api-key": [lambda: (f"x = '{(k := 'AIza' + key(35))}'", k)],
    "google-client-secret": [lambda: (f"x = '{(k := 'GOCSPX-' + key(28))}'", k)],
    "github-token": [
        lambda: (f"token = '{(k := 'ghp_' + key(36))}'", k),
        lambda: (f"git clone https://{(k := 'ghs_' + key(36))}@host.invalid", k),
        lambda: ((k := "github_pat_" + key(82)), k),
    ],
    "gitlab-token": [lambda: (f"x: {(k := 'glpat-' + key(20))}", k)],
    "nuget-key": [lambda: (f"dotnet nuget push -k {(k := 'oy2' + key(43, 'abcdefghij234567'))}", k)],
    "pypi-token": [lambda: (f"password = {(k := 'pypi-AgE' + key(120))}", k)],
    "npm-token": [lambda: (f"//registry.invalid/:_authToken={(k := 'npm_' + key(36))}", k)],
    "slack-token": [lambda: (f"x = '{(k := 'xoxb-' + key(40))}'", k)],
    "stripe-key": [lambda: (f"x = '{(k := 'sk_live_' + key(24))}'", k)],
    "connection-string": [
        lambda: (f'"Server=db.example.com;Database=a;User Id=b;Password={(k := password())};"', k),
        lambda: (f'@"Password={(k := key(12))};Data Source=host\\sql"', k),
        lambda: (f'"host=db;port=5432;pwd={(k := password())}"', k),
    ],
    "address-with-password": [
        lambda: (f"postgresql://user:{(k := password())}@host.invalid/db", k),
        lambda: (f"redis://:{(k := key(12))}@localhost", k),
    ],
    "password": [
        lambda: (f'password = "{(k := password())}"', k),
        lambda: (f"DB_PASSWORD: str = '{(k := password())}'", k),
        lambda: (f'{{"apiKey": "{(k := password())}"}}', k),
        lambda: (f'config["client_secret"] = "{(k := password())}"', k),
        lambda: (f'public string Password {{ get; set; }} = "{(k := password())}";', k),
        lambda: (f'<add key="ApiKey" value="{(k := password())}" />', k),
        lambda: (f'if password == "{(k := password())}":', k),
    ],
}


@pytest.mark.parametrize(("name", "sample"), [(name, item) for name, items in SAMPLES.items() for item in items])
def test_every_kind_is_found_once_and_hidden(name: str, sample: Callable[[], tuple[str, str]]) -> None:
    text, value = sample()

    (found,) = find_secrets_in(f"first\n  {text}\nlast\n".encode(), "src/a.py")

    assert (found.rule.name, found.line) == (name, 2)
    assert value not in found.code


def test_every_rule_has_a_sample() -> None:
    assert {rule.name for rule in RULES} == SAMPLES.keys()


@pytest.mark.parametrize("file", [".env", "src/.env.production", "app.yml", "a.ini"])
def test_values_without_quotes_count_in_settings_only(file: str) -> None:
    text = f"export DB_PASSWORD={password()}\n".encode()

    assert len(list(find_secrets_in(text, file))) == 1
    assert list(find_secrets_in(text, "a.py")) == []


@pytest.mark.parametrize(
    "text",
    [
        'password = "changeme"',
        'api_key = "your-key-here"',
        'api_key = "<your api key 1>"',
        'password = "example-password-1"',
        'token = "xxxxxxxxxxxxxxxx1"',
        'password = "********"',
        'password = "${DB_PASSWORD_1}"',
        'password = "{settings.password1}"',
        'password = "%DB_PASSWORD1%"',
        'password = "Password123"',
        "Server=a;Database=b;Password=$(SqlPassword1);",
        "Server=a;Database=b;Password={0};",
        "Server=a;Database=b;Password=;",
        "https://user:password@host.invalid",
        "https://${USER}:${TOKEN}@host.invalid",
        "AKIAIOSFODNN7" + "EXAMPLE",
        "ghp_" + "x" * 36,
        # Gitleaks would report this one if it were written in one piece.
        "-----BEGIN KIND-----\n...\n-----END KIND-----".replace("KIND", "PRIVATE KEY"),
        'if line == "-----BEGIN PRIVATE KEY-----":\n    return True',
    ],
)
def test_placeholders_are_skipped(text: str) -> None:
    assert list(find_secrets_in(text.encode(), ".env")) == []


@pytest.mark.parametrize(
    "text",
    [
        *(f'{name} = "{hashlib.new(name, b"x").hexdigest()}"' for name in ("md5", "sha1", "sha256", "sha512")),
        f"commit {hashlib.sha1(b'x', usedforsecurity=False).hexdigest()}",
        f'"integrity": "sha512-{key(86)}=="',
        f"ruff==0.1 --hash=sha256:{hashlib.sha256(b'x').hexdigest()}",
        f'<Project Guid="{uuid.uuid4()}" PublicKeyToken="b77a5c561934e089" />',
        "Version=4.0.0.0, Culture=neutral, PublicKeyToken=b77a5c561934e089",
        "def test_that_a_very_long_ordinary_function_name_with_many_words_does_not_count_as_2_secrets(): ...",
        "ThisIsAVeryLongPascalCaseClassNameForATokenValidationHandlerFactory2",
        'token = "password_reset_token_v2"',
        'token_type = "Bearer9182736"',
        'password = "Identifier"',
        'password = get_password("main", 12345)',
        "password = settings.database_password_2",
        'password_label = "Enter 1 password, then press Enter"',
        "https://host.invalid:8080/a@b",
        "git@github.com:owner/repository.git",
    ],
)
def test_ordinary_names_and_hashes_are_skipped(text: str) -> None:
    assert list(find_secrets_in(text.encode(), "a.py")) == []


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16", "utf-16-be", "latin-1"])
def test_other_encodings(encoding: str) -> None:
    text = f"é\r\npassword = '{password()}'\r\n".encode(encoding)

    (found,) = find_secrets_in(text, "a.py")

    assert found.line == 2


def test_large_file_is_read_in_blocks() -> None:
    """One of the secrets is across the end of the first block. Nothing is found twice."""
    filler = "ordinary text 1\n" * (BLOCK_SIZE // 16 - 20)
    text = f"{filler}{'a' * 290}\n{private_key()}\n{filler}token = 'ghp_{key(36)}'\n"
    start = time.monotonic()

    found = list(find_secrets_in(text.encode(), "a.py"))

    lines = text.split("\n")
    assert [item.rule.name for item in found] == ["private-key", "github-token"]
    assert [lines[item.line - 1][:10] for item in found] == ["-----BEGIN", "token = 'g"]
    assert time.monotonic() - start < 20


def test_difficult_text_is_read_quickly() -> None:
    """A pattern that tries too many combinations would never end, and nothing can interrupt it."""
    start = time.monotonic()

    for part in ("password", "a.", "-----BEGIN ", "password = {", "aws", "a://", "token : ", " ", "Password=a;"):
        list(find_secrets_in((part * 200_000)[:300_000].encode(), ".env"))

    assert time.monotonic() - start < 20


def test_log_is_read_by_counting_lines(workspace: Path) -> None:
    """Added code can look like any part of the output of "git log"."""
    file = workspace / "log"
    added = b"+++ b/other\n+@@ -1 +1 @@\n+commit 123\n+a\rb\n"
    file.write_bytes(
        b"commit aaa\n\ndiff --git x y\n--- /dev/null\n+++ pre-push-new/sp ace.py\t\n@@ -0,0 +5,4 @@\n"
        + added
        + b"\\ No newline at end of file\ncommit bbb\n\n--- pre-push-old/b.py\n+++ pre-push-new/b.py\n"
        + b"@@ -3,2 +2,0 @@ def x\n--- a\n-b\n@@ -9 +7 @@\n-c\n+d\n"
    )

    assert list(_read_log(file)) == [
        Addition("aaa", "sp ace.py", 5, b"++ b/other\n@@ -1 +1 @@\ncommit 123\na\rb\n"),
        Addition("bbb", "b.py", 7, b"d\n"),
    ]

    file.write_bytes(b"commit aaa\n+++ pre-push-new/a\n@@ -0,0 +1,3 @@\n+a\n")
    with pytest.raises(CheckError):
        list(_read_log(file))


@pytest.fixture
def blocked(use: Callable[..., None], private_folder: Path, repository: GitRepository) -> None:
    """Block Gitleaks, and use this search only."""
    use(secrets=search_with_own_rules)
    block(private_folder, "gitleaks")
    repository.git("update-ref", "refs/remotes/origin/main", "HEAD")
    repository.git("remote", "add", "origin", "https://host.invalid/x.git")


def push_head(repository: GitRepository, monkeypatch: pytest.MonkeyPatch) -> int:
    return push(monkeypatch, f"refs/heads/x {repository.git('rev-parse', 'HEAD')} refs/heads/x {ZERO}")


@pytest.mark.usefixtures("blocked", "no_copy_left")
def test_secrets_on_disk_and_in_commits(
    repository: GitRepository,
    private_folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    old, new = password(), f"ghp_{key(36)}"
    repository.commit({".gitattributes": "*.py -diff\n", "src/old é.py": f"x = 1\npassword = '{old}'\n"})
    repository.commit({"src/old é.py": None})
    (repository.path / "new.py").write_text(f"\n\nx = '{new}'\n", encoding="utf-8")

    for start, place in (
        (lambda: cli.main(["scan"]), {("new.py", 3)}),
        (lambda: cli.main(["scan", "--history"]), {("new.py", 3), ("src/old é.py", 2)}),
        (lambda: push_head(repository, monkeypatch), {("src/old é.py", 2)}),
    ):
        assert start() == 1  # type: ignore[no-untyped-call]
        content = report(private_folder)
        assert {(item["file"], item["line"]) for item in content["findings"]} == place
        assert any("a smaller search is used" in gap for gap in content["gaps"])

    output = "".join(capsys.readouterr())
    assert "Revoke this secret first" in output
    for secret in (old, new):
        assert secret not in output
        for file in private_folder.rglob("*"):
            assert not file.is_file() or secret.encode() not in file.read_bytes()


@pytest.mark.usefixtures("blocked", "no_copy_left")
@pytest.mark.parametrize("branches", [1, 2])
def test_secret_added_while_merging_is_found(
    repository: GitRepository, private_folder: Path, monkeypatch: pytest.MonkeyPatch, branches: int
) -> None:
    names = [f"branch{number}" for number in range(branches)]
    for name in names:
        repository.git("checkout", "--quiet", "-b", name, "main")
        repository.commit({f"{name}.py": "x = 1\n"})
    repository.git("checkout", "--quiet", "main")
    repository.commit({"main.py": "x = 1\n"})
    repository.git("merge", "--no-commit", "--no-ff", *names)
    repository.commit({"src/a.py": f"x = 1\npassword = '{password()}'\n"})

    assert push_head(repository, monkeypatch) == 1

    assert {(item["file"], item["line"]) for item in report(private_folder)["findings"]} == {("src/a.py", 2)}


@pytest.mark.usefixtures("blocked", "no_copy_left")
def test_clean_code_passes_with_a_gap(
    repository: GitRepository, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repository.commit({"b.py": "x = 2\n"})

    assert cli.main(["scan"]) == 0
    assert push_head(repository, monkeypatch) == 0

    assert capsys.readouterr().out.count("PASSED WITH GAPS") == 2


@pytest.mark.usefixtures("blocked", "no_copy_left")
def test_false_positive_is_accepted_on_disk_and_in_a_push(
    repository: GitRepository, private_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository.commit({"a.py": f"password = '{password()}'  # invented\n"})
    assert cli.main(["scan"]) == 1
    (item,) = report(private_folder)["findings"]
    entry = {"fingerprint": item["fingerprint"], "reason": "a", "expires": "2999-01-01", "false_positive": True}
    repository.commit({".security-baseline.json": json.dumps({"accepted": [entry]})})

    assert cli.main(["scan"]) == 0
    assert push_head(repository, monkeypatch) == 0


@pytest.mark.usefixtures("blocked", "no_copy_left")
def test_failures_are_never_a_pass(
    repository: GitRepository, private_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository.commit({"b.py": "x = 2\n"})
    kernel = ctypes.windll.kernel32
    kernel.CreateFileW.restype = ctypes.c_void_p
    handle = kernel.CreateFileW(str(repository.path / "b.py"), 0x80000000, 0, None, 3, 0, None)
    try:
        assert cli.main(["scan"]) == 2
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))
    assert report(private_folder)["did_not_run"] == ["secrets: files that could not be read (1): b.py"]

    name = repository.git("rev-parse", "HEAD:b.py")
    file = repository.path / ".git/objects" / name[:2] / name[2:]
    file.chmod(0o600)
    file.unlink()
    assert push_head(repository, monkeypatch) == 2


@pytest.mark.usefixtures("blocked")
def test_crash_is_never_a_pass(monkeypatch: pytest.MonkeyPatch, private_folder: Path) -> None:
    def crash(*_: object) -> None:
        raise SkillError("broken")

    monkeypatch.setattr("app.secret_search.find_secrets_in", crash)

    assert cli.main(["scan"]) == 2
    assert report(private_folder)["did_not_run"] == ["secrets: broken"]
