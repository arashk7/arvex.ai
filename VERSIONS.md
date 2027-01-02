# Versions

## 0.14.0

- Connect a local model (Ollama, LM Studio, llama.cpp, vLLM) or any LLM API (OpenRouter, Gemini, Anthropic, Groq, Mistral, DeepSeek, xAI, Together AI, or any compatible server) in **General settings** or with `arvex setup --llm`. List models with `arvex models`, and save several connections to switch between them.

## 0.13.0

- Start from eight ready-made agent types: coding, research, data, writing, planner, assistant, support, and manager. Choose one under **New agent**, or use `arvex agent create --template TYPE` or `arvex canvas create NAME --template TYPE`.
- Agents see the request they made next to each tool result, so they can quote a query or command and avoid repeating it.
- The workflow and loop editors show their **Save** and **New node** buttons for portable agents and open with the whole graph in view. New agents no longer overlap on the canvas.
- Drag an agent’s handle onto one or more projects in the main graph. Dropping a project agent onto the same project again reuses its instance. Manage portable agent connections from the canvas or CLI.
- Discover other agents on the graph, delegate a question or task, and receive the reply. Launch multiple independent workers from the same agent definition. New project agents enable delegation by default.
- Select an agent to open Chat, Properties, and Profiler in the collapsible sidebar. Agent authors choose which settings appear in Properties. Pin context usage, activity, CPU, or worker memory readings to the agent card.
- Build Agent Loops and Workflows by dragging installed nodes onto the graph. Create and edit Python nodes in Studio, inspect their inputs and outputs, and delete local nodes.
- Compact long conversations automatically as the context fills, or run `/compact` to compact on demand and retain the transcript.
- Schedule local workflows and resume runs paused for approval.
- Use **Arvexer** for VS Code to code with the Vexcod agent. The Linux x64 extension bundles Python and Arvex and creates its own virtual environment on first activation. [Installation and usage](test_projects/vexcod/README.md)
- Choose a model and approval mode beside the Arvexer chat composer. Attach files or selections, preview diffs, approve commands, and undo individual edits. Track context usage and active subagents, delegate a read-only code review, and resume work from a `PROJECT_STATE.md` checkpoint.

- Open the project workbench, Agent Studio, and portable agents together with `arvex gui`.

- Create and install definitions with `arvex agent create` and `arvex agent install`. Open a canvas with `arvex gui`.
- Register and run developer-provided Python functions with validated arguments, approvals, and private run traces.
- Edit only the step limit during a run. Scope changes to the current run or save them for later runs.
- Use schema version 2 for new definitions and preserve the local registry, conversation memory, and knowledge retrieval.
- Save canvas projects and agent placements in `arvex.json` only after a workspace change. Open the full Agent Editor from an agent’s actions.
- Release Arvex under Apache-2.0.
- Reach project agents from the `arvex` command again: `agents`, `history`, `channel`, `sandbox`, `create`, `approvals`, account sign-in through `setup`, and the client API with `arvex --server`.
- Use a saved ChatGPT, Claude Console, or Claude account connection for portable agent runs. A project's connection takes precedence over the user's.
- Let an agent ask to use your Linux desktop through Vexpilot, a separate project, by enabling **Desktop control** in its settings.
- Sandboxed agents keep their unapplied files from one run to the next, keep their work after a command times out, and return binary and long files. Portable agents and workflow tools follow the project's sandbox too. Drop a change set with `arvex sandbox discard`.
- The workbench has one terminal, shared by every page that shows it.
- Use the Claude Code program inside your VS Code extension for a Claude account when no other is installed.
- Set `timeout_seconds` on a tool for builds and tests of up to 10 minutes. Stopping a run also stops the commands its tools started.
- Allow up to 100 steps and 30 minutes per turn, 40,000 characters of tool arguments, and 16,000 output tokens per step. Time spent reviewing an approval no longer uses up the turn.
- Report token usage and subagent tool calls in the run trace.

## 0.12.0

- Open portable agents in the dedicated Agent Studio and author isolated Python components from per-section templates.
- Organize context into resizable volumes and edit the Loop’s runtime connections, including human review and stop routes.
- Use section editors for runtime limits, memory, knowledge, approval policy, tools, routing, traces, and evaluations. Studio follows the Arvex theme.
- Deploy agents from the registry or directory library with independent model, channel, and public argument settings.

## 0.11.0

- Scaffold, install, inspect, and run portable agent and plugin packages from the CLI. Keep runtime data in the user registry across definition upgrades.
- Run Python plugins through an isolated JSON worker. Configure the same versions and settings from the CLI or workbench.
- Index packaged knowledge in SQLite, resume preflight approvals, stream run progress, and inspect usage and plugin traces.

- Zoom into an agent’s workflow on the project canvas. Connect built-in and custom components to typed, single- or multiple-connection ports on the Agent node.
- Configure model-call limits, instruction blocks, tool guardrails, human review, routing checks, and action traces from the workflow.
- Show the Telegram tab when the project and agent enable the channel. Pair a private bot and use the agent’s configured tools with approval buttons in Telegram.
- Save and run workflow routing checks. Inspect the workflow revision, trigger, model-call count, and action outcomes in Activity.

## 0.10.0

