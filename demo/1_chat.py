"""Chat from Python and the CLI using one temporary agent."""

from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from arvex_clt import initialize
from arvex_server import create_agent, setup

from _project_api import project_api


with TemporaryDirectory() as directory:
    project = Path(directory)
    config = setup(project / "config")
    create_agent("aras", project, config_dir=config)
    with project_api(project, demo=True) as client:
        initialize(client.server, client.token, project)
        print(client.chat("aras", "Hello from Python."))

        result = subprocess.run(
            [sys.executable, "-m", "arvex_clt", "chat", "aras", "-m", "Hello from the CLI."],
            cwd=project, check=True, text=True, capture_output=True,
        )
        print(result.stdout.strip())

        history = client.history("aras")
        assert [entry["content"] for entry in history if entry["role"] == "user"] == [
            "Hello from Python.", "Hello from the CLI.",
        ]
        print(f"Retrieved {len(history)} saved messages through the API.")
