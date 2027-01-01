"""Tests of the check of Python packages with the real pip-audit, on environments that hold only metadata."""

from __future__ import annotations

from collections.abc import Callable
import json
import os
from pathlib import Path

from app import cli
from app.python_packages import check_python_packages, parse_requirement
from app.settings import load_settings
import pytest
from tests.fake_scanners import push, report
from tests.helpers import SCRIPTS, GitRepository, run_bash, snapshot

ZERO = "0" * 40
OLD = {"jinja2": ("2.10", ["MarkupSafe>=0.23"]), "MarkupSafe": ("1.1.1", [])}
"""Jinja2 2.10 has known vulnerabilities, such as CVE-2019-10906. MarkupSafe has none."""
PROJECT = "[project]\nname = 'My.Project'\nversion = '1'\ndependencies = [{}]\n"

pytestmark = [pytest.mark.network, pytest.mark.usefixtures("no_copy_left")]


@pytest.fixture(autouse=True)
def real_pip_audit(
    python_tools: Path,
    use_program: Callable[[str, Path], None],
    use: Callable[..., None],
    repository: GitRepository,  # noqa: ARG001
) -> None:
    """Scan with pip-audit only."""
    use_program("pip-audit", python_tools / "pip-audit.exe")
    use(pip_audit=check_python_packages)


@pytest.fixture
def environment(workspace: Path) -> Callable[..., Path]:
    """Return a function that creates a Python environment with the metadata of some packages."""

    def make(packages: dict[str, tuple[str, list[str]]], name: str = "an environment") -> Path:
        folder = workspace / name
        (folder / "Lib/site-packages").mkdir(parents=True)
        for package, (version, needs) in packages.items():
            metadata = folder / f"Lib/site-packages/{package}-{version}.dist-info/METADATA"
            metadata.parent.mkdir()
            lines = [f"Name: {package}", f"Version: {version}", *(f"Requires-Dist: {need}" for need in needs)]
            metadata.write_text("Metadata-Version: 2.1\n" + "".join(f"{line}\n" for line in lines), encoding="utf-8")
        return folder

    return make


def choose(folder: Path, *project: str) -> None:
    assert cli.main(["set-python", str(folder), *project]) == 0


def outcome(private_folder: Path) -> dict[str, list[str]]:
    content = report(private_folder)
    found = {(item["file"], item["rule"].split()[1]) for item in content["findings"]}
    return {
        "found": [f"{file}: {name}" for file, name in sorted(found)],
        "problems": [line.removeprefix("pip-audit: ") for line in content["did_not_run"]],
        "gaps": [line.removeprefix("pip-audit: ") for line in content["gaps"]],
        "notes": [note for check in content["checks"] for note in check["notes"]],
    }


