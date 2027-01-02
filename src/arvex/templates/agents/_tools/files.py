"""Workspace file tools. Paths stay inside the workspace and links are not followed."""

from fnmatch import fnmatch
from hashlib import sha256
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

MAX_FILE = 1_000_000
MAX_EXCERPT = 16_000
SKIP = {".git", ".venv", "venv", "node_modules", "__pycache__", "dist", "build", "target", ".arvex", ".cache"}
PRIVATE = {".git", ".arvex"}


def target(workspace, path):
    relative = Path(path)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("Use a path relative to the workspace, without '..'.")
    if PRIVATE & set(relative.parts):
        raise ValueError("That folder holds private state and is not available.")
    file = workspace.resolve()
    for part in relative.parts:
        file = file / part
        if file.is_symlink():
            raise ValueError("Symbolic links are not followed.")
    return file


def text_of(file):
    if not file.is_file():
        raise ValueError("There is no file at that path.")
    if file.stat().st_size > MAX_FILE:
        raise ValueError("That file is larger than 1 MB. Use search_text to find the relevant part.")
    raw = file.read_bytes()
    try:
        if b"\0" not in raw:
            return raw, raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    raise ValueError("That file is not UTF-8 text.")


def walk(workspace, directory):
    root = target(workspace, directory)
    if not root.is_dir():
        raise ValueError("There is no folder at that path.")
    for folder, folders, names in os.walk(root):
        folders[:] = sorted(name for name in folders if name not in SKIP and not (Path(folder) / name).is_symlink())
        for name in sorted(names):
            file = Path(folder) / name
            if file.is_file() and not file.is_symlink():
                yield file, file.relative_to(workspace.resolve()).as_posix()


def matches(relative, pattern):
    return (fnmatch(relative, pattern) or fnmatch(relative.rpartition("/")[2], pattern)
            or pattern.startswith("**/") and fnmatch(relative, pattern[3:]))


def list_files(*, workspace, directory=".", pattern="*"):
    found = []
    for _, relative in walk(workspace, directory):
        if matches(relative, pattern):
            if len(found) == 300:
                return {"files": found, "truncated": True}
            found.append(relative)
    return {"files": found, "truncated": False}


def read_file(*, workspace, path, start_line=1, line_count=400):
    raw, text = text_of(target(workspace, path))
    lines = text.splitlines(keepends=True)
    excerpt, end = "", start_line - 1
    for line in lines[start_line - 1:start_line - 1 + line_count]:
        if len(excerpt) + len(line) > MAX_EXCERPT:
            if not excerpt:
                excerpt, end = line[:MAX_EXCERPT] + "… [line cut]", end + 1
            break
        excerpt += line
        end += 1
    return {"path": path, "sha256": sha256(raw).hexdigest(), "start_line": start_line, "end_line": end,
            "total_lines": len(lines), "text": excerpt}


def search_text(*, workspace, query, directory=".", pattern="*"):
    expression = re.compile(re.escape(query), re.IGNORECASE)
    found = []
    for file, relative in walk(workspace, directory):
        if not matches(relative, pattern):
            continue
        try:
            _, text = text_of(file)
        except (ValueError, OSError):
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if expression.search(line):
                found.append({"path": relative, "line": number, "text": line.strip()[:240]})
                if len(found) == 60:
                    return {"matches": found, "truncated": True}
    return {"matches": found, "truncated": False}


def save(file, content, base):
    """Create a new file, or replace exactly the version that was read."""
    file.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=file.parent, prefix=".arvex-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content.encode())
            stream.close()
            if base:
                if not file.is_file() or sha256(file.read_bytes()).hexdigest() != base:
                    raise ValueError("The file changed after you read it. Read it again before editing.")
                temporary.chmod(file.stat().st_mode & 0o777)
                temporary.replace(file)
            else:
                temporary.chmod(0o644)
                try:
                    os.link(temporary, file)
                except FileExistsError:
                    raise ValueError("That file already exists. Read it and pass its sha256 as base.") from None
        finally:
            temporary.unlink(missing_ok=True)
    return sha256(content.encode()).hexdigest()


def write_file(*, workspace, path, content, base=""):
    file = target(workspace, path)
    if file == workspace.resolve():
        raise ValueError("Choose a file path.")
    return {"path": path, "sha256": save(file, content, base), "lines": len(content.splitlines())}


def replace_text(*, workspace, path, base, old, new):
    file = target(workspace, path)
    _, text = text_of(file)
    count = text.count(old)
    if count != 1:
        raise ValueError("The old text was not found. Copy it exactly, including whitespace." if not count
                         else f"The old text appears {count} times. Include more surrounding lines.")
    return {"path": path, "sha256": save(file, text.replace(old, new), base)}
