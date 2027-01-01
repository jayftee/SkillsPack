"""Hide secrets in text that other programs wrote, before it is stored, printed or given to the AI.

This recognises what usually surrounds a secret, such as "password =", and the shape of well-known tokens. Redacting too
much is fine, and missing a secret is not, so the patterns are broad. It does not replace the search for secrets.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator
import json
import re
from typing import Any

HIDDEN = "***"
SHORTEST = 4
"""Shorter values are hidden where they are found, but not searched for elsewhere: they would match ordinary words."""
ORDINARY = {"true", "false", "none", "null", "self", "string"}
PLACES = {"filename", "file", "File", "path", "uri", "check_id", "rule_id", "ruleId", "RuleID", "id"}
"""JSON names whose values must stay usable, even if the password is a word that appears in them."""

_NAME = (
    r"(?:pass(?:word|wd|phrase)|pwd|secret|token|credential|connection[_-]?string"
    r"|(?:api|access|account|private|shared|encryption)[_-]?key)[\w-]{0,40}"
)
# name = value, "name": value, name: type = value, name == value, <name>value</name>, "name" value="value"
_ASSIGNED = (
    r"""(?:\\*["'\])]*\s*(?::\s*[\w.\[\]| ]{1,40}?\s*)?(?:=>|:=|[=!]=|=|:)"""
    r"""|\\*["']\s+value\s*=|>(?=[^<\n]+</))"""
)
# get("name", "value") and set_name("value")
_ARGUMENT = r"""(?:\\*["']\s*,|\()"""
# Python and C# prefixes, such as b"" and @"", and quotes that are escaped inside other text.
_OPENING = r"[\s(\[{]*[@$A-Za-z]{0,3}\\*"
# An unclosed quote counts until the end of the line, because tools shorten the code that they show.
_QUOTED = (
    r'(?:"{3}([\s\S]*?)(?:"{3}|\Z)'
    r"|'{3}([\s\S]*?)(?:'{3}|\Z)"
    r'|"((?:\\.|""|[^"\\\n])*)'
    r"|'((?:\\.|''|[^'\\\n])*))"
)

_PATTERNS = [
    re.compile(pattern)
    for pattern in (
        r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY(?: BLOCK)?-----|\Z)",
        r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
        r"\b(?:gh[pousr]_|github_pat_|glpat-)[\w-]{20,}",
        r"\bxox[a-z]-[\w-]{10,}",
        r"\b[rs]k_(?:live|test)_\w{10,}",
        r"\bsk-[\w-]{20,}",
        r"\bAIza[\w-]{30,}",
        r"\bnpm_\w{30,}",
        r"\bpypi-AgE[\w-]{20,}",
        r"\boy2[a-z0-9]{43}\b",
        r"\beyJ[\w-]+\.[\w-]+\.[\w-]*",
        r"://([^/\s@\"']+)@",
        r"(?i:\b(?:bearer|basic))\s+(?=[\w.~+/=-]*\d)([\w.~+/=-]{8,})",
        rf"(?i:{_NAME}{_ASSIGNED}){_OPENING}{_QUOTED}",
        rf"(?i:{_NAME}{_ARGUMENT}){_OPENING}{_QUOTED}",
        rf"(?i:{_NAME}{_ASSIGNED})\s*([^\s\"'`;<]+)",
        rf"(?i:--[\w-]{{0,40}}{_NAME})\s+([^\s\"']+)",
    )
]
_NAME_PATTERN = re.compile(_NAME, re.IGNORECASE)


def _secret_group(match: re.Match[str]) -> int:
    """Return the group that holds the secret. Without groups, the whole match is the secret."""
    return match.lastindex or 0


def find_secrets(text: str) -> set[str]:
    """Return the values that look like secrets and are long enough to be searched for elsewhere."""
    values = {match[_secret_group(match)] for pattern in _PATTERNS for match in pattern.finditer(text)}
    return {value for value in values if _searchable(value)}


def _searchable(value: str) -> bool:
    return len(value.strip("* ")) >= SHORTEST and value.lower() not in ORDINARY


def redact(text: str, known: Collection[str] = ()) -> str:
    """Hide what looks like a secret, and every known one."""

    def hide(match: re.Match[str]) -> str:
        start, end = (position - match.start() for position in match.span(_secret_group(match)))
        return f"{match[0][:start]}{HIDDEN}{match[0][end:]}" if end > start else match[0]

    if known:
        # Longest first, so that a secret which starts with another one is hidden whole.
        text = re.sub("|".join(re.escape(value) for value in sorted(known, key=len, reverse=True)), HIDDEN, text)
    for pattern in _PATTERNS:
        text = pattern.sub(hide, text)
    return text


def redact_output(text: str) -> str:
    """Hide the secrets in a tool's output. JSON stays valid, and a secret found anywhere in it is hidden everywhere."""
    try:
        content = json.loads(text)
    except ValueError:
        return redact(text, find_secrets(text))
    known = {value for name, string in _strings(content) for value in _secrets_of(name, string)}
    return json.dumps(_redact_json(content, known), ensure_ascii=False)


def _strings(content: Any, name: str = "") -> Iterator[tuple[str, str]]:
    """Return every string of a JSON document, with the name it is stored under."""
    if isinstance(content, str):
        yield name, content
    elif isinstance(content, list):
        for item in content:
            yield from _strings(item, name)
    elif isinstance(content, dict):
        for key, value in content.items():
            yield from _strings(value, key)


def _secrets_of(name: str, string: str) -> set[str]:
    return find_secrets(string) | ({string} if _NAME_PATTERN.search(name) and _searchable(string) else set())


def _redact_json(content: Any, known: Collection[str], name: str = "") -> Any:
    if isinstance(content, str):
        if name in PLACES:
            return redact(content)
        return HIDDEN if content and _NAME_PATTERN.search(name) else redact(content, known)
    if isinstance(content, list):
        return [_redact_json(item, known, name) for item in content]
    if isinstance(content, dict):
        return {redact(key, known): _redact_json(value, known, key) for key, value in content.items()}
    return content
