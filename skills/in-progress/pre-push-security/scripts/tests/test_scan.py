"""Tests of a whole scan. Small Python programs stand in for the scanners."""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import sys
import threading
import time

from app import cli, scan
from app.baseline import BASELINE_FILE
from app.checks import ALWAYS, PYTHON, Check
from app.context import Context, Result
from app.findings import Finding, Severity, severity_of
from app.programs import ProgramTimeoutError, run_program
from app.settings import Settings
import pytest
from tests.fake_scanners import block, clean, crash, program, push, report, searcher
from tests.helpers import SCRIPTS, GitRepository, make_secret, run_bash

pytestmark = pytest.mark.usefixtures("installed_tools", "no_copy_left")


@pytest.mark.usefixtures("repository", "use")
def test_passed(private_folder: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["scan"]) == 0

    output = capsys.readouterr().out
    assert "\nPASSED.\n" in output
    assert "nuget: no csharp code" in output
    content = report(private_folder)
    assert content["result"] == "passed"
    assert {check["name"] for check in content["checks"] if check["status"] == "not needed"} == {
        "dotnet-analyzers",
        "nuget",
    }


@pytest.mark.usefixtures("repository", "use")
def test_blocked_tools_are_declared_gaps(private_folder: Path, capsys: pytest.CaptureFixture[str]) -> None:
    block(private_folder, "semgrep", "gitleaks")

    assert cli.main(["scan"]) == 0

    output = capsys.readouterr().out
    assert "PASSED WITH GAPS" in output
    content = report(private_folder)
    assert content["gaps"] == [
        "gitleaks: gitleaks is blocked in settings.json",
        "semgrep: semgrep is blocked in settings.json",
    ]
    for gap in content["gaps"]:
        assert gap in output
    assert {"name": "secrets", "status": "ran"}.items() <= content["checks"][1].items()


@pytest.mark.parametrize("severity", Severity)
def test_only_serious_findings_block(
    repository: GitRepository,
    use: Callable[..., None],
    private_folder: Path,
    capsys: pytest.CaptureFixture[str],
    severity: Severity,
) -> None:
    expected = int(severity >= Severity.HIGH)
    repository.commit({"src/a.py": "x = 1\neval(x)\n"})
    use(bandit=searcher("eval", severity))

    assert cli.main(["scan"]) == expected

    output = capsys.readouterr().out
    assert "src/a.py:2" in output
    assert ("1 finding must be fixed" in output) == bool(expected)
    (found,) = report(private_folder)["findings"]
    assert found["blocks"] == bool(expected)
    assert found["fingerprint"]


@pytest.mark.parametrize(
    ("adapter", "reason"),
    [
        (program("raise SystemExit(3)"), "failed with code 3"),
        (program("raise ValueError", 0, 1), "probably crashed"),
        (program("print('[1, 2')"), "probably crashed"),
        (program("pass"), "probably crashed"),
        (crash, "unexpected error: KeyError"),
        (lambda _: Result(problems=("b.csproj does not build",)), "b.csproj does not build"),
    ],
)
@pytest.mark.usefixtures("repository")
def test_crash_is_never_a_pass(
    use: Callable[..., None],
    private_folder: Path,
    capsys: pytest.CaptureFixture[str],
    adapter: Callable[[Context], Result],
    reason: str,
) -> None:
    use(ruff=adapter)

    assert cli.main(["scan"]) == 2

    output = capsys.readouterr().out
    assert "INCOMPLETE" in output
    assert "PASSED" not in output
    (problem,) = report(private_folder)["did_not_run"]
    assert problem.startswith("ruff: ")
    assert reason in problem
    assert reason in output


@pytest.mark.usefixtures("use")
@pytest.mark.parametrize("damage", ["folder", "state", "pins", "dotnet"])
def test_missing_tool_is_never_a_pass(repository: GitRepository, private_folder: Path, damage: str) -> None:
    repository.commit({"b.csproj": "<Project />"})
    file = private_folder / "state.json"
    state = json.loads(file.read_text(encoding="utf-8"))
    if damage == "folder":
        (private_folder / "venv-main/a file").unlink()
    elif damage == "state":
        file.unlink()
    elif damage == "pins":
        state["tools"]["bandit"]["pins"] = "older"
        file.write_text(json.dumps(state), encoding="utf-8")
    else:
        state["programs"] = {}
        file.write_text(json.dumps(state), encoding="utf-8")

    assert cli.main(["scan"]) == 2

    problems = " ".join(report(private_folder)["did_not_run"])
    assert ("nuget: the .NET SDK" if damage == "dotnet" else "bandit") in problems
    assert "setup --repair" in problems


