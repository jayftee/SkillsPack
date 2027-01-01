"""Tests of the check with the real DevSkim, and of our own rules."""

from __future__ import annotations

from collections.abc import Callable
import ctypes
import json
from pathlib import Path
import subprocess
from typing import Any

from app import cli, devskim
from app.csharp_code import check_with_dotnet_analyzers
from app.devskim import MENTIONS, SECRET_RULES, TURNED_OFF, check_with_devskim
from app.python_code import check_with_bandit, check_with_ruff
from config import build_devskim_rules
import pytest
from tests.fake_scanners import push, report
from tests.helpers import SCRIPTS, GitRepository

pytestmark = pytest.mark.usefixtures("no_copy_left")

ZERO = "0" * 40
RULES_FILE = SCRIPTS / "config/devskim-rules/leaks.json"
RULES: list[dict[str, Any]] = json.loads(RULES_FILE.read_text(encoding="utf-8"))
EXAMPLES = [(rule, text, True) for rule in RULES for text in rule["must-match"]]
EXAMPLES += [(rule, text, False) for rule in RULES for text in rule["must-not-match"]]
PYTHON_LEAK = 'logger.info("Signed in with %s", password)\n'
CSHARP_LEAK = 'class A { void M() { _logger.LogInformation("Signed in with {Value}", user.Password); } }\n'


@pytest.fixture
def program(checked_tools: Path) -> Path:
    return checked_tools / "bin/devskim/devskim.exe"


@pytest.fixture(autouse=True)
def real_devskim(
    program: Path,
    dotnet: Callable[..., str],  # noqa: ARG001
    use_program: Callable[[str, Path], None],
    use: Callable[..., None],
    repository: GitRepository,  # noqa: ARG001
) -> None:
    """Scan with DevSkim only. The repository already has a clean commit."""
    use_program("devskim", program)
    use(devskim=check_with_devskim)


def found(private_folder: Path) -> list[tuple[str, int, str, str]]:
    findings = report(private_folder)["findings"]
    return sorted((item["file"], item["line"], item["rule"], item["severity"]) for item in findings)


def notes(private_folder: Path) -> list[str]:
    return [note for check in report(private_folder)["checks"] for note in check["notes"]]


def test_rules_are_valid_and_up_to_date(program: Path) -> None:
    assert RULES_FILE.read_text(encoding="utf-8") == build_devskim_rules.render(), "run build_devskim_rules.py"

    result = subprocess.run([program, "verify", "-r", RULES_FILE], check=False, capture_output=True, encoding="utf-8")

    assert result.returncode == 0, result.stdout + result.stderr
    for kind in ("must-match", "must-not-match"):
        assert f"{len(RULES)} of {len(RULES)} rules have {kind} self-tests" in result.stdout + result.stderr


def test_every_kind_of_leak_is_covered_in_both_languages() -> None:
    names: dict[str, set[str]] = {"python": set(), "csharp": set()}
    for rule in RULES:
        names[rule["applies_to"][0]].add(rule["name"])
    # Bandit already finds the certificates in Python.
    shared = names["csharp"] - {"The certificate of the server is not checked"}
    assert names["python"] - {"Django shows detailed error pages"} == shared
    assert len(shared) == 5


def test_examples_of_our_rules(repository: GitRepository, private_folder: Path) -> None:
    """Scan every example as a file of its own, as a project would contain it."""
    expected = set()
    files: dict[str, str | None] = {}
    for number, (rule, text, matches) in enumerate(EXAMPLES):
        file = f"src/{number}.{'py' if 'python' in rule['applies_to'] else 'cs'}"
        files[file] = f"{text}\n"
        if matches:
            expected.add((file, rule["id"]))
    repository.commit(files)

    cli.main(["scan"])

    actual = {(file, rule) for file, _, rule, _ in found(private_folder)}
    others = {(f"src/{number}", rule["id"]) for number, (rule, _, matches) in enumerate(EXAMPLES) if not matches}
    assert expected <= actual
    assert not {(file.partition(".")[0], rule) for file, rule in actual} & others


