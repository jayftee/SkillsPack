"""Tests of the checks of Python code with the real Ruff and Bandit."""

from __future__ import annotations

from collections.abc import Callable
import ctypes
import os
from pathlib import Path
import subprocess
import sys

from app import cli
from app.python_code import LONGEST_COMMAND, check_with_bandit, check_with_ruff, is_test
import pytest
from tests.fake_scanners import push, report
from tests.helpers import GitRepository, make_secret

pytestmark = pytest.mark.usefixtures("no_copy_left")

ZERO = "0" * 40
PYTHON_SKILL = Path.home() / ".claude/skills/init-python-project"
WEAK = "import hashlib\n\nhashlib.md5(b'x')\n"
"""Ruff calls this S324, and Bandit B324, which is high."""
EXCEPTION = "[tool.ruff.lint.per-file-ignores]\n'legacy/**' = ['S']\n"


@pytest.fixture(autouse=True)
def real_tools(
    python_tools: Path,
    use_program: Callable[[str, Path], None],
    use: Callable[..., None],
    repository: GitRepository,  # noqa: ARG001
) -> None:
    """Scan with Ruff and Bandit only. The repository already has a clean commit."""
    use_program("ruff", python_tools / "ruff.exe")
    use_program("bandit", python_tools / "bandit.exe")
    use(ruff=check_with_ruff, bandit=check_with_bandit)


@pytest.fixture
def only_ruff(use: Callable[..., None]) -> None:
    use(ruff=check_with_ruff)


@pytest.fixture
def push_head(repository: GitRepository, monkeypatch: pytest.MonkeyPatch) -> Callable[[], int]:
    def start() -> int:
        return push(monkeypatch, f"refs/heads/main {repository.git('rev-parse', 'HEAD')} refs/heads/main {ZERO}")

    return start


def found(private_folder: Path) -> list[tuple[str, int, str, list[str]]]:
    findings = report(private_folder)["findings"]
    return sorted((item["file"], item["line"], item["rule"], item["tools"]) for item in findings)


def notes(private_folder: Path) -> list[str]:
    return [note for check in report(private_folder)["checks"] for note in check["notes"]]


BOTH = ["bandit", "ruff"]


def test_planted_problems_are_found_once(
    repository: GitRepository, private_folder: Path, push_head: Callable[[], int]
) -> None:
    password = make_secret()
    code = f"""\
import hashlib
import subprocess

hashlib.new("md5", b"x")
password = "{password}"


def run(command: str) -> None:
    subprocess.run(
        command,
        check=True,
        shell=True,
    )
"""
    repository.commit({"src/é à.py": code, "b.pyw": WEAK, ".github/c.py": WEAK})

    for result in (cli.main(["scan"]), push_head()):
        assert result == 1
        serious = [item for item in found(private_folder) if item[2] not in {"B404", "B603"}]
        assert serious == [
            (".github/c.py", 3, "B324", BOTH),
            ("b.pyw", 3, "B324", BOTH),
            ("src/é à.py", 4, "B324", BOTH),
            ("src/é à.py", 5, "S105", BOTH),
            ("src/é à.py", 12, "B602", BOTH),
        ]
        assert report(private_folder)["did_not_run"] == []
        assert password not in (next((private_folder / "reports").iterdir())).read_text(encoding="utf-8")


def test_clean_code_passes(private_folder: Path, push_head: Callable[[], int]) -> None:
    assert cli.main(["scan"]) == 0
    assert push_head() == 0
    assert found(private_folder) == []
    assert notes(private_folder) == []


@pytest.mark.skipif(not PYTHON_SKILL.is_dir(), reason="the skill init-python-project is not installed")
def test_project_of_init_python_project_passes(repository: GitRepository, private_folder: Path) -> None:
    script = PYTHON_SKILL / "scripts/apply_template.py"
    options = ["--project-name", "parcel-sync", "--python-version", "3.14"]
    subprocess.run([sys.executable, "-B", script, repository.path, *options], check=True, capture_output=True)
    assert (repository.path / "src/parcel_sync/__main__.py").is_file()

    assert cli.main(["scan"]) == 0

    assert report(private_folder)["result"] == "passed"
    assert [item for item in found(private_folder) if "ruff" in item[3]] == []


@pytest.mark.usefixtures("only_ruff")
def test_exceptions_of_the_project_are_kept(
    repository: GitRepository, private_folder: Path, push_head: Callable[[], int]
) -> None:
    repository.commit({"legacy/a.py": WEAK, "tool/legacy/b.py": WEAK, "tool/c.py": WEAK})
    everything = ["legacy/a.py", "tool/c.py", "tool/legacy/b.py"]
    cli.main(["scan"])
    assert [item[0] for item in found(private_folder)] == everything

    (repository.path / "pyproject.toml").write_text(EXCEPTION, encoding="utf-8")
    cli.main(["scan"])
    assert [item[0] for item in found(private_folder)] == everything[1:]
    # Settings that are not pushed do not count for a push.
    push_head()
    assert [item[0] for item in found(private_folder)] == everything

    repository.commit({"tool/ruff.toml": EXCEPTION.replace("tool.ruff.", "")})
    push_head()
    assert [item[0] for item in found(private_folder)] == ["tool/c.py"]


