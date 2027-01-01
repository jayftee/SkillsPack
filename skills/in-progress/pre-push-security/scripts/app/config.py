"""Read tools.json, the only place for versions, addresses and checksums."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Any

CONFIG_ROOT = Path(__file__).resolve().parent.parent / "config"
PINS = ("version", "url", "sha256", "package")


@dataclass(frozen=True)
class Component:
    """One folder to install: a single tool, or all the tools that share a Python environment."""

    name: str
    folder: str
    tools: Mapping[str, dict[str, Any]]


def load_config() -> dict[str, Any]:
    """Return the content of tools.json."""
    config: dict[str, Any] = json.loads((CONFIG_ROOT / "tools.json").read_text(encoding="utf-8"))
    return config


def load_tools() -> dict[str, dict[str, Any]]:
    """Return the settings of every tool, by name."""
    tools: dict[str, dict[str, Any]] = load_config()["tools"]
    return tools


def load_components(blocked_tools: Collection[str]) -> list[Component]:
    """Return what the Python code installs, which is everything allowed except Python itself."""
    config = load_config()
    tools = {name: tool for name, tool in config["tools"].items() if name not in {"python", *blocked_tools}}
    components = []
    for environment, settings in config["environments"].items():
        members = {name: tool for name, tool in tools.items() if tool.get("lock_file") == settings["lock_file"]}
        if members:
            components.append(Component(environment, environment, members))
    others = {name: tool for name, tool in tools.items() if tool["kind"] != "pip"}
    return components + [Component(name, tool["folder"], {name: tool}) for name, tool in others.items()]


def lock_file(tool: Mapping[str, Any]) -> Path:
    """Return the file that pins the packages a tool needs."""
    return CONFIG_ROOT / str(tool["lock_file"])


def pins_of(tool: Mapping[str, Any]) -> str:
    """Return a digest that changes when a tool must be installed again, even if its own version stays the same."""
    parts = [str(tool.get(key, "")) for key in PINS]
    if "lock_file" in tool:
        parts.append(lock_file(tool).read_text(encoding="utf-8"))
    if tool["kind"] == "pip":
        parts.append(load_tools()["python"]["version"])
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()