@pytest.mark.usefixtures("repository")
def test_slow_tool_is_stopped_with_its_children(
    workspace: Path, private_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = workspace / "the child finished"
    child = f"import time; time.sleep(6); open({str(marker)!r}, 'w').close()"
    parent = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])"
    checks = [
        Check(name="ruff", adapter=program(parent), languages=PYTHON, time_limit=2),
        Check(name="bandit", adapter=clean, languages=PYTHON),
    ]
    monkeypatch.setattr(scan, "CHECKS", checks)
    start = time.monotonic()

    assert cli.main(["scan"]) == 2

    assert time.monotonic() - start < 6
    assert report(private_folder)["did_not_run"] == ["ruff: stopped, because it took more than 2 seconds"]
    time.sleep(max(0, start + 9 - time.monotonic()))
    assert not marker.exists()


def test_adapter_without_a_program_has_a_time_limit() -> None:
    context = Context("secrets", None, Settings(), None, time.monotonic() - 1)  # type: ignore[arg-type]

    with pytest.raises(ProgramTimeoutError):
        context.time_left()


def test_program_within_its_time_limit(workspace: Path) -> None:
    command = [sys.executable, "-c", "import sys; print(sys.stdin.read()); sys.exit(5)"]

    result = run_program(command, workspace, text="é", time_limit=60)

    assert (result.returncode, result.stdout) == (5, "é\n")


@pytest.mark.usefixtures("repository")
def test_checks_run_in_parallel(monkeypatch: pytest.MonkeyPatch) -> None:
    barrier = threading.Barrier(2, timeout=20)

    def meet(_: Context) -> Result:
        barrier.wait()
        return Result()

    monkeypatch.setattr(scan, "CHECKS", [Check(name=name, adapter=meet) for name in ("ruff", "bandit")])

    assert cli.main(["scan"]) == 0


@pytest.mark.usefixtures("repository")
def test_findings_and_a_crash_are_both_shown(use: Callable[..., None], capsys: pytest.CaptureFixture[str]) -> None:
    use(bandit=searcher("x"), ruff=program("raise SystemExit(3)"))

    assert cli.main(["scan"]) == 1

    output = capsys.readouterr().out
    assert "must be fixed, and some checks did not run" in output
    assert "ruff: ruff failed with code 3" in output