@pytest.mark.usefixtures("only_ruff")
def test_settings_outside_the_repository_do_not_count(
    workspace: Path, repository: GitRepository, private_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exception = "[lint.per-file-ignores]\n'*.py' = ['S']\n"
    (workspace / "ruff.toml").write_text(exception, encoding="utf-8")
    (workspace / "ruff").mkdir()
    (workspace / "ruff/ruff.toml").write_text(exception, encoding="utf-8")
    monkeypatch.setenv("APPDATA", str(workspace))
    repository.commit({"a.py": WEAK, "sub/b.py": WEAK, "sub/pyproject.toml": "[tool.ruff]\n"})

    cli.main(["scan"])

    assert [item[0] for item in found(private_folder)] == ["a.py", "sub/b.py"]


def test_project_cannot_hide_files_or_have_them_changed(repository: GitRepository, private_folder: Path) -> None:
    settings = "[tool.ruff]\nfix = true\nfix-only = true\nunsafe-fixes = true\nforce-exclude = true\n"
    settings += "extend-exclude = ['src']\n[tool.ruff.lint]\nignore = ['S']\nexclude = ['src/**']\n"
    settings += "[tool.bandit]\nexclude_dirs = ['src']\n"
    code = f"{WEAK}try:\n    pass\nexcept Exception:\n    pass\n"
    repository.commit({"pyproject.toml": settings, "src/b.py": code, ".bandit": "[bandit]\nskips = B324\n"})

    assert cli.main(["scan"]) == 1

    assert ("src/b.py", 3, "B324", BOTH) in found(private_folder)
    assert repository.git("status", "--porcelain") == ""


@pytest.mark.parametrize("settings", ["[tool.ruff]\nrequired-version = '>=99'\n", "[[[\n"])
def test_unusable_settings_make_the_check_stricter(
    repository: GitRepository, private_folder: Path, settings: str
) -> None:
    repository.commit({"pyproject.toml": settings, "a.py": WEAK})

    assert cli.main(["scan"]) == 1

    assert ("a.py", 3, "B324", BOTH) in found(private_folder)
    assert "Ruff settings could not be used" in " ".join(notes(private_folder))


def test_hidden_findings_are_counted(repository: GitRepository, private_folder: Path) -> None:
    code = f"""\
{WEAK.strip()}  # noqa: S324  # nosec B324
hashlib.md5(b"y")  # {"nosec"}
# ruff: disable[S324]
hashlib.md5(b"z")  # nosec
x = 1  # noqa: F401  # nosec
"""
    repository.commit({"a.py": code, "b.py": f"# ruff: noqa\n{WEAK}"})

    cli.main(["scan"])

    assert notes(private_folder) == [
        "findings hidden by comments such as noqa: 3",
        "findings hidden by nosec comments: 3",
    ]


@pytest.mark.parametrize(
    ("comment", "accepted"),
    [
        ("# noqa: S314 - written by this program", True),
        ("# noqa: E501,S314", True),
        # These may be meant for something else.
        ("# noqa", False),
        ("# noqa: S324", False),
        ("# S314", False),
    ],
)
def test_named_noqa_counts_for_every_tool(
    repository: GitRepository, private_folder: Path, capsys: pytest.CaptureFixture[str], comment: str, *, accepted: bool
) -> None:
    code = f"import xml.etree.ElementTree as ET\n\n\ndef read(file):\n    return ET.parse(  {comment}\n        file\n    )\n"
    repository.commit({"a.py": code})

    cli.main(["scan"])

    rules = [rule for _, _, rule, _ in found(private_folder)]
    assert ("B314" in rules) != accepted
    content = report(private_folder)["accepted_in_code"]
    assert [(item["line"], item["tools"]) for item in content] == ([(5, BOTH)] if accepted else [])
    assert ("Accepted by a noqa comment in the code:" in capsys.readouterr().out) == accepted


def test_tests_and_virtual_environments(repository: GitRepository, private_folder: Path) -> None:
    for name in ("tests/a.py", "env/Lib/b.py"):
        repository.commit({name: WEAK})
    repository.commit({"env/pyvenv.cfg": "", "contest.py": WEAK})

    assert cli.main(["scan"]) == 1

    # Ruff still checks the tests, with the exceptions of the project.
    assert found(private_folder) == [("contest.py", 3, "B324", BOTH), ("tests/a.py", 3, "S324", ["ruff"])]
    assert is_test("src/Test_a.py")
    assert not is_test("src/latest/testing.py")


def test_files_that_cannot_be_checked_are_gaps(
    repository: GitRepository, private_folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repository.commit(
        {"bad.py": "def {{NAME}}(:\n", "a.ipynb": "{}", "new.py": "try:\n    x = 1\nexcept A, B:\n    x = 2\n"}
    )
    (repository.path / "old.py").write_bytes(b"# coding: latin-1\nx = '\xe9'\n")

    assert cli.main(["scan"]) == 0

    assert report(private_folder)["gaps"] == [
        "ruff: not valid Python, so not checked (2): bad.py, old.py",
        "ruff: notebooks are not checked (1): a.ipynb",
        "bandit: not valid Python, so not checked (1): bad.py",
    ]
    assert "PASSED WITH GAPS" in capsys.readouterr().out


def test_locked_file_is_never_a_pass(repository: GitRepository, private_folder: Path) -> None:
    repository.commit({"locked.py": "x = 1\n"})
    kernel = ctypes.windll.kernel32
    kernel.CreateFileW.restype = ctypes.c_void_p
    handle = kernel.CreateFileW(str(repository.path / "locked.py"), 0x80000000, 0, None, 3, 0, None)
    try:
        assert cli.main(["scan"]) == 2
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))

    assert report(private_folder)["did_not_run"] == [
        "ruff: files that could not be read (1): locked.py",
        "bandit: Bandit could not check locked.py: Permission denied",
    ]


