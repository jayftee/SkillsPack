"""Tests of "run.sh setup". A fake curl serves small archives, so that only the last test downloads anything."""

from __future__ import annotations

from collections.abc import Callable
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import winreg
import zipfile

import pytest
from tests.helpers import GIT_ROOT, SCRIPTS, run_bash, snapshot, write_program

CONFIG = json.loads((SCRIPTS / "config/tools.json").read_text(encoding="utf-8"))
PYTHON_VERSION = CONFIG["tools"]["python"]["version"]
REGISTRY_KEYS = (
    (winreg.HKEY_CURRENT_USER, r"Environment"),
    (winreg.HKEY_CURRENT_USER, r"Software\Python"),
    (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
    (winreg.HKEY_LOCAL_MACHINE, r"Software\Python"),
)

Setup = Callable[..., subprocess.CompletedProcess[str]]


@pytest.fixture
def skill(workspace: Path) -> Path:
    """Return a copy of the skill whose settings a test may change."""
    folder = workspace / "the skill"
    shutil.copytree(SCRIPTS, folder / "scripts", ignore=shutil.ignore_patterns("tests", "__pycache__"))
    return folder


@pytest.fixture
def download(workspace: Path, skill: Path, git_copy: Path) -> Path:
    """Make curl return this archive, which holds a fake Python, and pin its checksum."""
    fake_python = workspace / "fake python"
    write_program(fake_python, f"echo {PYTHON_VERSION}")
    archive = workspace / "download.zip"
    with zipfile.ZipFile(archive, "w") as file:
        file.write(fake_python, "tools/python.exe")
    pin_checksum(skill, archive)

    (git_copy / "ucrt64/bin/curl.exe").unlink()
    shutil.copy(GIT_ROOT / "usr/bin/cp.exe", workspace)
    script = f"""\
[[ $1 == --version ]] && echo curl 8.0.0 && exit
echo "$@" >> '{(workspace / "curl calls").as_posix()}'
while [[ $1 != --output ]]; do shift; done
'{(workspace / "cp.exe").as_posix()}' '{archive.as_posix()}' "$2"
"""
    write_program(git_copy / "ucrt64/bin/curl", script)
    return archive


def pin_checksum(skill: Path, archive: Path) -> None:
    file = skill / "scripts/config/tools.json"
    text = file.read_text(encoding="utf-8")
    old = json.loads(text)["tools"]["python"]["sha256"]
    file.write_text(text.replace(old, hashlib.sha256(archive.read_bytes()).hexdigest()), encoding="utf-8")


@pytest.fixture
def setup(skill: Path, git_copy: Path) -> Setup:
    """Return a function that runs setup with nothing else in PATH."""
    return lambda *arguments: run_bash(
        skill / "scripts/run.sh", "setup", *arguments, environment={"PATH": ""}, git_root=git_copy
    )


def curl_calls(workspace: Path) -> int:
    file = workspace / "curl calls"
    return len(file.read_text(encoding="utf-8").splitlines()) if file.exists() else 0


@pytest.mark.usefixtures("download")
def test_python_is_installed_once(setup: Setup, workspace: Path, private_folder: Path) -> None:
    first = setup("--apply")
    second = setup("--apply")

    assert f"Installed Python {PYTHON_VERSION}" in first.stdout, first.stderr
    assert "already installed" in second.stdout
    assert curl_calls(workspace) == 1
    assert (private_folder / "python/tools/python.exe").is_file()
    assert not (private_folder / "setup-tmp").exists()


@pytest.mark.usefixtures("download")
def test_broken_python_is_replaced(setup: Setup, private_folder: Path) -> None:
    write_program(private_folder / "python/tools/python.exe", "echo 3.13.0")
    (private_folder / "python/left over").touch()

    result = setup("--apply")

    assert f"Installed Python {PYTHON_VERSION}" in result.stdout, result.stderr
    assert not (private_folder / "python/left over").exists()


def test_wrong_checksum_stops_before_unpacking(
    setup: Setup, download: Path, git_copy: Path, workspace: Path, private_folder: Path
) -> None:
    with zipfile.ZipFile(download, "a") as file:
        file.writestr("added.txt", "changed after the checksum was pinned")
    marker = workspace / "unzip ran"
    (git_copy / "usr/bin/unzip.exe").unlink()
    write_program(git_copy / "usr/bin/unzip", f"[[ $1 == -v ]] && echo UnZip 6.00 || echo > '{marker.as_posix()}'")

    result = setup("--apply")

    assert result.returncode == 3
    assert "SHA-256" in result.stderr
    assert not marker.exists()
    assert list(private_folder.iterdir()) == []


@pytest.mark.parametrize("failure", ["download", "archive"])
def test_failure_leaves_nothing_behind(
    setup: Setup, skill: Path, download: Path, private_folder: Path, failure: str
) -> None:
    if failure == "download":
        download.unlink()
    else:
        download.write_bytes(b"not an archive")
        pin_checksum(skill, download)

    result = setup("--apply")

    assert result.returncode == 3
    assert list(private_folder.iterdir()) == []


@pytest.mark.parametrize("arguments", [(), ("--aply",), ("--apply", "extra")])
def test_wrong_options_are_refused(setup: Setup, private_folder: Path, arguments: tuple[str, ...]) -> None:
    assert setup(*arguments).returncode == 4
    assert not private_folder.exists()


@pytest.mark.usefixtures("download")
def test_plan_lists_everything_and_changes_nothing(setup: Setup, workspace: Path, private_folder: Path) -> None:
    before = snapshot(workspace)

    result = setup("--plan")

    assert result.returncode == 0, result.stderr
    assert snapshot(workspace) == before
    assert not private_folder.exists()
    for name, tool in CONFIG["tools"].items():
        assert f"{name} {tool['version']} ({tool['publisher']}, {tool['license']})" in result.stdout
        if tool["kind"] != "pip":
            assert f"from: {tool['url']}\n" in result.stdout
            assert f"to:   {private_folder.as_posix()}/{tool['folder']}\n" in result.stdout
    for name, environment in CONFIG["environments"].items():
        assert f"to:   {private_folder.as_posix()}/{name}\n" in result.stdout
        lock = (SCRIPTS / "config" / environment["lock_file"]).read_text(encoding="utf-8")
        packages = re.findall(r"^(\S+)==(\S+)", lock, re.MULTILINE)
        assert (
            f"all {len(packages)} packages: {', '.join(' '.join(package) for package in packages)}\n" in result.stdout
        )


@pytest.mark.parametrize("problem", ["options", "crash"])
def test_python_errors_do_not_look_like_scan_results(skill: Path, problem: str) -> None:
    if problem == "crash":
        (skill / "scripts/config/tools.json").unlink()
    arguments = ["setup", "--apply"] if problem == "crash" else ["setup", "--wrong"]

    command = [sys.executable, "-I", "-B", str(skill / "scripts/app"), *arguments]
    result = subprocess.run(command, check=False, capture_output=True, encoding="utf-8")

    assert result.returncode == 4
    assert result.stderr.startswith("pre-push-security: ")


def registry(key: int, path: str) -> list[object]:
    """Return everything below a registry key."""
    try:
        handle = winreg.OpenKey(key, path)
    except OSError:
        return []
    with handle:
        names, values, _ = winreg.QueryInfoKey(handle)
        children = [registry(key, rf"{path}\{winreg.EnumKey(handle, index)}") for index in range(names)]
        return [path, [winreg.EnumValue(handle, index) for index in range(values)], children]


def prerequisites_path() -> str:
    """Return a PATH that holds only .NET and Node.js."""
    programs = [shutil.which(name) for name in ("dotnet", "node")]
    if None in programs:
        pytest.skip("needs .NET and Node.js")
    return os.pathsep.join(str(Path(program).parent) for program in programs if program)


@pytest.mark.network
@pytest.mark.slow
def test_real_setup_without_any_python(private_folder: Path, workspace: Path) -> None:
    environment = {"PATH": prerequisites_path()}
    before = [registry(*key) for key in REGISTRY_KEYS]
    plan = run_bash(SCRIPTS / "run.sh", "setup", "--plan", environment=environment).stdout

    result = run_bash(SCRIPTS / "run.sh", "setup", "--apply", environment=environment)

    assert f"Installed Python {PYTHON_VERSION}" in result.stdout, result.stderr
    python = private_folder / "python/tools/python.exe"
    command = [str(python), "-I", "-c", "import sys; print(sys.version.split()[0], sys.prefix)"]
    output = subprocess.run(command, check=True, capture_output=True, encoding="utf-8", env=os.environ).stdout
    assert output.strip() == f"{PYTHON_VERSION} {python.parent}"
    assert [registry(*key) for key in REGISTRY_KEYS] == before

    planned = [Path(line.removeprefix("  to:   ")) for line in plan.splitlines() if line.startswith("  to:")]
    bookkeeping = {private_folder / name for name in ("state.json", "cache", "manifests")}
    unplanned = {
        path
        for path in {*private_folder.iterdir(), *(private_folder / "bin").iterdir()} - bookkeeping
        if not any(folder.is_relative_to(path) for folder in planned)
    }
    assert unplanned == set()

    state = json.loads((private_folder / "state.json").read_text(encoding="utf-8"))
    for name, record in state["tools"].items():
        assert Path(record["path"]).is_relative_to(private_folder)
        command = [record["path"], "version" if name == "dep-scan" else "--version"]
        if name == "cdxgen":
            command.insert(0, state["programs"]["node"])
        if name == "semgrep-rules":
            files = [file for file in Path(record["path"]).rglob("*") if not file.is_dir()]
            assert len(files) > 600
            assert {file.suffix for file in files} == {".yaml"}
        else:
            shown = subprocess.run(command, check=True, capture_output=True, encoding="utf-8", cwd=workspace)
            assert CONFIG["tools"][name]["version"] in shown.stdout + shown.stderr
    assert state["tools"].keys() == CONFIG["tools"].keys() - {"python"}
    assert result.returncode == 0, result.stderr
    check_repair_and_uninstall(private_folder, environment)


def check_repair_and_uninstall(private_folder: Path, environment: dict[str, str]) -> None:
    """Damage the real installation in several places. This is part of the test above, to download everything once."""

    def run(*arguments: str) -> subprocess.CompletedProcess[str]:
        return run_bash(SCRIPTS / "run.sh", *arguments, environment=environment)

    assert run("status").returncode == 0
    plan = run("setup", "--plan").stdout
    assert plan.count("nothing to download, already installed") == plan.count("  to:   ")

    (private_folder / "venv-main/Scripts/ruff.exe").unlink()
    shutil.rmtree(private_folder / "rules")
    status = run("status")
    assert status.returncode == 3
    assert re.search(r"^ruff: damaged .*Scripts/ruff.exe", status.stdout, re.MULTILINE)
    assert re.search(r"^semgrep-rules: damaged ", status.stdout, re.MULTILINE)
    assert "gitleaks: installed\n" in status.stdout

    (private_folder / "python/tools/Lib/json/decoder.py").unlink()
    status = run("status")
    assert status.returncode == 3
    assert "setup --repair" in status.stderr

    repair = run("setup", "--repair")
    assert repair.returncode == 0, repair.stderr
    installed = set(re.findall(r"^Install(?:ing|ed) ([\w-]+)", repair.stdout, re.MULTILINE))
    assert installed == {"Python", "venv-main", "semgrep-rules"}
    assert run("status").returncode == 0

    assert run("uninstall", "--apply").returncode == 0
    assert not private_folder.exists()


@pytest.mark.network
@pytest.mark.slow
def test_real_setup_refuses_every_wrong_checksum(skill: Path, private_folder: Path) -> None:
    config = skill / "scripts/config"
    for name in ("gitleaks", "devskim"):
        replace_in(config / "tools.json", CONFIG["tools"][name]["sha256"], "0" * 64)
    replace_in(config / "tools.json", CONFIG["tools"]["semgrep-rules"]["version"], "1" * 40)
    for package, file in (("ruff", "requirements-main.txt"), ("owasp-depscan", "requirements-depscan.txt")):
        text = (config / file).read_text(encoding="utf-8")
        entry = re.search(rf"^{package}==.*\n(?:    --hash=.*\n)+", text, re.MULTILINE)
        assert entry
        replace_in(config / file, entry[0], re.sub(r"sha256:\w+", "sha256:" + "0" * 64, entry[0]))
    lock = json.loads((config / "cdxgen/package-lock.json").read_text(encoding="utf-8"))["packages"]
    integrity = lock["node_modules/@cdxgen/cdxgen"]["integrity"]
    replace_in(config / "cdxgen/package-lock.json", integrity, "sha512-" + "A" * 86 + "==")

    result = run_bash(skill / "scripts/run.sh", "setup", "--apply", environment={"PATH": prerequisites_path()})

    assert result.returncode == 3
    for title in ("venv-main", "venv-depscan", "gitleaks", "devskim", "cdxgen", "semgrep-rules"):
        assert re.search(rf"^Not installed: {title}\b.*", result.stderr, re.MULTILINE), result.stderr
    assert "EINTEGRITY" in result.stderr
    assert json.loads((private_folder / "state.json").read_text(encoding="utf-8"))["tools"] == {}
    assert {path.name for path in private_folder.iterdir()} == {"python", "state.json", "manifests"}
    assert [file.name for file in (private_folder / "manifests").iterdir()] == ["python.json"]


def replace_in(file: Path, old: str, new: str) -> None:
    text = file.read_text(encoding="utf-8")
    assert old in text
    file.write_text(text.replace(old, new), encoding="utf-8")
