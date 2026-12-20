# Arvex

Arvex is a Python foundation for agents that live in your project.
It requires Python 3.11 or later. [Feature history](VERSIONS.md)

Agent Configuration includes context and model-call limits. Activity's **Usage
and context** section shows provider usage, request duration and selected context
size. Precise search, ranged reads, checked patches, selective MCP schemas and
retrievable tool evidence reduce repeated payloads across local and remote
execution. See [efficient execution](docs/efficiency.md) for configuration,
security boundaries, retention and compatibility.

Run the [Arvex and Codex benchmark](benchmarks/README.md) to compare coding
workflows on the same tasks and model.

## Start in a project directory

Create or enter a directory, then run Arvex there. The current directory
determines which agents you see.

```sh
mkdir my-project
cd my-project
arvex create-agent aras --instructions "Be concise."
arvex agents
arvex
arvex history aras
arvex config aras
```

Run `arvex` to choose an agent. When the project has one agent, Arvex opens it
directly. Use `arvex --agent NAME` to select one by name. In chat, use
`/history` to read the transcript and `/exit` or Ctrl+C to leave. Pass
`-m "Hello"` to send a single message.
For live chat, connect an account in the workbench's **General settings**, set
`OPENAI_API_KEY`, or use `arvex setup`.

Each agent lives under `agents/NAME/` with `agent.json`, `instruction.md`,
`skill.md`, `memory/chat.sqlite3`, and `.cache/`. Edit the instructions in
the file, browser, or terminal. Edit `skill.md` and enable it with
`arvex config NAME --skills skill.md`. Use the agent's `.cache/` for temporary
files and test runs. Project settings and API keys default to `.arvex/`.
ChatGPT registrations and rotating credentials are shared on this host under
`$XDG_CONFIG_HOME/arvex/chatgpt.json` (normally `~/.config/arvex/chatgpt.json`),
with project-local references keeping the selected account.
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

Click the project node to toggle **Project files** on the left. Double-click
a file or press Enter while it has focus to open its read-only preview.
The browser hides the `agents/` directory and private project state.

Remote clients appear as circular nodes linked to the project. Each node shows
the current connection status and reported tokens for that client’s turns,
including delegated work. Select a client node to browse an expandable tree of
files and folders in that client's project. The tree follows the client's local
file access and sandbox settings and hides private paths and symbolic links.
Subagents appear as smaller nodes linked to their creator while they remain in
live activity.

```sh
arvex gui
```

The workbench opens as a full-page **Live Constellation**, with the project
directory name at its center. Drag the canvas to pan, scroll or use the controls
to zoom, and drag agent nodes to arrange the workspace. **Fit constellation**
brings the graph back into view; search finds agents in larger projects.
Use **New agent**, the center node's **+**, or right-click empty space to
create an agent at that position.

Click an agent to open chat. Right-click it, press **Shift+F10**, or use its
menu button to open configuration, instructions, skills, or activity as tabs
in the same panel on the right. Switching tabs or panels preserves drafts,
unsaved edits, and running chats. Each agent has one panel and one dock entry.
Panels can be maximised or minimised and restored from the dock.
**Show constellation** minimises all panels.
An active chat keeps running when minimised, including when its close button
is used while it is busy. Click a subagent to open its details and messages in
a dedicated panel. Working agents glow. The canvas background moves slowly,
and reduced-motion preferences turn off the animation.

Right-click the project node and choose **Project settings**. Use **Channels**
to add, rename, or remove supported chat integrations. Every project channel
is available to every agent by default. Change availability in the agent’s
**Configuration** tab. Telegram still uses per-agent bot pairing.

Use the project **Skills** tab to add, edit, or delete Markdown files in
`agents/skills/`. Choose enabled skills in each agent’s **Skills** tab.
Colored lights under the agent show its enabled skills. Hover or focus a
light to see its name.

Use **Attach files** to add up to three PNG, JPEG, WebP, or UTF-8 text files
to a chat message. Images appear inline. Images can be up to 4 MiB each, all
attachments can total up to 6 MiB, and text files can total up to 8,000 bytes.
Use **Table** and **Code block** to insert Markdown templates. Chat renders
tables and fenced code in both messages and replies.

Agents can also show PNG, JPEG, and WebP images in their replies. Ask, for
example, **Show chart.png in chat**. The image is read from the agent's current
project or Docker sandbox using its file permissions. Each reply can show up to
three images, at most 2 MiB each. Click an image for a larger view or use
**Download**. Images stay with the chat after reloads or sandbox cleanup;
clearing history removes them. This is available for local workbench agents
with filesystem access; remote terminal clients keep their existing text-tool
protocol.

