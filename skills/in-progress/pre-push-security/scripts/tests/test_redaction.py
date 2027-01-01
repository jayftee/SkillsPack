"""Tests that a secret never leaves the program. Secrets are generated while the tests run."""

from __future__ import annotations

import json
from pathlib import Path
import secrets
import string
import subprocess
import sys

from app.__main__ import describe
from app.errors import SkillError
from app.findings import Finding, Severity
from app.programs import ProgramError, read_report, require_success, run_tool
from app.redaction import find_secrets, redact, redact_output
from app.settings import Settings
import pytest
from tests.helpers import SCRIPTS, make_secret

Q3 = '"' * 3
SHAPES = [
    'password = "{}"',
    "db_password: str = '{}'",
    f"password = {Q3}{{}}{Q3}",
    'string Password = @"{}";',
    '"ApiKey": "{}",',
    "PASSWORD={}",
    "password: {}",
    "Server=db;User Id=sa;Password={};Encrypt=true",
    "connect(password='{}')",
    'if token == "{}":',
    'os.environ.get("PASSWORD", "{}")',
    'builder.SetPassword("{}");',
    '<add key="Password" value="{}" />',
    "<Password>{}</Password>",
    "https://user:{}@host.invalid/simple",
    "Authorization: Bearer {}",
    "tool --password {} --verbose",
    "Possible hardcoded password: '{}'",
    '{{\\"client_secret\\": \\"{}\\"}}',
    'password = "{}',
]


def letters(length: int, alphabet: str = string.ascii_letters + string.digits) -> str:
    return "".join(secrets.choice(alphabet) for _ in range(length))


@pytest.mark.parametrize("shape", SHAPES)
def test_secret_is_hidden_in_every_shape(shape: str) -> None:
    secret = make_secret()

    hidden = redact(f"before\n{shape.format(secret)}\nafter")

    assert secret not in hidden
    assert hidden.startswith("before\n")
    assert hidden.endswith("\nafter")
    assert redact(hidden) == hidden


@pytest.mark.parametrize("value", ['ab"cd', "ab'cd", "ab cd;ef", "ab\\cd", "ab\ncd"])
def test_special_characters_do_not_end_a_secret_early(value: str) -> None:
    secret = make_secret() + value + make_secret()

    for text in (f"password = {secret!r}", json.dumps({"password": secret}), json.dumps({"a": f"token={secret!r}"})):
        for result in (redact(text), redact_output(text)):
            assert secret[:8] not in result
            assert secret[-8:] not in result


def test_known_tokens_need_no_context() -> None:
    tokens = [
        "AKIA" + letters(16, string.ascii_uppercase),
        "ghp_" + letters(36),
        "github_pat_" + letters(40),
        "pypi-AgE" + letters(60),
        "oy2" + letters(43, string.ascii_lowercase),
        "xoxb-" + letters(20),
        ".".join(("eyJ" + letters(20), letters(30), letters(30))),
        f"-----BEGIN RSA {'PRIVATE'} KEY-----\n{letters(64)}\n{letters(64)}\n-----END RSA {'PRIVATE'} KEY-----",
    ]

    for token in tokens:
        assert redact(f"f('{token}')") == "f('***')"


@pytest.mark.parametrize(
    "text",
    [
        "Use of weak MD5 hash for security. Consider usedforsecurity=False",
        "Possible SQL injection vector through string-based query construction.",
        'Possible hardcoded password assigned to: "db_password"',
        "https://github.com/semgrep/semgrep-rules/issues/4030",
        "Update Newtonsoft.Json 12.0.1 to 13.0.1. Basic authentication is not affected.",
        "58d30412abfcfc47500ad2c6ffd5915741b18916",
    ],
)
def test_ordinary_text_is_kept(text: str) -> None:
    assert redact(text) == text
    assert redact_output(json.dumps({"message": text})) == json.dumps({"message": text})


