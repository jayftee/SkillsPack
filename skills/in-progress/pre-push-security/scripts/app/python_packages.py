"""Look for Python packages with known vulnerabilities, with pip-audit.

The packages are listed here, not by pip-audit: it can drop the ones of an included requirements file without a word, and
finds nothing wrong with a folder that does not exist. Nothing in the project's environment is started or changed.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from importlib.metadata import distributions
from pathlib import Path, PurePosixPath
import re
import tempfile
import tomllib
from typing import Any

from app.context import CheckError, Context, Result, join_results, parse_json
from app.files import name_files
from app.findings import Finding, severity_of
from app.python_code import is_test
from app.scope import Language, Project, Target
from app.settings import find_site_packages, private_folder

OPTIONS = ["--no-deps", "--disable-pip", "--format=json", "--desc=on", "--aliases=on", "--progress-spinner=off"]
ENVIRONMENT = {"PYTHONUTF8": "1"}
VERSION = re.compile(
    r"v?(\d+!)?\d+(\.\d+)*([-_.]?(a|b|c|rc|alpha|beta|pre|preview|post|rev|r|dev)[-_.]?\d*)*(-\d+)?", re.IGNORECASE
)
LONGEST_DESCRIPTION = 150
NOT_ON_PYPI = "not on PyPI, so nothing is known about their vulnerabilities"
DEVELOPMENT = {"dev", "develop", "development", "test", "tests", "testing", "lint", "typing", "doc", "docs"}
"""Words in the name of an extra or a requirements file that is only for developers."""


@dataclass(frozen=True, order=True)
class Package:
    """One version of a package."""

    name: str
    """In the form of canonical()."""
    version: str


@dataclass(frozen=True)
class Requirement:
    """A package that something needs."""

    name: str
    extras: frozenset[str] = frozenset()
    marker: str = ""
    """When it is needed, such as python_version < "3.9"."""
    version: str = ""
    """Empty unless it is the only version allowed."""
    hashed: bool = False


@dataclass
class Needs:
    """What a project says that it needs."""

    required: list[Requirement] = field(default_factory=list)
    optional: list[Requirement] = field(default_factory=list)
    """For extras. They may be missing from the environment."""
    development: list[Requirement] = field(default_factory=list)
    """For the developer only. They may be missing too."""
    files: dict[Package, str] = field(default_factory=dict)
    """The requirements file that pins each package."""
    unpinned: bool = False
    own_name: str = ""
    unknown: bool = False
    """Something could not be read, such as the dependencies in a setup.py."""


@dataclass(frozen=True)
class Answer:
    """What pip-audit says about one package."""

    vulnerabilities: tuple[Mapping[str, Any], ...] = ()
    unknown: bool = False
    """PyPI does not have it."""


@dataclass(frozen=True)
class Listed:
    """The packages of a project."""

    used: Mapping[Package, str]
    """Those that the project needs to run, directly or not, with the file that names them."""
    development: tuple[Package, ...] = ()
    """Those that only its developer needs, directly or not."""
    others: tuple[Package, ...] = ()
    """Also in its environment."""
    problems: tuple[str, ...] = ()
    gaps: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()


def check_python_packages(context: Context) -> Result:
    """Check the packages of each Python project."""
    results = []
    for project in _python_projects(context):
        if is_test(f"{project.folder}/x"):
            results.append(Result(notes=(f"{project.folder} is a project for tests, so its packages are not checked",)))
            continue
        try:
            results.append(_check_project(context, project))
        except CheckError as error:
            results.append(Result(problems=(f"{project.file or project.folder}: {error}",)))
    return join_results(results)


def _python_projects(context: Context) -> list[Project]:
    return [project for project in context.subject.projects if project.language is Language.PYTHON]


def _check_project(context: Context, project: Project) -> Result:
    listed = list_packages(context, project)
    answers = ask_pip_audit(context, [*listed.used, *listed.development, *listed.others])
    findings = [
        finding
        for package, answer in answers.items()
        if package in listed.used
        for finding in _findings(package, answer, listed.used[package])
    ]
    notes = (
        *_describe(f"needed only to develop {project.file or project.folder}", listed.development, answers),
        *_describe(f"not used by {project.file}", listed.others, answers),
    )
    unknown = sorted({package.name for package in listed.used if answers[package].unknown})
    gaps = (*name_files(NOT_ON_PYPI, unknown), *listed.gaps)
    return Result(tuple(findings), listed.problems, gaps, (*notes, *listed.notes))


def _describe(title: str, packages: Iterable[Package], answers: Mapping[Package, Answer]) -> Iterator[str]:
    """Return a note about the vulnerable ones among packages that do not block."""
    vulnerable = [
        f"{package.name} {package.version} ({', '.join(sorted({_identify(item) for item in vulnerabilities}))})"
        for package in sorted(packages)
        if (vulnerabilities := answers[package].vulnerabilities)
    ]
    if vulnerable:
        yield f"{title}, so this does not block: {'; '.join(vulnerable)}"


def list_packages(context: Context, project: Project) -> Listed:
    """List the packages of a project, from its environment or from its pinned requirements files."""
    needs = read_needs(context.subject.target, project)
    # Loose scripts beside real projects must not count the packages of those projects a second time.
    loose = not project.file and any(other.file for other in _python_projects(context))
    if not loose and (environment := find_environment(context, project)):
        return _list_environment(project, needs, environment)
    named = (*needs.required, *needs.optional, *needs.development)
    if not needs.unknown and not named:
        return Listed({}, notes=(f"{project.file or project.folder} names no packages, so none was checked",))
    pinned = {package.name for package in needs.files}
    everything = {requirement.name for requirement in named}
    if needs.unknown or needs.unpinned or everything - pinned:
        raise CheckError(
            "its packages are not all pinned, so the Python environment of the project is needed. "
            f'Choose it once with: run.sh set-python "<its folder>"{_describe_folder(project)}'
        )
    to_run = {(item.name, item.version) for item in (*needs.required, *needs.optional)}
    used = {package: file for package, file in needs.files.items() if (package.name, package.version) in to_run}
    gaps: tuple[str, ...] = ()
    if not all(requirement.hashed for requirement in needs.required if requirement.version):
        # With hashes, pip refuses a file that leaves out a package. Without them, nothing shows that it is complete.
        gaps = (f"only the packages named in {', '.join(sorted(set(used.values())))}, not what they need",)
    return Listed(used, tuple(needs.files.keys() - used.keys()), gaps=gaps)


def _describe_folder(project: Project) -> str:
    return "" if project.folder == "." else f' "{project.folder}"'


def find_environment(context: Context, project: Project) -> Path | None:
    """Return the environment chosen for the project, or for a folder above it in the repository."""
    repository = context.subject.repository
    for folder in (PurePosixPath(project.folder), *PurePosixPath(project.folder).parents):
        if environment := context.settings.environment_of(repository / folder):
            return environment
    return None


def _list_environment(project: Project, needs: Needs, environment: Path) -> Listed:
    folders = find_site_packages(environment)
    if not folders or not all(folder.is_dir() for folder in folders):
        raise CheckError(f'{environment} is not a Python environment any more. Choose another one with "set-python"')
    installed: dict[str, tuple[str, list[str]]] = {}
    for distribution in distributions(path=[str(folder) for folder in folders]):
        name = distribution.metadata["Name"]
        if not name or not distribution.version:
            raise CheckError(f"a package in {environment} is damaged: its name or version is missing")
        installed.setdefault(canonical(name), (distribution.version, distribution.requires or []))

    missing = sorted({item.name for item in needs.required if not item.marker} - installed.keys() - {needs.own_name})
    may_be_missing = {item.name for item in (*needs.optional, *needs.development)}
    absent = sorted(may_be_missing - installed.keys() - {needs.own_name})
    used = (
        set(installed)
        if needs.unknown or not project.file
        else _find_used((*needs.required, *needs.optional), installed)
    )
    development = _find_used(needs.development, installed) - used
    packages = [Package(name, version) for name, (version, _) in installed.items() if name != needs.own_name]
    return Listed(
        {package: project.file or project.folder for package in packages if package.name in used},
        tuple(package for package in packages if package.name in development),
        tuple(package for package in packages if package.name not in used | development),
        tuple(name_files(f"needed by {project.file}, but not installed in {environment}, so not checked", missing)),
        notes=tuple(name_files("optional and not installed, so not checked", absent)),
    )


def _find_used(needs: Iterable[Requirement], installed: Mapping[str, tuple[str, list[str]]]) -> set[str]:
    """Return the installed packages that these requirements need, directly or not."""
    found: set[tuple[str, str]] = set()
    waiting = [(item.name, extra) for item in needs for extra in ("", *item.extras)]
    while waiting:
        name, extra = waiting.pop()
        if (name, extra) in found or name not in installed:
            continue
        found.add((name, extra))
        for line in installed[name][1]:
            item = parse_requirement(line)
            if item is None:
                continue
            extras = {canonical(name) for name in re.findall(r"extra\s*==\s*[\"']([^\"']+)", item.marker)}
            if extra in extras if extras else not extra:
                waiting += [(item.name, other) for other in ("", *item.extras)]
    return {name for name, _ in found}


def ask_pip_audit(context: Context, packages: Iterable[Package]) -> dict[Package, Answer]:
    """Ask about exactly these packages. Only their names and versions are sent, to pypi.org."""
    answers = {}
    waiting = []
    for package in sorted(set(packages)):
        if VERSION.fullmatch(package.version.partition("+")[0]):
            waiting.append(package)
        else:
            answers[package] = Answer(unknown=True)  # pip-audit would refuse the whole list.
    while waiting:
        # pip-audit refuses two versions of one package, which a requirements file has for different Pythons.
        group = {package.name: package for package in waiting}
        waiting = [package for package in waiting if package not in group.values()]
        answers |= _ask(context, group)
    return answers


def _ask(context: Context, group: Mapping[str, Package]) -> Iterator[tuple[Package, Answer]]:
    with tempfile.TemporaryDirectory(prefix="pre-push-") as temporary:
        file = Path(temporary) / "packages.txt"
        # A build such as 2.0+cu118 is not on PyPI, but has the vulnerabilities of 2.0.
        lines = [f"{package.name}=={package.version.partition('+')[0]}\n" for package in group.values()]
        file.write_text("".join(lines), encoding="utf-8")
        cache = private_folder() / "cache/pip-audit"
        arguments = [f"--requirement={file}", f"--cache-dir={cache}", *OPTIONS]
        # It also ends with 1 when it fails.
        result = context.run(arguments, codes=(0, 1), folder=Path(temporary), environment=ENVIRONMENT)
    if not result.stdout.strip():
        reason = (result.stderr.strip().splitlines() or ["no reason given"])[-1]
        raise CheckError(f"pip-audit failed. It needs to reach pypi.org: {reason[:300]}")
    content = {canonical(item["name"]): item for item in parse_json(result.stdout)["dependencies"]}
    if lost := sorted(group.keys() - content.keys()):
        raise CheckError(f"pip-audit did not answer for {', '.join(lost)}")
    for name, package in group.items():
        item = content[name]
        yield package, Answer(tuple(item.get("vulns", ())), unknown="skip_reason" in item)


def _identify(vulnerability: Mapping[str, Any]) -> str:
    """Return one name for a vulnerability, which often has several."""
    names = [vulnerability["id"], *vulnerability["aliases"]]
    return str(min((name for name in names if name.startswith("CVE-")), default=vulnerability["id"]))


def _findings(package: Package, answer: Answer, file: str) -> Iterator[Finding]:
    for item in answer.vulnerabilities:
        text = " ".join(str(item.get("description") or "").split())
        text = text if len(text) <= LONGEST_DESCRIPTION else f"{text[:LONGEST_DESCRIPTION]}..."
        fixed = " or ".join(item["fix_versions"])
        yield Finding(
            tools=("pip-audit",),
            rule=f"{_identify(item)} {package.name}",
            severity=severity_of("pip-audit"),
            file=file,
            message=f"{package.name} {package.version} has a known vulnerability: {text}",
            advice=f"Upgrade {package.name} to {fixed} or later" if fixed else "No corrected version is known yet",
        )


def canonical(name: str) -> str:
    """Return the form in which all spellings of a package's name are equal."""
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_requirement(line: str) -> Requirement | None:
    """Read one requirement, such as "name[extra]==1.0; marker". Return nothing for an address or a folder."""
    text, _, marker = line.partition(";")
    text, *hashes = re.split(r"\s--hash[=\s]", text)
    marker, *more = re.split(r"\s--hash[=\s]", marker)
    match = re.fullmatch(r"([A-Za-z0-9](?:[\w.-]*[A-Za-z0-9])?)\s*(?:\[([^\]]*)\])?\s*(|[(<>=!~@].*)", text.strip())
    if not match:
        return None
    name, extras, rest = match.groups()
    exact = re.fullmatch(r"={2,3}\s*([^\s,*]+)", rest.strip("() "))
    return Requirement(
        canonical(name),
        frozenset(canonical(extra.strip()) for extra in (extras or "").split(",") if extra.strip()),
        marker.strip(),
        exact[1] if exact else "",
        bool(hashes or more),
    )


