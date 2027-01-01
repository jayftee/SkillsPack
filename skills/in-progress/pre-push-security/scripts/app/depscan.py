"""Look for vulnerable packages with dep-scan, which also tells whether the code uses them.

dep-scan gets a copy of the code, with package lists that we write. If it read the project itself, cdxgen could run or
change the project's Python environment, and a file in the project could hide findings. The results must name every package
of our lists. The scan itself is offline: only the download of the database uses the network.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path, PurePosixPath
import re
import tempfile
from typing import Any
from urllib.parse import unquote

from app.context import CheckError, Context, Result, parse_json
from app.csharp import find_csharp_projects
from app.csharp_packages import NUGET_ORG, find_sources, read_assets
from app.files import name_files
from app.findings import Finding, severity_of
from app.programs import ProgramError, read_report
from app.python_code import is_test
from app.python_packages import VERSION, Package, canonical, list_packages
from app.scope import Language, Project
from app.settings import private_folder
from app.source_files import CSHARP_ENDINGS, PYTHON_ENDINGS, choose_files

DATABASE = "app-only"
"""The smaller database, without the packages of operating systems."""
UPDATE_AFTER = timedelta(days=1)
OLDEST_DATABASE = timedelta(days=7)
PROJECTS_AT_ONCE = 4
"""dep-scan would otherwise scan them one after the other, in about 10 seconds each."""
# The "research" list of packages is the only one that also shows where Python code uses them.
OPTIONS = ["--no-banner", "--offline", f"--vdb-flavor={DATABASE}", "--checks=vulnerabilities,reachability"]
OPTIONS += ["--bom-profile=research"]
OTHER_SETTINGS = ("DEPSCAN_", "CDXGEN_", "VDB_", "ATOM_")
"""Variables of the computer that start like this could change the results, so they are emptied."""
TYPES = {Language.PYTHON: "python", Language.CSHARP: "dotnet"}
ENDINGS = {Language.PYTHON: PYTHON_ENDINGS, Language.CSHARP: CSHARP_ENDINGS}
NEEDED = {"cdxgen", "vdb"}
"""The parts of dep-scan without which packages are not checked. The others only tell whether the code uses them."""
LEFT_OUT = {"pip", "setuptools", "wheel", "conda"}
"""Python packages that cdxgen leaves out on purpose, as tools for installing others. pip-audit does check them."""
USAGE = {
    "proven": "your code uses it",
    "likely": "your code uses it",
    "unlikely": "no use found in your code, which is no proof",
    "refuted": "no use found in your code, which is no proof",
}
GHSA = re.compile(r"https://github\.com/advisories/(GHSA-[\w-]+)")


@dataclass(frozen=True, order=True)
class Id:
    """A package, in a form that does not depend on how its name is written."""

    kind: str
    name: str
    version: str


@dataclass
class Packages:
    """The packages of every project."""

    names: dict[Id, str] = field(default_factory=dict)
    """With the usual spelling of their names."""
    files: defaultdict[Id, dict[str, None]] = field(default_factory=lambda: defaultdict(dict))
    """The project files that need each package."""
    private: set[str] = field(default_factory=set)
    problems: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def add(self, kind: str, name: str, version: str, file: str) -> None:
        """Add a package that a project needs."""
        key = identify(kind, name, version)
        self.names.setdefault(key, name)
        self.files[key][file] = None


def identify(kind: str, name: str, version: str) -> Id:
    """Return the same value for every way to write a package."""
    return Id(kind, canonical(name) if kind == "pypi" else name.casefold(), version.casefold())


def check_with_depscan(context: Context) -> Result:
    """Check the packages of every project together."""
    packages = Packages()
    with tempfile.TemporaryDirectory(prefix="pre-push-") as temporary:
        work = Path(temporary).resolve()
        code = work / "code"
        code.mkdir()
        _prepare_python(context, code, packages)
        _prepare_csharp(context, code, packages)
        findings: list[Finding] = []
        _leave_out(context, packages)
        if packages.names:
            _copy_code(context, code, packages)
            packages.gaps += _update_database(context, work)
            reports = _run(context, work, packages)
            findings = _read_reports(reports, packages)
        else:
            packages.notes.append("no package to check")
    return Result(tuple(findings), tuple(packages.problems), tuple(packages.gaps), tuple(packages.notes))


def _leave_out(context: Context, packages: Packages) -> None:
    """Say which packages are left to pip-audit. Where that is blocked, nothing checks them."""
    names = [key for key in packages.names if key.kind == "pypi" and key.name in LEFT_OUT]
    blocked = "pip-audit" in context.settings.blocked_tools
    title = "dep-scan cannot check these" if blocked else "only pip-audit checks these"
    (packages.gaps if blocked else packages.notes).extend(name_files(title, sorted({key.name for key in names})))
    for key in names:
        del packages.names[key]


def _folder_of(context: Context, code: Path, project: Project) -> Path:
    """Return the folder for a project in the copy. Its own name could make cdxgen skip it, such as "tests" or "build"."""
    return code / f"project{context.subject.projects.index(project)}"


def _prepare_python(context: Context, code: Path, packages: Packages) -> None:
    """Write the packages of each Python project in a requirements file."""
    for project in context.subject.projects:
        if project.language is not Language.PYTHON or is_test(f"{project.folder}/x"):
            continue
        try:
            listed = list_packages(context, project)
        except CheckError as error:
            packages.problems.append(f"{project.file or project.folder}: {error}")
            continue
        packages.problems += listed.problems
        packages.gaps += listed.gaps
        waiting = []
        for package, file in listed.used.items():
            # A build such as 2.0+cu118 has the vulnerabilities of 2.0.
            version = package.version.partition("+")[0]
            if VERSION.fullmatch(version):
                waiting.append(Package(package.name, version))
                packages.add("pypi", package.name, version, file)
            else:
                packages.gaps.append(f"{package.name} {package.version} has a version that is not understood")
        number = 0
        while waiting:
            # A file can hold only one version of a package, and a project can need several for different Pythons.
            group = {package.name: package for package in waiting}
            waiting = [package for package in waiting if package not in group.values()]
            folder = _folder_of(context, code, project)
            folder = folder.with_name(f"{folder.name}-{number}") if number else folder
            folder.mkdir(parents=True)
            lines = [f"{package.name}=={package.version}\n" for package in group.values()]
            (folder / "requirements.txt").write_text("".join(lines), encoding="utf-8")
            number += 1


def _prepare_csharp(context: Context, code: Path, packages: Packages) -> None:
    """Copy what the last restore of each C# project has chosen."""
    if not any(project.language is Language.CSHARP for project in context.subject.projects):
        return
    if not Path(context.state.programs.get("dotnet", "missing")).is_file():
        packages.problems.append('the .NET SDK was not found. Install it, then run "setup --repair"')
        return
    projects = find_csharp_projects(context)
    packages.problems += projects.problems
    known = {project.file: project for project in context.subject.projects if project.file}
    for start, files in projects.groups.items():
        for file in files:
            try:
                assets = read_assets(context, start, context.subject.repository / file)
            except (CheckError, ProgramError) as error:
                packages.problems.append(f"{file}: {' '.join(str(error).split())}")
                continue
            sources = find_sources(assets)
            for item, source in sources.items():
                name, _, version = item.rpartition(" ")
                packages.add("nuget", name, version, file)
                if not NUGET_ORG.match(source):
                    packages.private.add(name)
            folder = _folder_of(context, code, known[file])
            folder.mkdir(parents=True)
            # Not in "obj": when there are several projects, cdxgen does not look there, and loses the indirect packages.
            (folder / "project.assets.json").write_text(json.dumps(assets), encoding="utf-8")
            (folder / PurePosixPath(file).name).write_bytes((context.subject.repository / file).read_bytes())


