"""Remember what is installed, in state.json, and find out what has changed since."""

from __future__ import annotations

from enum import StrEnum
import json
from pathlib import Path
from typing import Any

from app.config import Component, load_components, load_tools, pins_of
from app.integrity import find_damage, record
from app.settings import Settings

PROGRAM_OF_KIND = {"dotnet-tool": "dotnet", "npm": "node"}
"""The program from this computer that each kind of tool needs to run."""


class Condition(StrEnum):
    """Whether a tool can be used. run.sh reads these words from the output of "status"."""

    INSTALLED = "installed"
    MISSING = "missing"
    OUTDATED = "outdated"
    DAMAGED = "damaged"
    BLOCKED = "blocked"


class State:
    """The content of state.json. Other parts of the file are kept as they are."""

    def __init__(self, private: Path) -> None:
        """Read the file. A damaged one counts as empty, so that setup installs everything again."""
        self.private = private
        self.file = private / "state.json"
        try:
            content = json.loads(self.file.read_text(encoding="utf-8"))
        except OSError, ValueError:
            content = {}
        self.content: dict[str, Any] = content if isinstance(content, dict) else {}

    @property
    def programs(self) -> dict[str, str]:
        """The full paths of .NET and Node.js, which are not ours."""
        programs: dict[str, str] = self.content.setdefault("programs", {})
        return programs

    @property
    def tools(self) -> dict[str, dict[str, str]]:
        """The version, full path and pins of each installed tool."""
        tools: dict[str, dict[str, str]] = self.content.setdefault("tools", {})
        return tools

    def manifest(self, name: str) -> Path:
        """Return the file that lists the files of a component."""
        return self.private / "manifests" / f"{name}.json"

    def add(self, component: Component) -> None:
        """Record that a component is installed."""
        folder = self.private / component.folder
        record(folder, self.manifest(component.name))
        for name, tool in component.tools.items():
            path = folder / tool.get("executable", "")
            self.tools[name] = {"version": tool["version"], "path": str(path), "pins": pins_of(tool)}

    def forget(self, component: Component) -> None:
        """Record that a component is not installed."""
        self.manifest(component.name).unlink(missing_ok=True)
        for name in component.tools:
            self.tools.pop(name, None)

    def conditions(self, component: Component) -> dict[str, tuple[Condition, str]]:
        """Return the condition of each tool of a component, with the reason if it cannot be used."""
        damage = find_damage(self.private / component.folder, self.manifest(component.name))
        conditions = {}
        for name, tool in component.tools.items():
            known = self.tools.get(name, {})
            program = PROGRAM_OF_KIND.get(tool["kind"])
            if not known:
                conditions[name] = (Condition.MISSING, "")
            elif known.get("pins") != pins_of(tool):
                conditions[name] = (Condition.OUTDATED, f"{known.get('version')} was installed for an earlier version")
            elif damage:
                conditions[name] = (Condition.DAMAGED, damage)
            elif program and not Path(self.programs.get(program, "missing")).is_file():
                conditions[name] = (Condition.DAMAGED, f"{program} is no longer where it was")
            else:
                conditions[name] = (Condition.INSTALLED, "")
        return conditions

    def save(self) -> None:
        """Write the file in one step, so that an interruption cannot damage it."""
        draft = self.file.with_suffix(".tmp")
        draft.write_text(json.dumps(self.content, indent=2) + "\n", encoding="utf-8")
        draft.replace(self.file)


def check_installation(settings: Settings, private: Path) -> dict[str, tuple[Condition, str]]:
    """Return the condition of every tool. Call this at the start of each run, before relying on any of them."""
    state = State(private)
    damage = find_damage(private / "python", state.manifest("python"))
    found = {"python": (Condition.DAMAGED if damage else Condition.INSTALLED, damage)}
    for component in load_components(settings.blocked_tools):
        found |= state.conditions(component)
    return {name: found.get(name, (Condition.BLOCKED, "")) for name in load_tools()}