def read_needs(target: Target, project: Project) -> Needs:
    """Read what a project needs from its pyproject.toml and the requirements files beside it."""
    needs = Needs()
    folder = PurePosixPath(project.folder)
    beside = [file for file in target.files if PurePosixPath(file).parent == folder]
    names = {PurePosixPath(file).name.lower() for file in beside}
    if PurePosixPath(project.file).name.lower() == "pyproject.toml":
        _read_pyproject(target.folder / project.file, needs, others=names)
    elif "setup.py" in names:
        needs.unknown = True
    if project.file:
        for file in beside:
            if PurePosixPath(file).match("requirements*.txt", case_sensitive=False):
                _read_requirements(target, project, file, needs, set(), development=_is_for_development(file))
    return needs


def _read_pyproject(file: Path, needs: Needs, others: Collection[str]) -> None:
    try:
        content = tomllib.loads(file.read_text(encoding="utf-8"))
        project = content.get("project", {})
        extras = project.get("optional-dependencies", {})
        optional = [str(line) for name, lines in extras.items() if not _is_for_development(name) for line in lines]
        # Groups are never installed with the project. One can include another, which is read anyway.
        groups = [lines for name, lines in extras.items() if _is_for_development(name)]
        groups += content.get("dependency-groups", {}).values()
        development = [line for lines in groups for line in lines if isinstance(line, str)]
        required = [str(line) for line in project.get("dependencies", [])]
        needs.own_name = canonical(str(project.get("name", "")))
        elsewhere = "poetry" in content.get("tool", {}) or not {"setup.py", "setup.cfg"}.isdisjoint(others)
        needs.unknown = "dependencies" in project.get("dynamic", []) or ("project" not in content and elsewhere)
    except (OSError, ValueError, AttributeError, TypeError) as error:
        raise CheckError(f"it is not valid: {error}") from None
    kinds = ((required, needs.required), (optional, needs.optional), (development, needs.development))
    for lines, items in kinds:
        for line in lines:
            item = parse_requirement(line)
            needs.unknown |= item is None
            # An extra of the project itself, as in "my-project[dev]", is read anyway.
            if item and item.name != needs.own_name:
                items.append(item)


