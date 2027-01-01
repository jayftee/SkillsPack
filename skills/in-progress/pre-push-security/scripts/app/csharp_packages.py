"""Look for NuGet packages with known vulnerabilities, with "dotnet list package --vulnerable".

That command says "nothing found" in cases where it has not looked: packages from a private source, no source that knows
about vulnerabilities, or a project that changed since its packages were restored. All of these are found here. Nothing is
restored, because that would change the project and download files.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
import json
from pathlib import Path
import re
import tempfile
from typing import Any

from app.context import CheckError, Context, Result, join_results, parse_json
from app.csharp import DOTNET_ENVIRONMENT, find_csharp_projects, find_differences
from app.files import name_files
from app.findings import Finding, severity_of
from app.programs import ProgramError

OPTIONS = ["--vulnerable", "--include-transitive", "--format", "json", "--output-version", "1"]
NO_RESTORE = "--no-restore"
"""Needed since .NET 10, which otherwise restores first. Earlier versions do not know it, and never restore."""
SOURCES = re.compile(
    r"\.(csproj|props|targets)$|(^|/)(global\.json|nuget\.config|packages\.config|packages\.lock\.json)$", re.IGNORECASE
)
NUGET_ORG = re.compile(r"https://([\w-]+\.)*nuget\.org/", re.IGNORECASE)
RESTORE = 'Run "dotnet restore", then scan again'


def check_nuget_packages(context: Context) -> Result:
    """Check the packages of each C# project, except those for tests."""
    projects = find_csharp_projects(context)
    results = [Result(problems=projects.problems, notes=projects.notes)]
    private: set[str] = set()
    for folder, files in projects.groups.items():
        for file in files:
            try:
                results.append(_check_project(context, folder, file, private))
            except (CheckError, ProgramError) as error:
                results.append(Result(problems=(f"{file}: {' '.join(str(error).split())}",)))
    # Most projects of a repository use the same ones, so they are told once.
    title = "packages that do not come from nuget.org, so nothing is known about their vulnerabilities"
    results.append(Result(gaps=(*name_files(title, sorted(private)), *find_differences(context, SOURCES))))
    return join_results(results)


def _check_project(context: Context, folder: Path, file: str, private: set[str]) -> Result:
    """Check one project, and add its packages from other sources to the private ones."""
    project = context.subject.repository / file
    assets = read_assets(context, folder, project)
    content = _list_vulnerable(context, folder, project)
    if problems := content.get("problems"):
        # Even a warning counts, such as the one for a source that gives no information about vulnerabilities.
        return Result(problems=tuple(f"{file}: {item['text']}" for item in problems))
    findings = [
        finding
        for item in content["projects"]
        for framework in item.get("frameworks", ())
        for kind in ("topLevelPackages", "transitivePackages")
        for package in framework.get(kind, ())
        for finding in _findings(package, file, direct=kind == "topLevelPackages")
    ]
    packages = find_sources(assets)
    if not any(NUGET_ORG.match(source) for source in content["sources"]):
        title = f"{file} does not use nuget.org, so nothing is known about the vulnerabilities of its packages"
        return Result(tuple(findings), gaps=tuple(name_files(title, sorted(packages))))
    private.update(name for name, source in packages.items() if not NUGET_ORG.match(source))
    return Result(tuple(findings))


def _run_dotnet(context: Context, folder: Path, arguments: list[str]) -> tuple[int, str, str]:
    program = Path(context.state.programs["dotnet"])
    result = context.run(arguments, codes=(0, 1), program=program, folder=folder, environment=DOTNET_ENVIRONMENT)
    return result.returncode, result.stdout, result.stderr


def _list_vulnerable(context: Context, folder: Path, project: Path) -> Any:
    """Return the answer of .NET. Its exit code is 0 even when it finds something."""
    command = ["list", str(project), "package", *OPTIONS]
    code, output, errors = _run_dotnet(context, folder, [*command, NO_RESTORE])
    if code and NO_RESTORE in errors:
        code, output, errors = _run_dotnet(context, folder, command)
    if code and not output.lstrip().startswith("{"):
        reason = " ".join((output.strip() or errors.strip() or "no reason given").split())
        raise CheckError(f"its packages could not be checked. .NET needs to reach every source: {reason[:300]}")
    content = parse_json(output)
    if code and not content.get("problems"):
        raise CheckError("its packages could not be checked, and .NET gives no reason")
    return content


