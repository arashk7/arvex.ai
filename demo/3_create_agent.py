"""Create and reopen a named agent with separate config, memory, and skill files."""

from pathlib import Path
from tempfile import TemporaryDirectory

from arvex_server import create_agent, load_agent, setup


with TemporaryDirectory() as directory:
    project = Path(directory)
    config = setup(project / "config")
    agent = create_agent("aras", project, config_dir=config, instructions="Be concise.")
    (agent.path / "skills" / "example.md").write_text("# Example skill\nSummarize the supplied text.\n", encoding="utf-8")
    reopened = load_agent(directory=project)
    assert reopened.instructions == "Be concise."
    assert reopened.history() == []
    for entry in sorted(reopened.path.rglob("*")):
        print(entry.relative_to(project))
