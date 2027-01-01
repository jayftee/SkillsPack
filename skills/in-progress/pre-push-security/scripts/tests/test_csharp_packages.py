"""Tests of the check of NuGet packages with the real .NET SDK."""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import re
import zipfile

from app import cli
from app.csharp_code import check_with_dotnet_analyzers
from app.csharp_packages import check_nuget_packages
import pytest
from tests.fake_scanners import push, report
from tests.helpers import GitRepository, snapshot

ZERO = "0" * 40
NUGET_ORG = "https://api.nuget.org/v3/index.json"
OLD = '<PackageReference Include="Newtonsoft.Json" Version="12.0.1" />'
"""It has one known vulnerability, which is high: GHSA-5crp-9r3c-p9vr."""
NEW = OLD.replace("12.0.1", "13.0.3")
PRIVATE = '<PackageReference Include="Private.Example" Version="1.0.0" />'
LOCAL_SOURCE = Path("C:/_LocalNuGet")

pytestmark = [pytest.mark.network, pytest.mark.usefixtures("no_copy_left")]


@pytest.fixture(autouse=True)
def only_nuget(use: Callable[..., None], repository: GitRepository) -> None:
    """Scan with this check only. Git ignores what a restore writes."""
    use(nuget=check_nuget_packages)
    repository.commit({".gitignore": "bin/\nobj/\n", "src/a.py": None, "nuget.config": sources(NUGET_ORG)})


@pytest.fixture
def framework(dotnet: Callable[..., str], workspace: Path) -> str:
    return f"net{dotnet(workspace, '--version').split('.')[0]}.0"


@pytest.fixture
def private_source(workspace: Path) -> Path:
    """Return a folder with a package that needs an old one."""
    folder = workspace / "private source"
    folder.mkdir()
    needs = '<dependencies><group targetFramework="netstandard2.0"><dependency id="Newtonsoft.Json" version="12.0.1" /></group></dependencies>'
    details = "<id>Private.Example</id><version>1.0.0</version><authors>x</authors><description>x</description>"
    with zipfile.ZipFile(folder / "Private.Example.1.0.0.nupkg", "w") as package:
        package.writestr("Private.Example.nuspec", f"<package><metadata>{details}{needs}</metadata></package>")
        package.writestr("lib/netstandard2.0/_._", "")
    return folder


def sources(*places: str | Path, more: str = "") -> str:
    lines = "".join(f'<add key="s{number}" value="{place}" />' for number, place in enumerate(places))
    return f"<configuration><packageSources><clear />{lines}</packageSources>{more}</configuration>\n"


def project(framework: str, *items: str) -> str:
    return (
        f'<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>{framework}</TargetFramework>'
        f"</PropertyGroup><ItemGroup>{''.join(items)}</ItemGroup></Project>\n"
    )


def found(private_folder: Path) -> list[tuple[str, str, str]]:
    return sorted((item["file"], item["severity"], item["rule"]) for item in report(private_folder)["findings"])


def problems(private_folder: Path) -> list[str]:
    return [line.removeprefix("nuget: ") for line in report(private_folder)["did_not_run"]]


def gaps(private_folder: Path) -> list[str]:
    return [line.removeprefix("nuget: ") for line in report(private_folder)["gaps"]]


def files_of(repository: GitRepository) -> set[tuple[str, int]]:
    return {item for item in snapshot(repository.path) if "\\.git\\" not in item[0]}


