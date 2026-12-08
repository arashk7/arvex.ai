# Arvex

Arvex is a Python foundation for agents that live in your project.
It requires Python 3.11 or later. [Feature history](VERSIONS.md)

## Start in a project directory

Create or enter a directory, then run Arvex there. The current directory
determines which agents you see.

```sh
mkdir my-project
cd my-project
arvex create-agent aras --instructions "Be concise."
arvex agents
arvex --demo
arvex history aras
arvex config aras
```

Run `arvex` to choose an agent. When the project has one agent, Arvex opens it
directly. Use `arvex --agent NAME` to select one by name. In chat, use
`/history` to read the transcript and `/exit` or Ctrl+C to leave. Pass
`-m "Hello"` to send a single message. Demo mode works offline.
For live chat, set `OPENAI_API_KEY` or connect an account using `arvex setup`.

Each agent lives under `agents/NAME/` with `agent.json`, `instruction.md`,
`skill.md`, `memory/chat.sqlite3`, and `.cache/`. Edit the instructions in
the file, browser, or terminal. Edit `skill.md` and enable it with
`arvex config NAME --skills skill.md`. Use the agent's `.cache/` for temporary
files and test runs. Project settings and credentials default to `.arvex/`.
If an agent's saved settings directory has moved, Arvex can use the setup
already saved in the current project's `.arvex/`.

```sh
arvex config aras --instructions "Cite your sources."
arvex config aras --rename assistant
arvex history assistant
```

Renaming moves the whole agent directory, including its history. Arvex can
still load old `.NAME/` agents. Renaming one moves it into `agents/` and
adds any missing templates and cache directory.

## Open the browser workbench

```sh
arvex gui --demo
```

The workbench lists the project's agents, displays their chat history, and
lets you chat, create agents, and edit configuration and instructions. It
opens in your browser on `127.0.0.1`, starting at port 9000. Use
`--port 9100` to choose a port or `--no-browser` to print the address
without opening it. To share the workbench and enable remote clients, use
`arvex gui --server`. From another computer on a trusted network, open
the printed network address and enter the workbench token. Press Ctrl+C
in the launching terminal to stop the workbench.

## Build and install

| Package | Command | Includes |
| --- | --- | --- |
| `arvex` | `arvex` | Local agents, terminal chat, browser workbench, project API, and MCP tools |
| `arvex-clt` | `arvex-clt` | Standalone HTTP client with no third-party runtime dependencies |

From the repository root:

```sh
uv sync
uv build --all-packages
uv run python -m unittest discover -s tests -v
```

Both wheels and source distributions are written to `dist/`. Install the
local wheels together on the host. A remote machine only needs the client.

```sh
pip install dist/arvex-0.6.0-py3-none-any.whl dist/arvex_clt-0.6.0-py3-none-any.whl
```

The workbench bundles React and Tailwind CSS assets and runs from the wheel.
To rebuild the browser assets after a frontend change, run
`npm ci --prefix web && npm run build --prefix web`.

For Python administration, import `create_agent`, `load_agent`, or `setup`
from `arvex`. For remote chat, import `Client` from `arvex_clt`.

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
arvex --server
```

Both `arvex --server` and `arvex gui --server` print the address and a **Client API token**.
Give client users that token. It permits listing agents, reading history, and
client chat/tool-result exchanges. It cannot change or create agents, read
server configuration, stop the server, or invoke server-side tools.

Install `arvex-clt` on the other computer, change into the directory where
the agent should work, and initialize it:

```sh
cd /path/to/local/work
export ARVEX_CLIENT_TOKEN=CLIENT_TOKEN
arvex-clt init http://SERVER_IP:8000
arvex-clt agents
arvex-clt chat aras -m "Read notes.txt and run the project's tests"
arvex-clt history aras
```

Initialization records the connection and local permissions in
`.arvexclient/config.json`. Existing client connections use the same file.
Each directory is initialized separately; commands do not search parent
directories. The client automatically fetches the selected agent's tool manifest
before each chat and enables its supported local executors. No separate MCP or
server installation is needed on the client machine. `arvex-client` is an alias
for `arvex-clt`.

By default, reads inside the project are allowed; creating, editing, deleting,
creating directories, reading or writing outside the project, and every terminal
command require the client's user to approve the exact operation. Use
`--file-access read` for a hard read-only limit, `--file-access none` to disable
files, or `--no-terminal` to disable shell commands. Tool access requires
permission from both the server agent and the client directory. The server
cannot raise the client's local permissions.

The model and memory remain on the server. When it needs a tool, the server
returns a tool request over HTTP. The client executes it directly in Python
in its initialized directory and posts the result back. There is no client
MCP server, inbound listener, or automatic directory upload. The agent uses
the client's project root, never the server's project files. File operations
allow project dotfiles but protect private Arvex state and refuse links.
Terminal commands start locally and run with the local user's permissions,
without an OS sandbox. Their full command and working directory are shown for
approval. Arbitrary scripts and shell expressions are treated as potentially
hazardous and always require confirmation.

To explicitly allow file operations (including outside paths) and known safe
terminal commands without a prompt, set `arvex config aras --approval-mode always`
on the server and initialize the client with `--approval-mode always`. Either
side retaining `ask` keeps the prompts. Potentially hazardous commands always
show a warning and require approval, even with `always`.

```python
from arvex_clt import Client, initialize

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
tool request expires after ten minutes and releases its agent transaction.
Server restarts discard unfinished client turns; completed chat history
persists. [Standalone client documentation](packages/arvex-clt/README.md)

