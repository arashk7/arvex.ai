"""Bounded shell execution without an MCP dependency."""

import math
import os
from pathlib import Path
import selectors
import signal
import subprocess
import time

from ..settings import ArvexError


OUTPUT_LIMIT = 12_000


def run_command(project, command, cwd=".", timeout=30):
    if not isinstance(command, str) or not command.strip() or len(command) > 12_000 or "\x00" in command:
        raise ArvexError("Provide a shell command of 1–12,000 characters.")
    if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or not 0 < timeout <= 120:
        raise ArvexError("Command timeout must be greater than zero and at most 120 seconds.")
    project = Path(project).resolve(strict=True)
    if not isinstance(cwd, str) or "\x00" in cwd:
        raise ArvexError("Provide a valid working directory.")
    directory = (project / cwd).resolve(strict=True)
    if not directory.is_relative_to(project) or not directory.is_dir():
        raise ArvexError("The command working directory must be inside the project.")
    # Commands intentionally run with the host user's permissions, not in a sandbox.
    with subprocess.Popen(command, shell=True, cwd=directory, stdin=subprocess.DEVNULL,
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
                        room = OUTPUT_LIMIT - len(output)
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

