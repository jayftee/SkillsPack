"""Tests of the documents: what they say about the tools must match what is installed, and their links must work."""

from __future__ import annotations

import json
from pathlib import Path
import re

from app.config import CONFIG_ROOT, load_components, load_tools
import pytest
from tests.helpers import SCRIPTS

SKILL = SCRIPTS.parent
REPOSITORY = SCRIPTS.parents[3]
DOCUMENTS = [*SKILL.glob("*.md"), REPOSITORY / "README.md"]
TITLES = {"gitleaks": "Gitleaks", "devskim": "DevSkim", "semgrep": "Semgrep", "semgrep-rules": "Semgrep rules"}
TITLES |= {"python": "Python", "ruff": "Ruff", "bandit": "Bandit"}


@pytest.mark.parametrize("name", load_tools())
def test_security_sheet_matches_the_installed_tools(name: str) -> None:
    sheet = (SKILL / "SECURITY-TEAM.md").read_text(encoding="utf-8")
    tool = load_tools()[name]

    title = TITLES.get(name, name)
    (row,) = [line for line in sheet.splitlines() if re.match(rf"\| {title} \| (commit|[\d.]+ \|)", line)]

    for key in ("version", "publisher", "license"):
        assert tool[key] in row
    if "sha256" in tool:
        assert f"`{tool['sha256']}`" in sheet
    elif tool["kind"] == "pip":
        lock = (CONFIG_ROOT / tool["lock_file"]).read_text(encoding="utf-8")
        entry = re.search(
            rf"^{tool['package']}=={re.escape(tool['version'])} .*\n(?:    --hash=.*\n)+", lock, re.MULTILINE
        )
        assert entry
        assert any(digest in sheet for digest in re.findall(r"sha256:(\w+)", entry[0]))
    elif tool["kind"] == "npm":
        packages = json.loads((CONFIG_ROOT / tool["lock_file"]).read_text(encoding="utf-8"))["packages"]
        assert packages[f"node_modules/{tool['package']}"]["integrity"].removeprefix("sha512-") in sheet


def test_security_sheet_counts_the_packages() -> None:
    sheet = (SKILL / "SECURITY-TEAM.md").read_text(encoding="utf-8")
    for component in load_components(()):
        lock = next(iter(component.tools.values())).get("lock_file", "")
        if lock.endswith(".txt"):
            count = len(re.findall(r"^[a-z0-9].*==", (CONFIG_ROOT / lock).read_text(encoding="utf-8"), re.MULTILINE))
            assert re.search(rf"{re.escape(lock)}\) \({count}\b", sheet)


@pytest.mark.parametrize("document", DOCUMENTS, ids=lambda document: document.name)
def test_links_lead_to_a_file(document: Path) -> None:
    for link in re.findall(r"\]\((\.[^)#]*)", document.read_text(encoding="utf-8")):
        assert (document.parent / link).exists(), link
