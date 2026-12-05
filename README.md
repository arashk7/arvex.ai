# Arvex

Arvex is a Python foundation for agents that live in your project.
It requires Python 3.11 or later. [Feature history](VERSIONS.md)

## Python packages

The repository builds two independent distributions:

| Package | Includes |
| --- | --- |
| `arvex` | Full Python API, agent creation/configuration, CLI, FastAPI server, and MCP tools |
| `arvexclient` | HTTP client, client CLI, and direct local filesystem/terminal tools; no MCP, model, or server dependencies |

`arvex` is the project at the repository root. `arvexclient` is a separate
project in `packages/arvexclient/`, with its own `pyproject.toml`, version,
lockfile, source, and README. Neither package depends on the other. Each
ships the tools it needs and can be built and installed independently.

Install the full runtime from this checkout with `pip install .` or
`uv sync`. Install only the client with `pip install ./packages/arvexclient`,
or run `pip install .` from inside its project directory.

## Install with uv

From the checkout, install the package and run the demos.

```sh
uv sync
uv run python demo/1_chat.py
uv run python demo/2_setup.py
uv run python demo/3_create_agent.py
```

Build the packages separately when ready:

```sh
# From the repository root: builds arvex into dist/
uv build

# From the client project: builds arvexclient into its own dist/
cd packages/arvexclient
uv build
```

The `arvex` version
comes from the latest version tag reachable from the checked-out commit. Tags
such as `0.1.1` and `v0.1.1` both produce version `0.1.1`. Later commits and
local edits use that same version until a new tag is reachable. A checkout
needs a version tag to build. The source distribution carries its resolved
version so it can be built without Git.

The client version is set independently in `packages/arvexclient/pyproject.toml`.
Install either resulting wheel on its own with `pip install PATH_TO_WHEEL`.
The client has no third-party runtime dependencies. The full runtime installs
its server/model/MCP dependencies without installing `arvexclient`.

For cross-package integration tests, install both projects into a development
environment with `pip install . ./packages/arvexclient`, then run
`python -m unittest discover -s tests -v`. Without the client installed,
the full-runtime suite skips the cross-package integration tests.

## Chat from Python

```python
from arvex import create_agent, load_agent, setup

setup()
agent = create_agent("aras", instructions="Be concise.")
print(agent.chat("Hello, Aras.", demo=True))

# In a later process in the same directory
agent = load_agent("aras")
print(agent.history())
```

Pass a directory to `setup()` to use a custom location for shared settings.
Pass `api_key=` to record an OpenAI credential from Python.
The original `arvex.ai` imports remain supported. `python -m arvex` also runs
the full CLI.

### Agent memory

Each agent keeps its full transcript in its own SQLite database. Chat uses a
bounded window of recent turns and compacts older turns into a running recap.
It also retrieves relevant excerpts from older turns using FTS5 keyword search
and sqlite-vec similarity search over locally computed word and character
vectors. The configured chat model updates the recap during live chat, with a
local excerpt-based fallback for demo mode or failed recap requests.

Existing transcripts are indexed as turns leave the recent context window.
Python's SQLite build must support FTS5 and loadable extensions.

## Work from a client machine

Create agents, connect models, and grant tool permissions on the server:

```sh
arvex create-agent aras
arvex config aras --tools filesystem terminal --file-access write
arvex server start
```

Start prints separate admin and **Client API token** credentials. Give client
users the client token. It only permits listing agents, reading history, and
client chat/tool-result exchanges. It cannot change or create agents, read
server configuration, stop the server, or invoke server-side tools.

Install `arvexclient` on the other computer, change into the directory where
the agent should work, and initialize it:

```sh
cd /path/to/local/work
export ARVEX_CLIENT_TOKEN=CLIENT_TOKEN
arvexclient init http://SERVER_IP:8000 --file-access write --terminal
arvexclient agents
arvexclient chat aras -m "Read notes.txt and run the project's tests"
arvexclient history aras
```

Without `-m`, `arvexclient chat aras` opens an interactive chat. Initialization
records the connection and local permissions in `.arvexclient/config.json`.
Each directory is initialized separately; commands do not search parent
directories. The defaults are read-only files and no terminal. Use
`--file-access none` to disable files. Tool access requires permission from
both the agent and the client directory.