def test_problems_are_found_on_disk_and_in_a_push(
    repository: GitRepository, private_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = ("src/é à.py", "bin/tool/a.py", ".github/b.PY", "c.pyw", "d.pyi")
    commit = repository.commit(
        {
            **dict.fromkeys(files, PYTHON_LEAK),
            "src/bin/D.cs": CSHARP_LEAK,
            "E.csx": CSHARP_LEAK,
            "src/App.csproj": "<Project />",
            ".gitignore": "ignored/\n",
        }
    )
    (repository.path / "ignored").mkdir()
    (repository.path / "ignored/a.py").write_text(PYTHON_LEAK, encoding="utf-8")
    expected = [(file, 1, "LEAK101", "high") for file in files]
    expected += [(file, 1, "LEAK102", "high") for file in ("src/bin/D.cs", "E.csx")]

    assert cli.main(["scan"]) == 1
    assert found(private_folder) == sorted(expected)
    assert push(monkeypatch, f"refs/heads/main {commit} refs/heads/main {ZERO}") == 1
    assert found(private_folder) == sorted(expected)
    assert report(private_folder)["did_not_run"] == []
    advice = report(private_folder)["findings"][0]["advice"]
    assert advice == build_devskim_rules.LOG_ADVICE
    assert repository.git("status", "--porcelain") == ""


def test_clean_code_passes(repository: GitRepository, private_folder: Path) -> None:
    repository.commit({"src/B.cs": "class B { }\n"})

    assert cli.main(["scan"]) == 0

    assert report(private_folder)["result"] == "passed"
    assert found(private_folder) == []
    assert notes(private_folder) == []


def test_severity_of_the_built_in_rules(repository: GitRepository, private_folder: Path) -> None:
    """A mention of MD5 does not block. Switching off a check of certificates does."""
    marker = f"-----BEGIN {'PRIVATE'} KEY-----"
    code = f"# TODO: later\nhost = 'localhost'\nname = MD5\nversion = TLSv1_3\nrequests.get(x, verify=False)\nkey = '{marker}'\n"
    repository.commit({"a.py": code})

    assert cli.main(["scan"]) == 1

    assert found(private_folder) == [
        ("a.py", 3, "DS126858", "medium"),
        ("a.py", 5, "DS126186", "critical"),
        ("a.py", 6, "DS173238", "critical"),
    ]
    findings = {item["rule"]: item for item in report(private_folder)["findings"]}
    assert [name for name, item in findings.items() if item["secret"]] == ["DS173238"]
    assert "https://github.com/" in findings["DS126186"]["advice"]
    assert not MENTIONS & TURNED_OFF.keys()
    assert not SECRET_RULES & (MENTIONS | TURNED_OFF.keys())


def test_same_problem_of_several_tools_is_shown_once(  # noqa: PLR0913, PLR0917
    repository: GitRepository,
    private_folder: Path,
    python_tools: Path,
    use_program: Callable[[str, Path], None],
    use: Callable[..., None],
    dotnet: Callable[..., str],
) -> None:
    for name in ("ruff", "bandit"):
        use_program(name, python_tools / f"{name}.exe")
    use(
        ruff=check_with_ruff,
        bandit=check_with_bandit,
        dotnet_analyzers=check_with_dotnet_analyzers,
        devskim=check_with_devskim,
    )
    code = "using System.Security.Cryptography;\n\npublic static class A\n{\n"
    code += "    public static byte[] Hash(byte[] data) => MD5.HashData(data);\n}\n"
    framework = f"net{dotnet(repository.path, '--version').partition('.')[0]}.0"
    project = f'<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>{framework}</TargetFramework>'
    repository.commit(
        {
            "a.py": "import hashlib\n\nhashlib.md5(b'x')\nhashlib.new(\n    'md5',\n    b'x',\n)\n",
            "lib/A.cs": code,
            "lib/Lib.csproj": f"{project}</PropertyGroup></Project>\n",
            ".gitignore": "bin/\nobj/\n",
        }
    )
    dotnet(repository.path / "lib", "restore")

    assert cli.main(["scan"]) == 1

    items = [(item["file"], item["line"], item["rule"], item["tools"]) for item in report(private_folder)["findings"]]
    weak = sorted(item for item in items if item[2] in {"B324", "S324", "CA5351", "DS126858", "DS196098", "DS168931"})
    assert [item[0] for item in weak] == ["a.py", "a.py", "lib/A.cs"]
    assert weak[0][1:] == (3, "B324", ["bandit", "devskim", "ruff"])
    assert weak[1][2:] == ("B324", ["bandit", "devskim", "ruff"])
    assert weak[2][1:] == (5, "CA5351", ["devskim", "dotnet-analyzers"])


def test_tests_and_virtual_environments_are_left_out(repository: GitRepository, private_folder: Path) -> None:
    repository.commit(
        {
            "tests/a.py": PYTHON_LEAK,
            "env/pyvenv.cfg": "",
            "env/Lib/b.py": PYTHON_LEAK,
            "App.Tests/C.cs": CSHARP_LEAK,
            "qa/D.cs": CSHARP_LEAK,
            "qa/UnitTests.csproj": "<Project />",
            "src/SpeedTests.cs": CSHARP_LEAK,
        }
    )

    assert cli.main(["scan"]) == 1

    assert found(private_folder) == [("src/SpeedTests.cs", 1, "LEAK102", "high")]
    assert notes(private_folder) == ["files of tests are not checked (3): App.Tests/C.cs, qa/D.cs, tests/a.py"]


def test_hidden_findings_are_counted(repository: GitRepository, private_folder: Path) -> None:
    repository.commit({"a.py": PYTHON_LEAK.replace("\n", "  # DevSkim: ignore LEAK101\n"), "b.py": "x = 1\n"})

    assert cli.main(["scan"]) == 0

    assert found(private_folder) == []
    assert notes(private_folder) == ["findings hidden by DevSkim comments: 1"]


def test_locked_file_is_never_a_pass(repository: GitRepository, private_folder: Path) -> None:
    repository.commit({"locked.py": PYTHON_LEAK, "b.py": PYTHON_LEAK})
    kernel = ctypes.windll.kernel32
    kernel.CreateFileW.restype = ctypes.c_void_p
    handle = kernel.CreateFileW(str(repository.path / "locked.py"), 0x80000000, 0, None, 3, 0, None)
    try:
        assert cli.main(["scan"]) == 1
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))

    assert found(private_folder) == [("b.py", 1, "LEAK101", "high")]
    assert report(private_folder)["did_not_run"] == ["devskim: files that could not be read (1): locked.py"]


