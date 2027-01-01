"""Exit codes and the error that ends the program with one."""

from __future__ import annotations

from enum import IntEnum

from app.redaction import redact


class ExitCode(IntEnum):
    """What the exit code tells the caller. CONTEXT.md section 8 explains each one."""

    PASSED = 0
    FINDINGS = 1
    INCOMPLETE = 2
    SETUP_NEEDED = 3
    FAILED = 4


class SkillError(Exception):
    """A problem to explain to the user without a traceback."""

    def __init__(self, message: str, code: ExitCode = ExitCode.FAILED) -> None:
        """Store the message, without secrets, and the exit code to end with."""
        super().__init__(redact(message))
        self.code = code
