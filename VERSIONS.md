# Versions

## 0.9.0

- Use one workbench window and dock entry per agent, with keyboard-accessible tabs for Chat, Configuration, Instructions, Skills, and Activity. Switching tabs preserves drafts, unsaved edits, and running chats.
- Connect ChatGPT, Claude account, and Claude Console from General settings. Pick a saved account or profile, explicitly reconnect, paste a ChatGPT callback URL from a remote browser or a Claude authorization code, and cancel pending sign-ins. Administrators can manage sign-ins through `/v1/connections`.
- Reuse ChatGPT registrations and token refresh across projects. Migrate legacy credentials on connect while preserving client IDs and host identity, keep distinct registrations separate, and retain an issued ID if sign-in is interrupted. New registrations suggest the app name `arvex`. ChatGPT Subscription Sharing limit errors explain how to recover.
- Use a Claude subscription through the official Claude Code runtime from the GUI, `arvex setup --claude-account`, or Python. Install the optional `claude-account` extra for a bundled runtime. Reuse native logins across projects, choose from Haiku, Sonnet, and Opus aliases, and use Arvex-managed tools. Claude Console remains available for API billing. [Claude account setup](docs/claude-account.md)
- Reuse saved Claude Console profiles across projects in both GUI and CLI setup. Require explicit reconnection after saved-credential failures and prevent concurrent sign-ins from starting duplicate logins.
- Enable opt-in rootless Docker sandboxing for local agents and HTTP clients. Run file operations and commands in filtered project copies with local permissions, resource limits, offline defaults, and private audit logs. Configure the local project policy in General settings or the admin `/v1/sandbox` API.
- Manage sandboxes through `arvex sandbox` and `arvex-clt sandbox`. Check the backend, list and diff saved changes, apply them with local approval, and clean up stale workspaces. Python clients support explicit sandbox policy and deterministic cleanup through a context manager or `Client.close()`. [Sandbox setup and review](docs/sandbox.md)
- Control each agent’s Internet access in Configuration, the CLI, or API. Sandbox networking requires permission and approval on the executing machine. Administrators can grant server execution for trusted HTTP internet MCP services while remote project tools run on the client.
- Bound context at every model step while preserving mandatory instructions and loaded skills. Retrieve retained tool evidence by reference within the originating turn and worker without rerunning the tool.
- Configure per-agent context and model-call limits in the GUI, admin API, or Python. Model-call limits also cover memory recaps. View provider token and cache usage, request duration, context size, and omitted messages in Activity or the admin execution report. [Execution settings and reporting](docs/efficiency.md)
- Add literal text search, ranged file reads, paginated directory listings, and SHA-256-checked patches to shared file tools. HTTP clients negotiate support for the new operations and retain compatibility with older servers.
- Search large MCP catalogs and load individual tool schemas on demand. Small catalogs include schemas immediately.
- Configure up to eight concurrent workers per coordinator, with a default of three. Read task plans and delegated-task progress with `Client.work()`.
- Reuse identical active read-only assignments within a turn. Retry subagent creation in the GUI or API with a request ID that prevents duplicate tasks.

## 0.8.0

- Explore agents and subagents in the Live Constellation with movable workbench windows and light and dark themes.
- Configure the project’s LLM connection and assign account-specific Fast, Balanced, and Advanced models.
- Save task plans across turns and track live activity in the workbench and CLI.
- Delegate tasks to parallel subagents with scoped file access, and message, cancel, or verify them from the workbench.
- Edit Markdown skills in the workbench and load their full instructions on demand.
- Clear shared chat history from the workbench, CLI, or API while preserving saved memory.
- Share local filesystem and terminal plugins between `arvex` and `arvex-clt`, replacing the bundled MCP servers.
- Connect agents to external MCP services over stdio or HTTP.
- Remove the `arvex-client` alias and the `--demo` CLI flag.

## 0.7.0

- Discover server-enabled tools automatically and execute them in the client's initialized project.
- Share file and terminal executors and permission checks between local agents and standalone clients.
- Require per-operation verification for writes, outside access, and terminal commands by default.
- Warn and require confirmation for potentially hazardous shell commands even in always-allow mode.
- Add file editing, deletion, directory creation, browser approvals, and the `arvex-client` command alias.

## 0.6.0

