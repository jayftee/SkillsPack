"""Tests of the check of C# code with the real .NET SDK."""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import re

from app import cli
from app.csharp import is_test_project
from app.csharp_code import check_with_dotnet_analyzers
import pytest
from tests.fake_scanners import push, report
from tests.helpers import GitRepository, snapshot

ZERO = "0" * 40
Scan = Callable[[], int]

pytestmark = pytest.mark.usefixtures("no_copy_left")


@pytest.fixture(autouse=True)
def only_analyzers(use: Callable[..., None], repository: GitRepository) -> None:
    """Scan with the .NET analyzers only. Git ignores what a build writes."""
    use(dotnet_analyzers=check_with_dotnet_analyzers)
    repository.commit({".gitignore": "bin/\nobj/\n", "src/a.py": None})


@pytest.fixture
def framework(dotnet: Callable[..., str], workspace: Path) -> str:
    """Return the newest framework, which needs no download."""
    return f"net{dotnet(workspace, '--version').split('.')[0]}.0"


@pytest.fixture
def push_head(repository: GitRepository, monkeypatch: pytest.MonkeyPatch) -> Scan:
    def start() -> int:
        return push(monkeypatch, f"refs/heads/main {repository.git('rev-parse', 'HEAD')} refs/heads/main {ZERO}")

    return start


def project(framework: str, properties: str = "", items: str = "", sdk: str = "Microsoft.NET.Sdk") -> str:
    return (
        f'<Project Sdk="{sdk}"><PropertyGroup><TargetFramework>{framework}</TargetFramework>{properties}'
        f"</PropertyGroup><ItemGroup>{items}</ItemGroup></Project>\n"
    )


def weak(name: str = "Weak", before: str = "") -> str:
    """Return a class that uses MD5, on line 3."""
    call = "System.Security.Cryptography.MD5.HashData(data)"
    return f"{before}\npublic static class {name} {{\n    public static byte[] Run(byte[] data) => {call};\n}}\n"


def found(private_folder: Path) -> list[tuple[str, int, str]]:
    return sorted((item["file"], item["line"], item["rule"]) for item in report(private_folder)["findings"])


def notes(private_folder: Path) -> list[str]:
    return [note for check in report(private_folder)["checks"] for note in check["notes"]]


def test_weak_code_is_found_and_nothing_changes(
    repository: GitRepository, private_folder: Path, dotnet: Callable[..., str], framework: str, push_head: Scan
) -> None:
    strict = "<TreatWarningsAsErrors>true</TreatWarningsAsErrors><EnableNETAnalyzers>false</EnableNETAnalyzers>"
    strict += "<WarningsAsErrors>CA5351</WarningsAsErrors><PostBuildEvent>echo x > copied.txt</PostBuildEvent>"
    library = project(framework, strict).replace("TargetFramework>", "TargetFrameworks>")
    reference = '<ProjectReference Include="../../a b/Same.csproj" />'
    repository.commit(
        {
            "a b/Same.csproj": library,
            "a b/é.cs": weak("First"),
            # The same name in another folder, which also needs the first one.
            "c;d $(e)'/x/Same.csproj": project(framework, "<AssemblyName>Other</AssemblyName>", reference),
            "c;d $(e)'/x/b.cs": weak("Second"),
        }
    )
    dotnet(repository.path, "restore", "c;d $(e)'/x/Same.csproj")
    before = snapshot(repository.path)

    for result in (cli.main(["scan"]), push_head()):
        assert report(private_folder)["did_not_run"] == []
        assert result == 1
        assert found(private_folder) == [("a b/é.cs", 3, "CA5351"), ("c;d $(e)'/x/b.cs", 3, "CA5351")]
        assert report(private_folder)["gaps"] == []
    assert {item for item in snapshot(repository.path) if "\\.git\\" not in item[0]} == {
        item for item in before if "\\.git\\" not in item[0]
    }
    assert repository.git("status", "--porcelain") == ""


def test_clean_code_passes(
    repository: GitRepository, private_folder: Path, dotnet: Callable[..., str], framework: str, push_head: Scan
) -> None:
    code = "public static class Fine\n{\n    public static int Run() => 1;\n}\n"
    repository.commit({"a.csproj": project(framework), "a.cs": code})
    dotnet(repository.path, "restore")

    assert cli.main(["scan"]) == 0
    assert push_head() == 0

    assert found(private_folder) == []
    assert report(private_folder)["gaps"] == []
    assert notes(private_folder) == []