The model and memory remain on the server. When it needs a tool, the server
returns a tool request over HTTP. The client executes it directly in Python
in its initialized directory and posts the result back. There is no client
MCP server, inbound listener, or automatic directory upload. File operations
are restricted to visible files inside the directory. Terminal commands
start there and run with the local user's permissions, without an OS sandbox.

```python
from arvexclient import initialize, Client

client = initialize("http://SERVER_IP:8000", "CLIENT_TOKEN", "/path/to/local/work",
                    file_access="read", terminal_access=False)
print(client.agents())
print(client.chat("aras", "Summarize notes.txt"))

# In a later process in that same directory:
client = Client.from_directory()
print(client.history("aras"))
```

Client chat requests have message IDs, and tool results are bound to their
turn and call IDs. Retried requests reuse recorded results. An abandoned
tool request expires after two minutes and releases its agent transaction.
Server restarts discard unfinished client turns; completed chat history
persists. [Independent client documentation](packages/arvexclient/README.md)

## Chat from the terminal

Run agent commands from the project directory containing `.aras/`. Name the
agent in each command so it applies to the intended directory.

```sh
uv run arvex setup
uv run arvex create-agent aras --instructions "Be concise."
uv run arvex start aras --demo
```

`arvex start` uses the agent's active channel, which defaults to the terminal.
Use `/exit` to leave interactive chat. To use the terminal directly for any
agent, run `arvex chat aras` or send one message with `arvex chat aras -m "Hello"`.

## Configure an agent

Run `arvex config aras` from the directory containing `.aras/` to see its
settings and interactively edit its name, model, instructions, filesystem
tools, enabled skills, active channel, and shared configuration directory.
`arvex config` selects the local agent when exactly one exists; otherwise it
lists the available names. Discovery only searches the current directory.

For scripts, pass settings directly or use `--show` / `--json` to display
configuration without prompting. Redirected input also disables the menu.

```sh
arvex config aras --show
arvex config aras --model MODEL --instructions "Be concise."
arvex config aras --file-access read
arvex config aras --tools filesystem terminal
arvex config aras --rename assistant
arvex config assistant --active-channel terminal
```

Model changes override the shared model for this agent, including when using
ChatGPT or Claude. Choose a model supported by your connected provider.
Renaming moves the agent directory and retains its memory, skills, and channel
settings. Stop its Telegram worker before editing settings.

The config view lists connected MCP servers, their available commands, and
the command and working directory needed to connect another MCP client.
Edit `tools` in the menu or use `--tools filesystem terminal` to connect both
bundled servers. `--tools` with no names disconnects all tools. Enabling
filesystem defaults to `read` access and preserves existing `write` access.
Use `--file-access none`, `read`, or `write` to change filesystem permissions.
Terminal is disabled until explicitly connected.

Install skills as Markdown files in `.assistant/skills/`, or as directories
containing `SKILL.md`. The config view lists available skills. Enable them
by their file or directory names; selected skill text is included in chat
instructions. Skills do not grant additional tool permissions.

```sh
arvex config assistant --skills writing.md code-review
arvex config assistant --skills  # Disable all skills
```

## Project API server

The project's HTTP APIs use FastAPI and are served by Uvicorn.

From the project directory containing your agent folders, start a background
server that other computers on your network can call:

```sh
arvex server start
arvex server status
arvex server stop
```

The server listens on `0.0.0.0:8000` by default. Start prints the local and
network API addresses and a generated API token. Use the server computer's
LAN IP address from another computer; `0.0.0.0` is the bind address.
Choose a port with `arvex server start --port 9000`, or bind only locally with
`--host 127.0.0.1`. The selected port must be reachable through the host's firewall.
Use `arvex server start --demo` to test without model API calls.

API requests require `Authorization: Bearer TOKEN`. The token persists in
`.arvex-server/token`; runtime state and logs are stored alongside it. The
admin token grants access to the project's agents, including server-side tools.
The separately generated `.arvex-server/client-token` is for `arvexclient` users.
The HTTP listener is intended for a trusted local network.

API documentation is available at `/docs` (Swagger UI) and `/redoc`; the
OpenAPI schema is at `/openapi.json`. Documentation is publicly readable and
contains no agent configuration or history. Use **Authorize** in Swagger UI
to supply the token before calling the API.

