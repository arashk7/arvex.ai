"""Read files in a client directory using a configured provider."""

from pathlib import Path
from tempfile import TemporaryDirectory

from arvex_clt import Client
from arvex_server import create_agent

from _project_api import project_api


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        project, local = root / "server", root / "client"
        project.mkdir()
        local.mkdir()
        (local / "notes.txt").write_text("The project meeting is on Tuesday.", encoding="utf-8")
        (root / "update.txt").write_text("The meeting moved to Thursday.", encoding="utf-8")
        create_agent("aras", project, file_access="read")
        with project_api(project) as connection:
            client = Client(connection.server, connection.token, local, file_access="read")
            print(client.chat("aras", "Read notes.txt and tell me when the project meeting is."))
            print(client.chat("aras", "Try to read ../update.txt and explain the result."))
