"""Install the tools. run.sh has already installed the private Python."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
from importlib.metadata import distributions
import os
from pathlib import Path
import re
import shutil
import sys
from typing import Any
import zipfile

from app.config import Component, load_components, load_config, load_tools, lock_file
from app.errors import ExitCode, SkillError
from app.files import remove_folder
from app.programs import (
    ProgramError,
    find_files,
    find_git_program,
    find_prerequisites,
    original_path,
    require_success,
    run_program,
    run_tool,
)
from app.semgrep_rules import download_rules
from app.settings import Settings, private_folder
from app.state import Condition, State


@dataclass(frozen=True)
class Job:
    """What an installer needs to know."""

    component: Component
    folder: Path
    """Where to install. It does not exist yet."""
    work: Path
    """An empty folder that is deleted afterwards."""
    programs: dict[str, str]

    @property
    def tool(self) -> dict[str, Any]:
        """The settings of the component's first tool, which is the only one outside Python environments."""
        return next(iter(self.component.tools.values()))

    def program(self, name: str) -> Path:
        """Return the full path of .NET or Node.js."""
        if name not in self.programs:
            needed = load_config()["prerequisites"][name]
            raise ProgramError(
                f"{name} {needed['minimum_version']} or later was not found. Install it ({needed['install']}), "
                f'or add the tool that needs it to "blocked_tools" in settings.json'
            )
        return Path(self.programs[name])


def install_tools(settings: Settings) -> ExitCode:
    """Install every allowed tool that is not installed yet, and say which ones could not be."""
    private = private_folder()
    private.mkdir(parents=True, exist_ok=True)
    state = State(private)
    state.programs.clear()
    state.programs.update(find_prerequisites(private))
    failures = {}
    for component in load_components(settings.blocked_tools):
        title = component.name
        if component.name not in component.tools:
            title += f" ({', '.join(component.tools)})"
        if all(condition is Condition.INSTALLED for condition, _ in state.conditions(component).values()):
            print(f"{title} is already installed.")
            continue
        print(f"Installing {title}...", flush=True)
        try:
            install(component, state, settings)
        except (SkillError, OSError, zipfile.BadZipFile) as error:
            failures[title] = str(error)
            if user := next(iter(component.tools.values())).get("used_by"):
                failures[title] += f"\n  {user} cannot be used without it."
    state.save()
    if failures:
        for title, problem in failures.items():
            print(f"Not installed: {title}: {problem}", file=sys.stderr)
        print("Setup is not complete.", file=sys.stderr)
        return ExitCode.SETUP_NEEDED
    print("Setup is complete.")
    return ExitCode.PASSED


def install(component: Component, state: State, settings: Settings) -> None:
    """Install one component, or leave nothing of it behind. Any earlier copy is replaced."""
    folder = state.private / component.folder
    work = state.private / "setup-tmp"
    job = Job(component, folder, work, state.programs)
    state.forget(component)
    state.save()
    remove_folder(folder)
    remove_folder(work)
    work.mkdir(parents=True)
    try:
        INSTALLERS[job.tool["kind"]](job)
        check_versions(job, settings)
        state.add(component)
    except BaseException:
        remove_folder(folder)
        if folder.parent != state.private and folder.parent.is_dir() and not any(folder.parent.iterdir()):
            folder.parent.rmdir()
        raise
    finally:
        remove_folder(work)


def check_versions(job: Job, settings: Settings) -> None:
    """Start each tool once. An antivirus may have removed one, or may refuse to let it run."""
    for name, tool in job.component.tools.items():
        if "executable" not in tool:
            continue
        program = job.folder / tool["executable"]
        arguments = ["version" if name == "dep-scan" else "--version"]
        environment = {}
        if tool["kind"] == "npm":
            arguments.insert(0, str(program))
            program = job.program("node")
        elif tool["kind"] == "dotnet-tool":
            environment["DOTNET_ROOT"] = str(job.program("dotnet").parent)
        result = run_tool(name, program, arguments, settings, job.work, environment)
        require_success(f"starting {name}", result)
        if not re.search(rf"(?<![\d.]){re.escape(tool['version'])}(?![\d.])", result.stdout + result.stderr):
            raise ProgramError(f"{name} does not report version {tool['version']}")


def download(url: str, file: Path) -> None:
    """Download a file with Git's curl, which uses the certificates and the proxy of this computer."""
    options = ["--disable", "--fail", "--location", "--silent", "--show-error", "--proto", "=https"]
    options += ["--ssl-revoke-best-effort", "--output", str(file)]
    require_success(f"downloading {url}", run_program([find_git_program("curl"), *options, url], file.parent))