def test_secret_is_hidden_wherever_json_repeats_it() -> None:
    secret = make_secret()
    report = {
        "results": [
            {"filename": "src/password.py", "code": f'2 password = "{secret}"\n', "metavars": {"$1": f'"{secret}"'}},
            {"filename": "src/other.py", "code": "f()", "note": [secret, 1, None, True]},
            {"Secret": secret, secret: "used as a name"},
        ]
    }

    result = redact_output(json.dumps(report))

    assert secret not in result
    content = json.loads(result)["results"]
    assert content[0]["filename"] == "src/password.py"
    assert content[1] == {"filename": "src/other.py", "code": "f()", "note": ["***", 1, None, True]}


def test_word_used_as_password_does_not_damage_file_names() -> None:
    report = {"filename": "src/orders.py", "check_id": "rules.orders", "code": 'password = "orders"', "text": "orders"}

    assert json.loads(redact_output(json.dumps(report))) == {
        "filename": "src/orders.py",
        "check_id": "rules.orders",
        "code": 'password = "***"',
        "text": "***",
    }


def test_planted_secret_is_in_no_output_log_report_or_error(workspace: Path, private_folder: Path) -> None:
    secret = make_secret()
    line = f'db_password = "{secret}"'
    script = workspace / "tool.py"
    script.write_text(
        "import json, sys\n"
        f"line = {line!r}\n"
        'print(json.dumps({"results": [{"code": line, "issue_text": line, "extra": line.split(chr(34))[1]}]}))\n'
        'print("log: " + line, file=sys.stderr)\n'
        'open("report.sarif", "w", encoding="utf-8-sig").write(json.dumps({"snippet": {"text": line}}))\n'
        "sys.exit(3)\n",
        encoding="utf-8",
    )

    result = run_tool("bandit", Path(sys.executable), [str(script)], Settings(), workspace)
    report = read_report(workspace / "report.sarif")
    finding = Finding(
        tools=("bandit",),
        rule="B105",
        severity=Severity.LOW,
        file="a.py",
        line=1,
        message=f"Possible value: {secret}",
        advice=f"Remove {secret}",
        code=line,
    )
    with pytest.raises(ProgramError) as failure:
        require_success("bandit", result)
    raw = subprocess.CompletedProcess(["x"], 1, "", line)
    with pytest.raises(ProgramError) as raw_failure:
        require_success("bandit", raw)
    errors = [failure.value, raw_failure.value, SkillError(f"cannot read: {line}")]

    everything = [result.stdout, result.stderr, report, repr(finding), *(str(error) for error in errors)]
    for text in everything:
        assert "***" in text
        assert secret not in text
    assert json.loads(result.stdout)["results"][0]["extra"] == "***"
    files = [file for file in private_folder.rglob("*") if file.is_file()]
    assert not [file for file in files if secret.encode() in file.read_bytes()]


def test_unexpected_error_shows_no_secret(workspace: Path) -> None:
    secret = make_secret()
    skill = workspace / "scripts/app"
    skill.mkdir(parents=True)
    (skill / "__main__.py").write_bytes((SCRIPTS / "app/__main__.py").read_bytes())
    (skill / "cli.py").write_text(f"def main(_):\n    return {{}}[{secret!r}]\n", encoding="utf-8")

    result = subprocess.run([sys.executable, "-I", "-B", str(skill)], capture_output=True, text=True, check=False)

    assert result.returncode == 4
    assert "KeyError at cli.py:2" in result.stderr
    assert secret not in result.stdout + result.stderr


def test_unexpected_file_error_names_the_file(workspace: Path) -> None:
    missing = workspace / "missing.txt"
    with pytest.raises(OSError, match="missing") as error:
        missing.read_text(encoding="utf-8")

    assert str(missing) in describe(error.value)


def test_short_and_ordinary_values_are_not_searched_for_elsewhere() -> None:
    assert find_secrets('password = "abc"; token = None; secret = "***"') == set()


def test_long_input_is_quick() -> None:
    redact_output("password " * 20_000 + "token" * 20_000 + '"' * 20_000)


def test_places_reported_by_gitleaks_stay_usable() -> None:
    """A commit message can make an ordinary word look like a secret."""
    item = {"File": "src/settings.py", "RuleID": "settings-key", "Message": "password: settings"}

    result = json.loads(redact_output(json.dumps(item)))

    assert (result["File"], result["RuleID"]) == ("src/settings.py", "settings-key")
    assert "settings" not in result["Message"]
