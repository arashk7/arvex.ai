"""Bounded project copies. Never traverse links or expose private project state."""

from hashlib import sha256
import os
from pathlib import Path
import stat

from ..errors import ArvexError
from ..tools.file_manager import _open_directory


def copy_project(permissions, destination):
    """Copy from directory descriptors; the original project is never mounted."""
    destination = Path(destination)
    baseline = {}
    total, count = 0, 0
    budget = permissions.config.project_mb * 1024 * 1024

    def visit(directory, relative):
        nonlocal total, count
        with os.scandir(directory) as entries:
            for entry in entries:
                path = (relative / entry.name).as_posix()
                if not permissions.traverse(path):
                    continue
                info = entry.stat(follow_symlinks=False)
                target = destination / path
                if stat.S_ISDIR(info.st_mode):
                    child = os.open(entry.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                    try:
                        if not os.path.samestat(info, os.fstat(child)):
                            raise ArvexError("Project directory changed while copying the sandbox.")
                        count += 1
                        if count > permissions.config.max_files:
                            raise ArvexError("Sandbox project exceeds max_files (including directories).")
                        target.mkdir(mode=0o700)
                        visit(child, relative / entry.name)
                        target.chmod(0o555)
                    finally:
                        os.close(child)
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and permissions.exposed(path):
                    count += 1
                    if count > permissions.config.max_files or info.st_size > budget - total:
                        raise ArvexError("Sandbox project exceeds its file or byte limit.")
                    descriptor = os.open(entry.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                    try:
                        opened = os.fstat(descriptor)
                        if not os.path.samestat(info, opened) or not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
                            raise ArvexError("Project file changed while copying the sandbox.")
                        digest = sha256()
                        with target.open("xb") as output:
                            while chunk := os.read(descriptor, min(65536, budget - total + 1)):
                                total += len(chunk)
                                if total > budget:
                                    raise ArvexError("Sandbox project exceeds its byte limit.")
                                digest.update(chunk)
                                output.write(chunk)
                        after = os.fstat(descriptor)
                        if after.st_nlink != 1 or (opened.st_size, opened.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                            raise ArvexError("Project file changed while copying the sandbox.")
                        target.chmod(0o444 | (info.st_mode & 0o111))
                        baseline[path] = digest.hexdigest()
                    finally:
                        os.close(descriptor)
                # Links (including hard links), sockets, devices and FIFOs are omitted.

    destination.mkdir(mode=0o700)
    with _open_directory(permissions.project) as directory:
        visit(directory, Path())
    destination.chmod(0o555)
    return baseline


def fingerprint(permissions):
    """Notice project edits made after a copy without reading file contents again."""
    rows = []
    for directory, folders, names in os.walk(permissions.project, followlinks=False):
        parent = Path(directory).relative_to(permissions.project)
        folders[:] = [name for name in folders if permissions.traverse((parent / name).as_posix())]
        for name in names:
            path = (parent / name).as_posix()
            if permissions.exposed(path):
                try:
                    info = os.lstat(os.path.join(directory, name))
                except OSError:
                    continue
                rows.append((path, info.st_size, info.st_mtime_ns, info.st_mode))
        if len(rows) > permissions.config.max_files:
            break
    return sha256(repr(sorted(rows)).encode()).hexdigest()


def carry_changes(permissions, snapshot, baseline, bundles):
    """Continue earlier unapplied work in a new copy.

    ``baseline`` keeps the project's own digests, so the next review still compares with the
    project. A file the user edited since then wins over the sandbox's older version.
    Returns the IDs that this copy now contains completely, and the paths left behind.
    """
    from .review import change_data

    complete, conflicts, opened = [], [], set()
    for bundle in bundles:
        clean = True
        for change in bundle["changes"]:
            path, before, after = change["path"], change.get("before"), change.get("after")
            present = baseline.get(path)
            if present == after and "executable" not in change:
                continue
            if change.get("unsupported") or not permissions.exposed(path) or present not in (before, after):
                conflicts.append(path)
                clean = False
                continue
            target = snapshot / path
            try:
                data = change_data(permissions.project, change)
                for parent in reversed(target.relative_to(snapshot).parents):
                    folder = snapshot / parent
                    folder.mkdir(mode=0o700, exist_ok=True)
                    folder.chmod(0o700)
                    opened.add(folder)
                mode = target.stat().st_mode & 0o111 if target.exists() else 0
                target.unlink(missing_ok=True)
                if data is not None:
                    target.write_bytes(data)
                    target.chmod(0o444 | (0o111 if change.get("executable", bool(mode)) else 0))
            except (ArvexError, OSError):
                conflicts.append(path)
                clean = False
        if clean:
            complete.append(bundle["id"])
    for folder in opened:
        folder.chmod(0o555)
    return complete, conflicts


def writable_cleanup(function, path, error):
    """Temporary snapshots have read-only directories; restore owner access to remove them."""
    os.chmod(Path(path).parent, 0o700)
    os.chmod(path, 0o700, follow_symlinks=False)
    function(path)