General settings configure
the LLM connection and three model choices: **Fast** for simple tasks,
**Balanced** for everyday use, and **Advanced** for complex work. Each choice
uses the refreshed list of models available to the current token or account.
Agents default to Balanced and can select any of the three tiers. Click an agent to open its chat,
configuration, instructions, or Markdown skills. Per-agent configuration controls
local plugins, access, approvals, model tier, enabled skills, and external
MCP services. Model selectors fetch the models available to that agent's current
provider credentials. The model catalog reflects account access; individual models
may have different API or structured-output capabilities. See
[structured output and schema validation](docs/structured-output.md) for provider
contracts and local validation. The workbench
opens in your browser on `127.0.0.1`, starting at port 9000. Use
`--port 9100` to choose a port or `--no-browser` to print the address
without opening it. To share the workbench and enable remote clients, use
`arvex gui --server`. From another computer on a trusted network, open
the printed network address and enter the workbench token. Press Ctrl+C
in the launching terminal to stop the workbench.

In **General settings → Theme**, choose **Light** or **Dark**. The preview
updates immediately; click **Save general settings** to keep the theme for
this project. The saved theme applies to the whole workbench and does not
require an LLM connection.

In **General settings → LLM connection**, choose **ChatGPT account** and click
**Continue with ChatGPT**, or choose **Claude Console** and click **Connect Claude**.
Complete provider consent in the browser. Claude's returned authorization code
can be pasted directly into the GUI; the official `ant` CLI must be installed on
the Arvex host. OpenAI API keys can be entered in this same settings window.
The provider becomes active only after sign-in succeeds. Saved connections are
reused; **Reconnect** explicitly starts reauthorization using the existing
ChatGPT registration. Pending sign-ins can be cancelled from the GUI.

When using a remote workbench, a provider's loopback callback might not reach
the Arvex host. For ChatGPT, expand **Browser callback could not reach Arvex?**
and paste the full callback URL from the browser address bar. The GUI validates
the callback URI and state before exchanging its code. Codes and credentials
are never stored in browser storage or returned in job status.

In **General settings → Project sandbox**, turn on **Enable sandboxing** and
click **Save sandbox settings**. The GUI also exposes the trusted image,
internet limit, CPU, memory, tool timeout and advanced workspace limits. This
saves the same local policy as the sandbox CLI. Rootless Docker and the trusted
image must already be installed on the host; enabling the policy never installs
software or silently falls back to host execution.

## Build and install

| Package | Command | Includes |
| --- | --- | --- |
| `arvex` | `arvex` | Local agents, terminal chat, browser workbench, project API, local plugins, and an MCP client |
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

Use **Clear history** in an agent's Chat view to remove its transcript, or run:

```sh
arvex history aras --clear
arvex-clt history aras --clear
```

This clears the agent's shared chat history across all interfaces. Searchable
memory excerpts and the running recap remain available; recent messages are
saved to memory before removal. Clearing history does not make the agent forget.
It requires no model API call. Wait for any active chat turn to finish first.
Python callers can use `agent.clear_history()` or `client.clear_history("aras")`.

## Work from a client machine

Create agents, connect models, and grant tool permissions on the server:

```sh
arvex create-agent aras
arvex config aras --tools filesystem terminal --file-access write
arvex --server
```

Both `arvex --server` and `arvex gui --server` print the address and a **Client API token**.
Give client users that token. It permits listing agents, reading or clearing history, and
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
server installation is needed on the client machine. The command is `arvex-clt`.

In host mode, reads inside the project are allowed by default; creating, editing, deleting,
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
Unless [sandboxing](docs/sandbox.md) is enabled, terminal commands start locally
with the local user's host permissions. Their full command and working directory are shown for
approval. Arbitrary scripts and shell expressions are treated as potentially
hazardous and always require confirmation.