## Configure an agent

Run `arvex config aras` from the project containing `agents/aras/` to see its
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

Install skills as Markdown files in `agents/assistant/skills/`, or as directories
containing `SKILL.md`. The config view lists available skills. Enable them
by their file or directory names; selected skill text is included in chat
instructions. Skills do not grant additional tool permissions.

```sh
arvex config assistant --skills writing.md code-review
arvex config assistant --skills  # Disable all skills
```

## Project API server

The project's HTTP APIs use FastAPI and are served by Uvicorn.

Use `--server` to enable the project API for network clients while terminal
chat or the browser workbench runs. Server mode listens on all network
interfaces by default.

```sh
arvex --server --port 8000
arvex gui --server --port 9000
```

Omit `--port` to select the first free port from 8000 for terminal chat or
9000 for the workbench. Use the printed LAN address from another computer,
or pass `--host 127.0.0.1` for local-only access. Use `--demo` to test without
model API calls. To make the API available without opening a browser, use
`arvex gui --server --no-browser`.

API requests require `Authorization: Bearer TOKEN`. The credentials
are stored under `.arvex-server/` for terminal chat and `.arvex-gui/` for the
workbench, alongside runtime state and logs. The `token` file grants admin
access, including server-side tools. The `client-token` file is for
`arvex-clt` users.
The HTTP listener is intended for a trusted local network.

API documentation is available at `/docs` (Swagger UI) and `/redoc`; the
OpenAPI schema is at `/openapi.json`. Documentation is publicly readable and
contains no agent configuration or history. Use **Authorize** in Swagger UI
to supply the token before calling the API.

The client uses the client-scoped endpoints listed below. Use the admin token
for direct API administration and requests that need server-side MCP tools.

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
| POST | `/v1/agents` | Create an agent |
| GET / PATCH | `/v1/agents/NAME/config` | Read or edit agent settings |
| GET | `/v1/agents/NAME/history` | Saved user and assistant messages |
| POST | `/v1/agents/NAME/chat` | Send `message` and optional `message_id` |

Client-scoped endpoints are `GET /v1/client/agents`,
`GET /v1/client/agents/NAME/history`, `GET /v1/client/agents/NAME/tools`,
`POST /v1/client/agents/NAME/chat`, and
`POST /v1/client/agents/NAME/turns/TURN_ID/results`. The Python client handles
the tool request/result loop. These routes never execute the agent's tools
on the server machine.

Only agent folders belonging to the server's project are available.
New agents appear without restarting. Live startup initializes each existing
agent's connected MCP servers; connections are reused across API requests and
closed on shutdown. Turns for the same agent run in order, while different
agents can work concurrently. Configuration changes are picked up on its next
message. In the browser workbench, protected operations display an approval
dialog. Approvals are bound to one message and one tool call. Direct admin API
requests without an approval interface fail closed in the default `ask` mode.
The workbench uses `GET /v1/agents/NAME/approvals?message_id=ID` and
`POST /v1/agents/NAME/approvals/ID` with `message_id` and `approved` to handle
those dialogs; client tokens cannot access these admin routes.

Press Ctrl+C in the terminal running Arvex to stop that session's API.
Servers in other project directories use distinct listening ports.

## File manager

New agents default to `file_access=write` with `approval_mode=ask`: reads
inside the current project and its children run automatically; all writes and
outside reads require verification. Existing agents keep their configured tool
limits and default to `ask` if no approval mode was saved.

```sh
arvex --agent aras -m "Read notes.txt and summarize it."
arvex config aras --file-access read  # hard read-only limit
arvex config aras --file-access write --approval-mode ask
```

`read` allows directory listings and UTF-8 reads. `write` adds creating files,
replacing existing file contents, deleting individual files, and creating child
directories. Deleting directories recursively is not supported. Use `none` to
revoke file tools. Private Arvex configuration, agent state, symbolic links, and
files with multiple hard links are protected. Project dotfiles are supported.
The configured model provider receives file results needed for the request.

The local terminal chat, browser workbench, and standalone client all use the
same permission policy. Each denied operation leaves the file unchanged. Python
callers can pass `confirm_tool_access=request_callback` to `agent.chat()`,
`agent.chat_session()`, `Client()`, or `initialize()`. The callback receives an
`ApprovalRequest` with the operation, absolute path, new contents or command,
and any hazard warning, and must return exactly `True` to approve one action.
Without a callback, protected operations are denied. In a terminal, callbacks
can use `arvex_clt.tools.permissions.console_approval`.

