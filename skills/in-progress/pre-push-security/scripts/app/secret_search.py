"""Our own search for secrets, beside Gitleaks or in its place where it is blocked.

Gitleaks knows more kinds of secret, but reports a password only if it looks random. This search finds ordinary ones too.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
import re

from app.allowed import Allowed, Candidate, describe_settings, find_settings
from app.context import Context, Result
from app.csharp import is_test_project
from app.files import find_unreadable, name_files
from app.findings import REVOKE_FIRST, Finding, Spot, severity_of
from app.history import read_additions
from app.programs import ProgramTimeoutError
from app.python_code import is_test
from app.redaction import HIDDEN

IN_TESTS = (
    "AI assistants must ask before they open these files of tests. They have a password, probably invented, that "
    "Gitleaks does not report"
)
GAP = (
    "Gitleaks is blocked, so a smaller search is used. It recognises private keys, connection strings, passwords next to "
    "their name, and the tokens of AWS, Azure, Google, GitHub, GitLab, NuGet, PyPI, npm, Slack and Stripe"
)
BLOCK_SIZE = 1_000_000
OVERLAP = 4_000
"""Long enough for the start of a private key."""
NEARBY = 300
"""How far from a password the rest of a connection string is searched for."""
FEWEST_CHARACTERS = 4
"""A token made of fewer different characters, such as "xxxxxxxx", is not a real one."""

_NAME = (
    r"(?<![\w.-])(?![\w.-]*public)[\w.-]{0,80}"
    r"(?:password|passwd|passphrase|pwd|secret|token|(?:api|access|account|secret)[_-]?key)"
)


@dataclass(frozen=True)
class Rule:
    """One kind of secret. The first group of the pattern is the secret."""

    name: str
    title: str
    pattern: re.Pattern[str]
    password: bool = False
    """A person chose it, so it can be almost anything. Ordinary words are left out."""
    nearby: re.Pattern[str] | None = None
    """What must be close to it."""
    settings_only: bool = False
    """Only for files without code. In code, a value without quotes is a variable or a function."""


@dataclass(frozen=True)
class Secret:
    """A secret, and where it is."""

    rule: Rule
    line: int
    code: str
    """The line, with its secrets hidden."""
    columns: tuple[int, int]
    """Where the secret starts and ends in its line."""


def _rule(name: str, title: str, pattern: str, **options: bool | re.Pattern[str]) -> Rule:
    return Rule(name, title, re.compile(pattern), **options)  # type: ignore[arg-type]


RULES = (
    # The header alone is often found in code that reads keys, so something like a key must follow it.
    _rule(
        "private-key",
        "private key",
        r"(-----BEGIN (?:[A-Z0-9]{1,20} ){0,3}PRIVATE KEY(?: BLOCK)?-----(?:(?!-----)[\s\S]){0,400}?[A-Za-z0-9+/=]{40})",
    ),
    _rule("aws-access-key", "AWS access key", r"(?<![A-Za-z0-9])((?:AKIA|ASIA)[A-Z2-7]{16})(?![A-Za-z0-9])"),
    _rule(
        "aws-secret-key",
        "AWS secret key",
        r"(?i:aws.{0,20}?(?:secret|key)[\w-]{0,20})[\"'\]]{0,2}\s{0,5}[:=]\s{0,5}[\"']?([A-Za-z0-9/+]{40})(?![A-Za-z0-9/+=])",
    ),
    _rule("azure-key", "Azure access key", r"(?i:\b(?:Account|SharedAccess)Key=)([A-Za-z0-9+/]{43,86}={1,2})"),
    _rule("azure-client-secret", "Azure client secret", r"(?<![\w.~-])([\w.~-]{3}[78]Q~[\w.~-]{31,34})(?![\w.~-])"),
    _rule("azure-sas", "Azure signed address", r"[?&;]sig=([A-Za-z0-9%+/]{40,}(?:%3[Dd]|=))"),
    _rule("google-api-key", "Google API key", r"(?<![\w-])(AIza[\w-]{35})(?![\w-])"),
    _rule("google-client-secret", "Google client secret", r"(?<![\w-])(GOCSPX-[\w-]{28})(?![\w-])"),
    _rule("github-token", "GitHub token", r"(?<![A-Za-z0-9])(gh[pousr]_[A-Za-z0-9]{36,255}|github_pat_\w{60,255})"),
    _rule("gitlab-token", "GitLab token", r"(?<![\w-])(glpat-[\w-]{20,})"),
    _rule("nuget-key", "NuGet key", r"(?<![A-Za-z0-9])(oy2[a-z0-9]{43})(?![A-Za-z0-9])"),
    _rule("pypi-token", "PyPI token", r"(?<![\w-])(pypi-AgE[\w-]{50,})"),
    _rule("npm-token", "npm token", r"(?<![A-Za-z0-9])(npm_[A-Za-z0-9]{36})(?![A-Za-z0-9])"),
    _rule("slack-token", "Slack token", r"(?<![A-Za-z0-9])(xox[abeoprs]-[A-Za-z0-9-]{20,})"),
    _rule("stripe-key", "Stripe key", r"(?<![A-Za-z0-9])([rs]k_live_[A-Za-z0-9]{20,})"),
    _rule(
        "connection-string",
        "password in a connection string",
        r"(?i:\b(?:password|pwd)\s{0,3}=\s{0,3})([^\s;\"'<>]{1,200})",
        password=True,
        nearby=re.compile(
            r"(?i)\b(?:server|data source|host|user id|uid|username|initial catalog|database)\s{0,3}=[^;=]+;|;\s{0,3}(?:server|data source|host|user id|uid|username|initial catalog|database)\s{0,3}="
        ),
    ),
    _rule(
        "address-with-password",
        "password in an address",
        r"(?<![A-Za-z0-9])[A-Za-z][A-Za-z0-9+.-]{1,20}://[^\s:/@\"'<>]{0,100}:([^\s/@\"'<>]{1,200})@[\w\[{$-]",
        password=True,
    ),
    # name = "value", "name": "value", name: str = "value", ["name"] = "value", name { get; } = "value", value="value"
    _rule(
        "password",
        "password or token",
        rf"(?i:{_NAME})[\"']?\]?\s{{0,20}}(?:\{{[^}}\n]{{0,40}}\}}\s{{0,20}}|:\s{{0,20}}[\w.| ]{{1,40}}?\s{{0,20}}(?==)|value\s{{0,5}}(?==))?"
        r"(?:=>|:=|={1,3}|:)\s{0,20}[@$A-Za-z]{0,2}[\"']([^\"'\s]{8,200})[\"']",
        password=True,
    ),
    _rule(
        "password",
        "password or token",
        rf"(?im:^[ \t]{{0,40}}(?:export[ \t]+|-[ \t]+)?{_NAME})[ \t]{{0,20}}[:=][ \t]{{0,20}}([^\s\"'#]{{8,200}})(?=\s|\Z)",
        password=True,
        settings_only=True,
    ),
)

SETTINGS_FILES = {".ini", ".cfg", ".conf", ".properties", ".yml", ".yaml", ".env"}
_PLACEHOLDER = re.compile(
    r"example|change[_-]?(?:me|it|this)|place[_-]?holder|dummy|redacted|x{5}|\*{3}|\.{3}|insert[_-]|replace[_-]|<[\w .-]+>"
    r"|your[_-]|^your|^(?:my|the|some|a|fake|test)?[_-]?(?:password|passwd|pwd|pass|secret|token|key|test|none|null)\d{0,3}$"
    # Values that are filled in later: ${NAME}, $(NAME), {name}, %(name)s, %NAME%, $NAME
    r"|\$\{|\$\(|\{[\w.:\[\]()]*\}|%\(|^%s$|^%\w+%$|^\$\w+$",
    re.IGNORECASE,
)
_NAME_LIKE = re.compile(r"(?:[A-Za-z]+\d?|\d{1,2})?(?:[_./:#-]+(?:[A-Za-z]+\d?|\d{1,2})?)+")
"""Several words, such as "reset_password_form2": the name of something."""
_LETTERS = re.compile(r"[A-Za-z]+")


def search_with_own_rules(context: Context) -> Result:
    """Search what the commits add if there are any, or else the files."""
    alone = "gitleaks" in context.settings.blocked_tools
    findings: list[Finding] = []
    in_tests: list[str] = []
    gaps = [GAP] if alone else []
    with find_settings(context) as folders:
        versions = [Allowed(folder) for folder in folders]
        notes = list(describe_settings(context, folders)) if alone else []
        try:
            for content, file, line, commit in _read_parts(context):
                context.time_left()
                for secret in find_secrets_in(content, file, line, commit, versions):
                    if not alone and secret.rule.name == "password" and _belongs_to_tests(file):
                        in_tests.append(file)
                    else:
                        findings.append(_report(secret, file, commit))
        except ProgramTimeoutError:
            if alone:
                raise
            gaps.append("our own search for passwords took too long and was stopped. Gitleaks searched everything")
    notes += name_files(IN_TESTS, list(dict.fromkeys(in_tests)))
    # Gitleaks reports these files too.
    target = context.subject.target
    problems = tuple(find_unreadable(target.folder, target.files)) if alone else ()
    return Result(tuple(findings), problems=problems, gaps=tuple(gaps), notes=tuple(notes))


def _read_parts(context: Context) -> Iterator[tuple[bytes, str, int, str]]:
    """Return each text to search, with its file, its first line and its commit."""
    target = context.subject.target
    if context.subject.commits:
        for addition in read_additions(context):
            yield addition.content, addition.file, addition.line, addition.commit
        return
    for name in target.files:
        context.time_left()
        try:
            yield (target.folder / name).read_bytes(), name, 1, ""
        except OSError:
            continue  # find_unreadable() reports it.


def _belongs_to_tests(file: str) -> bool:
    """Whether invented passwords are normal in a file. For C#, only the folders count."""
    return is_test(file) or is_test_project(str(PurePosixPath(file).with_name("x")))


