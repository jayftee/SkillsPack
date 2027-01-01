"""Read .security-baseline.json, where a project accepts known findings for a limited time."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
import json
import re
from typing import Any

from app.errors import ExitCode, SkillError
from app.findings import Finding
from app.scope import Target
from app.settings import require_object, without_duplicates

BASELINE_FILE = ".security-baseline.json"
REQUIRED = {"fingerprint", "reason", "expires"}


@dataclass(frozen=True)
class Entry:
    """One accepted finding."""

    fingerprint: str
    reason: str
    expires: date
    """The last day on which the finding is accepted."""
    false_positive: bool = False
    """The tool is wrong. This is the only way to accept something reported as a secret."""

    def find_objection(self, finding: Finding, today: date) -> str:
        """Say why this entry does not accept the finding that it names. Empty if it does."""
        if finding.secret and not self.false_positive:
            return "a secret cannot be accepted: revoke it, or mark the entry as a false positive if it is not a secret"
        if today > self.expires:
            return f"it was accepted until {self.expires}, which has passed"
        return ""


@dataclass(frozen=True)
class Baseline:
    """The entries of one file, by fingerprint."""

    entries: Mapping[str, Entry] = field(default_factory=dict)


def load_baseline(target: Target) -> Baseline:
    """Read the file that belongs to the scanned files: in a push, the committed one and not the one on disk."""
    if BASELINE_FILE not in target.files:
        return Baseline()
    try:
        text = (target.folder / BASELINE_FILE).read_text(encoding="utf-8-sig")
        content = require_object(json.loads(text, object_pairs_hook=without_duplicates), "the file", {"accepted"})
        items = content.get("accepted")
        if not isinstance(items, list):
            raise ValueError('"accepted" must be a list')
        entries: dict[str, Entry] = {}
        for number, item in enumerate(items, 1):
            entry = _parse(item, f"entry {number}")
            if entry.fingerprint in entries:
                raise ValueError(f"entry {number} has the same fingerprint as another one")
            entries[entry.fingerprint] = entry
    except (OSError, ValueError) as error:
        raise SkillError(f"it is not valid, so nothing is accepted: {error}", ExitCode.INCOMPLETE) from error
    return Baseline(entries)


def _parse(item: object, title: str) -> Entry:
    values = require_object(item, title, REQUIRED | {"false_positive"})
    if missing := REQUIRED - values.keys():
        raise ValueError(f"{title} needs: {', '.join(sorted(missing))}")
    fingerprint, reason, false_positive = values["fingerprint"], values["reason"], values.get("false_positive", False)
    if not isinstance(fingerprint, str) or not re.fullmatch(r"[0-9a-f]{32}", fingerprint):
        raise ValueError(f"{title}: copy the fingerprint from the report")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError(f"{title} needs a reason")
    if not isinstance(false_positive, bool):
        raise ValueError(f'{title}: "false_positive" must be true or false')
    return Entry(fingerprint, reason.strip(), _parse_date(values["expires"], title), false_positive)


def _parse_date(value: Any, title: str) -> date:
    try:
        day = date.fromisoformat(value)
    except TypeError, ValueError:
        day = None
    # fromisoformat() also reads other forms, such as 20270131.
    if day is None or day.isoformat() != value:
        raise ValueError(f'{title}: "expires" must be a date such as 2027-01-31')
    return day
