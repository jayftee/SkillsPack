"""Tests of the check with the real dep-scan, cdxgen and vulnerability database."""

from __future__ import annotations

import _winapi
from collections.abc import Callable, Iterator
from datetime import timedelta
import json
import os
from pathlib import Path
import shutil
import socket
import threading
from typing import Any
import zipfile

from app import cli, depscan
from app.context import Context
from app.csharp_packages import check_nuget_packages
from app.depscan import check_with_depscan
from app.findings import Finding, Severity, merge_findings
import pytest
from tests.fake_scanners import block, push, report
from tests.helpers import GIT_ROOT, GitRepository, snapshot

pytestmark = [pytest.mark.network, pytest.mark.usefixtures("no_copy_left")]

ZERO = "0" * 40
USES_REQUESTS = "import sys\n\nimport requests\n\nprint(requests.get(sys.argv[1]).text)\n"
USES_JSON = "using Newtonsoft.Json;\nSystem.Console.WriteLine(JsonConvert.DeserializeObject(args[0]));\n"
PINNED = "requests==2.19.0\nidna==3.15\n"
SOURCES = """\
<configuration><packageSources><clear /><add key="n" value="https://api.nuget.org/v3/index.json" />
<add key="p" value="{}" /></packageSources></configuration>
"""
PROJECT = """\
<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><OutputType>Exe</OutputType><TargetFramework>{}</TargetFramework>
</PropertyGroup><ItemGroup>{}</ItemGroup></Project>
"""
OLD_JSON = '<PackageReference Include="Newtonsoft.Json" Version="12.0.1" />'