def _report(secret: Secret, file: str, commit: str) -> Finding:
    return Finding(
        tools=("secrets",),
        rule=secret.rule.name,
        severity=severity_of("secrets"),
        file=file,
        line=secret.line,
        message=f"Found: {secret.rule.title}{f', in commit {commit[:8]}' if commit else ''}",
        advice=REVOKE_FIRST,
        code=secret.code,
        spot=Spot(commit, *secret.columns),
    )


def find_secrets_in(
    content: bytes, file: str, first_line: int = 1, commit: str = "", versions: Sequence[Allowed] = ()
) -> Iterator[Secret]:
    """Return the secrets of a file, or of a part that starts at this line, unless every version of the settings allows it."""
    # Without its zeros, UTF-16 text can be read like any other. Windows PowerShell writes it by default.
    text = content.replace(b"\0", b"").decode("utf-8", "replace")
    path = PurePosixPath(file)
    is_settings = path.suffix.lower() in SETTINGS_FILES or path.name.lower().startswith(".env")
    rules = [rule for rule in RULES if is_settings or not rule.settings_only]
    # A large file is read in blocks that overlap. What is found twice has the same place.
    found: dict[tuple[int, int], Rule] = {}
    for start in range(0, max(len(text), 1), BLOCK_SIZE):
        block = text[max(start - OVERLAP, 0) : start + BLOCK_SIZE]
        for place, rule in _search(block, rules):
            first, last = (position + max(start - OVERLAP, 0) for position in place)
            found.setdefault((first, last), rule)
    line, position = first_line, 0
    for (first, last), rule in sorted(found.items(), key=lambda item: item[0]):
        line += text.count("\n", position, first)
        position = first
        start, end = _find_line(text, first)
        candidate = Candidate(file, line, commit, text[first:last], text[start:end])
        if not versions or not all(version.permits(candidate) for version in versions):
            yield Secret(rule, line, _hide(text, first, list(found)), (first - start, last - start))


