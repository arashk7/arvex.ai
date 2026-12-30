"""Approval-gated terminal plugin service."""

from ..tools.terminal import run_command


class TerminalPlugin:
    def __init__(self, directory, *, confirm=None, approval_mode="ask"):
        self.directory, self.confirm, self.approval_mode = directory, confirm, approval_mode

    def execute(self, command, cwd=".", timeout=30, *, check=None):
        return run_command(self.directory, command, cwd, timeout=timeout,
                           confirm=self.confirm, approval_mode=self.approval_mode, check=check)
