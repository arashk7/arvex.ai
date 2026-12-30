"""Read-only project directory and text previews shared by both workbenches."""

import json
from pathlib import Path

from ..errors import ArvexError
from .file_manager import FileManager, _open_directory, _sensitive


class ProjectFiles(FileManager):
    def __init__(self, project, *, config_dir=None, visible=None):
        project = Path(project)
        super().__init__(project, "read", config_dir=config_dir or project / ".arvex")
        self.visible = visible

    def _private(self, target):
        parts = target.relative_to(self.project).parts if target.is_relative_to(self.project) else ()
        if (bool(parts and parts[0] == "agents") or ".git" in parts
                or _sensitive(target) or super()._private(target)):
            return True
        try:
            target.name.encode("utf-8")
        except UnicodeError:
            return True
        if self.visible is not None and parts:
            try:
                return not self.visible(Path(*parts).as_posix())
            except ArvexError:
                return True
        return False

    @staticmethod
    def relative(path):
        if not isinstance(path, str) or not path or len(path) > 4096 or "\x00" in path:
            raise ArvexError("Choose a path inside the project.")
        relative = Path(path)
        if relative.anchor or ".." in relative.parts:
            raise ArvexError("Choose a path inside the project.")
        return relative

    def list_directory(self, path, after):
        return self.execute("list", self.relative(path).as_posix(), json.dumps({"after": after}))

    def read_text(self, path):
        target = self.project / self.relative(path)
        if target == self.project or self._private(target):
            raise ArvexError("Choose a visible project file.")
        try:
            with _open_directory(target.parent) as directory:
                text = self._read(directory, target.name, limit=512 * 1024)
        except UnicodeError:
            raise ArvexError("The preview supports UTF-8 text files.") from None
        except OSError as error:
            raise ArvexError(error.strerror or "The file could not be opened.") from None
        if "\x00" in text:
            raise ArvexError("The preview supports UTF-8 text files.")
        return {"text": text}


