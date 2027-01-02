"""Run one reviewed shell command in the workspace."""

import os
import subprocess
from tempfile import TemporaryFile

HEAD, TAIL = 4_000, 10_000


def run_command(*, workspace, command):
    environment = {**os.environ, "TERM": "dumb", "NO_COLOR": "1", "GIT_TERMINAL_PROMPT": "0", "PAGER": "cat"}
    try:
        import pwd

        environment["HOME"] = pwd.getpwuid(os.getuid()).pw_dir
    except (ImportError, KeyError):
        pass
    with TemporaryFile() as output:
        # The command stays in this tool's process group, so stopping the run or reaching the tool's time limit ends it too.
        status = subprocess.run(["/bin/sh", "-c", command], cwd=workspace, env=environment, stdin=subprocess.DEVNULL,
                                stdout=output, stderr=subprocess.STDOUT, check=False).returncode
        size = output.seek(0, os.SEEK_END)
        output.seek(0)
        if size <= HEAD + TAIL:
            text = output.read().decode("utf-8", "replace")
        else:
            text = output.read(HEAD).decode("utf-8", "replace")
            output.seek(size - TAIL)
            text += f"\n… {size - HEAD - TAIL:,} bytes omitted …\n" + output.read().decode("utf-8", "replace")
    return {"exit_code": status, "output": text}
