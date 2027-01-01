"""Record the files of an installed folder, and find out later whether any is missing or has another size.

This finds accidents, such as a file removed by an antivirus. It is not a defence against someone who can change the
files. Contents are not compared, because reading everything at each run would be slow.

run.sh also starts this file directly, to check the private Python before relying on it. So it must not import the rest
of the app.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys

IGNORED = "__pycache__"
ARGUMENTS = 4


def list_files(folder: Path) -> dict[str, int]:
    """Return the size of every file in a folder, without those that Python creates while it runs."""
    files = {}
    pending = [""]
    while pending:
        parent = pending.pop()
        with os.scandir(folder / parent) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    if entry.name != IGNORED:
                        pending.append(f"{parent}{entry.name}/")
                else:
                    files[f"{parent}{entry.name}"] = entry.stat(follow_symlinks=False).st_size
    return files


def record(folder: Path, manifest: Path) -> None:
    """Write down the files of a folder that has just been installed."""
    manifest.parent.mkdir(parents=True, exist_ok=True)
    draft = manifest.with_suffix(".tmp")
    draft.write_text(json.dumps(list_files(folder), indent=0), encoding="utf-8")
    draft.replace(manifest)


def find_damage(folder: Path, manifest: Path) -> str:
    """Describe what is wrong with a folder. The result is empty if nothing is. Added files do not count."""
    try:
        expected = json.loads(manifest.read_text(encoding="utf-8"))
        actual = list_files(folder)
    except OSError, ValueError:
        return "its folder or its list of files cannot be read"
    wrong = [name for name, size in expected.items() if actual.get(name) != size]
    return f"{len(wrong)} files missing or changed, such as {wrong[0]}" if wrong else ""


def main() -> int:
    """Run "record" or "check" with a folder and its list of files."""
    if len(sys.argv) != ARGUMENTS:
        return 2
    action, folder, manifest = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
    if action == "record":
        record(folder, manifest)
        return 0
    return 1 if find_damage(folder, manifest) else 0


if __name__ == "__main__":
    sys.exit(main())