def _find_line(text: str, position: int) -> tuple[int, int]:
    end = text.find("\n", position)
    return text.rfind("\n", 0, position) + 1, len(text) if end < 0 else end


def _search(text: str, rules: list[Rule]) -> Iterator[tuple[tuple[int, int], Rule]]:
    """Return the place of each secret. If several rules match the same text, the first one counts."""
    taken: list[tuple[int, int]] = []
    for rule in rules:
        for match in rule.pattern.finditer(text):
            first, last = match.span(1)
            if any(first < end and start < last for start, end in taken):
                continue
            around = text[max(first - NEARBY, 0) : last + NEARBY]
            if (rule.nearby and not rule.nearby.search(around)) or is_placeholder(match[1], rule):
                continue
            taken.append((first, last))
            yield (first, last), rule


def is_placeholder(value: str, rule: Rule) -> bool:
    """Whether a value is obviously not a secret."""
    if _PLACEHOLDER.search(value) or len(set(value)) < FEWEST_CHARACTERS:
        return True
    # Code is full of texts such as token = "Identifier". A connection string leaves no doubt.
    ordinary = rule.name == "password" and _LETTERS.fullmatch(value)
    return bool(ordinary or (rule.password and _NAME_LIKE.fullmatch(value)))


def _hide(text: str, position: int, places: list[tuple[int, int]]) -> str:
    """Return a line without its secrets. They must not count in a fingerprint, which could be used to guess them."""
    start, end = _find_line(text, position)
    parts = []
    for first, last in sorted(places):
        if first < end and last > start:
            parts += [text[start:first], HIDDEN]
            start = last
    return "".join([*parts, text[start:end]])
