"""Rootless Docker backend, using argv-only CLI calls and bounded I/O."""

from functools import lru_cache
import json
import os
from pathlib import Path
import re
import stat
import tarfile
from tempfile import TemporaryFile
from typing import Protocol
from uuid import uuid4

from ..errors import ArvexError
from ..tools.terminal import run_process


class SandboxBackend(Protocol):
    """Implementations are installed by trusted Python code, never loaded from a tool call."""
    def start(self, snapshot, directory, writable): ...
    def execute(self, request): ...
    def status(self): ...
    def terminate(self): ...


def keeper_script(seconds):
    # A same-UID command must not ptrace PID 1 or rewrite its timer through /proc,
    # including on hosts with permissive Yama settings. Any failure exits (--rm).
    return ("import ctypes,sys,time; "
            "result=ctypes.CDLL(None).prctl(4,0,0,0,0); "
            "sys.exit(1) if result else None; "
            f"time.sleep({seconds})")


@lru_cache(maxsize=1)
def worker_script():
    """Reuse the existing secure executors in an isolated, in-memory Python package.

    -I -S and empty package search paths prevent project/sitecustomize imports.
    No worker file is placed in the writable workspace.
    """
    package = Path(__file__).parent.parent
    code = ["import sys, types", "sys.path = [p for p in sys.path if p and p != '/workspace']"]
    for name in ("arvex_clt", "arvex_clt.tools", "arvex_clt.sandbox"):
        code.append(f"m = types.ModuleType({name!r}); m.__path__ = []; sys.modules[{name!r}] = m")
    for name, filename in (("errors", "errors.py"), ("tools.permissions", "tools/permissions.py"),
                           ("tools.file_manager", "tools/file_manager.py"), ("tools.scopes", "tools/scopes.py"),
                           ("tools.terminal", "tools/terminal.py"), ("sandbox.worker", "sandbox/worker.py")):
        module = "arvex_clt." + name
        source = (package / filename).read_text(encoding="utf-8")
        code.append(f"m = types.ModuleType({module!r}); m.__package__ = {module.rpartition('.')[0]!r}; "
                    f"sys.modules[{module!r}] = m; exec({source!r}, m.__dict__)")
    code.append("sys.modules['arvex_clt.sandbox.worker'].main()")
    return "\n".join(code)