- Validate structured responses against the requested schema across OpenAI, ChatGPT, Claude Console, and Claude account connections, including chat and memory recaps. [Validation details](docs/structured-output.md)
- Reject duplicate JSON properties, non-finite numbers, invalid fields or operations, and structured actions followed by extra prose.
- Validate MCP arguments against tool input schemas before approval and execution, and check structured results against output schemas without fetching external schema references.
- Enforce cancellation and a cooperative 240-second deadline independently of planning and delegation, including checks before saving the final answer.
- Recheck permissions and cancellation after approval waits and before file, terminal, sandbox, and MCP execution. Remote clients also refresh server permissions before executing tools.
- Record state-changing actions durably before dispatch. Block replay of interrupted requests that may already have performed actions, while retaining cached answers for successful requests. [Agent loop safety](docs/agent-loop-safety.md)
- Let agents run commands, scripts, tests, and file operations inside Docker sandboxes without per-action approvals, even in `ask` mode. Permitted scoped subagent writes also run without task approval.
- Retain sandbox file access limits, tool enablement, scopes, cancellation checks, and resource limits. Require separate approval for network access once per sandbox session and for applying changes to the host. [Sandbox setup](docs/sandbox.md)
- Display agent-produced PNG, JPEG, and WebP images inline in GUI chat using `show_image`, with up to three images of 2 MiB each per reply. Read images from the local project or active sandbox under existing file permissions.
- Open chat images in a larger preview and download them. Save output images with assistant replies so they survive reloads and sandbox cleanup; remove them when chat history is cleared.

## 0.9.0

- Give each agent one keyboard-accessible tabbed panel and dock entry. Keep drafts and chats when switching tabs.
- Open file previews and subagent details in dedicated, maximizable panels on the right.
- Open the collapsible project tree on the left. Double-click files for text previews. Private state and `agents/` are hidden.
- Show remote clients as circular nodes with live status and token usage.
- Browse a remote client’s project tree within its file permissions and sandbox rules.
- Connect smaller subagent nodes directly to the agents that created them.
- Highlight working agents and subagents with a glow. Animate the background gently and respect reduced-motion settings.
- Right-click the project node to open Project settings.
- Add, rename, and remove project channels. All project channels are enabled per agent by default.
- Manage shared Markdown skills in `agents/skills/` and select them per agent.
- Show enabled skills as colored lights on each agent. Hover or focus to see the skill name.
- Attach images and UTF-8 files to chat. Display images inline.
- Insert and render Markdown tables and fenced code blocks in chat.
- Approve or deny exact tool operations from chat. Pending requests appear on the tab and dock.
- Keep concurrent coordinator and subagent approval requests independent.
- Show cumulative token totals for the project, each agent, and each subagent. Retain totals after worker deletion.
- Prioritize available OpenAI Mini, Nano, and Luna models in the model pickers.
- Connect and reconnect ChatGPT, Claude account, and Claude Console from the GUI or `/v1/connections`.
- Select saved accounts, paste remote sign-in callbacks or authorization codes, and cancel pending sign-ins.
- Reuse ChatGPT registrations and token refresh across projects. Migrate legacy credentials while preserving client IDs and host identity.
- Register new ChatGPT connections as `arvex` and explain Subscription Sharing quota errors.
- Process one model action at a time. Handle ChatGPT progress messages and structured actions with trailing commentary.
- Use Claude subscriptions through Claude Code from the GUI, CLI, or Python. [Claude account setup](docs/claude-account.md)
- Reuse native Claude sign-ins and select Haiku, Sonnet, or Opus with Arvex-managed tools.
- Reuse Claude Console profiles across projects and prevent duplicate sign-ins. Reconnect explicitly after credential failures.
- Sandbox local and remote tools in opt-in rootless Docker with filtered project copies, resource limits, and offline defaults.
- Configure sandboxes from the GUI or API. Review and apply changes or clean up workspaces through the CLI. [Sandbox setup](docs/sandbox.md)
- Set sandbox policy from Python and release resources with a context manager or `Client.close()`.
- Control Internet access per agent. Allow trusted HTTP MCP services to execute on the server when configured.
- Bound model context while retaining instructions and loaded skills. Retrieve saved tool evidence by reference.
- Configure per-agent context and model-call limits, including memory recaps. [Execution settings](docs/efficiency.md)
- Report provider tokens, cache usage, request duration, context size, and omitted messages in Activity and the API.
- Add literal search, ranged reads, paginated listings, and SHA-256-checked patches to shared file tools.
- Negotiate file-tool support between HTTP clients and servers for backward compatibility.
- Search large MCP catalogs and load tool schemas on demand.
- Run up to eight concurrent subagents per coordinator, with three by default. Track progress with `Client.work()`.
- Launch independent subagents in one model call and optionally wait for the results in the same action.
- Reuse active read-only assignments and prevent duplicate subagent launches on retries.
- Finish single-file assignments after a successful write without another model call.
- Remove inactive and finished subagents from the live graph. Cancel outstanding workers when their plan is canceled or replaced.
- Review finished workers in Activity. Delete subagents through Activity or their node menu.
- Benchmark Arvex against Codex on matched Python tasks with independent output checks. [Benchmark runner](benchmarks/README.md)
- View benchmark results for correctness, wall time, token usage, and delegation. [Visual report](benchmarks/benchmark-results.html)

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

