"""Check C# code with the security rules of the .NET SDK, which run while the project is built.

The build writes to a temporary folder, so the developer's own "bin" and "obj" stay as they are. It does not restore
packages, because that would change the project and download files.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
import os
from pathlib import Path, PurePosixPath
import re
import tempfile
from typing import Any
from xml.sax.saxutils import quoteattr

from app.context import CheckError, Context, Result, line_reader, parse_json
from app.csharp import DOTNET_ENVIRONMENT, find_csharp_projects, find_differences, is_test_project
from app.files import name_files, relative_path
from app.findings import Finding, severity_of
from app.programs import ProgramError, original_path, read_report
from app.scope import Language

SECURITY_RULE = re.compile(r"CA(?:2100|2109|2119|2153|23\d\d|3\d\d\d|5\d\d\d)")
SOURCES = re.compile(
    r"\.(cs|csproj|props|targets|razor|cshtml|xaml|editorconfig|globalconfig)$|(^|/)global\.json$", re.IGNORECASE
)
PROPERTIES = {
    "AnalysisModeSecurity": "All",
    # A project can turn the analyzers off, or ask for the rules of an old version.
    "AnalysisLevelSecurity": "latest",
    "EnableNETAnalyzers": "true",
    "RunAnalyzers": "true",
    "RunAnalyzersDuringBuild": "true",
    # The rules that are added here must not make the build fail.
    "TreatWarningsAsErrors": "false",
    "CodeAnalysisTreatWarningsAsErrors": "false",
    "WarningsAsErrors": "",
    # A scan does not copy, publish or pack the result.
    "PostBuildEvent": "",
    "GeneratePackageOnBuild": "false",
    "DeployOnBuild": "false",
    # Otherwise, the paths in the results may be replaced, and a program stays after the build.
    "ContinuousIntegrationBuild": "false",
    "UseSharedCompilation": "false",
}
OPTIONS = ["--no-restore", "--no-incremental", "-nodeReuse:false", "-noAutoResponse", "-v:quiet"]
OPTIONS += ["-clp:ErrorsOnly;NoSummary"]
ALL_PROJECTS = """\
<Project>
  <ItemGroup>
{items}
  </ItemGroup>
  <Target Name="Build">
    <MSBuild Projects="@(Each)" Targets="Rebuild" BuildInParallel="true" ContinueOnError="ErrorAndContinue" />
  </Target>
  <Target Name="Rebuild" DependsOnTargets="Build" />
</Project>
"""
"""Builds every project once, even if several others need it."""
EXTRA_SETTINGS = """\
<Project>
  <PropertyGroup>
    <_ScanName>$(MSBuildProjectName)-$([MSBuild]::StableStringHash('$(MSBuildProjectFullPath)'))</_ScanName>
    <_ScanName>$(_ScanName)-$(TargetFramework)</_ScanName>
    <OutputPath>$(MSBuildThisFileDirectory)bin\\$(_ScanName)\\</OutputPath>
    <OutDir>$(OutputPath)</OutDir>
    <IntermediateOutputPath>$(MSBuildThisFileDirectory)obj\\$(_ScanName)\\</IntermediateOutputPath>
    <ErrorLog>$(MSBuildThisFileDirectory)$(_ScanName).sarif,version=2.1</ErrorLog>
  </PropertyGroup>
  <Target Name="_ScanRecord" AfterTargets="CoreCompile">
    <WriteLinesToFile File="$(MSBuildThisFileDirectory)$(_ScanName).txt" Overwrite="true" Encoding="UTF-8"
                      Lines="$(MSBuildProjectFullPath);NoWarn $(NoWarn.Replace(';', ' '));@(Compile->'%(FullPath)')" />
  </Target>
