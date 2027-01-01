"""Read settings.json: what this computer allows, and the Python environment of each project.

Anything unexpected is refused. A misspelt name that was silently ignored could run a tool that is not allowed.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
import json
import os
from pathlib import Path
from typing import Any

from app.config import load_tools
from app.errors import ExitCode, SkillError


class AiReview(StrEnum):
    """Whether the AI may review the code, which sends it to the model."""

    ON = "on"
    ASK = "ask"
    OFF = "off"


@dataclass(frozen=True)
class Settings:
    """The computer's settings. Without a settings.json, nothing is blocked and the AI review asks first."""

    blocked_tools: frozenset[str] = frozenset()
    """Includes the tools that are only used by a blocked one."""
    ai_review: AiReview = AiReview.ASK
    environments: Mapping[str, Path] = field(default_factory=dict)
    """The Python environment of each project, by project_key()."""

    def environment_of(self, project: Path) -> Path | None:
        """Return the Python environment chosen for a project."""
        return self.environments.get(project_key(project))


def project_key(project: Path) -> str:
    """Return the same text for every way to write a project's path."""
    return os.path.normcase(project.resolve())


def private_folder() -> Path:
    """Return the private folder, which run.sh has located."""
    return Path(os.environ["PRE_PUSH_SECURITY_HOME"])


def load_settings(file: Path) -> Settings:
    """Read and check settings.json."""
    if not file.exists():
        return Settings()
    try:
        content = json.loads(file.read_text(encoding="utf-8-sig"), object_pairs_hook=without_duplicates)
        return _parse(content)
    except (OSError, ValueError) as error:
        raise SkillError(f"{file} is not valid: {error}", ExitCode.SETUP_NEEDED) from error


def find_site_packages(environment: Path) -> list[Path]:
    """Return the folders with the packages of a Python environment, given by its folder or its python.exe."""
    folders = [environment, *list(environment.parents)[:2]] if environment.is_file() else [environment]
    folder = next((folder for folder in folders if (folder / "Lib/site-packages").is_dir()), None)
    if folder is None:
        return []
    found = [folder / "Lib/site-packages"]
    config = folder / "pyvenv.cfg"
    if config.is_file():
        # A venv can also use the packages of the Python that it was made from.
        lines = [line.partition("=") for line in config.read_text(encoding="utf-8", errors="replace").splitlines()]
        values = {name.strip().lower(): value.strip() for name, _, value in lines}
        if values.get("include-system-site-packages", "").lower() == "true":
            found.append(Path(values.get("home", "")) / "Lib/site-packages")
    return found


def choose_environment(file: Path, project: Path, environment: Path) -> None:
    """Save the Python environment of a project in settings.json. Everything else in the file is kept."""
    if not project.is_dir():
        raise SkillError(f"{project} is not a folder")
    if not find_site_packages(environment):
        raise SkillError(f"{environment} is not a Python environment: it has no Lib/site-packages")
    if environment.is_relative_to(private_folder().resolve()):
        raise SkillError("this is the skill's own Python. Choose the environment that the project runs in")
    content: dict[str, Any] = {"blocked_tools": []}
    if file.exists():
        load_settings(file)
        content = json.loads(file.read_text(encoding="utf-8-sig"))
    key = project_key(project)
    others = {name: value for name, value in content.get("projects", {}).items() if project_key(Path(name)) != key}
    content["projects"] = {**others, str(project): {"python": str(environment)}}
    draft = file.with_suffix(".tmp")
    draft.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    draft.replace(file)


def without_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Refuse a JSON object that has the same name twice. Python would silently keep the last one."""
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError(f"a name appears twice among: {', '.join(name for name, _ in pairs)}")
    return result


def _parse(content: object) -> Settings:
    settings = require_object(content, "the file", {"blocked_tools", "ai_review", "projects"})
    if "blocked_tools" not in settings:
        raise ValueError('"blocked_tools" is missing. It may be empty: []')
    review = settings.get("ai_review", AiReview.ASK)
    if review not in list(AiReview):
        raise ValueError(f'"ai_review" must be one of: {", ".join(AiReview)}')
    return Settings(_blocked(settings["blocked_tools"]), AiReview(review), _environments(settings.get("projects", {})))


def require_object(value: object, title: str, names: set[str] | None = None) -> dict[str, Any]:
    """Return a JSON object, and refuse unknown names."""
    if not isinstance(value, dict):
        raise ValueError(f"{title} must be a JSON object, in braces")
    if names is not None and (unknown := value.keys() - names):
        raise ValueError(f"{title} has unknown names: {', '.join(sorted(unknown))}. Use: {', '.join(sorted(names))}")
    return value


def _blocked(names: object) -> frozenset[str]:
    tools = load_tools()
    allowed = [name for name, tool in tools.items() if "used_by" not in tool]
    if not isinstance(names, list):
        raise ValueError('"blocked_tools" must be a list')
    if unknown := [str(name) for name in names if name not in allowed]:
        raise ValueError(f"these tools cannot be blocked: {', '.join(unknown)}. The names are: {', '.join(allowed)}")
    return frozenset(names) | {name for name, tool in tools.items() if tool.get("used_by") in names}


def _environments(projects: object) -> dict[str, Path]:
    environments = {}
    for project, choices in require_object(projects, '"projects"').items():
        python = require_object(choices, project, {"python"}).get("python")
        if not isinstance(python, str) or not Path(python).is_absolute() or not Path(project).is_absolute():
            raise ValueError(f'"projects" needs full paths, as in "C:\\\\project": {{"python": ...}}. See: {project}')
        key = project_key(Path(project))
        if key in environments:
            raise ValueError(f"this project appears twice: {project}")
        environments[key] = Path(python)
    return environments