For host execution, to explicitly allow file operations (including outside paths) and known safe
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
arvex config aras --model-tier balanced --instructions "Be concise."
arvex config aras --model-tier fast
arvex config aras --model-tier advanced
arvex config aras --file-access read
arvex config aras --tools filesystem terminal
arvex config aras --rename assistant
arvex config assistant --active-channel terminal
```

Assign the three models in the browser's General settings, then choose a
**Model tier** in each agent's Configuration view. New agents use Balanced.
Changing a tier's model applies to every agent using that tier on its next turn.
Use **Refresh models** to get the current provider list. Saving the choices
checks that all selected models are available to the active connection.
Assignments are saved separately for each API token, ChatGPT account, or Claude
profile. Until configured, all three choices use the connection's existing
default model. The same model can be assigned to more than one tier.

For scripts, `arvex create-agent NAME --model-tier fast` selects a tier at
creation. Existing explicit model overrides remain supported with `--model MODEL`;
choosing a tier switches that agent to the corresponding general setting.
Renaming moves the agent directory and retains its memory, skills, and channel
settings. Stop its Telegram worker before editing settings.

Filesystem and terminal are separate local plugin services shared by `arvex`
and `arvex-clt`. Enable them with `--tools filesystem terminal`; `--tools`
with no names disables both. Enabling filesystem defaults to `read` access and
preserves existing `write` access. Use `--file-access none`, `read`, or `write`
to change its permissions. Terminal is disabled until explicitly enabled.

Arvex is an MCP **client** for external services. Configure connections in an
agent's browser Configuration view or its `agent.json` `mcp_servers` object:

```json
{
  "mcp_servers": {
    "documentation": {
      "transport": "stdio",
      "command": "documentation-service",
      "args": ["--stdio"]
    },
    "project-service": {
      "transport": "http",
      "url": "http://127.0.0.1:8080/mcp"
    }
  }
}
```

A stdio command starts in the project directory unless `cwd` is set. Arvex
lists tools from each configured service and offers them to the agent. Calls
require approval in `ask` mode. Connections open when that agent first chats
and are reused until its configuration changes or the session closes. No
filesystem or terminal MCP servers are bundled. `arvex-clt` has no MCP dependency;
its HTTP chat executes project tools locally. Administrators may explicitly grant
server HTTP internet tools with `execution: server`; see [tool placement](docs/sandbox.md#isolation-and-placement).

Install shared Markdown skills in `agents/skills/`. Agent-local skills can
also live in `agents/assistant/skills/` as Markdown files or directories
containing `SKILL.md`. Enable project skills by their `project/FILENAME.md`
IDs in the CLI and local skills by their file or directory names.
Only each enabled skill's name and short
description enter the initial prompt. The agent explicitly loads a skill's full
Markdown instructions when relevant. Skills do not grant additional tool permissions.
Use YAML-style front matter for the catalog:

```markdown
---
name: Code review
description: Review changes for bugs and missing validation.
---

# Code review

