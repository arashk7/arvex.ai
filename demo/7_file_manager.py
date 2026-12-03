"""Read a project file and approve an outside read using a configured provider."""

from pathlib import Path
from tempfile import TemporaryDirectory

from arvex.ai import create_agent


def confirm(operation, path):
    return input(f"Allow {operation} outside the project at {str(path)!r}? Type yes to allow: ") == "yes"


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        project = root / "project"
        project.mkdir()
        (project / "notes.txt").write_text("The project meeting is on Tuesday.", encoding="utf-8")
        (root / "update.txt").write_text("The meeting moved to Thursday.", encoding="utf-8")
        agent = create_agent("aras", project, file_access="read")
        print(agent.chat("Read notes.txt and tell me when the project meeting is."))
        print(agent.chat("Read ../update.txt and check whether the date changed.",
                         confirm_file_access=confirm))
