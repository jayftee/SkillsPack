"""Tests of the check with the real Semgrep and the real rules."""

from __future__ import annotations

from collections.abc import Callable, Iterator
import ctypes
import os
from pathlib import Path
import shutil
import socket
import threading

from app import cli
from app.semgrep import check_with_semgrep
import pytest
from tests.fake_scanners import push, report
from tests.helpers import GitRepository

pytestmark = pytest.mark.usefixtures("no_copy_left")

ZERO = "0" * 40
SHELL = "import subprocess\n\n\ndef run(x):\n    subprocess.run(x, shell=True)\n"
WEAK = "import hashlib\n\nhashlib.md5(b'x')\n"
SQL = """\
using System.Data.SqlClient;

public class Users
{
    public void Find(string name)
    {
        var command = new SqlCommand("select * from users where name = '" + name + "'");
    }
}
"""
SHELL_RULE = "python.lang.security.audit.subprocess-shell-true"
SQL_RULE = "csharp.lang.security.sqli.csharp-sqli"
SMALL_RULE = """\
rules:
- id: small
  pattern: bad(...)
  message: Bad
  languages: [python]
  severity: ERROR
  metadata: {category: security}
"""


@pytest.fixture(autouse=True)
def real_semgrep(
    python_tools: Path,
    checked_tools: Path,
    use_program: Callable[[str, Path], None],
    use: Callable[..., None],
    repository: GitRepository,  # noqa: ARG001
) -> None:
    """Scan with Semgrep only. The repository already has a clean commit."""
    use_program("semgrep", python_tools / "semgrep.exe")
    use_program("semgrep-rules", checked_tools / "rules/semgrep")
    use(semgrep=check_with_semgrep)


@pytest.fixture
def small_rules(workspace: Path, use_program: Callable[[str, Path], None]) -> Path:
    """Replace the rules with a single one, which is much faster. Returns their folder."""
    folder = workspace / "small rules"
    for name in ("python", "csharp", "generic/x"):
        (folder / name).mkdir(parents=True)
    (folder / "python/small.yaml").write_text(SMALL_RULE, encoding="utf-8")
    for name in ("csharp", "generic/x"):
        rule = SMALL_RULE.replace("small", "other").replace("python", "generic")
        (folder / name / "other.yaml").write_text(rule.replace("bad(...)", "never here"), encoding="utf-8")
    use_program("semgrep-rules", folder)
    return folder