From another computer:

```sh
curl http://192.168.1.10:8000/v1/agents \
  -H "Authorization: Bearer TOKEN"

curl http://192.168.1.10:8000/v1/agents/aras/chat \
  -H "Authorization: Bearer TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"message":"Hello from another computer","message_id":"request-1"}'
```

Chat returns `{"agent":"aras","answer":"..."}`. An optional `message_id`
allows a request to be retried without saving or executing its turn twice.
Reuse that ID only for the same message. Each agent shares its existing chat
history with the terminal, Python, and Telegram interfaces.

| Method | Endpoint | Result |
| --- | --- | --- |
| GET | `/health` | Server readiness and project |
| GET | `/v1/agents` | Agent names in this project |
| GET | `/v1/agents/NAME/config` | Agent settings and connected MCP tools |
| GET | `/v1/agents/NAME/history` | Saved user and assistant messages |
| POST | `/v1/agents/NAME/chat` | Send `message` and optional `message_id` |

Client-scoped endpoints are `GET /v1/client/agents`,
`GET /v1/client/agents/NAME/history`, `POST /v1/client/agents/NAME/chat`, and
`POST /v1/client/agents/NAME/turns/TURN_ID/results`. The Python client handles
the tool request/result loop. These routes never execute the agent's tools
on the server machine.

Only agent folders directly inside the server's project are available.
New agents appear without restarting. Live startup initializes each existing
agent's connected MCP servers; connections are reused across API requests and
closed on shutdown. Turns for the same agent run in order, while different
agents can work concurrently. Configuration changes are picked up on its next
message. Outside-project filesystem requests are denied because HTTP requests
cannot approve an interactive file-access prompt.

Run `arvex server stop` from the same project directory. It stops that
project's background server and lets active requests finish. Servers in other
project directories are independent and need distinct listening ports.

## File manager

File access defaults to `none`. From the project directory, grant an agent
permission and ask it to work with a file.

```sh
arvex configure aras --file-access read
arvex chat aras -m "Read notes.txt and summarize it."
```

`read` allows directory listings and UTF-8 reads. `write` also allows
creating new files in existing directories. Use `none` to revoke access.
Hidden paths, symlinks, and the shared Arvex configuration are blocked.
The configured model provider receives file results needed for the request.

Arvex initializes all connected MCP servers over stdio when a live chat
session opens, before the first message. Interactive terminal and Telegram
sessions reuse the connections until they exit. A one-shot chat closes them
when the turn ends. From Python, use `with agent.chat_session() as chat:` to
reuse connections across calls. Offline demo mode does not start MCP servers.

Arvex asks for confirmation for each operation outside the project. Type
`yes` at the interactive terminal prompt to approve the displayed operation
and path. Telegram and noninteractive CLI sessions deny outside requests.
From Python, set `file_access=` when creating an agent or call
`agent.configure_file_access("read")` on an existing agent. Pass
`confirm_file_access` to `agent.chat()` to handle outside requests. The callback
receives the operation and absolute path and must return `True` to approve.
[File manager demo](demo/7_file_manager.py)

To connect a separate MCP client, configure it to run
`arvex mcp filesystem --agent aras` from the agent's project directory.
The server reads the agent's permissions on each call and requires MCP form
elicitation to approve outside requests.
Run `uv run python demo/8_filesystem_mcp.py` for an offline model fixture
that exercises the real MCP connection.

## Terminal tool and standalone MCP servers

Connect the terminal tool from the agent's project directory:

```sh
arvex config aras --tools filesystem terminal
arvex chat aras -m "Run the project's tests and explain the result."
```

The terminal server exposes `run_command(command, cwd=".", timeout=30)`.
It returns combined stdout/stderr, the exit code, and timeout/truncation flags.
Output is capped at 12,000 bytes; the timeout can be set up to 120 seconds.
The working directory must be inside the project. Commands run with the host
user's permissions: terminal access is not sandboxed and is independent of
the filesystem tool's read/write restrictions.

Both tools are MCP servers that other clients can start without running the
Arvex agent or creating an agent directory:

```sh
arvex-filesystem-mcp --project /path/to/project --file-access read
arvex-terminal-mcp --project /path/to/project
```

