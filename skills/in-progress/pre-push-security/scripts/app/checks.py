"""The checks of a scan: when each one is needed, and what runs it."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from app.context import Context, Result
from app.csharp_code import check_with_dotnet_analyzers
from app.csharp_packages import check_nuget_packages
from app.depscan import check_with_depscan
from app.devskim import check_with_devskim
from app.gitleaks import search_with_gitleaks
from app.last_run import only_when_needed
from app.python_code import check_with_bandit, check_with_ruff
from app.python_packages import check_python_packages
from app.scope import Language
from app.secret_search import search_with_own_rules
from app.semgrep import check_with_semgrep

Adapter = Callable[[Context], Result]


@dataclass(frozen=True, kw_only=True)
class Check:
    """One check, and when it is needed."""

    name: str
    """The same name as in SEVERITIES, and as in tools.json if it has a tool there."""
    adapter: Adapter | None = None
    """Empty until the adapter is written. Until then, the check counts as one that did not run."""
    languages: frozenset[Language] = frozenset(Language)
    """Run if any of these is found. Empty to run always."""
    tools: tuple[str, ...] = ()
    """What must be installed, by its name in tools.json."""
    needs_dotnet: bool = False
    reads_commits: bool = False
    """In a push, look at every new commit once, instead of the files of each branch."""
    time_limit: int = 120
    """In seconds."""


PYTHON = frozenset({Language.PYTHON})
CSHARP = frozenset({Language.CSHARP})
ALWAYS: frozenset[Language] = frozenset()

CHECKS = (
    Check(
        name="gitleaks",
        adapter=search_with_gitleaks,
        languages=ALWAYS,
        tools=("gitleaks",),
        reads_commits=True,
        time_limit=300,
    ),
    Check(
        name="secrets",
        adapter=search_with_own_rules,
        languages=ALWAYS,
        reads_commits=True,
        time_limit=300,
    ),
    Check(name="ruff", adapter=check_with_ruff, languages=PYTHON, tools=("ruff",)),
    Check(name="bandit", adapter=check_with_bandit, languages=PYTHON, tools=("bandit",)),
    Check(name="pip-audit", adapter=check_python_packages, languages=PYTHON, tools=("pip-audit",), time_limit=300),
    Check(
        name="dotnet-analyzers",
        adapter=check_with_dotnet_analyzers,
        languages=CSHARP,
        needs_dotnet=True,
        time_limit=600,
    ),
    Check(name="nuget", adapter=check_nuget_packages, languages=CSHARP, needs_dotnet=True, time_limit=300),
    Check(name="devskim", adapter=check_with_devskim, tools=("devskim",), time_limit=300),
    Check(name="semgrep", adapter=check_with_semgrep, tools=("semgrep", "semgrep-rules"), time_limit=300),
    Check(
        name="dep-scan",
        adapter=only_when_needed(check_with_depscan),
        tools=("dep-scan", "cdxgen"),
        time_limit=900,
    ),
)
"""Every check of a scan."""