</Project>
"""
"""Read by every project just before the SDK decides where to write. Each framework of a project gets its own files."""
HOOK = "CustomBeforeMicrosoftCSharpTargets"
"""The property that makes a project read them. Packages for Windows apps need the one for Microsoft.Common.targets."""
ERROR = re.compile(r"^(.*?)\s*: error (.*?)(?: \[([^\[\]]+?)(?:::[^\]]*)?\])?$", re.MULTILINE)


@dataclass
class Build:
    """What a build of several projects has produced."""

    reports: list[dict[str, Any]] = field(default_factory=list)
    """In the SARIF format."""
    compiled: set[str] = field(default_factory=set)
    """Every file that was compiled, in the form of _key()."""
    disabled: set[str] = field(default_factory=set)
    """Security rules in the project's NoWarn. The reports say nothing about these."""
    failures: dict[str, str] = field(default_factory=dict)
    """The reason for each project that was not built."""


def check_with_dotnet_analyzers(context: Context) -> Result:
    """Build the projects and keep the security rules."""
    projects = find_csharp_projects(context)
    total = Build()
    for folder, files in projects.groups.items():
        try:
            build = _build(context, folder, files)
        except (CheckError, ProgramError) as error:
            build = Build(failures=dict.fromkeys(files, " ".join(str(error).split())))
        total.reports += build.reports
        total.compiled |= build.compiled
        total.disabled |= build.disabled
        total.failures |= build.failures

    findings, notes = _read_findings(context, total)
    return Result(
        findings,
        problems=(*projects.problems, *(f"{file} does not build: {why}" for file, why in total.failures.items())),
        gaps=(
            *name_files("C# files that no project compiles, so not checked", _find_uncompiled(context, total)),
            *find_differences(context, SOURCES),
        ),
        notes=(*projects.notes, *notes),
    )


def _build(context: Context, folder: Path, files: list[str]) -> Build:
    repository = context.subject.repository
    with tempfile.TemporaryDirectory(prefix="pre-push-") as temporary:
        work = Path(temporary).resolve()
        items = "\n".join(f"    <Each Include={quoteattr(_escape(str(repository / file)))} />" for file in files)
        (work / "all.proj").write_text(ALL_PROJECTS.format(items=items), encoding="utf-8")
        (work / "extra.targets").write_text(EXTRA_SETTINGS, encoding="utf-8")
        properties = {**PROPERTIES, HOOK: _escape(str(work / "extra.targets"))}
        arguments = [f"-p:{name}={value}" for name, value in properties.items()]
        result = context.run(
            ["build", str(work / "all.proj"), *OPTIONS, *arguments],
            codes=(0, 1),
            program=Path(context.state.programs["dotnet"]),
            folder=folder,
            # The project's own build steps may need any program of the computer.
            environment={**DOTNET_ENVIRONMENT, "PATH": original_path() or os.environ["PATH"]},
        )
        build = Build()
        built = set()
        for record in work.glob("*.txt"):
            project, ignored, *compiled = read_report(record).splitlines()
            report = record.with_suffix(".sarif")
            if report.is_file() and _has_security_rules(content := parse_json(read_report(report))["runs"][0]):
                built.add(_key(project))
                build.reports.append(content)
                build.compiled.update(map(_key, compiled))
                build.disabled.update(SECURITY_RULE.findall(ignored))
        # A project that does not compile may still have results.
        unfinished = [file for file in work.glob("*.sarif") if not file.with_suffix(".txt").is_file()]
        build.reports += [parse_json(read_report(file))["runs"][0] for file in unfinished]
    build.failures = _find_failures(repository, files, built, result.stdout, failed=result.returncode != 0)
    return build


def _escape(path: str) -> str:
    """Write a path so that MSBuild gives no meaning to its characters."""
    return re.sub(r"[%*?@$();']", lambda match: f"%{ord(match[0]):02X}", path)


def _key(path: str) -> str:
    """Return the form in which two names of the same file are equal."""
    return str(Path(path).resolve()).casefold()


def _has_security_rules(report: Mapping[str, Any]) -> bool:
    """Whether the analyzers ran. An old kind of project can build without them, and then nothing is found."""
    return any(SECURITY_RULE.fullmatch(rule["id"]) for rule in report["tool"]["driver"].get("rules", []))


