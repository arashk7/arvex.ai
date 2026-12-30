"""A developer-owned function registered as the image counter's Python tool."""

from pathlib import Path


EXTENSIONS = frozenset({".avif", ".bmp", ".gif", ".heic", ".jpeg", ".jpg",
                        ".png", ".svg", ".tif", ".tiff", ".webp"})


def count_images(*, workspace: Path, directory: str) -> dict:
    root = workspace.resolve(strict=True)
    relative = Path(directory)
    if relative.is_absolute():
        raise PermissionError("Choose a directory relative to the run workspace.")
    target = (root / relative).resolve()
    if not target.is_relative_to(root):
        raise PermissionError("Choose a directory inside the run workspace.")
    if not target.exists():
        raise FileNotFoundError(f"Directory does not exist: {directory}")
    if not target.is_dir():
        raise NotADirectoryError(f"Path is not a directory: {directory}")
    count = sum(1 for path in target.iterdir()
                if path.suffix.casefold() in EXTENSIONS and not path.is_symlink() and path.is_file())
    return {"directory": target.relative_to(root).as_posix(), "count": count}