Read the changes, check behavior, and report actionable findings.
```

The Project settings Skills tab manages shared Markdown files. Enable them
in the agent’s Skills tab.

```sh
arvex config assistant --skills project/writing.md code-review
arvex config assistant --skills  # Disable all skills
```

## Planning and parallel subagents

In an agent's **Configuration**, enable **Plan complex tasks first** to have it
create a plan for large or multi-stage requests. The live plan shows pending,
in-progress, completed, and blocked steps. The agent asks for clarification or
permission when needed; otherwise it continues through the steps. Plans survive
across messages, and the agent can cancel or replace them when the request changes.

```sh
arvex config aras --planning
arvex config aras --subagents --subagent-access read --max-subagents 3
arvex agents
```

Each regular agent can launch independent subagents together in one model call. A child
inherits instructions, enabled skills, and the LLM connection from a named agent
template in this project. The parent chooses **Fast**, **Balanced**, or **Advanced**
for the task and can also switch its own model tier for the current turn.
Names include the label and template, for example `sub_review_aras_a1b2c3`.
Subagents do not inherit chat history or unrestricted tool access.

The **Activity** tab and the panel beside chat show plans, child names, model
tiers, status, results, messages, and file grants. Use **Delegate a task** to start
a child manually. Enter one relative path per line; directories end in `/`.
Leave the paths empty for a reasoning-only worker with no file access.
Select a child to send guidance, inspect its result, or cancel it. Subagents
appear under their creator in the constellation and Activity, including when
they inherit a different agent's template. The Activity tab shows the current
worker count. Use **Delete subagent** from a node's menu or the trash button
beside a worker in Activity. Deleting a running worker cancels its work and
removes its transcript, messages, and tool evidence.
Root agents and children display their live status.
While running, they show activities such as **Chatting**, **Analysing**,
**Planning**, **Developing**, **Researching**, **Testing**, **Reviewing**,
**Executing**, or **Supervising** subagents. Tool actions update the activity
automatically. Agents can also report a sustained phase with `set_activity`;
this only changes the display and grants no permissions. The GUI and
`arvex agents` show these labels, while the API keeps lifecycle `status` and
current `activity` separate. Waiting, completed, failed, cancelled, and
interrupted tasks retain their lifecycle labels.

Live activity shows workers with an active assignment. Finished and inactive
workers move automatically to **Finished subagents**, where you can inspect
their results or delete them. The coordinator cancels its outstanding assignments
when it cancels or replaces their plan.
Record checks in the child details, choose **Mark verified & keep**, and optionally
choose **Clear verified history**.
The creator can do the same with `review_subagent`, providing verification
evidence before clearing history. This tool only manages its own completed children.
Cleanup retains the child's identity, status, scope, and verification note;
it leaves saved long-term memory and the template agent's history intact.
`arvex agents` lists current child names and statuses, including workers in
another running Arvex process.

Delegation is constrained by enforced tool permissions:

- Default delegated file access is read-only, with no files granted implicitly.
  Parent and template permissions are upper bounds and are checked again on each operation.
- Grants name specific project files or directories. Outside paths, traversal,
  links, hidden paths, private Arvex state, and known credential/key files are denied.
- Writes require the user's delegated-write setting, parent/template write
  permission, and explicit path grants. Host writes require task approval in
  `ask` mode. Sandbox writes need no approval; remote clients enforce their own
  permission limits and host approval policy.
- Children have no terminal, MCP, configuration editing, or further-delegation tools.
- Default concurrency is three children per parent, configurable from one to eight.
  A process runs at most eight workers. A turn can spawn at most eight children.
  Main workflow turns have a 32-step limit; child tasks have a 12-step limit and
  stop taking further actions after their two-minute deadline.
- Cancellation is cooperative: an in-flight model request may finish, but the
  worker checks cancellation before executing another tool or publishing a result.

In `arvex-clt` chat, delegated file requests go through the client and execute
only inside its initialized directory and explicit grants; the server does not
run those file operations. Client tokens cannot launch server-side workers through
the administration API. Without the optional Docker sandbox, main-agent terminal
commands run with the host user's permissions after approval; delegated file grants
do not isolate the main agent's shell.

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
or pass `--host 127.0.0.1` for local-only access. To make the API available without opening a browser, use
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
| GET / PATCH | `/v1/config` | General settings and LLM connection (credentials omitted) |
| GET / PATCH | `/v1/sandbox` | Machine-local sandbox policy; admin only |
| GET / POST | `/v1/connections` | Saved ChatGPT account metadata / start GUI provider sign-in; admin only |
| GET / DELETE | `/v1/connections/ID` | Poll / cancel a provider sign-in attempt; admin only |
| POST | `/v1/connections/ID/input` | Submit a callback URL or Claude authorization code; admin only |
| GET | `/v1/models` | Models available to the project connection |
| GET | `/v1/agents/NAME/models` | Models available to this agent's connection |
| GET / PUT | `/v1/agents/NAME/skills/SKILL` | Read or save a local Markdown skill |
| GET | `/v1/agents` | Agent names in this project |
| GET | `/v1/workbench` | Agent and subagent status summaries |
| GET | `/v1/workbench/usage` | Accumulated provider-reported token usage for the project, agents, and subagents |
| GET | `/v1/agents/NAME/work` | Live plan and delegated tasks. Add `include_archived=true` for finished chat workers. |
| POST | `/v1/agents/NAME/subagents` | Start an explicitly scoped task |
| GET | `/v1/agents/NAME/subagents/ID` | Task result and messages |
| DELETE | `/v1/agents/NAME/subagents/ID` | Cancel and delete the subagent and its task history |
| POST | `/v1/agents/NAME/subagents/ID/review` | Record verification; retain or clear a completed child's history |
| POST | `/v1/agents/NAME/subagents/ID/messages` | Send task guidance |
| POST | `/v1/agents/NAME/subagents/ID/cancel` | Cancel a worker |
| POST | `/v1/agents` | Create an agent |
| GET / PATCH | `/v1/agents/NAME/config` | Read or edit agent settings |
| GET / DELETE | `/v1/agents/NAME/history` | Read or clear chat history, keeping saved memory |
| POST | `/v1/agents/NAME/chat` | Send `message` and optional `message_id` |

Client-scoped endpoints are `GET /v1/client/agents`,
`GET /v1/client/agents/NAME/history`, `DELETE /v1/client/agents/NAME/history`,
`GET /v1/client/agents/NAME/tools`,
`POST /v1/client/agents/NAME/chat`, and
`POST /v1/client/agents/NAME/turns/TURN_ID/results`. The Python client handles
the tool request/result loop. These routes never execute the agent's tools
on the server machine.

Only agent folders belonging to the server's project are available.
New agents appear without restarting. The workbench can open before an LLM
or external MCP service is connected. Each agent opens its external connections
on its first local chat turn; connections are reused and closed on shutdown. Turns for the same agent run in order, while different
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

New agents default to `file_access=write` with `approval_mode=ask`. In host mode, reads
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
Without a callback, protected host operations are denied. Sandbox operations
run without per-action approval. In a terminal, callbacks
can use `arvex_clt.tools.permissions.console_approval`.

For host tools, `arvex config aras --approval-mode always` explicitly skips file approval
prompts, including outside paths. This never enables disabled tools and never
skips hazardous command confirmation. Client sessions must also allow this
mode locally. [File manager demo](demo/7_file_manager.py)

## Terminal plugin

Enable the terminal plugin for the agent, then allow it for the client directory.

```sh
arvex config aras --tools filesystem terminal
arvex-clt init http://127.0.0.1:8000 --terminal
arvex-clt chat aras -m "Run the project's tests and explain the result."
```

The terminal plugin runs commands in the project directory and returns combined
stdout/stderr, exit code, and timeout/truncation flags. Output is capped at
12,000 bytes. Without sandboxing it runs with the host user's permissions. In that
host mode, every command needs verification with `ask`. Shell expressions, scripts, redirections, and other
potentially hazardous commands require confirmation even in `always` mode.
File access limits alone do not sandbox the shell.

In the workbench, review the exact command and working directory in the chat's
approval card. Choose **Approve once** to continue the pending turn, or **Deny**
to decline that operation.

The plugins are Python services, separate from the MCP client. They use the
same implementations and approval policy locally and in `arvex-clt`. The
[filesystem plugin example](demo/8_filesystem_plugin.py) exercises permissions
without a live model account.

## Isolate project tools with rootless Docker

Enable sandboxing on the machine executing the project tools:

```sh
# Local agents:
arvex sandbox init --image python:3.12-slim
arvex sandbox check