def _copy_code(context: Context, code: Path, packages: Packages) -> None:
    """Copy the code of each project beside its packages, without its settings and without setup.py."""
    subject = context.subject
    unreadable = []
    for file in choose_files(subject).code:
        path = PurePosixPath(file)
        for language, endings in ENDINGS.items():
            if path.suffix.lower() not in endings or path.name.lower() == "setup.py":
                continue
            for project in _owners(subject.projects, language, path):
                folder = _folder_of(context, code, project)
                if not folder.is_dir():
                    continue
                copy = folder / path.relative_to(project.folder)
                try:
                    content = (subject.target.folder / file).read_bytes()
                except OSError:
                    unreadable.append(file)
                    continue
                copy.parent.mkdir(parents=True, exist_ok=True)
                copy.write_bytes(content)
    packages.problems += name_files("files that could not be read", unreadable)


def _owners(projects: tuple[Project, ...], language: Language, path: PurePosixPath) -> list[Project]:
    """Return the projects in the nearest folder above a file. There can be several C# projects in one folder."""
    for folder in path.parents:
        if found := [item for item in projects if item.language is language and item.folder == str(folder)]:
            return found
    return []


def _environment(context: Context, work: Path) -> dict[str, str]:
    """Keep dep-scan and cdxgen away from the settings, environments and folders of this computer."""
    cache = private_folder() / "cache/dep-scan"
    temporary = work / "temporary"
    temporary.mkdir(exist_ok=True)
    programs = [context.state.programs[name] for name in ("node", "dotnet") if name in context.state.programs]
    # The start file that npm makes for cdxgen, which is not a program of its own. dep-scan runs "node" in its place.
    cdxgen = Path(context.state.tools["cdxgen"]["path"]).parents[3] / ".bin/cdxgen.cmd"
    return {
        **{name: "" for name in os.environ if name.upper().startswith(OTHER_SETTINGS)},
        # cdxgen would run the Python of an active environment, and could install pip there.
        "VIRTUAL_ENV": "",
        "CONDA_PREFIX": "",
        "PATH": os.pathsep.join([*(str(Path(program).parent) for program in programs), os.environ["PATH"]]),
        "APPDATA": str(cache / "settings"),
        "VDB_HOME": str(cache / "vdb"),
        "CDXGEN_CMD": str(cdxgen),
        "DEPSCAN_PROJECT_WORKERS": str(PROJECTS_AT_ONCE),
        "TEMP": str(temporary),
        "TMP": str(temporary),
        "PYTHONUTF8": "1",
        "NO_COLOR": "1",
        "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
    }