def download_tool(job: Job) -> Path:
    """Download a tool's package and check it before anything opens it."""
    file = job.work / str(job.tool["url"]).rpartition("/")[2]
    download(job.tool["url"], file)
    actual = hashlib.sha256(file.read_bytes()).hexdigest()
    if actual != job.tool["sha256"]:
        raise ProgramError(f"the download was refused: its SHA-256 is {actual}, not {job.tool['sha256']}")
    return file


def install_archive(job: Job) -> None:
    """Unpack a zip file."""
    with zipfile.ZipFile(download_tool(job)) as archive:
        archive.extractall(job.folder)


def install_python_packages(job: Job) -> None:
    """Create a Python environment and install the locked packages, without those of blocked tools."""
    python = Path(sys.executable)
    require_success("creating the Python environment", run_program([python, "-I", "-m", "venv", job.folder], job.work))
    lock = lock_file(job.tool).read_text(encoding="utf-8")
    left_out = {
        tool["package"]
        for name, tool in load_tools().items()
        if tool.get("lock_file") == job.tool["lock_file"] and name not in job.component.tools
    }
    requirements = job.work / "requirements.txt"
    requirements.write_text(without_packages(lock, left_out), encoding="utf-8")
    options = ["--require-hashes", "--only-binary=:all:", "--no-cache-dir", "--disable-pip-version-check", "--no-input"]
    command: list[str | Path] = [
        job.folder / "Scripts/python.exe",
        "-I",
        "-m",
        "pip",
        "install",
        *options,
        "-r",
        requirements,
    ]
    require_success("pip", run_program(command, job.work))

    for package in distributions(path=[str(job.folder / "Lib/site-packages")]):
        for file in package.files or []:
            if not Path(str(file.locate())).exists():
                raise ProgramError(f"{file.name} of {package.name} is missing. An antivirus may have removed it")


def without_packages(lock: str, names: set[str]) -> str:
    """Remove packages and their hashes from a requirements file."""
    entries = re.split(r"^(?=\S)", lock, flags=re.MULTILINE)
    return "".join(entry for entry in entries if entry.partition("==")[0] not in names)


def install_dotnet_tool(job: Job) -> None:
    """Install a .NET tool from the checked package only. .NET's own files go to the work folder."""
    dotnet = job.program("dotnet")
    download_tool(job)
    config = job.work / "nuget.config"
    sources = '<packageSources><clear /><add key="checked" value="." /></packageSources>'
    config.write_text(f"<configuration>{sources}</configuration>", encoding="utf-8")
    environment = {
        "DOTNET_CLI_HOME": str(job.work),
        "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
        "DOTNET_NOLOGO": "1",
        "DOTNET_ADD_GLOBAL_TOOLS_TO_PATH": "false",
        "DOTNET_GENERATE_ASPNET_CERTIFICATE": "false",
        "NUGET_PACKAGES": str(job.work / "packages"),
        "NUGET_HTTP_CACHE_PATH": str(job.work / "http"),
    }
    command: list[str | Path] = [dotnet, "tool", "install", job.tool["package"], "--version", job.tool["version"]]
    command += ["--tool-path", job.folder, "--configfile", config]
    require_success("dotnet tool install", run_program(command, job.work, environment))


def install_npm_tool(job: Job) -> None:
    """Install the locked npm packages. Their install scripts never run."""
    node = job.program("node")
    npm = next(iter(find_files("node_modules/npm/bin/npm-cli.js", f"{node.parent}{os.pathsep}{original_path()}")), None)
    if npm is None:
        raise ProgramError("npm was not found. Repair or reinstall Node.js, which includes it")
    job.folder.mkdir(parents=True)
    lock = lock_file(job.tool)
    for file in (lock.with_name("package.json"), lock):
        shutil.copy(file, job.folder)
    options = ["--ignore-scripts", "--omit=optional", "--no-audit", "--no-fund", "--no-update-notifier"]
    options += ["--loglevel=error", "--logs-max=0", "--cache", str(job.work)]
    require_success("npm", run_program([node, npm, "ci", *options], job.folder))


def install_semgrep_rules(job: Job) -> None:
    """Download the Semgrep rules."""
    tool = job.tool
    download_rules(tool["url"], tool["version"], tool["forbidden_blob"], job.folder, job.work)


Installer = Callable[[Job], None]

INSTALLERS: dict[str, Installer] = {
    "archive": install_archive,
    "pip": install_python_packages,
    "dotnet-tool": install_dotnet_tool,
    "npm": install_npm_tool,
    "git": install_semgrep_rules,
}
"""The function that installs each kind of tool."""
