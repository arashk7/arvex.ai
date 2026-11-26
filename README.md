# Aras

Aras 0.1 is a local terminal platform for named AI agents. Each agent has its own
database, memory directory, role, AI connection, and permissions. Terminal and
Telegram conversations have separate memory audiences, even for the same owner.

This is the first runnable iteration. It includes a menu, persistent conversations,
explicit saved memories, local document retrieval, ChatGPT account sign-in, and a
bundled Telegram plugin. See [memory and permissions](docs/SECURITY.md) before
connecting a channel, and [implementation details](docs/ARCHITECTURE.md) for scope.

## Install

Requires Python 3.11+ on Linux or macOS, with SQLite FTS5 support. The terminal,
storage, retrieval, and offline demo use only the Python standard library.

Install from this repository in a virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install '.[auth]'
aras
```

Installation registers the `aras` command in the environment's `bin` directory.
After activating that environment, you can run it from any directory. The
distribution is named `aras-agents`; the import package and CLI are named `aras`.
The package has not been published to PyPI.

The first launch creates the default agent `aras` and opens the menu. Chat starts
only when selected. To explore without connecting any service:

```bash
aras chat aras --demo
aras doctor
```

The demo echoes messages with an explicit offline label. It exercises storage and
routing; it does not simulate intelligence or claim to have connected to OpenAI.

Data defaults to `~/.local/share/aras`, or `$XDG_DATA_HOME/aras` when an absolute
`XDG_DATA_HOME` is set. All working directories therefore share the same agents,
permissions, credentials, and memories. `ARAS_HOME` overrides that default, and an
explicit `--home /absolute/data/path` **before** the command takes precedence over
both environment variables.

To keep using data created by the earlier project-local version, explicitly select
its existing directory. Data is never moved automatically:

```bash
aras --home /absolute/path/to/Aras/.aras
```

For development, install editable instead with `python -m pip install -e '.[auth]'`.
You can also run from source with `python3 -m aras`; it uses the same data defaults.
The base install `python -m pip install .` supports offline use without auth
dependencies; `[auth]` adds the dependencies needed for ChatGPT sign-in.

To expose the command in a separate application environment with pipx, if installed:

```bash
pipx install '.[auth]'
pipx ensurepath
```

Open a new terminal after updating your PATH. To build a distributable wheel:

```bash
python -m pip wheel --no-deps --wheel-dir dist .
python -m pip install 'dist/aras_agents-0.1.0-py3-none-any.whl[auth]'
aras --version
```

## Connect your ChatGPT account

Install with `[auth]` as above. The
provider uses OpenAI's documented public-client ChatGPT plan authorization flow:
browser consent, PKCE, state, nonce, signature-verified identity, and rotating refresh
tokens. You do not paste an OpenAI API key or ChatGPT browser cookies into Aras.

```bash
python3 -m aras ai login default
python3 -m aras ai models default
python3 -m aras agent configure aras --model MODEL_FROM_THE_LIST
python3 -m aras ai test aras
python3 -m aras chat aras
```

Open the displayed sign-in URL in a browser on the same machine. Aras waits up to
three minutes for the local callback. Remote/headless sign-in is not automated in
this version. Model listing is not proof of entitlement; `ai test` completes a real
inference request. Available features and usage depend on OpenAI and your account.

Additional named connections are supported: `ai login personal`, followed by
`agent configure researcher --connection personal --model MODEL`. Use `ai status
personal` to inspect status and `ai logout personal` to clear that connection.
Logout attempts remote revocation and reports if it could not be confirmed.

The implementation follows the current [local application sign-in flow](https://developers.openai.com/siwc/token-sharing-open-source/sign-in)
and [inference requirements](https://developers.openai.com/siwc/token-sharing-open-source/models-and-inference).
Account authorization and live service behavior have to be verified on your account;
the automated suite uses mocked remote services and cryptographic test tokens.

## Agents and permissions

```bash
python3 -m aras agent create researcher --role 'Research documents and cite evidence.'
python3 -m aras agent list
python3 -m aras agent configure researcher --model MODEL
python3 -m aras permission show researcher
python3 -m aras permission revoke researcher knowledge.read
python3 -m aras permission grant researcher knowledge.read
```

Agents default to `ai.invoke`, `memory.read`, `memory.write`, `knowledge.read`, and
owner-only `knowledge.import`. `telegram.reply` requires an explicit grant. There
are no shell, arbitrary file access, arbitrary outbound messaging, or agent
administration tools available to the model.

Renaming an agent with `agent configure researcher --name analyst` preserves its
internal ID and memory. Agent deletion is intentionally absent from this iteration.

## Memory

Inside chat, use `/remember TEXT`, `/memories`, `/forget ID`, `/new`, `/sources`,
and `/back`. A new conversation keeps saved memories. Completed conversation
turns are stored automatically; durable facts are saved explicitly, not inferred
silently from model responses or documents.

Equivalent owner commands:

```bash
python3 -m aras memory remember aras 'I prefer concise explanations.'
python3 -m aras memory list aras
python3 -m aras memory search aras 'explanation preferences'
python3 -m aras memory export aras
python3 -m aras memory forget aras NOTE_ID
```

`export` writes JSON to standard output. Reads and exports obey the agent's memory
read permission. The owner can explicitly inspect the paired Telegram audience by
adding `--channel telegram`; it is never merged with terminal memory automatically.

Forgetting a saved note removes it and its indexes. Independent mentions already
present in conversations or the Telegram delivery queue remain. To clear all notes,
knowledge, and conversations in an agent's selected audience:

```bash
python3 -m aras memory clear aras --include-history --yes
python3 -m aras memory clear aras --channel telegram --include-history --yes
```

Stop the Telegram worker before clearing its history. The second command also
clears this agent's delivery records for the paired chat. It cannot erase copies in
Telegram, provider systems, filesystem snapshots, or backups. See the security guide
for the exact deletion boundary.

## Knowledge and retrieval

```bash
python3 -m aras knowledge import aras /path/to/guide.md
python3 -m aras knowledge search aras 'my question'
python3 -m aras knowledge list aras
python3 -m aras knowledge remove aras ANY_CHUNK_ID_FROM_THE_SOURCE
```

Imports currently accept UTF-8 `.txt` and `.md` files up to 2 MB. Content is stored
as attributed chunks in the agent database. Importing the same canonical path
atomically replaces its previous chunks for that audience. Removing any chunk ID
from a document removes all chunks from that source in that audience.

Keyword retrieval works immediately. It uses BM25 scoring after audience filtering,
phrase reranking, source IDs, and context limits. A small core of recent explicit
memories is also available during chat so simple preferences do not depend entirely
on keyword matches.

For genuine local semantic retrieval, install the optional dependency and explicitly
download a model:

```bash
python -m pip install -e '.[semantic]'
python -c 'from sentence_transformers import SentenceTransformer; SentenceTransformer("sentence-transformers/all-MiniLM-L6-v2", trust_remote_code=False)'
python -m aras knowledge semantic aras sentence-transformers/all-MiniLM-L6-v2
```

After setup, Aras loads cached model files only. New imports and saved memories get
embeddings; enabling a model also reindexes the currently selected audience. Repeat
the semantic command with `--channel telegram` for that audience. Keyword and cosine
rankings are combined using reciprocal rank fusion. `knowledge semantic aras off`
disables semantic search. The optional model integration has not been exercised with
a downloaded model in this workspace; its retrieval contract is tested with an
injected deterministic embedder.

Imported knowledge is private to the selected audience. To make a source available
to Telegram, explicitly import it again with `--channel telegram`. Indexes are local;
selected evidence and conversation context are sent to the AI provider during chat.

## Telegram

The first bundled plugin uses the official Bot API and long polling. You need a
Telegram bot credential from BotFather. Credentials are entered through a hidden
prompt and stored outside agent memory.

```bash
python3 -m aras plugin install telegram
python3 -m aras telegram configure --agent aras
python3 -m aras telegram pair
```

In a second terminal, start the receiver using the same data directory:

```bash
python3 -m aras telegram run
```

Send the displayed `/pair CODE` to your bot within five minutes. Then, in the first
terminal:

```bash
python3 -m aras telegram status
python3 -m aras telegram approve PENDING_USER_ID
python3 -m aras permission grant aras telegram.reply
python3 -m aras telegram enable
```

Pairing alone does not activate the bot. Check the pending numeric user ID before
approving it. Only the approved owner in that private chat is accepted. Groups and
unpaired users are ignored. Bot commands: `/help`, `/agent [name]`, `/new`, `/status`,
`/remember TEXT`, `/memories`, `/forget ID`. Other agents need their own
`telegram.reply` grant before selection.

Use `telegram disable` to block conversation handling, or `plugin uninstall telegram`
to remove the bot credential and pairing. Exiting the menu does not stop a worker
started in another terminal. Ctrl-C in the worker terminal stops polling. This
version does not install an operating-system background service automatically.

Delivery is persisted before sending. Inspect `telegram queue` for failures.
Interrupted sends become `uncertain` and are never automatically replayed. Resolve
one with `telegram resolve UPDATE_ID --dismiss` or `--retry`; retrying an uncertain
delivery can duplicate the last segment. A failed processing run also requires an
explicit retry. Aras does not claim exactly-once delivery over the Bot API.

## Validation

```bash
python3 -m unittest discover -s tests -v
python3 -m aras doctor
```

Tests cover isolated agents/audiences, sessions, revocation, source replacement,
deletion, bounded retrieval, optional embedding contracts, streamed response failure,
OAuth state and signatures, credential separation, pairing, queue recovery, and
command-line flows. No test sends real Telegram messages or uses your AI account.

Current limits: one local owner; Telegram private chats only; OpenAI is the first
provider; no PDF/OCR, automatic fact consolidation, cross-agent delegation, general
tool execution, third-party executable plugin installation, scheduler, or visual
workflow editor. These remain extensions to the implemented core.
