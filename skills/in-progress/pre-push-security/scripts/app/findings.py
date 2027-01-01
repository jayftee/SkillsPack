"""What a scanner found, in the same form for every tool."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import InitVar, dataclass, replace
from enum import IntEnum
import hashlib
import re

from app.redaction import find_secrets, redact
from app.topics import TOPIC_OF


class Severity(IntEnum):
    """How serious a finding is. CONTEXT.md section 8 says which ones block a push."""

    LOW = 1
    MEDIUM = 2
    HIGH = 3
    CRITICAL = 4


SEVERITIES: dict[str, dict[str, Severity]] = {
    # A secret has no grade: each one must be revoked.
    "gitleaks": {"": Severity.CRITICAL},
    "secrets": {"": Severity.CRITICAL},
    "bandit": {"high": Severity.HIGH, "medium": Severity.MEDIUM, "low": Severity.LOW},
    # Ruff calls everything an error. Bandit checks the same rules and grades them, and its grade wins if it is higher.
    "ruff": {"error": Severity.MEDIUM, "warning": Severity.LOW},
    "devskim": {
        "critical": Severity.CRITICAL,
        "important": Severity.HIGH,
        "moderate": Severity.MEDIUM,
        "bestpractice": Severity.LOW,
        "manualreview": Severity.LOW,
    },
    "semgrep": {
        "critical": Severity.CRITICAL,
        "high": Severity.HIGH,
        "error": Severity.HIGH,
        "medium": Severity.MEDIUM,
        "warning": Severity.MEDIUM,
        "low": Severity.LOW,
        "info": Severity.LOW,
    },
    # Every security rule is a warning by default, including SQL injection, so a warning must block.
    "dotnet-analyzers": {"error": Severity.HIGH, "warning": Severity.HIGH, "note": Severity.LOW},
    "nuget": {
        "critical": Severity.CRITICAL,
        "high": Severity.HIGH,
        "moderate": Severity.MEDIUM,
        "low": Severity.LOW,
    },
    # pip-audit gives no grade.
    "pip-audit": {"": Severity.HIGH},
    "dep-scan": {
        "critical": Severity.CRITICAL,
        "high": Severity.HIGH,
        "medium": Severity.MEDIUM,
        "low": Severity.LOW,
    },
}
"""The severity of each tool's own words, in lower case. Any other word counts as high, so that it is not missed."""


RANKS = ("bandit", "dotnet-analyzers", "ruff", "semgrep", "devskim", "dep-scan")
"""The tools whose findings are merged, from the one that understands the code best."""

SECRET_TOOLS = {"gitleaks", "secrets"}
REVOKE_FIRST = (
    "Revoke this secret first, where it was created: removing it from the code is not enough. Then load the new one "
    "from outside the repository. If a commit that is not pushed yet contains it, rewrite that commit."
)


def severity_of(tool: str, word: str = "") -> Severity:
    """Translate a tool's own severity."""
    return SEVERITIES[tool].get(word.lower(), Severity.HIGH)


@dataclass(frozen=True)
class Spot:
    """Where a secret is in its line. It tells whether two tools found the same one."""

    commit: str
    """Empty for a file on disk."""
    first: int
    last: int


@dataclass(frozen=True, kw_only=True)
class Finding:
    """One problem. Secrets are hidden when it is created, so no finding ever holds one."""

    tools: tuple[str, ...]
    """One tool, or several after merging."""
    rule: str
    """The tool's rule. For a package, the advisory and the package name, so that two packages are not merged."""
    severity: Severity
    file: str
    """Relative to the repository. See relative_path()."""
    line: int = 0
    """Zero when the finding concerns a whole file or a package."""
    lines: tuple[int, int] = (0, 0)
    """The first and last line of the whole statement, if the tool tells. Used to merge duplicates."""
    message: str
    advice: str = ""
    usage: str = ""
    """For a package, whether the code uses it, if the tool can tell. This never changes the severity."""
    fingerprint: str = ""
    """Stays the same when the code moves to another line. merge_findings() tells identical lines apart."""
    secret: bool = False
    """Whether it reveals a secret, which cannot be accepted. Always true for the tools that only look for secrets."""
    accepted_in_code: bool = False
    """Whether a noqa comment on its line names the rule. After merging, this counts for every tool."""
    spot: Spot | None = None
    """Only for the tools that search for secrets. It is not in the report, because it shows how long the secret is."""
    code: InitVar[str] = ""
    """The line of code, used for the fingerprint and to find secrets in the message. It is not kept."""

    def __post_init__(self, code: str) -> None:
        """Hide secrets and calculate the fingerprint."""
        known = find_secrets(code)
        object.__setattr__(self, "secret", self.secret or not SECRET_TOOLS.isdisjoint(self.tools))
        object.__setattr__(self, "message", redact(self.message, known))
        object.__setattr__(self, "advice", redact(self.advice, known))
        if not self.fingerprint:
            # Without redaction, the fingerprint of a short password could be used to guess it.
            line = " ".join(redact(code, known).split())
            object.__setattr__(self, "fingerprint", _digest(self.shared_rule, self.file, line))

    @property
    def shared_rule(self) -> str:
        """The topic of the rule, or the name that Ruff and Bandit have in common: Ruff's S324 is Bandit's B324."""
        rule = re.sub(r"^S(?=\d+$)", "B", self.rule) if "ruff" in self.tools else self.rule
        if "semgrep" in self.tools and self.rule.rpartition(".")[2] in TOPIC_OF:
            return TOPIC_OF[self.rule.rpartition(".")[2]]
        return TOPIC_OF.get(rule, rule)

    @property
    def rank(self) -> int:
        """The place of the tool in RANKS. The lowest one gives its name and its line to a merged finding."""
        return min((RANKS.index(tool) for tool in self.tools if tool in RANKS), default=len(RANKS))


