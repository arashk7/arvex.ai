"""Sign in with ChatGPT, then chat once using the connected account."""

from tempfile import TemporaryDirectory

from arvex.ai import create_agent, setup


if __name__ == "__main__":
    config = setup(chatgpt=True)
    with TemporaryDirectory() as project:
        agent = create_agent("aras", project, config_dir=config)
        print(agent.chat("Explain what a project-local agent is in one sentence."))