def test_old_package_is_found_and_nothing_changes(  # noqa: PLR0913, PLR0917
    repository: GitRepository,
    private_folder: Path,
    dotnet: Callable[..., str],
    framework: str,
    use: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Both checks of C# read the same project at the same time.
    use(nuget=check_nuget_packages, dotnet_analyzers=check_with_dotnet_analyzers)
    repository.commit(
        {
            "a b/old.csproj": project(framework, OLD),
            "c/uses.csproj": project(framework, '<ProjectReference Include="../a b/old.csproj" />'),
            "new/new.csproj": project(framework, NEW),
            "tests/t.csproj": project(framework, OLD),
        }
    )
    for name in ("c", "new"):
        dotnet(repository.path / name, "restore")
    before = files_of(repository)

    assert cli.main(["scan"]) == 1
    tip = repository.git("rev-parse", "HEAD")
    assert push(monkeypatch, f"refs/heads/main {tip} refs/heads/main {ZERO}") == 1

    rule = "GHSA-5crp-9r3c-p9vr Newtonsoft.Json"
    assert found(private_folder) == [("a b/old.csproj", "high", rule), ("c/uses.csproj", "high", rule)]
    advice = {item["file"]: item["advice"] for item in report(private_folder)["findings"]}
    assert advice["a b/old.csproj"].startswith("Upgrade Newtonsoft.Json to a corrected version. See https://")
    assert advice["c/uses.csproj"].startswith("Another package needs")
    assert problems(private_folder) == []
    assert gaps(private_folder) == []
    assert files_of(repository) == before


def test_private_packages_are_unchecked(
    repository: GitRepository, private_folder: Path, dotnet: Callable[..., str], framework: str, private_source: Path
) -> None:
    config = sources(NUGET_ORG, private_source)
    repository.commit({"nuget.config": config, "a.csproj": project(framework, PRIVATE)})
    repository.commit({"b/b.csproj": project(framework, '<ProjectReference Include="../a.csproj" />')})
    dotnet(repository.path / "b", "restore")

    assert cli.main(["scan"]) == 1

    # The package that it needs is checked.
    rule = "GHSA-5crp-9r3c-p9vr Newtonsoft.Json"
    assert found(private_folder) == [("a.csproj", "high", rule), ("b/b.csproj", "high", rule)]
    (gap,) = gaps(private_folder)
    assert "do not come from nuget.org" in gap
    assert gap.endswith("(1): Private.Example 1.0.0")


@pytest.mark.skipif(not LOCAL_SOURCE.is_dir(), reason="this computer has no private source")
def test_cleancoders_analyzers_is_unchecked(
    repository: GitRepository, private_folder: Path, dotnet: Callable[..., str], framework: str
) -> None:
    package = '<PackageReference Include="CleanCoders.Analyzers" Version="0.2.3" />'
    repository.commit({"nuget.config": sources(NUGET_ORG, LOCAL_SOURCE), "a.csproj": project(framework, package, NEW)})
    dotnet(repository.path, "restore")

    assert cli.main(["scan"]) == 0

    (gap,) = gaps(private_folder)
    assert gap.endswith("(1): CleanCoders.Analyzers 0.2.3")


def test_every_sdk_gives_an_answer(
    repository: GitRepository, private_folder: Path, dotnet: Callable[..., str], workspace: Path
) -> None:
    versions = re.findall(r"^(\d+)(\S+)", dotnet(workspace, "--list-sdks"), re.MULTILINE)
    for number, (major, rest) in enumerate(versions):
        sdk = json.dumps({"sdk": {"version": major + rest, "rollForward": "disable"}})
        name = f"p{number}"
        repository.commit({f"{name}/global.json": sdk, f"{name}/a.csproj": project(f"net{major}.0", OLD)})
        dotnet(repository.path / name, "restore")
    before = files_of(repository)

    assert cli.main(["scan"]) == 1

    assert problems(private_folder) == []
    assert [item[0] for item in found(private_folder)] == [f"p{number}/a.csproj" for number in range(len(versions))]
    assert files_of(repository) == before


def test_restore_that_is_missing_or_old_is_never_a_pass(
    repository: GitRepository, private_folder: Path, dotnet: Callable[..., str], framework: str
) -> None:
    reference = '<ProjectReference Include="../a/a.csproj" />'
    repository.commit({"a/a.csproj": project(framework, NEW), "b/b.csproj": project(framework, reference)})

    assert cli.main(["scan"]) == 2
    assert problems(private_folder) == [
        f'{name}: its packages are not restored. Run "dotnet restore", then scan again'
        for name in ("a/a.csproj", "b/b.csproj")
    ]

    dotnet(repository.path / "b", "restore")
    assert cli.main(["scan"]) == 0
    before = files_of(repository)
    (repository.path / "a/a.csproj").write_text(project(framework, OLD), encoding="utf-8")
    assert cli.main(["scan"]) == 2
    assert ["have changed since they were restored" in problem for problem in problems(private_folder)] == [True, True]
    # .NET 10 and later would have restored them.
    assert {item for item in files_of(repository) if "\\obj\\" in item[0]} == {
        item for item in before if "\\obj\\" in item[0]
    }


def test_lock_file_that_changed_alone_is_never_a_pass(
    repository: GitRepository, private_folder: Path, dotnet: Callable[..., str], framework: str
) -> None:
    repository.commit({"a.csproj": project(framework, NEW)})
    dotnet(repository.path, "restore", "--use-lock-file")
    assert cli.main(["scan"]) == 0

    lock = repository.path / "packages.lock.json"
    lock.write_text(lock.read_text(encoding="utf-8").replace('"13.0.3"', '"12.0.1"'), encoding="utf-8")
    assert cli.main(["scan"]) == 2
    assert "have changed since they were restored" in problems(private_folder)[0]


def test_without_nuget_org_it_is_a_gap(
    repository: GitRepository, private_folder: Path, dotnet: Callable[..., str], framework: str, private_source: Path
) -> None:
    repository.commit({"a.csproj": project(framework, OLD)})
    dotnet(repository.path, "restore")
    repository.commit({"nuget.config": sources(private_source)})

    assert cli.main(["scan"]) == 0

    (gap,) = gaps(private_folder)
    assert "does not use nuget.org" in gap
    assert gap.endswith("(1): Newtonsoft.Json 12.0.1")


def test_source_without_an_answer_is_never_a_pass(
    repository: GitRepository, private_folder: Path, dotnet: Callable[..., str], framework: str, private_source: Path
) -> None:
    repository.commit({"a.csproj": project(framework, OLD)})
    dotnet(repository.path, "restore")

    repository.commit({"nuget.config": sources(NUGET_ORG, "https://127.0.0.1:9/v3/index.json")})
    assert cli.main(["scan"]) == 2
    assert "needs to reach every source" in problems(private_folder)[0]

    audit = f'<auditSources><clear /><add key="x" value="{private_source}" /></auditSources>'
    repository.commit({"nuget.config": sources(NUGET_ORG, more=audit)})
    assert cli.main(["scan"]) == 2
    assert "did not provide any vulnerability data" in problems(private_folder)[0]


def test_old_formats_and_missing_sdk_are_never_a_pass(
    repository: GitRepository, private_folder: Path, dotnet: Callable[..., str], framework: str
) -> None:
    packages = '<packages><package id="Newtonsoft.Json" version="12.0.1" targetFramework="net48" /></packages>\n'
    old = (
        '<Project ToolsVersion="15.0" xmlns="http://schemas.microsoft.com/developer/msbuild/2003"><PropertyGroup>'
        "<TargetFrameworkVersion>v4.8</TargetFrameworkVersion><OutputType>Library</OutputType></PropertyGroup>"
        '<ItemGroup><None Include="packages.config" /></ItemGroup>'
        '<Import Project="$(MSBuildToolsPath)\\Microsoft.CSharp.targets" /></Project>\n'
    )
    repository.commit(
        {
            "a/a.csproj": old,
            "a/packages.config": packages,
            "b/global.json": json.dumps({"sdk": {"version": "5.0.100", "rollForward": "disable"}}),
            "b/b.csproj": project(framework),
            "c/c.csproj": "<Project",
            "d/d.csproj": project(framework, OLD),
        }
    )
    dotnet(repository.path / "d", "restore")

    assert cli.main(["scan"]) == 1

    # The others are still checked.
    assert [item[0] for item in found(private_folder)] == ["d/d.csproj"]
    lines = problems(private_folder)
    assert [line.partition(":")[0] for line in lines] == ["a/a.csproj", "c/c.csproj", "b/b.csproj"]
    assert "packages.config" in lines[0]


def test_crash_is_never_a_pass(
    repository: GitRepository, private_folder: Path, dotnet: Callable[..., str], framework: str, workspace: Path
) -> None:
    repository.commit({"a.csproj": project(framework, NEW)})
    dotnet(repository.path, "restore")
    file = private_folder / "state.json"
    state = json.loads(file.read_text(encoding="utf-8"))
    script = workspace / "dotnet.cmd"
    script.write_text(f'@if "%1"=="list" (echo {{"version": 1,) else ("{state["programs"]["dotnet"]}" %*)\n')
    state["programs"]["dotnet"] = str(script)
    file.write_text(json.dumps(state), encoding="utf-8")

    assert cli.main(["scan"]) == 2

    assert "probably crashed" in problems(private_folder)[0]