def test_project_keeps_its_own_build_steps(
    repository: GitRepository, private_folder: Path, dotnet: Callable[..., str], framework: str
) -> None:
    """Packages for Windows apps use this property, and stop the build if somebody else has changed it."""
    hook = "<CustomBeforeMicrosoftCommonTargets>$(MSBuildThisFileDirectory)own.targets</CustomBeforeMicrosoftCommonTargets>"
    check = '<Target Name="Check" BeforeTargets="CoreCompile"><Error Condition="\'$(Own)\' != \'true\'" Text="x" /></Target>'
    content = project(framework, hook).replace("</Project>", f"{check}</Project>")
    own = "<Project><PropertyGroup><Own>true</Own></PropertyGroup></Project>\n"
    repository.commit({"a.csproj": content, "own.targets": own, "a.cs": weak()})
    dotnet(repository.path, "restore")

    assert cli.main(["scan"]) == 1

    assert report(private_folder)["did_not_run"] == []
    assert found(private_folder) == [("a.cs", 3, "CA5351")]


def test_failed_build_is_never_a_pass(
    repository: GitRepository, private_folder: Path, dotnet: Callable[..., str], framework: str
) -> None:
    files = {"good/good.csproj": project(framework), "good/a.cs": weak(), "bad/bad.csproj": project(framework)}
    repository.commit({**files, "bad/b.cs": "public class {\n", "new/new.csproj": project(framework)})
    dotnet(repository.path / "good", "restore")
    dotnet(repository.path / "bad", "restore")

    assert cli.main(["scan"]) == 1
    # The others are still checked.
    assert found(private_folder) == [("good/a.cs", 3, "CA5351")]
    bad, new = report(private_folder)["did_not_run"]
    assert "bad/bad.csproj does not build: bad/b.cs: CS1001" in bad
    assert "new/new.csproj does not build: " in new
    assert "restore" in new

    repository.commit({"good/a.cs": "public static class Fine { }\n"})
    assert cli.main(["scan"]) == 2


def test_missing_sdk_is_never_a_pass(
    repository: GitRepository, private_folder: Path, dotnet: Callable[..., str], framework: str
) -> None:
    repository.commit(
        {
            "old/global.json": json.dumps({"sdk": {"version": "5.0.100", "rollForward": "disable"}}),
            "old/src/old.csproj": project(framework),
            "a/a.csproj": project(framework),
            "a/a.cs": weak(),
        }
    )
    dotnet(repository.path / "a", "restore")

    assert cli.main(["scan"]) == 1

    assert found(private_folder) == [("a/a.cs", 3, "CA5351")]
    (problem,) = report(private_folder)["did_not_run"]
    assert "old/src/old.csproj does not build: " in problem


def test_sdk_of_global_json_is_used(
    repository: GitRepository, private_folder: Path, dotnet: Callable[..., str], workspace: Path
) -> None:
    versions = re.findall(r"^(\d+)(\S+)", dotnet(workspace, "--list-sdks"), re.MULTILINE)
    for number, (major, rest) in enumerate(versions):
        sdk = json.dumps({"sdk": {"version": major + rest, "rollForward": "disable"}})
        name = f"p{number}"
        repository.commit(
            {f"{name}/global.json": sdk, f"{name}/a.csproj": project(f"net{major}.0"), f"{name}/a.cs": weak()}
        )
        dotnet(repository.path / name, "restore")

    assert cli.main(["scan"]) == 1

    assert report(private_folder)["did_not_run"] == []
    assert found(private_folder) == [(f"p{number}/a.cs", 3, "CA5351") for number in range(len(versions))]


def test_hidden_findings_and_disabled_rules_are_told(
    repository: GitRepository, private_folder: Path, dotnet: Callable[..., str], framework: str
) -> None:
    repository.commit(
        {
            "a.csproj": project(framework, "<NoWarn>$(NoWarn);CA5350</NoWarn>"),
            "a.cs": weak(before="#pragma warning disable CA5351"),
            ".editorconfig": "root = true\n[*.cs]\ndotnet_diagnostic.CA5394.severity = none\n",
        }
    )
    dotnet(repository.path, "restore")

    assert cli.main(["scan"]) == 0

    assert notes(private_folder) == [
        "findings hidden by comments or attributes in the code: 1",
        "security rules that the project turns off: CA5350, CA5394",
    ]


@pytest.mark.parametrize(
    ("settings", "header"),
    [
        ("<AnalysisLevel>none</AnalysisLevel><RunAnalyzers>false</RunAnalyzers>", ""),
        ("<AnalysisLevel>5.0</AnalysisLevel><AnalysisMode>None</AnalysisMode>", ""),
        ("<AnalysisLevelSecurity>none</AnalysisLevelSecurity><ErrorLog>mine.sarif</ErrorLog>", ""),
        (
            "<Configuration>Release</Configuration><Platform>x64</Platform><UseArtifactsOutput>true</UseArtifactsOutput>",
            "",
        ),
        ("", "// <auto-generated/>"),
    ],
)
def test_project_cannot_turn_the_check_off(  # noqa: PLR0913, PLR0917
    repository: GitRepository,
    private_folder: Path,
    dotnet: Callable[..., str],
    framework: str,
    settings: str,
    header: str,
) -> None:
    shared = f"<Project><PropertyGroup>{settings}</PropertyGroup></Project>\n"
    repository.commit({"Directory.Build.props": shared, "a.csproj": project(framework), "a.cs": weak(before=header)})
    dotnet(repository.path, "restore")

    assert cli.main(["scan"]) == 1

    assert found(private_folder) == [("a.cs", 3, "CA5351")]


