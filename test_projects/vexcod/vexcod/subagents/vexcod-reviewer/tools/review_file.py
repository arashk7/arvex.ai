"""Read project text for the coding reviewer."""

from pathlib import Path


def read_file(*, workspace, path, start_line=1):
    relative = Path(path)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("Choose a workspace-relative file.")
    file = workspace.resolve()
    for part in relative.parts:
        file /= part
        if part.startswith(".") or part in {"node_modules", "__pycache__", "dist", "build"} or file.is_symlink():
            raise ValueError("That file is outside the reviewable project sources.")
    if not file.is_file() or file.stat().st_size > 256_000:
        raise ValueError("Choose a regular text file below 256 KB.")
    lines = file.read_text(encoding="utf-8").splitlines(keepends=True)
    excerpt = "".join(lines[start_line - 1:start_line + 99])[:10_000]
    return {"path": path, "start_line": start_line, "total_lines": len(lines), "text": excerpt}
