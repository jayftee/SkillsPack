from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import re

from tests.helpers import REAL_PRIVATE_FOLDER, GitRepository

CONFIG_ROOT = Path(__file__).resolve().parent.parent / "config"


def test_repository_helper_keeps_deleted_files_in_history(make_repository: Callable[[str], GitRepository]) -> None:
    repository = make_repository("my project")
    first = repository.commit({"src/app.py": "print('hello')\n"})
    repository.commit({"src/app.py": None})

    assert " " in str(repository.path)
    assert not (repository.path / "src/app.py").exists()
    assert repository.git("show", f"{first}:src/app.py") == "print('hello')"


def test_private_folder_is_temporary(private_folder: Path, tmp_path: Path) -> None:
    assert private_folder.is_relative_to(tmp_path)
    assert private_folder != REAL_PRIVATE_FOLDER


def test_lock_files_match_tools_json() -> None:
    tools = json.loads((CONFIG_ROOT / "tools.json").read_text(encoding="utf-8"))["tools"]
    for tool in tools.values():
        if tool["kind"] == "pip":
            lock = (CONFIG_ROOT / tool["lock_file"]).read_text(encoding="utf-8")
            assert re.search(rf"^{re.escape(tool['package'])}=={re.escape(tool['version'])} ", lock, re.MULTILINE)


def test_cdxgen_lock_file_matches_tools_json() -> None:
    tool = json.loads((CONFIG_ROOT / "tools.json").read_text(encoding="utf-8"))["tools"]["cdxgen"]
    entries = json.loads((CONFIG_ROOT / tool["lock_file"]).read_text(encoding="utf-8"))["packages"]
    wanted = [tool["package"], *tool["optional_packages"].split()]

    assert set(entries[""]["dependencies"]) == set(wanted)
    assert all("optional" not in entries[f"node_modules/{name}"] for name in wanted)
    assert entries[f"node_modules/{tool['package']}"]["version"] == tool["version"]
    assert entries[f"node_modules/{tool['package']}"]["resolved"] == tool["url"]
    assert all(entry["integrity"] for path, entry in entries.items() if path)
