"""Bounded shell execution without an MCP dependency."""

import math
import os
from pathlib import Path
import selectors
import signal
import subprocess
import time

from ..errors import ArvexError
from .permissions import ApprovalRequest, command_warning, validate_approval_mode


OUTPUT_LIMIT = 12_000


class TerminalApprovalRequired(ArvexError):
    def __init__(self, request):
        super().__init__(request.message + "\nCommand denied; explicit confirmation was not provided.")
        self.request = request


def run_command(project, command, cwd=".", timeout=30, *, confirm=None, approval_mode="ask", check=None):
    validate_approval_mode(approval_mode)
    if not isinstance(command, str) or not command.strip() or len(command) > 12_000 or "\x00" in command:
        raise ArvexError("Provide a shell command of 1–12,000 characters.")
    if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or not 0 < timeout <= 120:
        raise ArvexError("Command timeout must be greater than zero and at most 120 seconds.")
    project = Path(project).resolve(strict=True)
    if not isinstance(cwd, str) or "\x00" in cwd:
        raise ArvexError("Provide a valid working directory.")
    directory = (project / cwd).resolve(strict=True)
    if not directory.is_dir():
        raise ArvexError("The command working directory must be a directory.")
    warning = command_warning(command)
    request = ApprovalRequest("execute", directory, command,
                              "Terminal commands require explicit confirmation.", warning)
    if (approval_mode != "always" or warning is not None) and (confirm is None or confirm(request) is not True):
        raise TerminalApprovalRequired(request)
    if check is not None:
        check()
    return run_process(command, shell=True, cwd=directory, timeout=timeout)


def run_process(command, *, timeout, cwd=None, env=None, stdin=None, shell=False, output_limit=OUTPUT_LIMIT):
    """Drain bounded output and kill the process group; callers authorize execution.

    Accept an argv list for trusted control programs without involving a shell.
    A file descriptor for stdin avoids buffering large workspace transfers.
    """
    with subprocess.Popen(command, shell=shell, cwd=cwd, env=env,
                          stdin=subprocess.DEVNULL if stdin is None else stdin,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True) as process:
        output = bytearray()
        truncated, timed_out = False, False
        deadline = time.monotonic() + timeout
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while selector.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out = True
                        break
                    for key, _ in selector.select(remaining):
                        chunk = os.read(key.fd, 8192)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        room = output_limit - len(output)
                        output.extend(chunk[:room])
                        truncated |= len(chunk) > room
                if not timed_out:
                    try:
                        process.wait(timeout=max(0, deadline - time.monotonic()))
                    except subprocess.TimeoutExpired:
                        timed_out = True
        finally:
            # Stop descendants too, including commands that outlive their shell.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
    return {"output": output.decode("utf-8", errors="replace"), "exit_code": process.returncode,
            "timed_out": timed_out, "truncated": truncated}

