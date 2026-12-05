# Versions

## 0.5.0
- Make config terminal command to edit and see the configuration set to an agent
- Tools connected to agent should be also being shown and edited in the config.
- An new mcp tool for terminal access is added.
- Arvex can be run as a server with start, stop and status commands.
- Using FastAPI in all API provided in arvex
- Convert the project to two python package one arvex another is arvexclient
- Make packages as independent build projects with separate lockfiles
  and bundled tools, without a workspace or runtime dependency between them.
- Adding RAG memory for agents that it uses SQlite, sqlite vec and FTS5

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