def test_crash_is_never_a_pass(use_program: Callable[[str, Path], None], private_folder: Path, workspace: Path) -> None:
    script = workspace / "devskim.cmd"
    for content, reason in (("exit 0", "its results are missing"), ("exit 127", "failed with code 127")):
        script.write_text(f"@{content}\n", encoding="utf-8")
        use_program("devskim", script)

        assert cli.main(["scan"]) == 2

        (problem,) = report(private_folder)["did_not_run"]
        assert reason in problem


@pytest.mark.parametrize(("content", "reason"), [("[{", "failed with code"), (None, "rules are missing")])
def test_unusable_rules_are_never_a_pass(
    private_folder: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch, content: str | None, reason: str
) -> None:
    folder = workspace / "config/devskim-rules"
    folder.mkdir(parents=True)
    if content:
        (folder / "leaks.json").write_text(content, encoding="utf-8")
    monkeypatch.setattr(devskim, "CONFIG_ROOT", folder.parent)

    assert cli.main(["scan"]) == 2

    assert reason in report(private_folder)["did_not_run"][0]


def test_complaint_of_devskim_is_never_a_pass(
    program: Path, use_program: Callable[[str, Path], None], private_folder: Path, workspace: Path
) -> None:
    script = workspace / "devskim.cmd"
    script.write_text(f'@"{program}" %*\n@echo [10:00:00 WRN] Could not read a file 1>&2\n', encoding="utf-8")
    use_program("devskim", script)

    assert cli.main(["scan"]) == 2

    assert "Could not read a file" in report(private_folder)["did_not_run"][0]


def test_project_without_code_has_nothing_to_check(repository: GitRepository, private_folder: Path) -> None:
    repository.commit({"src/a.py": None, "pyproject.toml": ""})

    assert cli.main(["scan"]) == 0

    assert found(private_folder) == []