def _update_database(context: Context, work: Path) -> Iterator[str]:
    """Download the database if it is missing or old. Without a network, a recent one is used, and that is a gap."""
    age = _database_age()
    if age is not None and age <= UPDATE_AFTER:
        return
    folder = work / "start"
    folder.mkdir(exist_ok=True)
    (private_folder() / "cache/dep-scan/vdb").mkdir(parents=True, exist_ok=True)
    try:
        arguments = ["vdb", "download", f"--flavor={DATABASE}", "--format=json"]
        context.run(arguments, folder=folder, environment=_environment(context, work))
    except ProgramError as error:
        if age is None or age > OLDEST_DATABASE:
            lines = str(error).split("\n")
            raise CheckError(f"its database could not be downloaded from ghcr.io: {lines[-1].strip()[:300]}") from None
        yield f"its database could not be updated, so vulnerabilities of the last {age.days + 1} days may be missing"
    if _database_age() is None:
        raise CheckError("its database is missing after the download")


def _database_age() -> timedelta | None:
    """Return the age of the database, or nothing if there is none that can be used."""
    folder = private_folder() / "cache/dep-scan/vdb"
    try:
        details = json.loads((folder / "vdb.meta").read_text(encoding="utf-8"))
        created = datetime.fromisoformat(details["created_utc"])
        complete = details["artifact"]["name"] == DATABASE and all(
            (folder / name).stat().st_size for name in ("data.vdb7", "data.index.vdb7")
        )
        return datetime.now(UTC) - created if complete else None
    except OSError, ValueError, KeyError, TypeError:
        return None


def _run(context: Context, work: Path, packages: Packages) -> Path:
    """Scan the copy, and return the folder of the results."""
    start = work / "start"
    start.mkdir(exist_ok=True)
    reports = work / "reports"
    private = work / "private.txt"
    private.write_text("".join(f"{name}\n" for name in sorted(packages.private)), encoding="utf-8")
    decisions = work / "decisions.toml"
    decisions.touch()
    kinds = {key.kind for key in packages.names}
    types = [
        TYPES[language] for language, kind in ((Language.PYTHON, "pypi"), (Language.CSHARP, "nuget")) if kind in kinds
    ]
    # The folder comes first: "-t" would take it for one more type.
    arguments = ["scan", str(work / "code"), *OPTIONS, f"--decisions={decisions}", f"--reports-dir={reports}"]
    if packages.private:
        arguments.append(f"--internal-package-prefix-file={private}")
    for name in types:
        arguments += ["-t", name]
    context.run(arguments, folder=start, environment=_environment(context, work))
    return reports


