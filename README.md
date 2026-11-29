# arvex.ai

Arvex is a Python foundation for agents that live in your project.
It requires Python 3.11 or later. [Feature history](VERSIONS.md)

## Install with uv

From the checkout, install the package and run the demos.

```sh
uv sync
uv run python demo/1_chat.py
uv run python demo/2_setup.py
uv run python demo/3_create_agent.py
```

`uv build` creates a source distribution and wheel in `dist/`. Install the
wheel into a virtual environment with
`uv pip install dist/arvex_ai-0.1.0-py3-none-any.whl`.

## Chat from Python

```python
from arvex.ai import create_agent, load_agent, setup

setup()
agent = create_agent("aras", instructions="Be concise.")
print(agent.chat("Hello, Aras.", demo=True))

# In a later process in the same directory
agent = load_agent("aras")
print(agent.history())
```

Pass a directory to `setup()` to use a custom location for shared settings.
Pass `api_key=` to record an OpenAI credential from Python.

## Chat from the terminal

```sh
uv run arvex setup
uv run arvex create-agent aras --instructions "Be concise."
uv run arvex chat aras --demo
```

Use `/exit` to leave interactive chat or `-m "Hello"` to send one message.
For live chat, set `OPENAI_API_KEY` or record it with
`uv run arvex setup --prompt-key`, then omit `--demo`. Setup uses
`gpt-4.1-mini` by default. Select a different model with `--model` when
creating an agent.