class DockerBackend:
    def __init__(self, config):
        self.config = config
        self.name = "arvex-sandbox-" + uuid4().hex
        self.socket = Path(f"/run/user/{os.getuid()}/docker.sock")
        self.directory = None
        self.started = False
        self.closed = False
        self.cleanup_pending = False

    def _run(self, arguments, *, timeout=10, data=None, stdin=None, limit=64000):
        if self.directory is None:
            raise ArvexError("Docker control directory is unavailable.")
        command = ["/usr/bin/docker", "--host", "unix://" + str(self.socket), "--config", str(self.directory), *arguments]
        environment = {"PATH": "/usr/bin:/bin", "HOME": str(self.directory), "LANG": "C.UTF-8"}
        try:
            if data is not None:
                with TemporaryFile() as stream:
                    stream.write(data)
                    stream.seek(0)
                    return self._run(arguments, timeout=timeout, stdin=stream, limit=limit)
            result = run_process(command, timeout=timeout, stdin=stdin, env=environment, output_limit=limit)
        except OSError as error:
            raise ArvexError("Rootless Docker is unavailable; sandbox execution was refused.") from error
        if result["timed_out"] or result["truncated"]:
            raise ArvexError("Sandbox control operation exceeded its time or output limit.")
        if result["exit_code"]:
            # Do not expose Docker diagnostics containing host paths or daemon configuration to an agent.
            raise ArvexError("Rootless Docker rejected the sandbox operation. Check the local Docker installation and image.")
        return result["output"]

    def _json(self, arguments, **options):
        try:
            return json.loads(self._run(arguments, **options))
        except ValueError as error:
            raise ArvexError("Invalid sandbox control response.") from error

    def start(self, snapshot, directory, writable):
        if self.closed:
            raise ArvexError("The sandbox backend has closed.")
        self.directory = Path(directory) / "docker"
        self.directory.mkdir(mode=0o700)
        try:
            info = self.socket.lstat()
        except OSError as error:
            raise ArvexError("A local rootless Docker socket is required at " + str(self.socket)) from error
        if os.getuid() == 0 or not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o002:
            raise ArvexError("Sandbox requires an owned, non-public rootless Docker socket and an unprivileged host user.")
        engine = self._json(["info", "--format", "{{json .}}"])
        security = engine.get("SecurityOptions", [])
        if (not any(value == "name=rootless" for value in security)
                or not any(value.startswith("name=seccomp") for value in security)
                or engine.get("CgroupVersion") != "2" or engine.get("CgroupDriver") != "systemd"):
            raise ArvexError("Sandbox requires rootless Docker, seccomp, cgroup v2 and the systemd cgroup driver.")
        image = self._json(["image", "inspect", self.config.image])
        image_id = image[0].get("Id", "") if isinstance(image, list) and image else ""
        if re.fullmatch(r"sha256:[a-f0-9]{64}", image_id) is None:
            raise ArvexError("Sandbox image must already exist locally with a valid immutable image ID.")
        # Refuse image-defined mounts, which Docker could otherwise create as writable volumes.
        if image[0].get("Config", {}).get("Volumes"):
            raise ArvexError("Sandbox images cannot declare volumes.")
        config = self.config
        arguments = ["run", "--detach", "--rm", "--pull=never", "--name", self.name,
                     "--label", "ai.arvex.sandbox=true", "--restart=no", "--read-only",
                     "--user=65534:65534", "--cap-drop=ALL", "--security-opt=no-new-privileges:true",
                     "--network=" + config.network, "--cgroupns=private", "--ipc=private",
                     "--hostname=arvex-sandbox", "--log-driver=none", "--no-healthcheck", "--workdir=/workspace",
                     f"--cpus={config.cpus}", f"--memory={config.memory_mb}m", f"--memory-swap={config.memory_mb}m",
                     f"--pids-limit={config.pids}", "--ulimit=nofile=256:256", "--ulimit=core=0:0",
                     "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=32m,mode=1777"]
        if writable:
            arguments += ["--tmpfs", f"/workspace:rw,exec,nosuid,nodev,size={config.workspace_mb}m,uid=65534,gid=65534,mode=0700"]
        else:
            if "," in str(snapshot):
                raise ArvexError("Sandbox snapshot path cannot contain commas.")
            arguments += ["--mount", f"type=bind,source={snapshot},target=/workspace,readonly,bind-propagation=rprivate"]
        arguments += ["--entrypoint=/usr/bin/env", image_id, "-i", "PATH=/usr/local/bin:/usr/bin:/bin", "HOME=/tmp",
                      "TMPDIR=/tmp", "LANG=C.UTF-8", "python3", "-I", "-S", "-c",
                      keeper_script(config.session_seconds)]
        # Mark before creating so a CLI timeout or interrupted response still triggers name-based cleanup.
        self.started = True
        try:
            self._run(arguments)
            probe = "import json,pathlib; p=pathlib.Path('/sys/fs/cgroup'); print(json.dumps({n:(p/n).read_text().strip() for n in ('memory.max','memory.swap.max','cpu.max','pids.max')}))"
            limits = self._json(self._exec(probe))
            quota, period = limits["cpu.max"].split()
            if (limits["memory.max"] == "max" or int(limits["memory.max"]) > config.memory_mb * 1024 * 1024
                    or limits["memory.swap.max"] != "0"
                    or limits["pids.max"] == "max" or int(limits["pids.max"]) > config.pids
                    or quota == "max" or int(quota) / int(period) > config.cpus + .001):
                raise ArvexError("The Docker daemon did not enforce the sandbox resource limits.")
            if writable:
                with TemporaryFile() as archive:
                    with tarfile.open(fileobj=archive, mode="w") as output:
                        for item in sorted(Path(snapshot).iterdir()):
                            output.add(item, arcname=item.name, recursive=True)
                    archive.seek(0)
                    reply = self._json(self._exec(worker_script(), "import", str(config.workspace_mb * 1024 * 1024)),
                                       stdin=archive, timeout=config.timeout)
                    if reply.get("ok") is not True:
                        raise ArvexError("Could not initialize the isolated sandbox workspace.")
        except BaseException:
            self.terminate()
            raise

    def _exec(self, program, *arguments):
        return ["exec", "--interactive", "--workdir=/workspace", self.name, "/usr/bin/env", "-i",
                "PATH=/usr/local/bin:/usr/bin:/bin", "HOME=/tmp", "TMPDIR=/tmp", "LANG=C.UTF-8",
                "python3", "-I", "-S", "-c", program, *arguments]

    def execute(self, request):
        if not self.started or self.closed:
            raise ArvexError("Sandbox is not running.")
        timeout = min(request.get("timeout") or self.config.timeout, self.config.timeout)
        try:
            reply = self._json(self._exec(worker_script()), data=json.dumps({**request, "timeout": timeout}).encode(),
                               # The worker may need a moment to stop what a timed-out command left running.
                               timeout=(self.config.timeout if request["operation"] in ("snapshot", "export") else timeout) + 5,
                               limit={"snapshot": 4_000_000, "show_image": 4_000_000, "export": 24_000_000}.get(
                                   request["operation"], 128000))
        except BaseException:
            self.terminate()
            raise
        if not isinstance(reply, dict) or type(reply.get("ok")) is not bool:
            self.terminate()
            raise ArvexError("Invalid sandbox worker response.")
        if not reply["ok"]:
            raise ArvexError(str(reply.get("error", "Sandbox tool failed."))[:12000])
        result = reply.get("result")
        if isinstance(result, dict) and result.get("timed_out") and result.pop("stopped", False) is not True:
            self.terminate()  # The worker could not stop every descendant, so remove the whole container.
        return result

    def status(self):
        if not self.started or self.closed:
            return {"running": False, "backend": "docker", "cleanup_pending": self.cleanup_pending}
        result = self._json(["inspect", "--format", "{{json .State}}", self.name])
        return {"backend": "docker", "running": result.get("Running") is True,
                "oom_killed": result.get("OOMKilled") is True, "exit_code": result.get("ExitCode")}

    def terminate(self):
        if not self.closed and self.started:
            # An absent container is already cleaned. Retry cleanup after transient control failures.
            try:
                self._run(["rm", "--force", self.name])
            except ArvexError:
                try:
                    self._run(["rm", "--force", self.name])
                except ArvexError:
                    # The bounded PID 1 lifetime and --rm also apply if this process is killed or Docker is unavailable.
                    self.cleanup_pending = True
        self.closed = True