@pytest.mark.parametrize("tool", ["ruff", "bandit"])
def test_crash_is_never_a_pass(use_program: Callable[[str, Path], None], private_folder: Path, tool: str) -> None:
    use_program(tool, Path(os.environ["SYSTEMROOT"]) / "System32/where.exe")

    assert cli.main(["scan"]) == 2

    (problem,) = report(private_folder)["did_not_run"]
    assert problem.startswith(f"{tool}: its results are missing")


def test_failure_inside_bandit_is_never_a_pass(
    repository: GitRepository, private_folder: Path, use_program: Callable[[str, Path], None], workspace: Path
) -> None:
    """Bandit ends normally when one of its rules fails."""
    script = workspace / "bandit.cmd"
    output = '{"errors": [], "metrics": {"_totals": {"nosec": 0, "skipped_tests": 0}}, "results": []}'
    script.write_text(f"@echo off\necho {output}\necho [tester]\tERROR\tBandit internal error running: x 1>&2\n")
    use_program("bandit", script)
    repository.commit({"b.py": "x = 1\n"})

    assert cli.main(["scan"]) == 2

    assert "Bandit internal error running: x" in report(private_folder)["did_not_run"][0]


def test_more_files_than_one_command_can_hold(repository: GitRepository, private_folder: Path) -> None:
    folder = repository.path / ("long name " * 10).strip()
    folder.mkdir()
    count = 2 * LONGEST_COMMAND // 100
    for number in range(count):
        (folder / f"{number}.py").write_text("x = 1\n", encoding="utf-8")
    (folder / "last.py").write_text(WEAK, encoding="utf-8")

    assert cli.main(["scan"]) == 1

    assert [item[3] for item in found(private_folder)] == [BOTH]
    assert report(private_folder)["did_not_run"] == []


def test_project_without_code_has_nothing_to_check(repository: GitRepository, private_folder: Path) -> None:
    """Without the name of a file, Ruff would check everything, including what Git ignores."""
    repository.commit({"src/a.py": None, "pyproject.toml": "", ".gitignore": "ignored/\n"})
    (repository.path / "ignored").mkdir()
    (repository.path / "ignored/a.py").write_text(WEAK, encoding="utf-8")

    assert cli.main(["scan"]) == 0

    assert found(private_folder) == []


QUERY = "f\"SELECT * FROM users WHERE name = '{name}'\""


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (f"return db.execute({QUERY})", 1),
        ('return db.execute("SELECT * FROM users WHERE name = \'" + name + "\'")', 1),
        ("return db.execute(\"SELECT * FROM users WHERE name = '%s'\" % name)", 1),
        (f"query = {QUERY}\n    return db.execute(query)", 1),
        (f"query = 'x'\n    query += {QUERY}\n    return db.executemany(text(query), [])", 1),
        (f"db.query = {QUERY}\n    return db.execute(db.query)", 1),
        ("return db.execute('SELECT * FROM users WHERE name = ?', (name,))", 0),
        (f"print({QUERY})\n    return db.execute('SELECT 1')", 0),
        (f"message = {QUERY}\n    return db.execute('SELECT 1', message)", 0),
        (f"db.message = {QUERY}\n    return db.execute(db.query)", 0),
    ],
)
def test_sql_blocks_only_if_it_is_run(repository: GitRepository, private_folder: Path, body: str, code: int) -> None:
    other = "\n\ndef other(db, query, message):\n    return db.execute(query, message)\n"
    repository.commit({"a.py": f"def find(db, name):\n    {body}\n{other}"})

    assert cli.main(["scan"]) == code

    assert [item["rule"] for item in report(private_folder)["findings"] if item["blocks"]] == ["B608"] * code