def test_old_package_is_found_and_nothing_changes(
    repository: GitRepository,
    private_folder: Path,
    environment: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repository.commit({"pyproject.toml": PROJECT.format("'flask'")})
    folder = environment({**OLD, "Flask": ("99.0", ["Jinja2 (>=2)"])})
    choose(folder)
    before = snapshot(folder)

    assert cli.main(["scan"]) == 1
    tip = repository.git("rev-parse", "HEAD")
    assert push(monkeypatch, f"refs/heads/main {tip} refs/heads/main {ZERO}") == 1

    result = outcome(private_folder)
    assert result["found"] == ["pyproject.toml: jinja2"]
    assert result["problems"] == []
    assert result["gaps"] == ["not on PyPI, so nothing is known about their vulnerabilities (1): flask"]
    output = capsys.readouterr().out
    assert "CVE-2019-10906 jinja2" in output
    assert "Upgrade jinja2 to 2.10.1 or later" in output
    assert snapshot(folder) == before


def test_environment_is_asked_for(
    repository: GitRepository, private_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository.commit({"a/pyproject.toml": PROJECT.format("'jinja2'")})

    assert cli.main(["scan"]) == 2
    tip = repository.git("rev-parse", "HEAD")
    assert push(monkeypatch, f"refs/heads/main {tip} refs/heads/main {ZERO}") == 2

    (problem,) = outcome(private_folder)["problems"]
    assert problem.startswith("a/pyproject.toml: ")
    assert problem.endswith('run.sh set-python "<its folder>" "a"')


def test_packages_of_other_projects_do_not_block(
    repository: GitRepository, private_folder: Path, environment: Callable[..., Path]
) -> None:
    needs = ["Jinja2; extra == 'docs'", "idna; python_version >= '3'"]
    choose(environment({**OLD, "requests": ("99.0", needs), "idna": ("99.0", [])}))
    repository.commit({"pyproject.toml": PROJECT.format("'requests'")})

    assert cli.main(["scan"]) == 0
    result = outcome(private_folder)
    assert result["found"] == []
    (note,) = result["notes"]
    assert note.startswith("not used by pyproject.toml, so this does not block: jinja2 2.10 (CVE-")
    assert result["gaps"] == ["not on PyPI, so nothing is known about their vulnerabilities (2): idna, requests"]

    repository.commit({"pyproject.toml": PROJECT.format("'requests[Docs]>=2'")})
    assert cli.main(["scan"]) == 1
    # Without a complete list of what the project needs, everything counts.
    repository.commit({"pyproject.toml": "[tool.poetry.dependencies]\nrequests = '*'\n"})
    assert cli.main(["scan"]) == 1


@pytest.mark.parametrize(
    ("files", "blocks"),
    [
        ({"pyproject.toml": "[dependency-groups]\ndev = ['tool']\n"}, False),
        ({"pyproject.toml": "[project.optional-dependencies]\nunit-tests = ['tool']\n"}, False),
        ({"pyproject.toml": "[project.optional-dependencies]\nfast = ['tool']\n"}, True),
        # The project may need the same package to run.
        (
            {"pyproject.toml": "[dependency-groups]\ndev = ['tool']\nother = ['idna']\n", "requirements.txt": "tool"},
            True,
        ),
        ({"requirements.txt": "-e .\n", "requirements-dev.txt": "-r requirements.txt\n-e .[dev]\ntool>=1\n"}, False),
        ({"requirements.txt": "-r dev.txt\n", "dev.txt": "tool\n"}, True),
        ({"requirements-dev.txt": "-r base.txt\n", "base.txt": "tool\n"}, True),
        # It is not known what this needs.
        ({"requirements.txt": "-e ./other\n"}, True),
    ],
)
def test_packages_for_development_do_not_block(
    repository: GitRepository,
    private_folder: Path,
    environment: Callable[..., Path],
    files: dict[str, str | None],
    *,
    blocks: bool,
) -> None:
    files["pyproject.toml"] = PROJECT.format("'idna'") + (files.get("pyproject.toml") or "")
    repository.commit(files)
    choose(environment({**OLD, "tool": ("99.0", ["jinja2"]), "idna": ("3.15", [])}))

    assert cli.main(["scan"]) == int(blocks)

    result = outcome(private_folder)
    assert result["found"] == (["pyproject.toml: jinja2"] if blocks else [])
    told = [note for note in result["notes"] if "jinja2 2.10 (CVE-" in note]
    assert len(told) == (0 if blocks else 1)
    assert all(note.startswith("needed only to develop pyproject.toml, so this does not block: ") for note in told)


def test_pinned_packages_for_development_do_not_block(repository: GitRepository, private_folder: Path) -> None:
    repository.commit(
        {"requirements.txt": "idna==3.15\n", "requirements-dev.txt": "-r requirements.txt\njinja2==2.10\n"}
    )

    assert cli.main(["scan"]) == 0

    result = outcome(private_folder)
    assert result["gaps"] == ["only the packages named in requirements.txt, not what they need"]
    assert "needed only to develop" in result["notes"][0]


def test_each_project_has_its_own_environment(
    repository: GitRepository, private_folder: Path, environment: Callable[..., Path]
) -> None:
    project = PROJECT.format("'jinja2'")
    repository.commit({"a/pyproject.toml": project, "b/pyproject.toml": project, "tests/c/pyproject.toml": project})
    choose(environment(OLD))
    choose(environment({"jinja2": ("99.0", [])}, "another"), "b")

    assert cli.main(["scan"]) == 1

    result = outcome(private_folder)
    assert result["found"] == ["a/pyproject.toml: jinja2"]
    assert "tests/c is a project for tests, so its packages are not checked" in result["notes"]
    # src/a.py belongs to no project.
    assert ". names no packages, so none was checked" in result["notes"]


def test_missing_packages_are_never_a_pass(
    repository: GitRepository, private_folder: Path, environment: Callable[..., Path]
) -> None:
    content = PROJECT.format("'jinja2', 'colorama; sys_platform == \"x\"'")
    repository.commit({"pyproject.toml": f"{content}[dependency-groups]\ndev = ['pytest', 'my-project[a]']\n"})
    choose(environment({}))

    assert cli.main(["scan"]) == 2

    result = outcome(private_folder)
    assert len(result["problems"]) == 1
    assert "so not checked (1): jinja2" in result["problems"][0]
    assert result["notes"] == ["optional and not installed, so not checked (1): pytest"]


def test_environment_that_is_gone_is_never_a_pass(
    repository: GitRepository, private_folder: Path, environment: Callable[..., Path]
) -> None:
    repository.commit({"pyproject.toml": PROJECT.format("")})
    folder = environment({})
    choose(folder)
    folder.rename(folder.with_name("moved"))

    assert cli.main(["scan"]) == 2

    assert "is not a Python environment any more" in outcome(private_folder)["problems"][0]


def test_packages_of_the_base_python_are_included(repository: GitRepository, environment: Callable[..., Path]) -> None:
    repository.commit({"pyproject.toml": PROJECT.format("'jinja2'")})
    folder = environment({})
    base = environment(OLD, "base")
    (folder / "pyvenv.cfg").write_text(f"home = {base}\ninclude-system-site-packages = true\n", encoding="utf-8")
    choose(folder)

    assert cli.main(["scan"]) == 1


def test_pinned_requirements_are_enough(repository: GitRepository, private_folder: Path) -> None:
    lines = "--index-url https://x.invalid\n-r more/base.txt  # comment\nidna==99.0\ntorch==2.0.0+cu118 ; python_version<'3'\n"
    repository.commit({"requirements.txt": lines, "more/base.txt": "Jinja2 == 2.10\n"})

    assert cli.main(["scan"]) == 1

    result = outcome(private_folder)
    assert "more/base.txt: jinja2" in result["found"]
    assert result["problems"] == []
    assert result["gaps"] == [
        "not on PyPI, so nothing is known about their vulnerabilities (1): idna",
        "only the packages named in more/base.txt, requirements.txt, not what they need",
    ]


def test_hashed_requirements_are_complete(repository: GitRepository, private_folder: Path) -> None:
    hashes = f"\\\n    --hash=sha256:{ZERO} \\\n    --hash=sha256:{ZERO}\n"
    lines = f"markupsafe==1.1.1 ; python_version < '3.9' {hashes}markupsafe==2.0.1 {hashes}"
    repository.commit({"requirements.txt": None or ""})
    (repository.path / "requirements.txt").write_text(lines, encoding="utf-16")

    assert cli.main(["scan"]) == 0

    assert outcome(private_folder) == {"found": [], "problems": [], "gaps": [], "notes": []}


@pytest.mark.parametrize("line", ["jinja2", "jinja2>=2.10", "jinja2==2.*", "-e .", "./folder", "-r missing.txt"])
def test_other_requirements_need_an_environment(repository: GitRepository, private_folder: Path, line: str) -> None:
    repository.commit({"requirements.txt": f"idna==3.15\n{line}\n"})

    assert cli.main(["scan"]) == 2

    assert "set-python" in outcome(private_folder)["problems"][0]


def test_project_without_packages(repository: GitRepository, private_folder: Path) -> None:
    repository.commit({"pyproject.toml": PROJECT.format("")})

    assert cli.main(["scan"]) == 0

    assert outcome(private_folder)["notes"] == ["pyproject.toml names no packages, so none was checked"]


def test_invalid_project_file_is_never_a_pass(repository: GitRepository, private_folder: Path) -> None:
    repository.commit({"pyproject.toml": "[[[\n"})

    assert cli.main(["scan"]) == 2

    assert outcome(private_folder)["problems"][0].startswith("pyproject.toml: it is not valid")


def test_without_a_network_is_never_a_pass(
    repository: GitRepository, private_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    repository.commit({"requirements.txt": "idna==3.15\n"})

    assert cli.main(["scan"]) == 2

    assert "It needs to reach pypi.org" in outcome(private_folder)["problems"][0]


@pytest.mark.parametrize(
    ("output", "reason"), [("", "probably crashed"), ('{"dependencies": []}', "did not answer for idna")]
)
def test_incomplete_answer_is_never_a_pass(  # noqa: PLR0913, PLR0917
    repository: GitRepository,
    private_folder: Path,
    workspace: Path,
    use_program: Callable[[str, Path], None],
    output: str,
    reason: str,
) -> None:
    script = workspace / "pip-audit.cmd"
    script.write_text(f"@echo {output or 'Traceback'}\n", encoding="utf-8")
    use_program("pip-audit", script)
    repository.commit({"requirements.txt": "idna==3.15\n"})

    assert cli.main(["scan"]) == 2

    assert reason in outcome(private_folder)["problems"][0]


def test_choice_is_saved_and_the_rest_is_kept(
    repository: GitRepository, private_folder: Path, environment: Callable[..., Path]
) -> None:
    file = private_folder / "settings.json"
    other = {"C:\\other": {"python": "C:\\é"}}
    file.write_text(json.dumps({"ai_review": "off", "blocked_tools": ["semgrep"], "projects": other}), encoding="utf-8")
    first, second = environment({}), environment({}, "é à")
    (second / "python.exe").touch()

    choose(first)
    choose(second / "python.exe")

    content = json.loads(file.read_text(encoding="utf-8"))
    assert content.pop("projects") == {**other, str(repository.path): {"python": str(second / "python.exe")}}
    assert content == {"ai_review": "off", "blocked_tools": ["semgrep"]}
    assert load_settings(file).environment_of(repository.path) == second / "python.exe"
    # Bash reads the same file for the plan.
    plan = run_bash(SCRIPTS / "run.sh", "setup", "--plan", environment={"PATH": os.environ["PATH"]}).stdout
    assert "semgrep" in plan.partition("Blocked in ")[2]


@pytest.mark.parametrize("wrong", ["nothing", "private folder/venv", "project"])
def test_wrong_choices_are_refused(
    private_folder: Path, environment: Callable[..., Path], workspace: Path, wrong: str
) -> None:
    folder = workspace / "nothing" if wrong == "nothing" else environment({}, wrong.replace("project", "fine"))
    project = ["missing"] if wrong == "project" else []

    assert cli.main(["set-python", str(folder), *project]) == 4

    assert not (private_folder / "settings.json").exists()


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("My_Pkg.x[A,b_c] == 1.0 ; extra == 'x'", ("my-pkg-x", {"a", "b-c"}, "1.0", "extra == 'x'")),
        ("a (>=1,<2)", ("a", set(), "", "")),
        ("a==1,!=2", ("a", set(), "", "")),
        ("a @ https://host.invalid/a.zip", ("a", set(), "", "")),
    ],
)
def test_requirement(line: str, expected: tuple[str, set[str], str, str]) -> None:
    item = parse_requirement(line)
    assert item is not None
    assert (item.name, set(item.extras), item.version, item.marker) == expected


@pytest.mark.parametrize("line", ["./a", "git+https://host.invalid/a", "C:\\a", "https://host.invalid/a.zip", ""])
def test_not_a_requirement(line: str) -> None:
    assert parse_requirement(line) is None
