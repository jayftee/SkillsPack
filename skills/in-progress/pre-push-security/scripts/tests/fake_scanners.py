"""Small Python programs that stand in for the scanners, and helpers for the tests of a whole scan."""

from __future__ import annotations

from collections.abc import Callable
import io
import json
from pathlib import Path
import sys
from typing import Any

from app import cli
from app.context import Context, Result, parse_json
from app.files import relative_path
from app.findings import Finding, Severity
import pytest

SEARCH = """\
import json, pathlib, sys
word, code = sys.argv[1], int(sys.argv[2])
found = [
    {"file": str(file), "line": number, "code": line}
    for file in pathlib.Path().rglob("*.py")
    for number, line in enumerate(file.read_text(encoding="utf-8").splitlines(), 1)
    if word in line
]
print(json.dumps(found))
sys.exit(code if found else 0)
"""
"""A scanner that reports every line with a word, and ends with its own code for "found problems"."""


def searcher(word: str, severity: Severity = Severity.HIGH) -> Callable[[Context], Result]:
    """Return an adapter for the scanner above."""

    def adapter(context: Context) -> Result:
        result = context.run(["-c", SEARCH, word, "1"], codes=(0, 1))
        return Result(
            tuple(
                Finding(
                    tools=(context.check,),
                    rule=word,
                    severity=severity,
                    file=relative_path(item["file"], context.subject.target.folder),
                    line=item["line"],
                    message=f"Found: {item['code']}",
                    advice="Remove it",
                    code=item["code"],
                )
                for item in parse_json(result.stdout)
            )
        )

    return adapter


def program(script: str, *codes: int) -> Callable[[Context], Result]:
    """Return an adapter that starts a Python script and expects JSON."""

    def adapter(context: Context) -> Result:
        parse_json(context.run(["-c", script], codes=codes or (0,)).stdout)
        return Result()

    return adapter


def crash(_: Context) -> Result:
    raise KeyError("x")


def clean(_: Context) -> Result:
    return Result()


def report(private_folder: Path) -> dict[str, Any]:
    (file,) = (private_folder / "reports").iterdir()
    content: dict[str, Any] = json.loads(file.read_text(encoding="utf-8"))
    return content


def block(private_folder: Path, *tools: str) -> None:
    (private_folder / "settings.json").write_text(json.dumps({"blocked_tools": tools}), encoding="utf-8")


def push(monkeypatch: pytest.MonkeyPatch, *lines: str) -> int:
    content = io.TextIOWrapper(io.BytesIO("".join(f"{line}\n" for line in lines).encode()))
    monkeypatch.setattr(sys, "stdin", content)
    return cli.main(["hook", "origin", "https://host.invalid/x.git"])