@pytest.fixture
def contacted(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Stand in for the way to the internet, and record every attempt to use it. Nothing is ever answered."""
    attempts: list[str] = []
    with socket.create_server(("127.0.0.1", 0)) as server:

        def listen() -> None:
            while True:
                try:
                    connection, _ = server.accept()
                except OSError:
                    return
                with connection:
                    attempts.append(connection.recv(200).decode(errors="replace"))

        threading.Thread(target=listen, daemon=True).start()
        address = f"http://127.0.0.1:{server.getsockname()[1]}"
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            monkeypatch.setenv(name, address)
        for name in ("NO_PROXY", "no_proxy"):
            monkeypatch.delenv(name, raising=False)
        yield attempts


def found(private_folder: Path) -> list[tuple[str, int, str, str]]:
    findings = report(private_folder)["findings"]
    return sorted((item["file"], item["line"], item["rule"], item["severity"]) for item in findings)


def notes(private_folder: Path) -> list[str]:
    return [note for check in report(private_folder)["checks"] for note in check["notes"]]


def test_planted_problems_are_found_without_network(
    repository: GitRepository, private_folder: Path, contacted: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("SEMGREP_BASELINE_COMMIT", "SEMGREP_RULES", "SEMGREP_APP_TOKEN"):
        monkeypatch.setenv(name, "HEAD")
    files = ("src/é à.py", "node_modules/a.PY", ".github/b.pyw")
    commit = repository.commit(
        {
            **dict.fromkeys(files, SHELL),
            "lib/Users.cs": SQL,
            "lib/Script.csx": SQL,
            "weak.py": WEAK,
            "tests/c.py": SHELL,
            ".semgrepignore": "*\n",
            "src/.semgrepignore": "*\n",
        }
    )
    (repository.path / "lib/Wide.cs").write_text(SQL, encoding="utf-16")
    wide = [("lib/Wide.cs", 7, SQL_RULE, "high")]
    expected = [(file, 5, SHELL_RULE, "high") for file in files]
    expected += [(file, 7, SQL_RULE, "high") for file in ("lib/Users.cs", "lib/Script.csx")]
    expected += [("weak.py", 3, "python.lang.security.insecure-hash-algorithm-md5", "medium")]

    assert cli.main(["scan"]) == 1
    assert found(private_folder) == sorted(expected + wide)
    assert report(private_folder)["did_not_run"] == []
    assert report(private_folder)["gaps"] == []
    assert notes(private_folder) == ["files of tests are not checked (1): tests/c.py"]

    assert push(monkeypatch, f"refs/heads/main {commit} refs/heads/main {ZERO}") == 1
    assert found(private_folder) == sorted(expected)
    assert contacted == []
    assert repository.git("status", "--porcelain") == "?? lib/Wide.cs"


def test_listener_notices_a_connection(contacted: list[str]) -> None:
    """Otherwise the test above would prove nothing."""
    with socket.create_connection(("127.0.0.1", int(os.environ["HTTPS_PROXY"].rpartition(":")[2]))) as connection:
        connection.sendall(b"CONNECT semgrep.dev:443")
        connection.shutdown(socket.SHUT_WR)
        connection.recv(1)
    assert contacted == ["CONNECT semgrep.dev:443"]


def test_other_files_hidden_findings_and_rules_that_are_not_about_security(
    repository: GitRepository, private_folder: Path
) -> None:
    repository.commit(
        {
            "src/a.py": "import hashlib\nimport time\n\ntime.sleep(100)\nhashlib.md5(b'x')  # nosemgrep\n",
            "deploy/web/nginx.conf": "location /i {\n    alias /data/w3/images/;\n}\n",
        }
    )

    assert cli.main(["scan"]) in {0, 1}

    # Without "security" in its category, a rule such as "arbitrary-sleep" is not for us.
    assert {item[:2] for item in found(private_folder)} == {("deploy/web/nginx.conf", 1)}
    assert notes(private_folder) == ["findings hidden by nosem comments: 1"]


@pytest.mark.usefixtures("small_rules")
def test_clean_code_passes(repository: GitRepository, private_folder: Path) -> None:
    repository.commit({"src/b.py": "good()\n", "B.cs": "class B { }\n"})

    assert cli.main(["scan"]) == 0

    assert report(private_folder)["result"] == "passed"
    assert found(private_folder) == []
    assert notes(private_folder) == []


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (
            SMALL_RULE + SMALL_RULE.replace("rules:\n", "").replace("small", "broken").replace("bad(...)", "'foo((('"),
            "broken",
        ),
        ("rules: [\n", "Invalid YAML"),
    ],
)
def test_rules_that_fail_to_load_are_reported(
    repository: GitRepository, private_folder: Path, small_rules: Path, content: str, reason: str
) -> None:
    (small_rules / "python/small.yaml").write_text(content, encoding="utf-8")
    repository.commit({"a.py": "bad()\n"})

    result = cli.main(["scan"])

    assert reason in " ".join(report(private_folder)["did_not_run"])
    if reason == "broken":
        # The other rules were used.
        assert result == 1
        assert found(private_folder) == [("a.py", 1, "python.small", "high")]
    else:
        assert result == 2


def test_missing_rules_are_never_a_pass(private_folder: Path, small_rules: Path) -> None:
    shutil.rmtree(small_rules / "python")

    assert cli.main(["scan"]) == 2

    assert report(private_folder)["did_not_run"] == ["semgrep: rules are missing: python"]


def test_rules_with_the_same_short_name_are_all_used(
    repository: GitRepository, private_folder: Path, small_rules: Path
) -> None:
    (small_rules / "python/sub").mkdir()
    (small_rules / "python/sub/small.yaml").write_text(SMALL_RULE.replace("bad(", "worse("), encoding="utf-8")
    repository.commit({"a.py": "bad()\nworse()\n"})

    assert cli.main(["scan"]) == 1

    assert found(private_folder) == [("a.py", 1, "python.small", "high"), ("a.py", 2, "python.sub.small", "high")]


@pytest.mark.usefixtures("small_rules")
def test_file_that_is_not_understood_is_a_gap(repository: GitRepository, private_folder: Path) -> None:
    repository.commit({"src/bad.py": "x = bad\ndef {{NAME}}(:\n"})

    assert cli.main(["scan"]) == 0

    assert report(private_folder)["gaps"] == ["semgrep: not fully understood, so only partly checked (1): src/bad.py"]


@pytest.mark.usefixtures("small_rules")
def test_locked_file_is_never_a_pass(repository: GitRepository, private_folder: Path) -> None:
    repository.commit({"locked.py": "bad()\n"})
    kernel = ctypes.windll.kernel32
    kernel.CreateFileW.restype = ctypes.c_void_p
    handle = kernel.CreateFileW(str(repository.path / "locked.py"), 0x80000000, 0, None, 3, 0, None)
    try:
        assert cli.main(["scan"]) == 2
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))

    assert report(private_folder)["did_not_run"] == ["semgrep: files that could not be read (1): locked.py"]


@pytest.mark.usefixtures("small_rules")
@pytest.mark.parametrize(("code", "reason"), [(0, "its results are missing"), (3, "failed with code 3")])
def test_crash_is_never_a_pass(
    use_program: Callable[[str, Path], None], private_folder: Path, workspace: Path, code: int, reason: str
) -> None:
    script = workspace / "semgrep.cmd"
    script.write_text(f"@exit {code}\n", encoding="utf-8")
    use_program("semgrep", script)

    assert cli.main(["scan"]) == 2

    (problem,) = report(private_folder)["did_not_run"]
    assert reason in problem


@pytest.mark.usefixtures("small_rules")
def test_failure_without_a_reason_is_never_a_pass(
    use_program: Callable[[str, Path], None], private_folder: Path, workspace: Path
) -> None:
    script = workspace / "semgrep.cmd"
    script.write_text('@echo {"results": [], "errors": []}\n@exit 2\n', encoding="utf-8")
    use_program("semgrep", script)

    assert cli.main(["scan"]) == 2

    assert "gave no reason" in report(private_folder)["did_not_run"][0]