@pytest.fixture(autouse=True)
def real_depscan(  # noqa: PLR0913, PLR0917
    dotnet: Callable[..., str],  # noqa: ARG001
    depscan_tools: Path,
    installed_tools: Path,
    use_program: Callable[[str, Path], None],
    use: Callable[..., None],
    repository: GitRepository,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scan with dep-scan only, from a folder with a space in its path, and with the PATH that run.sh gives."""
    tools = installed_tools / "real tools"
    tools.mkdir()
    for name in ("venv-depscan", "node"):
        _winapi.CreateJunction(str(depscan_tools / name), str(tools / name))
    (installed_tools / "cache/dep-scan").mkdir(parents=True)
    _winapi.CreateJunction(str(depscan_tools / "cache/dep-scan/vdb"), str(installed_tools / "cache/dep-scan/vdb"))
    use_program("dep-scan", tools / "venv-depscan/Scripts/depscan.exe")
    use_program("cdxgen", tools / "node/node_modules/@cdxgen/cdxgen/bin/cdxgen.js")
    file = installed_tools / "state.json"
    state = json.loads(file.read_text(encoding="utf-8"))
    state["programs"]["node"] = shutil.which("node")
    file.write_text(json.dumps(state), encoding="utf-8")
    folders = [GIT_ROOT / name / "bin" for name in ("ucrt64", "mingw64", "clangarm64", "usr")]
    monkeypatch.setenv("PATH", os.pathsep.join(str(folder) for folder in folders if folder.is_dir()))
    repository.commit({".gitignore": "bin/\nobj/\n", "src/a.py": None})
    use(dep_scan=check_with_depscan)


@pytest.fixture
def environment(workspace: Path) -> Callable[..., Path]:
    """Return a function that makes a Python environment which holds only the names of packages."""

    def make(**versions: str) -> Path:
        folder = workspace / "environment"
        for name, version in versions.items():
            details = folder / f"Lib/site-packages/{name}-{version}.dist-info"
            details.mkdir(parents=True)
            (details / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
        return folder

    return make


@pytest.fixture
def private_source(workspace: Path) -> Path:
    """Return a folder with a private NuGet package."""
    folder = workspace / "private source"
    folder.mkdir()
    details = "<id>Private.Example</id><version>1.0.0</version><authors>x</authors><description>x</description>"
    with zipfile.ZipFile(folder / "Private.Example.1.0.0.nupkg", "w") as package:
        package.writestr("Private.Example.nuspec", f"<package><metadata>{details}</metadata></package>")
        package.writestr("lib/netstandard2.0/_._", "")
    return folder


@pytest.fixture
def contacted(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Record every attempt to use the internet. Nothing is ever answered."""
    attempts: list[str] = []
    with socket.create_server(("127.0.0.1", 0)) as server:

        def listen() -> None:
            while True:
                try:
                    connection, _ = server.accept()
                except OSError:
                    return
                with connection:
                    attempts.append(connection.recv(200).decode(errors="replace"))

        threading.Thread(target=listen, daemon=True).start()
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            monkeypatch.setenv(name, f"http://127.0.0.1:{server.getsockname()[1]}")
        for name in ("NO_PROXY", "no_proxy"):
            monkeypatch.delenv(name, raising=False)
        yield attempts


def framework(dotnet: Callable[..., str], folder: Path) -> str:
    return f"net{dotnet(folder, '--version').split('.')[0]}.0"


def found(private_folder: Path) -> dict[tuple[str, str], dict[str, Any]]:
    return {(item["file"], item["rule"]): item for item in report(private_folder)["findings"]}


def problems(private_folder: Path) -> str:
    return "\n".join(report(private_folder)["did_not_run"])


def files_of(folder: Path) -> set[tuple[str, int]]:
    return {item for item in snapshot(folder) if "\\.git\\" not in item[0]}


def test_both_languages(  # noqa: PLR0913, PLR0917
    repository: GitRepository,
    private_folder: Path,
    dotnet: Callable[..., str],
    private_source: Path,
    use: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    workspace: Path,
) -> None:
    private = '<PackageReference Include="Private.Example" Version="1.0.0" />'
    target = framework(dotnet, workspace)
    repository.commit(
        {
            "nuget.config": SOURCES.format(private_source),
            # cdxgen skips folders with such a name.
            "build/py/requirements.txt": PINNED,
            "build/py/main.py": USES_REQUESTS,
            # dep-scan handles several projects of one language in another way than a single one.
            "other/requirements.txt": "PyYAML==5.3\n",
            "other/main.py": "print(1)\n",
            "a b/old.csproj": PROJECT.format(target, OLD_JSON + private),
            "a b/Program.cs": USES_JSON,
            # It needs the old package only through the other project.
            "uses/uses.csproj": PROJECT.format(target, '<ProjectReference Include="../a b/old.csproj" />'),
            "uses/Program.cs": "System.Console.WriteLine(1);\n",
            # These files of the project would hide every finding.
            ".depscan/decisions.toml": 'version = 1\n[[decision]]\nstate = "false_positive"\nreason = "x"\n',
            ".config/depscan.toml": "[scan]\nmalware_only = true\n",
        }
    )
    dotnet(repository.path / "uses", "restore")
    before = files_of(repository.path)
    seen: list[list[str]] = []
    run = Context.run

    def record(self: Context, arguments: list[str], **options: Any) -> Any:
        seen.append(arguments)
        if names := [item.partition("=")[2] for item in arguments if item.startswith("--internal-package-prefix-file")]:
            seen.append(Path(names[0]).read_text(encoding="utf-8").split())
        return run(self, arguments, **options)

    monkeypatch.setattr(Context, "run", record)
    use(dep_scan=check_with_depscan, nuget=check_nuget_packages)
    monkeypatch.setenv("VIRTUAL_ENV", str(workspace / "not ours"))
    monkeypatch.setenv("DEPSCAN_SEVERITY", "critical")
    tip = repository.git("rev-parse", "HEAD")

    assert push(monkeypatch, f"refs/heads/main {tip} refs/heads/main {ZERO}") == 1

    assert problems(private_folder) == ""
    items = found(private_folder)
    python = items["build/py/requirements.txt", "CVE-2018-18074 requests"]
    assert (python["severity"], python["tools"]) == ("high", ["dep-scan"])
    assert python["usage"] == "your code uses it"
    assert items["other/requirements.txt", "CVE-2020-14343 pyyaml"]["severity"] == "critical"
    csharp = items["a b/old.csproj", "GHSA-5crp-9r3c-p9vr Newtonsoft.Json"]
    assert (csharp["severity"], csharp["tools"]) == ("high", ["dep-scan", "nuget"])
    assert csharp["usage"] == "your code uses it"
    assert "13.0.1" in csharp["advice"]
    assert items["uses/uses.csproj", "GHSA-5crp-9r3c-p9vr Newtonsoft.Json"]["tools"] == ["dep-scan", "nuget"]
    assert not any("idna" in rule for _, rule in items)
    assert ["Private.Example"] in seen
    assert files_of(repository.path) == before
    assert not (workspace / "not ours").exists()
    (notes,) = [item["notes"] for item in report(private_folder)["checks"] if item["name"] == "dep-scan"]
    assert any("not assessed by dep-scan" in note and "exposure" in note for note in notes)


def test_python_environment_is_neither_run_nor_changed(
    repository: GitRepository, private_folder: Path, environment: Callable[..., Path]
) -> None:
    folder = environment(requests="2.19.0", PyYAML="5.3")
    repository.commit(
        {"pyproject.toml": '[project]\nname = "x"\ndependencies = ["requests"]\n', "main.py": USES_REQUESTS}
    )
    assert cli.main(["set-python", str(folder), str(repository.path)]) == 0
    before = snapshot(folder)

    assert cli.main(["scan"]) == 1

    assert ("pyproject.toml", "CVE-2018-18074 requests") in found(private_folder)
    # The project does not need the other package.
    assert not any("yaml" in rule for _, rule in found(private_folder))
    assert snapshot(folder) == before


def test_nothing_is_sent_out(repository: GitRepository, private_folder: Path, contacted: list[str]) -> None:
    repository.commit({"requirements.txt": "private-example==1.0.0\nrequests==2.19.0\n"})
    with socket.create_connection(("127.0.0.1", int(os.environ["HTTPS_PROXY"].rpartition(":")[2]))) as connection:
        connection.sendall(b"test")
        connection.recv(1)
    assert contacted == ["test"]

    assert cli.main(["scan"]) == 1

    assert contacted == ["test"]
    assert problems(private_folder) == ""


def test_clean_project(repository: GitRepository, private_folder: Path) -> None:
    repository.commit({"requirements.txt": "six==1.17.0 --hash=sha256:00\n", "a.py": "import six\n"})

    assert cli.main(["scan"]) == 0

    assert report(private_folder)["findings"] == []
    assert problems(private_folder) == ""


@pytest.mark.parametrize("blocked", [False, True])
def test_packages_that_cdxgen_leaves_out(repository: GitRepository, private_folder: Path, *, blocked: bool) -> None:
    repository.commit({"requirements.txt": "pip==26.3\nsetuptools==84.2.1\nsix==1.17.0\n"})
    if blocked:
        block(private_folder, "pip-audit")

    assert cli.main(["scan"]) == 0

    content = report(private_folder)
    (notes,) = [item["notes"] for item in content["checks"] if item["name"] == "dep-scan"]
    assert any(note == "only pip-audit checks these (2): pip, setuptools" for note in notes) == (not blocked)
    assert ("dep-scan: dep-scan cannot check these (2): pip, setuptools" in content["gaps"]) == blocked


def test_no_packages(repository: GitRepository, private_folder: Path) -> None:
    repository.commit({"a.py": "x = 1\n"})

    assert cli.main(["scan"]) == 0
    (notes,) = [item["notes"] for item in report(private_folder)["checks"] if item["name"] == "dep-scan"]
    assert notes == ["no package to check"]


def test_project_that_cannot_be_listed(
    repository: GitRepository, private_folder: Path, dotnet: Callable[..., str], workspace: Path
) -> None:
    """The other projects are still checked."""
    repository.commit(
        {
            "a/pyproject.toml": '[project]\nname = "x"\ndependencies = ["requests"]\n',
            "b/requirements.txt": PINNED,
            "c/c.csproj": PROJECT.format(framework(dotnet, workspace), OLD_JSON),
        }
    )

    assert cli.main(["scan"]) == 1

    assert "a/pyproject.toml: its packages are not all pinned" in problems(private_folder)
    assert "c/c.csproj: its packages are not restored" in problems(private_folder)
    assert ("b/requirements.txt", "CVE-2018-18074 requests") in found(private_folder)


def test_lost_package_is_never_a_pass(
    repository: GitRepository, private_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the files that we write, cdxgen finds nothing."""
    repository.commit({"requirements.txt": "six==1.17.0\n", "a.py": "import six\n"})
    copy = depscan._copy_code

    def damage(context: Context, code: Path, packages: depscan.Packages) -> None:
        copy(context, code, packages)
        for file in code.rglob("requirements.txt"):
            file.write_text("idna==3.15\n", encoding="utf-8")

    monkeypatch.setattr(depscan, "_copy_code", damage)

    assert cli.main(["scan"]) == 2
    assert "packages that dep-scan did not check (1): six 1.17.0" in problems(private_folder)


@pytest.mark.parametrize("damage", ["database", "cdxgen"])
def test_crash_is_never_a_pass(
    repository: GitRepository,
    private_folder: Path,
    workspace: Path,
    use_program: Callable[[str, Path], None],
    damage: str,
) -> None:
    repository.commit({"requirements.txt": PINNED})
    if damage == "cdxgen":
        use_program("cdxgen", workspace / "a/b/c/d/cdxgen.js")
    else:
        database = private_folder / "cache/dep-scan/vdb"
        meta = json.loads((database / "vdb.meta").read_text(encoding="utf-8"))
        database.rmdir()  # Only the junction.
        database.mkdir()
        meta["created_utc"] = "2999-01-01T00:00:00+00:00"
        (database / "vdb.meta").write_text(json.dumps(meta), encoding="utf-8")
        for name in ("data.vdb7", "data.index.vdb7"):
            (database / name).write_bytes(b"damaged")

    assert cli.main(["scan"]) == 2
    assert problems(private_folder)


@pytest.mark.parametrize(("days", "code"), [(0.5, 0), (3, 0), (9, 2), (None, 2)])
@pytest.mark.usefixtures("contacted")
def test_old_database_without_a_network(
    repository: GitRepository,
    private_folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    days: float | None,
    code: int,
) -> None:
    age = None if days is None else timedelta(days=days)
    repository.commit({"requirements.txt": "six==1.17.0\n"})
    monkeypatch.setattr(depscan, "_database_age", lambda: age)

    assert cli.main(["scan"]) == code

    assert ("could not be downloaded" in problems(private_folder)) == (code == 2)
    gaps = " ".join(report(private_folder)["gaps"])
    assert ("vulnerabilities of the last 4 days may be missing" in gaps) == (days == 3)


def test_usage_survives_a_merge() -> None:
    common = {"rule": "CVE-1 a", "file": "a.txt", "message": "x"}
    first = Finding(tools=("pip-audit",), severity=Severity.HIGH, **common)  # type: ignore[arg-type]
    second = Finding(tools=("dep-scan",), severity=Severity.LOW, usage="your code uses it", **common)  # type: ignore[arg-type]

    (merged,) = merge_findings([first, second])

    assert (merged.severity, merged.usage) == (Severity.HIGH, "your code uses it")


def test_low_grade_does_not_hide_a_finding() -> None:
    """See dep-scan's bugs 838 and 848."""
    packages = depscan.Packages()
    packages.add("nuget", "Newtonsoft.Json", "12.0.1", "a.csproj")
    axes = {"presence": "unlikely", "reach": "unlikely"}
    item = {"rule": "CVE-1", "severity": "high", "exploitability": {"grade": "low", "axes": axes}}

    (finding,) = depscan._findings(item, next(iter(packages.names)), packages)

    assert finding.severity is Severity.HIGH