@pytest.mark.usefixtures("repository")
def test_check_that_is_not_written_yet_is_never_a_pass(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(scan, "CHECKS", [Check(name="ruff", languages=ALWAYS)])

    assert cli.main(["scan"]) == 2
    assert "not written yet" in capsys.readouterr().out


@pytest.mark.usefixtures("repository", "use")
def test_invalid_settings_ask_for_setup(private_folder: Path) -> None:
    block(private_folder, "semgerp")

    assert cli.main(["scan"]) == 3


@pytest.mark.usefixtures("use")
def test_outside_a_repository(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("PRE_PUSH_SECURITY_REPOSITORY", "")

    assert cli.main(["scan"]) == 4
    assert "not in a Git repository" in capsys.readouterr().err


def test_push_scans_the_commit_and_not_the_disk(
    repository: GitRepository, use: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    commits: list[tuple[str, ...]] = []

    def record(context: Context) -> Result:
        commits.append(context.subject.commits)
        return Result()

    use(bandit=searcher("eval"), gitleaks=record)
    bad = repository.commit({"src/a.py": "eval(x)\n"})
    (repository.path / "src/a.py").write_text("x = 1\n", encoding="utf-8")
    zero = "0" * 40

    assert cli.main(["scan"]) == 0
    assert push(monkeypatch, f"refs/heads/main {bad} refs/heads/main {zero}") == 1
    good = repository.commit({"src/a.py": "x = 2\n"})
    assert push(monkeypatch, f"refs/heads/main {good} refs/heads/main {bad}") == 0
    assert push(monkeypatch, f"(delete) {zero} refs/heads/main {good}") == 0
    assert [len(found) for found in commits] == [0, 2, 1]


def test_same_code_on_two_branches_is_reported_once(
    repository: GitRepository, use: Callable[..., None], monkeypatch: pytest.MonkeyPatch, private_folder: Path
) -> None:
    use(bandit=searcher("eval"))
    first = repository.commit({"src/a.py": "eval(x)\n"})
    second = repository.commit({"src/a.py": "\n\neval(x)\n"})
    zero = "0" * 40

    lines = [f"refs/heads/{name} {tip} refs/heads/{name} {zero}" for name, tip in (("a", first), ("b", second))]
    assert push(monkeypatch, *lines) == 1

    assert len(report(private_folder)["findings"]) == 1


@pytest.mark.usefixtures("repository", "use")
def test_old_report_does_not_survive_a_scan_that_stops_early(
    monkeypatch: pytest.MonkeyPatch, private_folder: Path
) -> None:
    assert cli.main(["scan"]) == 0

    assert push(monkeypatch, "not what Git sends") == 2

    assert list((private_folder / "reports").iterdir()) == []


def test_secret_is_not_in_the_summary_or_the_report(
    repository: GitRepository, use: Callable[..., None], private_folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secret = make_secret()
    line = f'password = "{secret}"'
    repository.commit({"src/a.py": f"{line}\n"})

    def talk(_: Context) -> Result:
        return Result(problems=(line,), gaps=(line,), notes=(line,))

    use(
        bandit=searcher("password", severity_of("gitleaks")),
        ruff=program(f"import sys; sys.exit({line!r})"),
        semgrep=talk,
    )

    assert cli.main(["scan"]) == 1

    output = "".join(capsys.readouterr())
    assert "***" in output
    assert secret not in output
    for file in private_folder.rglob("*"):
        assert not file.is_file() or secret.encode() not in file.read_bytes()


def test_files_with_a_secret_are_named_for_the_ai(
    repository: GitRepository, use: Callable[..., None], capsys: pytest.CaptureFixture[str]
) -> None:
    repository.commit({"src/b.py": "planted\nplanted\n"})
    use(bandit=searcher("x = 1"))
    assert cli.main(["scan"]) == 1
    assert "MUST NOT OPEN" not in capsys.readouterr().out

    use(gitleaks=searcher("planted"))
    assert cli.main(["scan"]) == 1

    _, _, rest = capsys.readouterr().out.partition("MUST NOT OPEN")
    assert rest.splitlines()[1] == "  src/b.py"
    assert not rest.splitlines()[2].startswith("  ")


@pytest.mark.usefixtures("repository")
def test_scanned_code_cannot_control_the_terminal(use: Callable[..., None], capsys: pytest.CaptureFixture[str]) -> None:
    message = "a\x1b[2J\nPASSED.\r\u202eb" + "c" * 1000

    def adapter(_: Context) -> Result:
        found = Finding(tools=("ruff",), rule="S1", severity=Severity.HIGH, file="a.py", message=message)
        return Result((found,))

    use(ruff=adapter)

    assert cli.main(["scan"]) == 1

    output = capsys.readouterr().out
    assert not {"\x1b", "\r", "\u202e"} & set(output)
    assert "\nPASSED" not in output
    assert max(len(line) for line in output.splitlines()) < 400


@pytest.mark.usefixtures("repository")
def test_long_list_is_shortened(
    use: Callable[..., None], private_folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def adapter(_: Context) -> Result:
        kinds = [Severity.LOW] * 30 + [Severity.CRITICAL]
        return Result(
            tuple(
                Finding(tools=("ruff",), rule=f"S{number}", severity=kind, file="a.py", message="m")
                for number, kind in enumerate(kinds)
            )
        )

    use(ruff=adapter)

    assert cli.main(["scan"]) == 1

    output = capsys.readouterr().out
    assert "CRITICAL" in output
    assert "and 11 more in the report" in output
    assert len(report(private_folder)["findings"]) == 31


@pytest.mark.usefixtures("private_python")
@pytest.mark.parametrize("command", ["scan", "hook"])
def test_through_run_sh_with_any_file_name(repository: GitRepository, private_folder: Path, command: str) -> None:
    """Start the real program. Its output goes to a pipe, where Windows uses an old character set."""
    commit = repository.commit({"src/日本 é.py": "x = 1\n", BASELINE_FILE: '{"accepted": 0}'})
    arguments = ["hook", "origin", "https://host.invalid/x.git"] if command == "hook" else ["scan"]
    text = f"refs/heads/é {commit} refs/heads/é {'0' * 40}\n"

    result = run_bash(SCRIPTS / "run.sh", *arguments, folder=repository.path, text=text)

    # The adapters do not exist yet, or are started with Python instead of the real tools.
    assert result.returncode == 2, result.stderr
    assert "INCOMPLETE" in result.stdout
    content = report(private_folder)
    assert (content["command"], content["exit_code"]) == (command, 2)
    assert any('"accepted" must be a list' in problem for problem in content["did_not_run"])
