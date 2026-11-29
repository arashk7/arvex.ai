"""Chat from Python and the CLI using one temporary agent."""

from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from arvex.ai import create_agent, load_agent, setup


with TemporaryDirectory() as directory:
    project = Path(directory)
    config = setup(project / "config")
    agent = create_agent("aras", project, config_dir=config)
    print(agent.chat("Hello from Python.", demo=True))

    result = subprocess.run(
        [sys.executable, "-m", "arvex.ai", "chat", "aras", "--demo", "-m", "Hello from the CLI."],
        cwd=project, check=True, text=True, capture_output=True,
    )
    print(result.stdout.strip())

    history = load_agent("aras", project).history()
    assert [entry["content"] for entry in history if entry["role"] == "user"] == [
        "Hello from Python.", "Hello from the CLI.",
    ]
    print(f"Reopened the agent with {len(history)} saved messages.")
