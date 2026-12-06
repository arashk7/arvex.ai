"""Sign in to Claude Console and chat with a temporary agent."""

from pathlib import Path
from tempfile import TemporaryDirectory

from arvex_server import create_agent, setup

from _project_api import project_api


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        project = Path(directory)
        config = setup(project / "config", claude=True)
        create_agent("aras", project, config_dir=config)
        with project_api(project) as client:
            print(client.chat("aras", "Explain what a project-local agent is in one sentence."))