def read_assets(context: Context, folder: Path, project: Path) -> dict[str, Any]:
    """Return what the last restore has chosen. Raise an error if the project needs other packages by now."""
    with tempfile.TemporaryDirectory(prefix="pre-push-") as temporary:
        file = Path(temporary).resolve() / "graph.json"
        arguments = ["msbuild", str(project), "-t:GenerateRestoreGraphFile", f"-p:RestoreGraphOutputPath={file}"]
        arguments += ["-nodeReuse:false", "-noAutoResponse", "-nologo", "-v:quiet"]
        code, output, _ = _run_dotnet(context, folder, arguments)
        if code or not file.is_file():
            raise CheckError(f"its packages could not be read: {' '.join(output.split())[:300]}")
        graph = _read_json(file)
    details: list[dict[str, Any]] = [item["restore"] for item in graph["projects"].values()]
    own = [item for item in details if Path(item.get("projectPath", "")).resolve() == project.resolve()]
    output_path = own[0].get("outputPath") if own else None
    if not output_path:
        raise CheckError("it lists its packages in an old format, such as packages.config, which .NET cannot check")
    restored = Path(output_path)
    try:
        assets: dict[str, Any] = _read_json(restored / "project.assets.json")
        before = _read_json(restored / f"{project.name}.nuget.dgspec.json")
    except OSError, ValueError:
        raise CheckError(f"its packages are not restored. {RESTORE}") from None
    if _needs(graph) != _needs(before) or not _matches_lock_file(project.parent / "packages.lock.json", assets):
        raise CheckError(f"its packages have changed since they were restored. {RESTORE}")
    return assets


def _read_json(file: Path) -> Any:
    return json.loads(file.read_text(encoding="utf-8-sig"))


def _needs(graph: Mapping[str, Any]) -> dict[tuple[str, str], Any]:
    """Return what a project and the ones that it refers to need, for each framework."""
    needs = {}
    for name, project in graph["projects"].items():
        references = project["restore"].get("frameworks", {})
        for framework, content in project.get("frameworks", {}).items():
            needs[name.casefold(), framework] = (
                content.get("dependencies", {}),
                content.get("centralPackageVersions", {}),
                sorted(references.get(framework, {}).get("projectReferences", {})),
            )
    return needs


def _matches_lock_file(file: Path, assets: Mapping[str, Any]) -> bool:
    """Whether the restored packages are those of packages.lock.json, which may have changed on its own."""
    if not file.is_file():
        return True
    try:
        frameworks = _read_json(file)["dependencies"].values()
        locked = {
            f"{name}/{item['resolved']}".casefold()
            for packages in frameworks
            for name, item in packages.items()
            if "resolved" in item
        }
    except (OSError, ValueError, KeyError, AttributeError, TypeError) as error:
        raise CheckError(f"its packages.lock.json is not valid: {type(error).__name__}") from None
    return locked <= {name.casefold() for name in assets["libraries"]}


def find_sources(assets: Mapping[str, Any]) -> dict[str, str]:
    """Return where each package came from: an address, a folder, or nothing if that is unknown."""
    sources = {}
    for name, library in assets["libraries"].items():
        if library["type"] != "package":
            continue
        source = ""
        for folder in assets["packageFolders"]:
            try:
                source = source or str(_read_json(Path(folder) / library["path"] / ".nupkg.metadata").get("source", ""))
            except OSError, ValueError:
                continue
        sources[name.replace("/", " ")] = source
    return sources


def _findings(package: Mapping[str, Any], file: str, *, direct: bool) -> Iterator[Finding]:
    name, version = package["id"], package["resolvedVersion"]
    for item in package.get("vulnerabilities", ()):
        url = item["advisoryurl"]
        fix = (
            f"Upgrade {name} to a corrected version"
            if direct
            else f"Another package needs {name}. Upgrade that one, or add a reference to a corrected version of {name}"
        )
        yield Finding(
            tools=("nuget",),
            rule=f"{url.rstrip('/').rpartition('/')[2]} {name}",
            severity=severity_of("nuget", item["severity"]),
            file=file,
            message=f"{name} {version} has a known vulnerability",
            advice=f"{fix}. See {url}",
        )
