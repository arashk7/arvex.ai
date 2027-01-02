"""Trusted worker injected in memory; no agent-controlled imports or shell bootstrap."""

from base64 import b64encode
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import signal
import stat
import subprocess
import sys
import tarfile
from tempfile import TemporaryFile
import time

from arvex_clt.errors import ArvexError
from arvex_clt.tools.file_manager import FileManager, _open_directory
from arvex_clt.tools.scopes import ScopedFileManager
from arvex_clt.tools.terminal import run_command


ROOT = Path("/workspace")


def import_workspace():
    total = 0
    with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as archive:
        for item in archive:
            name = PurePosixPath(item.name)
            if name.is_absolute() or any(part in ("", ".", "..") for part in item.name.split("/")):
                raise ArvexError("Invalid sandbox archive path.")
            target = ROOT / item.name
            if item.isdir():
                target.mkdir(mode=0o700, parents=True, exist_ok=True)
            elif item.isfile():
                total += item.size
                if total > int(sys.argv[2]):
                    raise ArvexError("Sandbox archive exceeds its byte limit.")
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with archive.extractfile(item) as source, target.open("xb") as output:
                    while chunk := source.read(65536):
                        output.write(chunk)
                target.chmod(0o600 | (item.mode & 0o111))
            else:
                raise ArvexError("Sandbox archives cannot contain links or special files.")
    return {"bytes": total}


def skipped(relative, names, prefixes):
    return (any(part in names for part in relative.split("/"))
            or any(relative == item or relative.startswith(item + "/") for item in prefixes))