def _find_failures(
    repository: Path, files: Iterable[str], built: set[str], output: str, *, failed: bool
) -> dict[str, str]:
    """Return the reason for each project that was not built for every framework, with the analyzers."""
    errors = defaultdict(list)
    for place, text, project in ERROR.findall(output):
        file = place.partition("(")[0].strip()
        where = f"{relative_path(file, repository)}: " if file and Path(file).is_absolute() else ""
        errors[_key(project or file)].append(f"{where}{text}")
    first = next((lines[0] for lines in errors.values()), " ".join(output.split())[-300:])
    failures = {}
    for file in files:
        key = _key(str(repository / file))
        if key in errors:
            failures[file] = errors[key][0]
        elif key not in built:
            failures[file] = first if failed else "the security rules of the SDK did not run on it"
    if failed and not failures:
        failures = dict.fromkeys(files, first)
    return failures


def _read_findings(context: Context, build: Build) -> tuple[tuple[Finding, ...], list[str]]:
    repository = context.subject.repository
    known = {file.casefold(): file for file in context.subject.target.files}
    read_line = line_reader(repository)
    findings: dict[tuple[str, int, int, str], Finding] = {}
    hidden, outside, disabled = set(), set(), set(build.disabled)
    for report in build.reports:
        disabled |= _find_disabled(report)
        for item in report["results"]:
            if not SECURITY_RULE.fullmatch(item["ruleId"]):
                continue
            place = item["locations"][0]["physicalLocation"] if item.get("locations") else {}
            path = relative_path(place["artifactLocation"]["uri"], repository) if place else ""
            region = place.get("region", {"startLine": 0})
            line = region["startLine"]
            key = (path, line, region.get("startColumn", 0), item["ruleId"])
            if item.get("suppressions"):
                hidden.add(key)
            elif place and path.casefold() not in known:
                outside.add(key)
            else:
                file = known.get(path.casefold(), ".")
                findings[key] = Finding(
                    tools=("dotnet-analyzers",),
                    rule=item["ruleId"],
                    severity=severity_of("dotnet-analyzers", item.get("level", "warning")),
                    file=file,
                    line=line,
                    lines=(line, region.get("endLine", line)),
                    message=item["message"]["text"],
                    advice=f"See https://learn.microsoft.com/dotnet/fundamentals/code-analysis/quality-rules/{item['ruleId'].lower()}",
                    code=read_line(file, line) if line else "",
                )
    notes = []
    if hidden:
        notes.append(f"findings hidden by comments or attributes in the code: {len(hidden)}")
    if outside:
        notes.append(f"findings in files that are generated, or not in Git, are left out: {len(outside)}")
    if disabled:
        notes.append(f"security rules that the project turns off: {', '.join(sorted(disabled))}")
    return tuple(findings.values()), notes


def _find_disabled(report: Mapping[str, Any]) -> set[str]:
    """Return the security rules that the project's settings turn off, for some files or all of them."""
    rules = report["tool"]["driver"].get("rules", [])
    names = {rule["id"] for rule in rules if "external" in rule.get("properties", {}).get("suppressionKinds", ())}
    return {name for name in names if SECURITY_RULE.fullmatch(name)}


def _find_uncompiled(context: Context, build: Build) -> list[str]:
    """Return the C# files that no project has compiled, without tests and the projects that are reported anyway."""
    repository = context.subject.repository
    projects = [item.file for item in context.subject.projects if item.language is Language.CSHARP and item.file]
    folders = {PurePosixPath(file).parent: file for file in projects}
    names = []
    for file in context.subject.target.files:
        owner = next((folders[folder] for folder in PurePosixPath(file).parents if folder in folders), "")
        skipped = is_test_project(owner or file) or owner in build.failures or not (repository / file).is_file()
        if file.lower().endswith(".cs") and not skipped and _key(str(repository / file)) not in build.compiled:
            names.append(file)
    return names