# Remote agents' local project tools (run on the client):
arvex-clt sandbox init --image python:3.12-slim
arvex-clt sandbox check
```

Provision a trusted image in Linux rootless Docker first. The backend requires
cgroup v2, systemd resource delegation and seccomp; it refuses rootful Docker
and never falls back to host execution. Existing projects retain their current
behavior until sandboxing is enabled.

Local and HTTP agents share routing, local permission checks, sandbox lifecycle
management and tool execution. Filesystem operations, commands, code and tests
run in filtered project copies. Networking is disabled by default; HTTP control
traffic and explicitly registered server internet MCP tools stay outside the
sandbox. Configure filesystem exposure, CPU, memory, process and time limits in
`.arvex/sandbox.json` or the client's `.arvexclient/sandbox.json`.

Enabling sandboxing lets agents run commands, execute code and tests, and
create, edit, or delete files inside the isolated copy without per-operation
approval, including with `approval_mode=ask`. Permitted subagent writes also
run without a task approval prompt inside the sandbox. File access limits,
enabled tools, explicit subagent scopes, and resource limits still apply.
Host tools and external MCP services retain their approval rules.

Set **Internet access** in each agent's Configuration tab, or use
`arvex config NAME --internet` / `--no-internet`. It defaults to off and controls
registered server web tools and sandbox networking. Sandbox internet also needs
the executing machine's `network: bridge` permission and local approval; the
agent setting cannot override a remote client's limits. Model and HTTP control
connections remain available.

Containers start lazily and are reused within a session. Project changes remain
isolated until the local user reviews and applies them:

```sh
arvex sandbox list
arvex sandbox diff SESSION_ID
arvex sandbox apply SESSION_ID
# Use arvex-clt sandbox for the client's saved changes.
```

Private logs and review bundles stay in `.arvex-sandbox/`. Containers and copied
workspaces are cleaned up automatically; saved review bundles remain available.
See [sandbox architecture, configuration, security limits and tests](docs/sandbox.md)
for the complete setup and Python API.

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

Use **General settings → ChatGPT account → Continue with ChatGPT** in the GUI,
or the equivalent terminal setup:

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

Arvex uses the fixed initial app-name hint **arvex**. OpenAI owns the first
registration/consent page and lets the user edit that display name; Arvex cannot
force or bypass it. Later sign-ins reuse the issued client ID and host identity,
omit the registration naming hint, and usually need no browser at all while saved
credentials remain usable. This follows OpenAI's
[registration and returning sign-in flow](https://developers.openai.com/siwc/token-sharing-open-source/sign-in).

Previously, separate project stores could register separate Arvex entries.
Explicitly connecting now migrates legacy project credentials into the protected
shared store while preserving their existing client IDs and identities.
Different account/workspace registrations remain separate, even if labels or
email addresses match; conflicting local labels receive distinct saved aliases.
The issued client ID is retained even if token exchange is interrupted, so a
retry reauthorizes that registration instead of creating another. Existing entries
in OpenAI's account settings are not deleted or renamed automatically.

Create the agent in the project directory before starting chat. In Python, use
`arvex.setup(openai=True)` to connect the account. The
[live sign-in demo](demo/4_chatgpt.py) opens the browser and sends one request
using the connected plan.

To use API-key billing, set `OPENAI_API_KEY` and run
`uv run arvex setup --use-api-key`, or record a key with
`uv run arvex setup --prompt-key`. Agents use their own configured model in
API-key mode. The default for newly created agents is `gpt-4.1-mini`.

## Connect your Claude account

Use **General settings → LLM connection → Claude account · subscription** to
connect your own Claude plan through the official Claude Code runtime. Install
the optional bundled runtime once, then launch the workbench with it enabled:

```sh
uv sync --extra claude-account
uv run --extra claude-account arvex gui
```

Click **Connect Claude**. The default label reuses your host's existing Claude
Code login across projects. Credentials remain with Claude Code, and Arvex keeps
control of all filesystem, terminal and sandbox permissions. This mode does not
require `ant` and never falls back to Console/API billing. Terminal setup is
`arvex setup --claude-account`; Python setup is `arvex.setup(claude_account=True)`.
See [Claude account configuration and execution boundaries](docs/claude-account.md).

## Connect your Claude Console account

Install Anthropic's standalone `ant` CLI and put it on the **Arvex host's PATH**.
It is a separate Go executable: adding `anthropic` or `anthropic-cli` to Python
dependencies, or running `uv sync`, does not install it. Follow the
[official installation instructions](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart)
for the Linux release binary, Homebrew, or Go installation.

For example, with a supported Go installation:

```sh
go install github.com/anthropics/anthropic-cli/v2/cmd/ant@latest
export PATH="$PATH:$(go env GOPATH)/bin"
ant --version
uv run arvex gui
```

Make the PATH change persistent in your shell or service configuration, and
restart an already running Arvex process so it inherits the change. From your project
directory, use **General settings → Claude Console → Connect Claude** to sign in
and choose a Claude Console workspace in the browser. Paste its returned code
in the GUI when prompted; no terminal login command is needed. The GUI uses the
official CLI's documented `--no-browser` flow, keeps its output private, and
terminates the login process on cancellation or timeout. Terminal setup remains
available as an alternative.
[Anthropic CLI sign-in](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/authentication)

```sh
uv run arvex setup --claude
uv run arvex --agent aras -m "Hello"
```

This Console connection uses the selected workspace for Claude API billing.
To use your own Claude plan instead, select the separate **Claude account** option.
[Anthropic credential rules](https://code.claude.com/docs/en/legal-and-compliance)

Use `arvex setup --claude work --model MODEL` to choose a named `ant` profile
and model. The default model is `claude-haiku-5-5`. Anthropic's CLI manages
token renewal. Existing agents use the selected Claude profile for both
terminal and Telegram chat.

Both GUI Connect and CLI setup first reuse the saved profile; connecting from
another project does not create a project-specific Claude profile. Saved names
are available in the GUI's account/profile picker. When saved credentials cannot
be refreshed, Arvex reports the error and does not silently launch another login
or replace the profile. Retry transient errors, or explicitly choose **Reconnect**
in the GUI / `arvex setup --claude work --reconnect` for reauthorization using
that same profile. A shared lock prevents simultaneous first-time GUI/CLI
connections from starting duplicate logins. Credential storage and renewal remain
with the official CLI, following its [profile and refresh behavior](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/scripting).

Create the agent in the project directory before starting chat. In Python, call
`arvex.setup(claude=True)`. The [live Claude demo](demo/6_claude.py)
opens the browser and sends one API request sequence. To switch back to
OpenAI, use `arvex setup --openai` or `arvex setup --use-api-key`.