def read_file(path, *, keep):
    """Return size, digest, mode and at most ``keep`` + 1 leading bytes, without following links."""
    with _open_directory(path.parent) as directory:
        descriptor = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        try:
            opened = os.fstat(descriptor)
            if not stat.S_ISREG(opened.st_mode):
                raise ArvexError("Review requires a regular workspace file.")
            digest, content, size = sha256(), bytearray(), 0
            while chunk := os.read(descriptor, 65536):
                digest.update(chunk)
                size += len(chunk)
                content.extend(chunk[:max(0, keep + 1 - len(content))])
            after = os.fstat(descriptor)
            if (opened.st_size, opened.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise ArvexError("Workspace file changed during review.")
            return size, digest.hexdigest(), opened.st_mode, bytes(content)
        finally:
            os.close(descriptor)


def snapshot(baseline, names=(), prefixes=()):
    """Describe every reviewable file. Small changed text is inline; other output is exported separately."""
    entries = {}
    inline = 1_500_000
    for directory, folders, files in os.walk(ROOT, followlinks=False):
        parent = Path(directory).relative_to(ROOT)
        folders[:] = [name for name in folders if not skipped((parent / name).as_posix(), names, prefixes)]
        for name in [*files, *(name for name in folders if (Path(directory) / name).is_symlink())]:
            path = Path(directory) / name
            relative = path.relative_to(ROOT).as_posix()
            if skipped(relative, names, prefixes):
                continue
            entry = None
            for _ in range(3):  # A program that is still writing gets a few chances to settle.
                try:
                    info = path.lstat()
                    if stat.S_ISLNK(info.st_mode):
                        entry = {"sha256": sha256(b"link:" + os.fsencode(os.readlink(path))).hexdigest(),
                                 "unsupported": True, "link": True}
                    elif stat.S_ISREG(info.st_mode):
                        size, digest, mode, content = read_file(path, keep=12000)
                        entry = {"sha256": digest, "size": size, "executable": bool(mode & 0o100)}
                        if baseline.get(relative) != digest:
                            try:
                                text = content.decode("utf-8") if size <= 12000 else None
                            except UnicodeError:
                                text = None
                            cost = len(json.dumps(text)) if text is not None else 0
                            if text is not None and cost <= inline:
                                entry["content"] = text
                                inline -= cost
                            else:
                                entry["unsupported"] = True
                    break
                except FileNotFoundError:
                    break
                except ArvexError:
                    entry = {"sha256": sha256(os.urandom(16)).hexdigest(), "unsupported": True}
            if entry is None:
                continue  # Removed while reading, or a socket, device or FIFO.
            entries[relative] = entry
            if len(entries) > 10000:
                raise ArvexError("Too many workspace files to review.")
    return entries


def export(paths, limit):
    """Return complete binary or large outputs for private storage on the host."""
    result = {}
    for relative in paths:
        try:
            size, digest, _, content = read_file(ROOT / relative, keep=limit)
        except (ArvexError, OSError):
            continue
        if size <= limit:
            limit -= size
            result[relative] = {"sha256": digest, "data": b64encode(content).decode("ascii")}
    return result


def stop_processes():
    """Stop everything a timed-out request left behind. The kernel spares PID 1 and this process.

    Signalling every process is only safe inside the container's own PID namespace. Anywhere
    else, such as a test that runs this worker on the host, refuse and touch nothing.
    """
    if os.getuid() != 65534 or os.uname().nodename != "arvex-sandbox" or ROOT != Path("/workspace"):
        return False
    for _ in range(20):
        try:
            os.kill(-1, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except PermissionError:
            return False
        remaining = 0
        for entry in os.listdir("/proc"):
            if entry.isdigit() and int(entry) not in (1, os.getpid()):
                try:
                    state = Path("/proc", entry, "stat").read_text().rpartition(")")[2].split()[0]
                except (OSError, IndexError):
                    continue
                remaining += state not in ("Z", "X")
        if not remaining:
            return True
        time.sleep(.05)
    return False


def invoke_tool(request):
    """Run one registered Python function exactly as the host does, but inside the copy."""
    with TemporaryFile() as output, TemporaryFile() as stdout, TemporaryFile() as stderr, TemporaryFile() as stdin:
        stdin.write(json.dumps({key: request[key] for key in ("source", "file", "function", "arguments")}
                               | {"workspace": str(ROOT)}).encode())
        stdin.seek(0)
        with subprocess.Popen([sys.executable, "-I", "-c", request["runner"], str(output.fileno())], stdin=stdin,
                              stdout=stdout, stderr=stderr, pass_fds=(output.fileno(),), cwd=ROOT, start_new_session=True) as process:
            try:
                status = process.wait(timeout=request["timeout"])
            except subprocess.TimeoutExpired:
                status = None
            finally:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        reply = {"exit_code": status, "timed_out": status is None}
        for name, stream, limit in (("response", output, 24_001), ("stdout", stdout, 8_001), ("stderr", stderr, 8_001)):
            stream.seek(0)
            reply[name] = b64encode(stream.read(limit)).decode("ascii")
        return reply


def main():
    try:
        if len(sys.argv) > 1 and sys.argv[1] == "import":
            result = import_workspace()
        else:
            raw = sys.stdin.buffer.read(4_000_001)
            if len(raw) > 4_000_000:
                raise ArvexError("Sandbox request exceeds its size limit.")
            request = json.loads(raw)
            operation = request["operation"]
            if operation not in ("snapshot", "export", "tool") and len(raw) > 64000:
                raise ArvexError("Sandbox tool request exceeds its size limit.")
            if operation == "snapshot":
                result = snapshot(request.get("baseline", {}), request.get("names", ()), request.get("prefixes", ()))
            elif operation == "export":
                result = export(request["paths"], request["limit"])
            elif operation == "tool":
                result = invoke_tool(request)
            elif operation == "execute":
                directory = (ROOT / request["path"]).resolve(strict=True)
                if not directory.is_relative_to(ROOT):
                    raise ArvexError("Sandbox working directory escaped the workspace.")
                result = run_command(ROOT, request["content"], request["path"], timeout=request["timeout"],
                                     confirm=lambda _: True, approval_mode="always")
            else:
                options = {"config_dir": ROOT / ".arvex", "approval_mode": "always"}
                if request.get("scope") is not None:
                    manager = ScopedFileManager(ROOT, request["file_access"], scope=request["scope"]["paths"], **options)
                else:
                    manager = FileManager(ROOT, request["file_access"], **options)
                result = manager.execute(operation, request["path"], request["content"])
        if isinstance(result, dict) and result.get("timed_out") is True:
            result["stopped"] = stop_processes()
        print(json.dumps({"ok": True, "result": result}, ensure_ascii=True))
    except (ArvexError, OSError, ValueError, KeyError) as error:
        print(json.dumps({"ok": False, "error": str(error)[:12000]}, ensure_ascii=True))


if __name__ == "__main__":
    main()