def test_files_outside_the_build_are_told(
    repository: GitRepository, private_folder: Path, dotnet: Callable[..., str], framework: str
) -> None:
    repository.commit(
        {
            "a/a.csproj": project(framework, items='<Compile Remove="old.cs" />'),
            "a/a.cs": "public static class Fine { }\n",
            "a/old.cs": weak(),
            "loose.cs": weak(),
            "tests/helper.cs": weak(),
            "MyApp.Tests/MyApp.Tests.csproj": project(framework),
            "MyApp.Tests/b.cs": weak(),
        }
    )
    dotnet(repository.path / "a", "restore")
    # Ignored by Git, but compiled.
    (repository.path / ".git/info").mkdir(exist_ok=True)
    (repository.path / ".git/info/exclude").write_text("made.cs\n", encoding="utf-8")
    (repository.path / "a/made.cs").write_text(weak("Made"), encoding="utf-8")

    assert cli.main(["scan"]) == 0

    gap = "dotnet-analyzers: C# files that no project compiles, so not checked (2): a/old.cs, loose.cs"
    assert report(private_folder)["gaps"] == [gap]
    assert notes(private_folder) == [
        "projects for tests are not checked (1): MyApp.Tests/MyApp.Tests.csproj",
        "findings in files that are generated, or not in Git, are left out: 1",
    ]


def test_push_tells_when_the_working_folder_differs(
    repository: GitRepository, private_folder: Path, dotnet: Callable[..., str], framework: str, push_head: Scan
) -> None:
    repository.commit({"a.csproj": project(framework), "a.cs": weak(), "b.txt": "x"})
    dotnet(repository.path, "restore")
    (repository.path / "a.cs").write_text("public static class Fine { }\n", encoding="utf-8")
    (repository.path / "b.txt").write_text("y", encoding="utf-8")
    (repository.path / "new.cs").write_text("public static class New { }\n", encoding="utf-8")

    assert push_head() == 0
    title = "dotnet-analyzers: checked as in the working folder, which differs from the pushed commit"
    assert report(private_folder)["gaps"] == [f"{title} (2): a.cs, new.cs"]

    repository.git("rm", "--quiet", "--force", "--cached", "a.csproj")
    (repository.path / "a.csproj").unlink()
    assert push_head() == 2
    assert "not in the working folder" in report(private_folder)["did_not_run"][0]


@pytest.mark.parametrize("kind", ["web", "wpf", "console"])
def test_other_kinds_of_projects(
    repository: GitRepository, private_folder: Path, dotnet: Callable[..., str], framework: str, kind: str
) -> None:
    sdk = "Microsoft.NET.Sdk.Web" if kind == "web" else "Microsoft.NET.Sdk"
    properties = "<OutputType>Exe</OutputType>"
    target = framework
    main = "public static class Program { public static void Main() { } }\n"
    files = {"weak.cs": weak()}
    if kind == "wpf":
        target, properties, main = f"{framework}-windows", "<UseWPF>true</UseWPF>", ""
        window = '<UserControl x:Class="App.View" xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"'
        files["View.xaml"] = (
            f'{window} xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml" xmlns:a="clr-namespace:App"><a:Own /></UserControl>\n'
        )
        files["View.xaml.cs"] = (
            "namespace App;\npublic partial class View { public View() { InitializeComponent(); } }\n"
            "public class Own : System.Windows.Controls.Control { }\n"
        )
    elif kind == "web":
        page = '@page "/"\n@{ var x = System.Security.Cryptography.MD5.HashData(new byte[1]); }\n<p>@x.Length</p>\n'
        files["Pages/Index.cshtml"] = page
        files["wwwroot/a.css"] = "p { }\n"
    repository.commit({"a.csproj": project(target, properties, sdk=sdk), "main.cs": main, **files})
    dotnet(repository.path, "restore")
    before = {item for item in snapshot(repository.path) if "\\.git\\" not in item[0]}

    assert cli.main(["scan"]) == 1

    assert report(private_folder)["did_not_run"] == []
    expected = [("Pages/Index.cshtml", 2, "CA5351")] if kind == "web" else []
    assert found(private_folder) == [*expected, ("weak.cs", 3, "CA5351")]
    assert {item for item in snapshot(repository.path) if "\\.git\\" not in item[0]} == before


@pytest.mark.parametrize(
    ("file", "expected"),
    [
        ("tests/A/A.csproj", True),
        ("src/A.Tests/A.Tests.csproj", True),
        ("src/AppTests.csproj", True),
        ("src/App.UnitTests.csproj", True),
        ("src/Contest/Contest.csproj", False),
        ("src/Latest.csproj", False),
        ("src/TestTools.csproj", False),
    ],
)
def test_projects_for_tests(file: str, expected: bool) -> None:
    assert is_test_project(file) is expected