`arvex config aras --approval-mode always` explicitly skips file approval
prompts, including outside paths. This never enables disabled tools and never
skips hazardous command confirmation. Client sessions must also allow this
mode locally. [File manager demo](demo/7_file_manager.py)

To connect a separate MCP client, configure it to run
`arvex mcp filesystem --agent aras` from the agent's project directory.
The server reads permissions on each call and uses MCP form elicitation for
protected operations. Run `uv run python demo/8_filesystem_mcp.py` for an
offline model fixture that exercises the real MCP connection.

## Terminal tool and standalone MCP servers

Enable the terminal tool for the agent, then allow it for the client directory.

```sh
arvex config aras --tools filesystem terminal
arvex-clt init http://127.0.0.1:8000 --terminal
arvex-clt chat aras -m "Run the project's tests and explain the result."
```

The terminal server exposes `run_command(command, cwd=".", timeout=30)`.
It returns combined stdout/stderr, the exit code, and timeout/truncation flags.
Output is capped at 12,000 bytes; the timeout can be set up to 120 seconds.
The working directory defaults to the project. In `ask` mode, every command
needs verification, including commands in outside directories. Commands run
with the host user's permissions, so approving a command authorizes its actual
shell behavior, including writes or outside access. File tool restrictions do
not sandbox the shell. Only simple literal builtins such as `pwd`, `echo`, and
`printf` are classified as known safe. All other commands, including project
scripts, shell substitutions, redirections, and destructive commands, show a
hazard warning and require explicit approval even in `always` mode.
Without an interactive approval callback or MCP form elicitation, they are denied.

Both tools are MCP servers that other clients can start without running the
Arvex agent or creating an agent directory:

```sh
arvex-filesystem-mcp --project /path/to/project --file-access read
arvex-terminal-mcp --project /path/to/project
```

Equivalent module entry points are `python -m arvex_server.tools.filesystem_mcp`
and `python -m arvex_server.tools.terminal_mcp` with the same arguments. These are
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
chat within ten minutes. After pairing, keep `arvex --server` running in one terminal
and start the Telegram worker in another terminal in the same project.

```sh
uv run arvex channel start --agent aras
```

Telegram sends messages through the `arvex-clt` client and shares the agent's
history with terminal chat. Its tools use the server project's directory,
with the agent's shared configuration directory excluded from file access.
Telegram has no interactive tool approval prompt, so protected operations are
denied in `ask` mode. Explicit agent `approval_mode=always` permits file
operations; hazardous commands remain denied without interactive verification.
Keep the channel worker running to receive messages and press Ctrl+C to stop.
Repeat `arvex channel add telegram --agent aras` to pair again.

Pass `--bot-id ID` to verify an expected numeric bot ID, or let Arvex read it
from Telegram. The channel settings, including the bot ID and pairing, are recorded under
`channels.telegram` in `agents/aras/agent.json`. The token is saved separately in the
agent's shared configuration directory. For scripts, supply the token through
`ARVEX_TELEGRAM_BOT_TOKEN`.

Run `arvex --server --demo` to test Telegram without a model provider.
The [offline channel demo](demo/5_telegram.py) simulates Telegram and verifies
setup, pairing, removal, and shared history. If a delivery is interrupted, resend the
message to request another reply.

To remove Telegram, stop the worker with Ctrl+C and run the following command.

```sh
uv run arvex channel rm telegram --agent aras
```

This clears the agent's Telegram pairing. The agent keeps its chat history,
and the shared bot token remains available to other agents.

## Connect your ChatGPT account

```sh
uv run arvex setup --openai
uv run arvex --agent aras -m "Hello"
```

Complete the browser sign-in and approve use of your ChatGPT plan. Eligible
requests use that plan. Arvex picks an available model for the connected
account. Use `arvex setup --openai --model MODEL` to choose another available
model or `arvex setup --openai work` to connect under a separate account label.
Existing agents use the selected account and its model the next time you chat.
[OpenAI sign-in and plan usage](https://developers.openai.com/siwc/token-sharing-open-source)

Create the agent in the project directory before starting chat. In Python, use
`arvex.setup(openai=True)` to connect the account. The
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
uv run arvex --agent aras -m "Hello"
```

Arvex uses the selected workspace for Claude API billing. Anthropic limits
Claude.ai subscription sign-in to its own apps.
[Anthropic credential rules](https://code.claude.com/docs/en/legal-and-compliance)

Use `arvex setup --claude work --model MODEL` to choose a named `ant` profile
and model. The default model is `claude-haiku-5-5`. Anthropic's CLI manages
token renewal. Existing agents use the selected Claude profile for both
terminal and Telegram chat.

Create the agent in the project directory before starting chat. In Python, call
`arvex.setup(claude=True)`. The [live Claude demo](demo/6_claude.py)
opens the browser and sends one API request sequence. To switch back to
OpenAI, use `arvex setup --openai` or `arvex setup --use-api-key`.
