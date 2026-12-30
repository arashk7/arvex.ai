"""Approval policy shared by local agents and standalone clients."""

from dataclasses import dataclass
from pathlib import Path
import shlex
import sys

from ..errors import ArvexError


APPROVAL_MODES = ("ask", "always")


def validate_approval_mode(mode):
    if mode not in APPROVAL_MODES:
        raise ArvexError("Approval mode must be ask or always.")


@dataclass(frozen=True)
class ApprovalRequest:
    operation: str
    path: Path
    content: str = ""
    reason: str = "User verification is required."
    warning: str | None = None

    @property
    def message(self):
        lines = [self.reason, f"Operation: {self.operation}; path: {str(self.path)!r}"]
        if self.warning:
            lines.append("WARNING: " + self.warning)
        if self.content:
            label = "Command" if self.operation == "execute" else "New contents"
            lines.append(f"{label}: {self.content!r}")
        return "\n".join(lines)


def console_approval(request):
    """Show exact tool arguments and fail closed without an interactive user."""
    print(request.message, file=sys.stderr)
    if not sys.stdin.isatty():
        return False
    try:
        return input("Allow this operation once? [y/N] ").strip().lower() in ("y", "yes")
    except (EOFError, KeyboardInterrupt):
        return False


def command_warning(command):
    """Only literal shell builtins are known safe; arbitrary programs need review.

    A shell command can escape its cwd, run project scripts, or hide destructive
    behavior in substitutions. A denylist cannot prove those commands safe.
    """
    try:
        words = shlex.split(command)
    except ValueError:
        words = []
    if (words and not any(char in command for char in "$`;&|<>\\\n\r(){}*?[]~")
            and (words[0] in ("echo", "printf", "true", "false") or words == ["pwd"])):
        return None
    return ("Potentially hazardous shell command: it can modify or delete data, access paths outside "
            "the project, use the network, or execute other code. Review the entire command.")
