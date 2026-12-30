"""Bounded file operations for the Vexcod coding agent."""

from hashlib import sha256
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

MAX_FILE = 256_000
COMMAND_TIMEOUT = 25
SKIP = {".git", ".venv", "node_modules", "__pycache__", "dist", "build", ".arvex"}


def target(workspace, path):
    relative = Path(path)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("Choose a workspace-relative path.")
    root = workspace.resolve()
    file = root
    for part in relative.parts:
        file = file / part
        if file.is_symlink() or part in SKIP:
            raise ValueError("That path is outside the editable workspace.")
    return file


def text_file(file):
    if not file.is_file() or file.stat().st_size > MAX_FILE:
        raise ValueError("Choose a regular text file below 256 KB.")
    return file.read_bytes()


def files(workspace, directory):
    root = target(workspace, directory)
    for folder, dirs, names in os.walk(root):
        dirs[:] = sorted(name for name in dirs if name not in SKIP and not name.startswith(".") and
                         not (Path(folder) / name).is_symlink())
        for name in sorted(names):
            path = Path(folder) / name
            if not name.startswith(".") and not path.is_symlink() and path.is_file():
                yield path


def list_files(*, workspace, directory):
    return [str(file.relative_to(workspace.resolve())) for _, file in zip(range(150), files(workspace, directory))]


def read_file(*, workspace, path, start_line=1):
    raw = text_file(target(workspace, path))
    lines = raw.decode("utf-8").splitlines(keepends=True)
    excerpt = "".join(lines[start_line - 1:start_line + 149])[:11000]
    return {"path": path, "sha256": sha256(raw).hexdigest(), "start_line": start_line,
            "total_lines": len(lines), "text": excerpt}


def search_text(*, workspace, directory, query):
    matches = []
    for _, file in zip(range(1500), files(workspace, directory)):
        try:
            content = text_file(file).decode("utf-8")
        except (ValueError, OSError):
            continue
        for line, text in enumerate(content.splitlines(), 1):
            if query.casefold() in text.casefold():
                matches.append({"path": str(file.relative_to(workspace.resolve())), "line": line, "text": text[:240]})
                if len(matches) >= 30:
                    return matches
    return matches


def replace_text(*, workspace, path, base, old, new):
    file = target(workspace, path)
    if file.exists():
        original = text_file(file)
        if sha256(original).hexdigest() != base:
            raise ValueError("File changed. Read it again before proposing an edit.")
        text = original.decode("utf-8")
        if not old or text.count(old) != 1:
            raise ValueError("Match one exact, unique excerpt.")
        content = text.replace(old, new, 1)
    else:
        if base or old:
            raise ValueError("A new file must start with an empty base and old excerpt.")
        content = new
    file.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=file.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content.encode())
            stream.close()
            if file.exists():
                if not base or sha256(text_file(file)).hexdigest() != base:
                    raise ValueError("File changed while preparing the edit.")
                temporary.chmod(file.stat().st_mode & 0o777)
                temporary.replace(file)
            else:
                if base:
                    raise ValueError("File was removed while preparing the edit.")
                temporary.chmod(0o644)
                os.link(temporary, file)
        finally:
            temporary.unlink(missing_ok=True)
    return {"path": path, "sha256": sha256(content.encode()).hexdigest()}


def run_command(*, workspace, argv):
    # The IDE presents the entire argv for approval. Arguments go directly to the process.
    import subprocess
    from tempfile import TemporaryFile
    with TemporaryFile() as output:
        try:
            result = subprocess.run(argv, cwd=workspace, stdin=subprocess.DEVNULL,
                                    stdout=output, stderr=subprocess.STDOUT, timeout=COMMAND_TIMEOUT, check=False)
        except subprocess.TimeoutExpired:
            raise ValueError(f"The command exceeded {COMMAND_TIMEOUT} seconds. Use the VS Code terminal for longer commands.") from None
        output.seek(0)
        return {"exit_code": result.returncode, "output": output.read(12000).decode("utf-8", errors="replace")}
