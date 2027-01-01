"""List the files that the AI may review. The setting, and the files that hold a secret, are not left for it to respect."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.context import Subject
from app.errors import ExitCode, SkillError
from app.report import report_file
from app.scope import files_on_disk, find_projects, run_git
from app.settings import AiReview, Settings
from app.source_files import choose_files

SECRET_CHECKS = {"gitleaks", "secrets"}


def list_files_to_review(repository: Path, settings: Settings, *, everything: bool) -> None:
    """Print the setting, then the code to review: what the remote does not have yet, or everything."""
    if settings.ai_review is AiReview.OFF:
        print('AI review: off. Do not review any code. "ai_review" in settings.json says so.')
        return
    target = files_on_disk(repository)
    code = choose_files(Subject(repository, target, tuple(find_projects(target.files)))).code
    changed = set(code) if everything else _find_changes(repository)
    with_secrets = _find_secrets(repository, code)
    files = [file for file in code if file in changed and file not in with_secrets]
    skipped = [file for file in code if file in changed and file in with_secrets]
    print(f"AI review: {settings.ai_review}")
    print(f"Files to review: {len(files)}{'' if everything else ', changed since the last push'}")
    for file in files:
        print(f"  {file}")
    if skipped:
        print(f"Do not open these, because a secret was found in them: {len(skipped)}")
        for file in skipped:
            print(f"  {file}")


def _find_changes(repository: Path) -> set[str]:
    """Return the files of the commits that no remote has, and the uncommitted ones."""
    names = run_git(repository, "ls-files", "-z", "--others", "--exclude-standard")
    if run_git(repository, "rev-parse", "--quiet", "--verify", "HEAD", accepted=(0, 1)):
        options = ("--name-only", "--no-renames", "-z")
        names += run_git(repository, "log", "--format=", "-m", *options, "HEAD", "--not", "--remotes")
        names += run_git(repository, "diff", *options, "HEAD")
    else:
        names += run_git(repository, "ls-files", "-z", "--cached")
    return set(names.split("\0"))


def _find_secrets(repository: Path, code: tuple[str, ...]) -> set[str]:
    """Return the files with a secret, from a scan that is newer than every file."""
    file = report_file(repository)
    if not file.exists():
        raise SkillError('run "scan" first: a file with a secret must not be reviewed', ExitCode.INCOMPLETE)
    report: dict[str, Any] = json.loads(file.read_text(encoding="utf-8"))
    ran = {check["name"] for check in report["checks"] if check["status"] == "ran"}
    failed = {problem.partition(":")[0] for problem in report["did_not_run"]}
    if report["command"] != "scan" or not SECRET_CHECKS & ran or SECRET_CHECKS & failed:
        raise SkillError('the last check did not search every file for secrets. Run "scan" again', ExitCode.INCOMPLETE)
    newest = max(((repository / name).stat().st_mtime for name in code), default=0)
    if newest > file.stat().st_mtime:
        raise SkillError('the code changed since the last scan. Run "scan" again', ExitCode.INCOMPLETE)
    return {finding["file"] for finding in report["findings"] if finding["secret"]}
