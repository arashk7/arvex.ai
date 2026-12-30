"""Trusted worker injected in memory; no agent-controlled imports or shell bootstrap."""

from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import stat
import sys
import tarfile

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


def snapshot(baseline):
    entries = {}
    # Descriptor-relative operations preserve FileManager's symlink/race protections.
    for directory, _, names in os.walk(ROOT, followlinks=False):
        for name in names:
            path = Path(directory) / name
            relative = path.relative_to(ROOT).as_posix()
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ArvexError("Review requires regular workspace files without links.")
            digest = sha256()
            content = bytearray()
            with _open_directory(path.parent) as directory_fd:
                descriptor = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
                try:
                    opened = os.fstat(descriptor)
                    if not os.path.samestat(info, opened) or not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
                        raise ArvexError("Workspace file changed during review.")
                    while chunk := os.read(descriptor, 65536):
                        digest.update(chunk)
                        if len(content) <= 12000:
                            content.extend(chunk[:12001 - len(content)])
                    after = os.fstat(descriptor)
                    if after.st_nlink != 1 or (opened.st_size, opened.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                        raise ArvexError("Workspace file changed during review.")
                finally:
                    os.close(descriptor)
            entry = {"sha256": digest.hexdigest()}
            try:
                if len(content) > 12000:
                    raise ValueError()
                text = content.decode("utf-8")
                if baseline.get(relative) != entry["sha256"]:
                    entry["content"] = text
            except (UnicodeError, ValueError):
                entry["unsupported"] = True
            entries[relative] = entry
            if len(entries) > 10000:
                raise ArvexError("Too many workspace files to review.")
    return entries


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
            if operation != "snapshot" and len(raw) > 64000:
                raise ArvexError("Sandbox tool request exceeds its size limit.")
            if operation == "snapshot":
                result = snapshot(request.get("baseline", {}))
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
        print(json.dumps({"ok": True, "result": result}, ensure_ascii=True))
    except (ArvexError, OSError, ValueError, KeyError) as error:
        print(json.dumps({"ok": False, "error": str(error)[:12000]}, ensure_ascii=True))


if __name__ == "__main__":
    main()