def _digest(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:32]


def merge_findings(findings: Iterable[Finding]) -> list[Finding]:
    """Merge duplicates, give each finding a fingerprint of its own, and put the most serious first."""
    merged: dict[tuple[str, int, str], Finding] = {}
    for finding in _align_lines(_leave_out_repeated_secrets(list(findings))):
        key = (finding.file, finding.line, finding.shared_rule)
        merged[key] = _merge(merged[key], finding) if key in merged else finding

    seen: Counter[str] = Counter()
    result = []
    for _, finding in sorted(merged.items(), key=lambda item: item[0]):
        number = seen[finding.fingerprint]
        seen[finding.fingerprint] += 1
        # The same line can appear twice in a file. Accepting one must not accept the other.
        result.append(
            replace(finding, fingerprint=_digest(finding.fingerprint, str(number)), code="") if number else finding
        )
    return sorted(result, key=lambda finding: -finding.severity)


def _leave_out_repeated_secrets(findings: list[Finding]) -> list[Finding]:
    """Leave out what our own search found if Gitleaks found the same secret, which it describes better.

    The place in the line decides. Another secret in the same line must stay: accepting the first would hide it.
    """
    known = defaultdict(list)
    for finding in findings:
        if finding.tools == ("gitleaks",) and finding.spot:
            known[finding.file, finding.line, finding.spot.commit].append(finding.spot)

    def is_repeated(finding: Finding) -> bool:
        spot = finding.spot
        if finding.tools != ("secrets",) or spot is None:
            return False
        others = known[finding.file, finding.line, spot.commit]
        return any(other.first < spot.last and spot.first < other.last for other in others)

    return [finding for finding in findings if not is_repeated(finding)]


def _align_lines(findings: list[Finding]) -> Iterator[Finding]:
    """Give the findings of several tools the same line when they are about the same statement.

    For a call that takes several lines, Ruff usually names the first one, and Bandit the one with the bad argument. A tool
    that knows where the statement starts and ends decides, and the earliest one in RANKS if there are several.
    """
    places = defaultdict(set)
    exact = defaultdict(set)
    statements = defaultdict(list)
    for item in findings:
        places[item.file, item.shared_rule, item.line].add(item.rank)
        if item.lines[0]:
            exact[item.file, item.shared_rule, item.line].add(item.rank)
            statements[item.file, item.shared_rule].append(item)
    used = set()
    for item in findings:
        # A finding that already matches such a tool on its own line stays there.
        if min(exact[item.file, item.shared_rule, item.line], default=item.rank) >= item.rank:
            around = [
                other
                for other in statements[item.file, item.shared_rule]
                if other.rank < item.rank
                and other.lines[0] <= item.line <= other.lines[1]
                # A statement is not available for two findings of the same tool, or if that tool names its line too.
                and item.rank not in places[other.file, other.shared_rule, other.line]
                and (item.rank, id(other)) not in used
            ]
            if around:
                other = min(around, key=lambda other: (other.rank, other.lines[1] - other.lines[0]))
                used.add((item.rank, id(other)))
                yield replace(item, line=other.line, fingerprint=other.fingerprint, code="")
                continue
        yield item


def _merge(first: Finding, second: Finding) -> Finding:
    best, other = sorted((first, second), key=lambda finding: (-finding.severity, finding.rank))
    tools = tuple(sorted({*first.tools, *second.tools}))
    secret = first.secret or second.secret
    advice, usage = best.advice or other.advice, best.usage or other.usage
    in_code = first.accepted_in_code or second.accepted_in_code
    return replace(best, tools=tools, advice=advice, usage=usage, secret=secret, accepted_in_code=in_code, code="")