Equivalent module entry points are `python -m arvex.ai.tools.filesystem_mcp`
and `python -m arvex.ai.tools.terminal_mcp` with the same arguments. These are
stdio servers; configure an MCP client to launch the command.

To use an existing agent's permissions instead, launch
`arvex mcp filesystem --agent aras` or `arvex mcp terminal --agent aras` from
its project directory. Agent-bound servers recheck permissions on every call.

## Chat from Telegram

Create a bot with BotFather, then run setup from the agent's project
directory. Arvex asks for the bot token in a hidden prompt and verifies the bot.
[Telegram bot setup](https://core.telegram.org/bots/tutorial)

```sh
uv run arvex channel add telegram --agent aras
```

While setup is waiting, send the printed `/pair CODE` to the bot in a private
chat within ten minutes. Setup finishes and makes Telegram active once the bot
receives the code. Then start the agent and send a message in Telegram.

```sh
uv run arvex start aras
```

Telegram uses the same agent and chat history as the terminal. Keep the start
command running to receive messages and press Ctrl+C to stop. Repeat
`arvex channel add telegram --agent aras` to pair again. Set `active_channel`
to `"terminal"` in `.aras/agent.json` to make `arvex start aras` use the
terminal again, or run `arvex config aras --active-channel terminal`.

Pass `--bot-id ID` to verify an expected numeric bot ID, or let Arvex read it
from Telegram. The channel settings, including the bot ID and pairing, are recorded under
`channels.telegram` in `.aras/agent.json`. The token is saved separately in the
agent's shared configuration directory. For scripts, supply the token through
`ARVEX_TELEGRAM_BOT_TOKEN`.

Run `arvex start aras --demo` to test Telegram without using a model provider.
The [offline channel demo](demo/5_telegram.py) simulates Telegram and verifies
setup, pairing, removal, and shared history. If a delivery is interrupted, resend the
message to request another reply.

To remove Telegram, stop the worker with Ctrl+C and run the following command.

```sh
uv run arvex channel rm telegram --agent aras
```

This clears the agent's Telegram pairing and returns an active Telegram
channel to the terminal. The agent keeps its chat history, and the shared bot
token remains available to other agents.

## Connect your ChatGPT account

```sh
uv run arvex setup --chatgpt
uv run arvex chat aras -m "Hello"
```

Complete the browser sign-in and approve use of your ChatGPT plan. Eligible
requests use that plan. Arvex picks an available model for the connected
account. Use `arvex setup --chatgpt --model MODEL` to choose another available
model or `arvex setup --chatgpt work` to connect under a separate account label.
Existing agents use the selected account and its model the next time you chat.
[OpenAI sign-in and plan usage](https://developers.openai.com/siwc/token-sharing-open-source)

In Python, use `setup(chatgpt=True)`. The
[live sign-in demo](demo/4_chatgpt.py) opens the browser and sends one request
using the connected plan.

To use API-key billing, set `OPENAI_API_KEY` and run
`uv run arvex setup --use-api-key`, or record a key with
`uv run arvex setup --prompt-key`. Agents use their own configured model in
API-key mode. The default for newly created agents is `gpt-4.1-mini`.

## Connect your Claude Console account

Install Anthropic's `ant` CLI and put it on your PATH. From your project
directory, sign in and choose a Claude Console workspace in the browser.
[Anthropic CLI installation and sign-in](https://platform.claude.com/docs/en/manage-claude/authentication)

```sh
uv run arvex setup --claude
uv run arvex chat aras -m "Hello"
```

Arvex uses the selected workspace for Claude API billing. Anthropic limits
Claude.ai subscription sign-in to its own apps.
[Anthropic credential rules](https://code.claude.com/docs/en/legal-and-compliance)

Use `arvex setup --claude work --model MODEL` to choose a named `ant` profile
and model. The default model is `claude-haiku-5-5`. Anthropic's CLI manages
token renewal. Existing agents use the selected Claude profile for both
terminal and Telegram chat.

In Python, call `setup(claude=True)`. The [live Claude demo](demo/6_claude.py)
opens the browser and sends one API request sequence. To switch back to
OpenAI, use `arvex setup --chatgpt` or `arvex setup --use-api-key`.
