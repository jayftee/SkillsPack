"""Run a slow check only when needed, and otherwise show again what it found last time.

Showing it again matters: if the results were forgotten, a push that was blocked would pass at the second attempt.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from functools import wraps
import hashlib
import json
from pathlib import Path
import re
from typing import Any

from app.context import CheckError, Context, Result
from app.findings import Finding, Severity
from app.python_packages import find_environment
from app.scope import Language
from app.settings import find_site_packages, private_folder, project_key

LONGEST_AGE = timedelta(days=7)
"""New vulnerabilities are found in packages that did not change."""
DEPENDENCY_FILES = re.compile(
    r"(^|/)(pyproject\.toml|setup\.py|setup\.cfg|pipfile|requirements[^/]*\.txt|requirements/[^/]+\.txt|pylock[^/]*\.toml"
    r"|[^/]+\.lock|[^/]+\.csproj|[^/]+\.props|[^/]+\.targets|packages\.config|packages\.lock\.json|global\.json"
    r"|nuget\.config)$",
    re.IGNORECASE,
)

Adapter = Callable[[Context], Result]


def only_when_needed(adapter: Adapter) -> Adapter:
    """Return an adapter that runs the given one if the dependencies changed, or if its last results are too old."""

    @wraps(adapter)
    def run(context: Context) -> Result:
        file = result_file(context)
        dependencies = fingerprint(context)
        if not context.deep and (last := _read(file, context.check, dependencies)):
            return last
        # If this run fails, the next one must not be skipped.
        file.unlink(missing_ok=True)
        result = adapter(context)
        if not result.problems:
            _write(file, dependencies, result)
        return result

    return run


def result_file(context: Context) -> Path:
    """Return where the last results for a repository are kept."""
    repository = context.subject.repository
    digest = hashlib.sha256(project_key(repository).encode()).hexdigest()[:8]
    return private_folder() / "cache" / context.check / "results" / f"{repository.name}-{digest}.json"


def fingerprint(context: Context) -> str:
    """Identify what the results depend on: the dependency files, the packages in the Python environments, and the tools."""
    subject = context.subject
    environments = {
        project.folder: _describe_environment(find_environment(context, project))
        for project in subject.projects
        if project.language is Language.PYTHON
    }
    tool = context.state.tools.get(context.check, {}).get("pins", "")
    digest = hashlib.sha256(json.dumps([tool, _identify_skill(), str(subject.projects), environments]).encode())
    for name in sorted(name for name in subject.target.files if DEPENDENCY_FILES.search(name)):
        try:
            content = (subject.target.folder / name).read_bytes()
        except OSError:
            raise CheckError(f"{name} could not be read") from None
        digest.update(f"\0{name}\0{hashlib.sha256(content).hexdigest()}".encode())
    return digest.hexdigest()


def _describe_environment(environment: Path | None) -> list[str]:
    """Return the names of the metadata folders, which hold the version of each package. So an upgrade counts."""
    folders = find_site_packages(environment) if environment else []
    return [str(environment), *sorted(item.name for folder in folders for item in folder.glob("*.*-info"))]


def _identify_skill() -> str:
    """Identify this version of the skill, which may choose other packages than the version before it."""
    files = sorted(Path(__file__).parent.glob("*.py"))
    return hashlib.sha256(b"\0".join(file.read_bytes() for file in files)).hexdigest()


def _read(file: Path, check: str, dependencies: str) -> Result | None:
    """Return the last results, unless they cannot be used any more. A damaged file counts as none."""
    try:
        content = json.loads(file.read_text(encoding="utf-8"))
        finished = datetime.fromisoformat(content["finished"])
        age = datetime.now(UTC) - finished
        # A date in the future means that the clock was wrong.
        if content["dependencies"] != dependencies or not timedelta() <= age <= LONGEST_AGE:
            return None
        findings = tuple(_read_finding(item) for item in content["findings"])
        note = f"the dependencies did not change, so these are the results of {finished.astimezone():%Y-%m-%d %H:%M}"
        again = f'"scan --deep" runs {check} again'
        return Result(findings, gaps=tuple(content["gaps"]), notes=(f"{note}. {again}", *content["notes"]))
    except OSError, ValueError, KeyError, TypeError:
        return None


def _read_finding(item: dict[str, Any]) -> Finding:
    values = {**item, "tools": tuple(item["tools"]), "severity": Severity(item["severity"])}
    return Finding(**{**values, "lines": tuple(item["lines"])})


def _write(file: Path, dependencies: str, result: Result) -> None:
    """Save the results in one step. Findings never hold a secret."""
    content = {
        "finished": datetime.now(UTC).isoformat(timespec="seconds"),
        "dependencies": dependencies,
        "findings": [asdict(finding) for finding in result.findings],
        "gaps": result.gaps,
        "notes": result.notes,
    }
    file.parent.mkdir(parents=True, exist_ok=True)
    draft = file.with_suffix(".tmp")
    draft.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")
    draft.replace(file)
