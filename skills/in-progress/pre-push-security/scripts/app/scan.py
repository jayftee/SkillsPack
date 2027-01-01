"""Run the checks on a push or on the files on disk."""

from __future__ import annotations

from collections.abc import Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
import os
from pathlib import Path
import time

from app.__main__ import describe
from app.baseline import BASELINE_FILE, Baseline, Entry, load_baseline
from app.checks import CHECKS, Check
from app.context import Context, Result, Subject
from app.errors import SkillError
from app.findings import Finding, merge_findings
from app.programs import ProgramTimeoutError
from app.scope import Push, Target, export_commit, files_on_disk, find_projects, list_history
from app.settings import Settings, private_folder
from app.state import Condition, State, check_installation

WORKERS = min(8, max(2, (os.cpu_count() or 2) // 2))
"""How many checks run at the same time. Most scanners already use several processors."""


class Status(StrEnum):
    """What happened to a check."""

    RAN = "ran"
    FAILED = "failed"
    """It should have run and did not, for any reason."""
    BLOCKED = "blocked"
    NOT_NEEDED = "not needed"


@dataclass(frozen=True)
class Outcome:
    """What happened to one check."""

    check: str
    status: Status
    reason: str = ""
    result: Result = field(default_factory=Result)
    seconds: float = 0


@dataclass(frozen=True)
class Scan:
    """Everything a scan found and did."""

    findings: tuple[Finding, ...]
    outcomes: tuple[Outcome, ...]
    accepted: tuple[tuple[Finding, Entry], ...] = ()
    """Left out of the findings, because the project accepts them."""
    objections: tuple[str, ...] = ()
    """Why some entries of the baseline do not accept the finding that they name."""
    accepted_in_code: tuple[Finding, ...] = ()
    """Left out of the findings, because a noqa comment in the code names the rule."""
    unused: tuple[Entry, ...] = ()
    """Entries of the baseline that no longer match anything."""


class Scanner:
    """Runs the checks and collects what they return."""

    def __init__(self, repository: Path, settings: Settings, *, deep: bool = False) -> None:
        """Find out which tools can be used."""
        self.deep = deep
        self.repository = repository
        self.settings = settings
        self.state = State(private_folder())
        self.conditions = check_installation(settings, private_folder())
        self.checks = CHECKS
        self.outcomes: list[Outcome] = []
        self.findings: dict[str, Finding] = {}
        self.entries: dict[str, Entry] = {}
        self.accepted: dict[str, tuple[Finding, Entry]] = {}
        self.accepted_in_code: dict[str, Finding] = {}
        self.objections: dict[str, str] = {}

    def scan_disk(self, *, history: bool = False) -> Scan:
        """Scan the files on disk, and every commit if asked."""
        target = files_on_disk(self.repository)
        commits = list_history(self.repository) if history else ()
        with ThreadPoolExecutor(WORKERS) as pool:
            baseline = self._load_baseline(target)
            files = self._start(pool, self._subject(target), self.checks)
            subject = Subject(self.repository, target, commits=commits)
            older = self._start(pool, subject, [check for check in self.checks if check.reads_commits and commits])
            self._collect(files, baseline)
            self._collect(older, baseline)
        return self._scan(pushed=False)

    def scan_push(self, push: Push) -> Scan:
        """Scan the new commits, and the files of the last commit of each branch."""
        with ThreadPoolExecutor(WORKERS) as pool:
            history = []
            if push.commits:
                subject = Subject(self.repository, Target(self.repository, ()), commits=push.commits, tips=push.tips)
                history = self._start(pool, subject, [check for check in self.checks if check.reads_commits])
            for tip in push.tips:
                try:
                    with export_commit(self.repository, tip) as target:
                        checks = [check for check in self.checks if not check.reads_commits]
                        self._collect(
                            self._start(pool, self._subject(target, tip), checks), self._load_baseline(target)
                        )
                except SkillError as error:
                    # Keep what was found: the copy may only have failed to be deleted.
                    self.outcomes.append(Outcome(f"copy of commit {tip[:8]}", Status.FAILED, str(error)))
            # The commits belong to no branch in particular, so the baseline of each one counts.
            self._collect(history, Baseline(self.entries))
        return self._scan(pushed=True)

    def _load_baseline(self, target: Target) -> Baseline:
        """Read the accepted findings. If the file is not valid, nothing is accepted and the scan is incomplete."""
        try:
            baseline = load_baseline(target)
        except SkillError as error:
            self.outcomes.append(Outcome(BASELINE_FILE, Status.FAILED, str(error)))
            return Baseline()
        self.entries |= baseline.entries
        return baseline

    def _subject(self, target: Target, *tips: str) -> Subject:
        return Subject(self.repository, target, tuple(find_projects(target.files)), tips=tips)

    def _start(self, pool: ThreadPoolExecutor, subject: Subject, checks: Iterable[Check]) -> list[Future[Outcome]]:
        return [pool.submit(self._run, check, subject) for check in checks]

    def _collect(self, futures: Iterable[Future[Outcome]], baseline: Baseline) -> None:
        """Wait for a group of checks. Groups are merged separately, because two branches often hold the same code."""
        outcomes = [future.result() for future in futures]
        self.outcomes += outcomes
        for finding in merge_findings(finding for outcome in outcomes for finding in outcome.result.findings):
            entry = baseline.entries.get(finding.fingerprint)
            objection = entry.find_objection(finding, date.today()) if entry else ""
            if entry and not objection:
                self.accepted[finding.fingerprint] = (finding, entry)
                continue
            if finding.accepted_in_code and not finding.secret:
                # Without another tool, there is nothing new to tell: Ruff only counts what its comments hide.
                if finding.tools != ("ruff",):
                    self.accepted_in_code[finding.fingerprint] = finding
                continue
            self.findings.setdefault(finding.fingerprint, finding)
            if objection:
                self.objections[finding.fingerprint] = f"{finding.file}: {finding.rule}: {objection}"

    def _scan(self, *, pushed: bool) -> Scan:
        findings = sorted(self.findings.values(), key=lambda finding: -finding.severity)
        # A finding that one branch accepts and another does not still counts.
        accepted = [item for name, item in self.accepted.items() if name not in self.findings]
        return Scan(
            tuple(findings),
            tuple(self.outcomes),
            tuple(accepted),
            tuple(self.objections.values()),
            tuple(item for name, item in self.accepted_in_code.items() if name not in self.findings),
            tuple(self._find_unused(pushed=pushed)),
        )

    def _find_unused(self, *, pushed: bool) -> list[Entry]:
        """Return the entries to clean up.

        If a check did not run, its entries match nothing although they are still needed, so none is returned. A push
        searches only new commits for secrets, so it cannot tell whether a false positive is still there.
        """
        if any(
            outcome.status in {Status.FAILED, Status.BLOCKED} or outcome.result.problems for outcome in self.outcomes
        ):
            return []
        return [
            entry
            for name, entry in self.entries.items()
            if name not in self.findings and name not in self.accepted and not (pushed and entry.false_positive)
        ]

    def _run(self, check: Check, subject: Subject) -> Outcome:
        """Run one check. Whatever goes wrong, the result says so."""
        if check.languages and not check.languages & subject.languages:
            return Outcome(check.name, Status.NOT_NEEDED, f"no {' or '.join(sorted(check.languages))} code")
        if outcome := self._find_obstacle(check):
            return outcome
        assert check.adapter is not None  # noqa: S101
        start = time.monotonic()
        context = Context(check.name, subject, self.settings, self.state, start + check.time_limit, self.deep)
        try:
            result = check.adapter(context)
        except ProgramTimeoutError:
            reason = f"stopped, because it took more than {check.time_limit} seconds"
        except SkillError as error:
            reason = str(error)
        except Exception as error:
            reason = f"unexpected error: {describe(error)}"
        else:
            return Outcome(check.name, Status.RAN, result=result, seconds=time.monotonic() - start)
        return Outcome(check.name, Status.FAILED, reason, seconds=time.monotonic() - start)

    def _find_obstacle(self, check: Check) -> Outcome | None:
        """Say why a check cannot start, if it cannot."""
        for tool in check.tools:
            condition, reason = self.conditions[tool]
            if condition is Condition.BLOCKED:
                return Outcome(check.name, Status.BLOCKED, f"{tool} is blocked in settings.json")
            if condition is not Condition.INSTALLED:
                details = f" ({reason})" if reason else ""
                return Outcome(check.name, Status.FAILED, f'{tool} is {condition}{details}. Run "setup --repair"')
        if check.needs_dotnet and not Path(self.state.programs.get("dotnet", "missing")).is_file():
            reason = 'the .NET SDK was not found. Install it, then run "setup --repair"'
            return Outcome(check.name, Status.FAILED, reason)
        if check.adapter is None:
            return Outcome(check.name, Status.FAILED, "this check is not written yet")
        return None