def _read_reports(reports: Path, packages: Packages) -> list[Finding]:
    try:
        manifest = parse_json(read_report(reports / "depscan.manifest.json"))
        content = parse_json(read_report(reports / "depscan.findings.json"))["findings"]
        # Several projects of one language each have a folder of their own for their list.
        lists = [parse_json(read_report(file)) for file in reports.rglob("sbom-*.cdx.json")]
    except OSError:
        raise CheckError("its results are missing, so it probably crashed") from None
    _check_manifest(manifest, packages)
    seen = {_read_address(item["purl"]) for bom in lists for item in bom.get("components", ()) if item.get("purl")}
    if lost := sorted(f"{packages.names[key]} {key.version}" for key in packages.names.keys() - seen):
        packages.problems += name_files("packages that dep-scan did not check", lost)
    unknown = []
    findings = []
    for item in content:
        keys = [_read_address(address) for address in item["components"]]
        unknown += [f"{item['rule']} {key.name}" for key in keys if key not in packages.names]
        findings += [finding for key in keys if key in packages.names for finding in _findings(item, key, packages)]
    packages.notes += name_files("left out, because these are not packages of a project", unknown)
    packages.notes += _not_assessed(content)
    return findings


def _check_manifest(manifest: dict[str, Any], packages: Packages) -> None:
    """Report every part of dep-scan that did not do its work."""
    for stage in manifest["stages"]:
        if stage["status"] not in {"completed", "skipped"}:
            reason = stage.get("reason", "no reason given")
            packages.problems.append(f'its step "{stage["name"]}" is {stage["status"]}: {reason}')
        for output in stage.get("outputs", ()):
            if output["status"] != "completed":
                packages.problems.append(
                    f"{output['file']} is {output['status']}: {output.get('reason', 'no reason given')}"
                )
    for analyzer in manifest["analyzers"]:
        name, kind = analyzer["name"], analyzer.get("projectType", "")
        # For C#, dosai does the work of atom, which does not know that language.
        if analyzer["status"] == "completed" or (name == "atom" and kind == TYPES[Language.CSHARP]):
            continue
        line = f"{name} ({kind}) is {analyzer['status']}: {analyzer.get('reason', 'no reason given')}"
        (packages.problems if name in NEEDED else packages.notes).append(line)
    if NEEDED - {analyzer["name"] for analyzer in manifest["analyzers"]}:
        packages.problems.append("its results do not say that the packages were checked")


def _not_assessed(content: list[dict[str, Any]]) -> Iterator[str]:
    """Say which questions dep-scan could not answer, and for how many findings. This never hides a finding."""
    axes: Counter[str] = Counter()
    for item in content:
        axes.update(name for name, value in item["exploitability"]["axes"].items() if value == "not_assessed")
        axes.update(["coverage"] if item.get("coverage", {}).get("state") != "assessed" else [])
    if axes:
        details = ", ".join(f"{name} ({count})" for name, count in sorted(axes.items()))
        yield f"not assessed by dep-scan, with the number of findings: {details}"


def _read_address(address: str) -> Id:
    """Read a package address, such as pkg:pypi/requests@2.19.0."""
    kind, _, rest = address.removeprefix("pkg:").partition("/")
    name, _, version = re.split(r"[?#]", rest)[0].rpartition("@")
    return identify(kind, unquote(name), unquote(version))


def _findings(item: dict[str, Any], key: Id, packages: Packages) -> Iterator[Finding]:
    """Return one finding for each project. dep-scan's own grade is ignored: it can be "low" for a real problem."""
    name = packages.names[key]
    links = [str(link["url"]) for link in item.get("references", ())]
    advisories = [match[1] for link in links if (match := GHSA.match(link))]
    # The same names as in the two other checks of packages, so that the findings are merged.
    rule = advisories[0] if key.kind == "nuget" and advisories else item["rule"]
    fixed = " or ".join(item.get("fix", {}).get("fixed_versions", ()))
    advice = f"Upgrade {name} to {fixed} or later" if fixed else "No corrected version is known yet"
    link = next((link for link in links if GHSA.match(link)), links[0] if links else "")
    for file in packages.files[key]:
        yield Finding(
            tools=("dep-scan",),
            rule=f"{rule} {name}",
            severity=severity_of("dep-scan", item.get("severity") or ""),
            file=file,
            message=f"{name} {key.version} has a known vulnerability: {item['rule']}",
            advice=f"{advice}. See {link}" if link else advice,
            usage=USAGE.get(item["exploitability"]["axes"].get("reach", ""), ""),
        )