- Store agents in the current project's `agents/NAME/` directory.
- Give each agent `instruction.md`, `skill.md`, a `.cache/` directory, and SQLite history.
- Rename agents with `arvex config NAME --rename NEW_NAME` and preserve their history and files.
- Move legacy `.NAME/` agents into `agents/` when renaming them.
- Create, list, configure, and inspect agents with `create-agent`, `agents`, `config`, and `history`.
- Open terminal chat with `arvex`. Choose an agent when several exist or pass `--agent NAME`.
- Use `/history` during terminal chat or `-m` to send a single message.
- Open the local React workbench with `arvex gui` to create agents, edit settings and instructions, or chat.
- Run terminal or browser chat offline with `--demo`.
- Enable the authenticated network API with `arvex --server` or `arvex gui --server`.
- Pick the first free port from 8000 for terminal server mode or 9000 for the workbench.
- Override the port with `--port` and stop the listener with Ctrl+C.
- Use `arvex-clt` for remote chat, history, and agent lists with a scoped client token.
- Share chat history across the terminal, browser, remote client, and Telegram.
- Store provider settings in the project's `.arvex/` and reuse them when an agent's saved settings path is missing.
- Use `arvex setup --openai` or `setup(openai=True)` for ChatGPT sign-in.
- Build wheels and source distributions for `arvex` and `arvex-clt` with `uv build --all-packages`.
- Bundle the React and Tailwind CSS workbench in the `arvex` wheel.

## 0.5.1

- Keep recent turns in a bounded context window and compact older turns into
  a running recap. Recall relevant passages with SQLite FTS5 and sqlite-vec
  while preserving the full chat history.

## 0.5.0

- Use `arvex config` to view and edit agent settings, including the model,
  instructions, enabled skills, channel, and connected MCP tools.
- Add an opt-in terminal MCP tool for running shell commands. Run the filesystem
  and terminal tools as standalone MCP servers, or reuse their connections across
  turns in an Arvex chat session.
- Run a project’s agents as a background service with `arvex server start`,
  `arvex server status`, and `arvex server stop`. The FastAPI server offers
  token-authenticated access to agent listings, settings, history, and chat.
- Use `arvexclient` from Python or the command line to chat with remote agents.
  With permission, file and terminal tools run on the client machine while
  conversation history stays on the server.
- Split the project into `arvex` and `arvexclient`. Each package builds and
  installs independently, with its own lockfile and bundled tools.
- Move the local ChatGPT sign-in callback to FastAPI.

## 0.4.1

- Route agent file operations through an MCP tool map. Start the local stdio
  server on the first file operation and reuse it across the chat session.
  Keep per-agent permissions and request approval through MCP for outside paths.
  [MCP file manager demo](demo/8_filesystem_mcp.py)

## 0.4.0

- Add a file manager with per-agent permissions to list directories, read text
  files, and create new files. Outside-project operations require explicit
  approval through the terminal or a Python callback.
  [File manager demo](demo/7_file_manager.py)

## 0.3.0

- Add Claude Console account sign-in through Anthropic's `ant` CLI with
  `arvex setup --claude` and `setup(claude=True)`. Chat uses the selected
  workspace and Claude model across channels. [Claude demo](demo/6_claude.py)

## 0.2.0

- Add Telegram as an opt-in channel plugin. `arvex channel add telegram --agent NAME`
  waits for private pairing, saves bot settings, and activates the channel.
  `arvex start` opens the active channel, with the terminal as the default.
  Telegram shares the agent's terminal history.
  [Telegram channel demo](demo/5_telegram.py)
- Add `arvex channel rm telegram --agent NAME` to remove an agent's Telegram pairing and
  return to the terminal when Telegram was active.
- Require an explicit agent name for chat, startup, and channel changes
  from the project directory.

## 0.1.2

- Derive the package version during `uv build` from the latest reachable Git
  version tag.

## 0.1.1
- Add `arvex setup --chatgpt` and `setup(chatgpt=True)` for browser sign-in,
  selectable ChatGPT accounts, and chat using the connected plan.
  [Live sign-in demo](demo/4_chatgpt.py)

## 0.1.0

- Add `setup()` and `load_credentials()` for shared configuration and OpenAI
  credentials. Setup defaults to `~/.config/arvex/ai/config.json` and accepts a
  custom directory. [Setup demo](demo/2_setup.py)
- Add `create_agent()` and `load_agent()` for local agent directories with
  settings, memory, and a place to store skill files. For example,
  `create_agent("aras")` creates `.aras/` in the current directory.
  [Agent creation demo](demo/3_create_agent.py)
- Add Python and CLI chat with up to three model steps per turn, persistent
  history, and an offline demo mode. Live chat uses the OpenAI Responses API.
  [Chat demo](demo/1_chat.py) · [Responses API](https://developers.openai.com/api/reference/resources/responses/methods/create)
- Build and install the `arvex.ai` package with uv.

