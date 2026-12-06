"""Sign in with ChatGPT, then chat once using the connected account."""

from tempfile import TemporaryDirectory

from arvex_server import create_agent, setup

from _project_api import project_api


if __name__ == "__main__":
    config = setup(openai=True)
    with TemporaryDirectory() as project:
        create_agent("aras", project, config_dir=config)
        with project_api(project) as client:
            print(client.chat("aras", "Explain what a project-local agent is in one sentence."))