def _is_for_development(name: str) -> bool:
    """Tell whether the name of an extra or of a requirements file says that only developers need it."""
    return not DEVELOPMENT.isdisjoint(re.split(r"[^a-z]+", PurePosixPath(name).name.lower()))


def _is_project_itself(line: str, file: str, project: Project) -> bool:
    """Tell whether a requirement is the project, as in "-e ." or ".[dev]". Its pyproject.toml is read anyway."""
    path = re.sub(r"^(-e|--editable)[\s=]+|\[[^\]]*\]$", "", line).strip("\"'")
    if PurePosixPath(project.file).name.lower() != "pyproject.toml" or not re.fullmatch(r"\.{1,2}([/\\].*)?", path):
        return False
    return (_join(PurePosixPath(file).parent, path) or ".") == project.folder


def _read_requirements(  # noqa: PLR0913
    target: Target, project: Project, file: str, needs: Needs, seen: set[str], *, development: bool
) -> None:
    """Read a requirements file, and those that it includes."""
    if file in seen:
        return
    seen.add(file)
    for line in _requirement_lines(target.folder / file):
        item = parse_requirement(line)
        if include := re.match(r"(?:-r|--requirement)[\s=]*(.+)", line):
            other = _join(PurePosixPath(file).parent, include[1].strip())
            if other in target.files:
                # Those for development often include the normal ones.
                only = development and _is_for_development(other)
                _read_requirements(target, project, other, needs, seen, development=only)
            else:
                needs.unknown = True
        elif item:
            (needs.development if development else needs.required).append(item)
            needs.unpinned |= not item.version
            if item.version:
                needs.files[Package(item.name, item.version)] = file
        elif not line.startswith("-") or re.match(r"(-e|--editable)\b", line):
            needs.unknown |= not _is_project_itself(line, file, project)


def _requirement_lines(file: Path) -> Iterator[str]:
    """Return the lines of a requirements file, without comments."""
    try:
        content = file.read_bytes()
    except OSError:
        raise CheckError(f"{file.name} could not be read") from None
    # Windows PowerShell 5 writes UTF-16.
    encoding = "utf-16" if content.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    text = re.sub(r"\\\r?\n", " ", content.decode(encoding, "replace"))
    lines = (re.sub(r"(^|\s)#.*", "", line).strip() for line in text.splitlines())
    yield from filter(None, lines)


def _join(folder: PurePosixPath, name: str) -> str:
    """Return the path of a file that another one names, without ".."."""
    parts: list[str] = []
    for part in (folder / name.replace("\\", "/")).parts:
        if part == ".." and parts:
            parts.pop()
        else:
            parts.append(part)
    return "/".join(parts)
