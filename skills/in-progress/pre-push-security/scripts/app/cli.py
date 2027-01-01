"""Read the command line and run the command."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
from typing import NoReturn

from app.errors import ExitCode, SkillError
from app.hook import install_hook, remove_hook
from app.report import decide, print_summary, report_file, write_report
from app.review import list_files_to_review
from app.saved_report import save_report
from app.scan import Scanner
from app.scope import read_push
from app.settings import Settings, choose_environment, load_settings, private_folder
from app.setup import install_tools
from app.state import Condition, check_installation


class Parser(argparse.ArgumentParser):
    """A parser whose errors do not end with argparse's exit code 2, which means "incomplete" here."""

    def error(self, message: str) -> NoReturn:
        """Report wrong options."""
        raise SkillError(message)


def show_status(settings: Settings) -> ExitCode:
    """Print the condition of every tool. run.sh reads this too, to show in the plan what is already installed."""
    conditions = check_installation(settings, private_folder())
    for name, (condition, reason) in conditions.items():
        print(f"{name}: {condition}{f' ({reason})' if reason else ''}")
    if all(condition in {Condition.INSTALLED, Condition.BLOCKED} for condition, _ in conditions.values()):
        return ExitCode.PASSED
    print('Run "setup --repair" to install again what is missing, outdated or damaged.')
    return ExitCode.SETUP_NEEDED


def current_repository() -> Path:
    """Return the top folder of the repository, which run.sh has located."""
    folder = os.environ.get("PRE_PUSH_SECURITY_REPOSITORY", "")
    if not folder:
        raise SkillError("this folder is not in a Git repository")
    return Path(folder)


def change_hook(command: str) -> ExitCode:
    """Add Git's pre-push hook to the repository, or remove it."""
    change = install_hook if command == "install-hook" else remove_hook
    change(current_repository(), private_folder())
    return ExitCode.PASSED


def choose_python(options: argparse.Namespace) -> ExitCode:
    """Save which Python environment a project runs in. The check of its packages needs to know."""
    project = (current_repository() / options.project).resolve()
    environment = Path(options.environment).resolve()
    choose_environment(private_folder() / "settings.json", project, environment)
    print(f"The packages of {project} will be checked in {environment}")
    return ExitCode.PASSED


def scan(settings: Settings, options: argparse.Namespace) -> ExitCode:
    """Scan the files on disk, or what Git is about to push."""
    repository = current_repository()
    # If this scan stops early, an older report must not look like its result.
    report_file(repository).unlink(missing_ok=True)
    history = options.command == "scan" and options.history
    if options.command == "hook":
        push = read_push(repository, options.remote, sys.stdin.buffer.read().decode("utf-8", "replace"))
        print(f"Checking {len(push.commits)} new commits before the push...", flush=True)
        result = Scanner(repository, settings).scan_push(push)
    else:
        print(f"Checking the files on disk{' and every commit' if history else ''}...", flush=True)
        result = Scanner(repository, settings, deep=options.deep).scan_disk(history=history)
    print_summary(result, write_report(repository, options.command, result, history=history))
    return decide(result)


def run_command(settings: Settings, options: argparse.Namespace) -> ExitCode:
    """Run the command that was asked for."""
    match options.command:
        case "setup":
            return install_tools(settings)
        case "status":
            return show_status(settings)
        case "set-python":
            return choose_python(options)
        case "install-hook" | "remove-hook":
            return change_hook(options.command)
        case "save-report":
            repository = current_repository()
            save_report(repository, Path(os.environ.get("PRE_PUSH_SECURITY_FOLDER") or repository))
        case "review-files":
            list_files_to_review(current_repository(), settings, everything=options.all)
        case _:
            return scan(settings, options)
    return ExitCode.PASSED


def main(arguments: list[str]) -> int:
    """Run one command and return its exit code."""
    parser = Parser(prog="run.sh", allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("setup", help="install the tools", allow_abbrev=False)
    modes = setup.add_mutually_exclusive_group(required=True)
    for mode in ("--apply", "--repair", "--update"):
        modes.add_argument(mode, action="store_true")
    commands.add_parser("status", help="show which tools can be used", allow_abbrev=False)
    python = commands.add_parser("set-python", help="choose a project's Python environment", allow_abbrev=False)
    python.add_argument("environment", help="its folder, or its python.exe")
    python.add_argument("project", nargs="?", default=".", help="a folder of the repository, if not all of it")
    disk = commands.add_parser("scan", help="check the files on disk", allow_abbrev=False)
    disk.add_argument("--history", action="store_true", help="also search every commit for secrets")
    disk.add_argument("--deep", action="store_true", help="run dep-scan even if the dependencies did not change")
    commands.add_parser("install-hook", help="check every push from this repository", allow_abbrev=False)
    commands.add_parser("remove-hook", help="stop checking every push", allow_abbrev=False)
    commands.add_parser("save-report", help="write the last result to a file in artifacts/security", allow_abbrev=False)
    review = commands.add_parser("review-files", help="list the files that the AI may review", allow_abbrev=False)
    review.add_argument("--all", action="store_true", help="not only those changed since the last push")
    hook = commands.add_parser("hook", help="check a push. Git's pre-push hook runs this", allow_abbrev=False)
    hook.add_argument("remote")
    hook.add_argument("address")
    try:
        options = parser.parse_args(arguments)
        settings = load_settings(private_folder() / "settings.json")
        return run_command(settings, options)
    except SkillError as error:
        print(f"pre-push-security: {error}", file=sys.stderr)
        return error.code
