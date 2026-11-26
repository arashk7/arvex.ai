# Memory and permissions

Aras 0.1 treats the local operating-system user as the administrator. Its boundaries
protect one agent or remote conversation from reaching another through the Aras
runtime. They do not protect files from other programs running as that same user or
from an administrator with filesystem access. This is a single-owner application,
not a multi-tenant hosting service.

## Storage boundaries

Each immutable agent ID maps to its own directory and SQLite database:

```text
ARAS_DATA_DIRECTORY/
  platform.json                     # agent registry, roles, permissions, channel bindings
  credentials/
    openai-CONNECTION.json           # OAuth credentials, separate from agent data
    telegram.json                    # bot credential
  agents/AGENT_ID/
    memory/state.sqlite              # memories, knowledge chunks, sessions, runs, audit metadata
    knowledge/                       # reserved for future source artifacts
    workspace/                       # reserved; model has no filesystem tool
    artifacts/                       # reserved for future outputs
  telegram.sqlite                    # authorized inbound messages and delivery state
  locks/                             # cross-process registry, refresh, execution, worker locks
```

Directories use mode `0700`; managed files use `0600`. The CLI applies umask `0077`.
The data directory defaults to `~/.local/share/aras`, respects absolute
`XDG_DATA_HOME`, and can be overridden with `ARAS_HOME` or `--home`. It is independent
of the shell's current working directory. Earlier `.aras/` directories remain usable
through an explicit override; the application does not silently move credentials.
These are filesystem access controls, not encryption at rest. Aras does not copy
credentials from another application's configuration or reuse browser cookies.

Agent IDs, not names, form storage paths. Registry paths and storage components are
checked against traversal and symbolic links. SQLite sidecar paths are checked too.
The checks assume the local owner is not maliciously replacing directories between
system calls; Aras does not claim protection against a same-user filesystem race.

## Audience boundaries

The gateway creates a trusted `Context`. A model cannot supply or override it.

| Channel | Audience | Creator |
| --- | --- | --- |
| Terminal | `terminal:owner` | Local CLI |
| Telegram private chat | `telegram:private:CHAT_ID` | Telegram adapter after pairing validation |

Notes and sessions have audience columns. Reads, history, deletion, and retrieval
are constrained to that audience. Candidate filtering happens before ranking or
embedding queries; disallowed rows are never sent to the model. Credentials are not
in a searchable table. Terminal and Telegram sessions are separate by default.

The local owner may explicitly administer the Telegram audience using
`--channel telegram`. This does not grant a Telegram conversation terminal authority.
Code imported into the same Python process is trusted code; `Context` is an internal
runtime contract, not a cryptographic capability token for hostile plugins.

## Capabilities

| Capability | Enforcement |
| --- | --- |
| `ai.invoke` | Required before generation and checked again after completion |
| `memory.read` | Required for saved notes, history, and conversational context |
| `memory.write` | Required for explicit notes, note deletion, and conversation persistence |
| `knowledge.read` | Required before knowledge rows enter retrieval |
| `knowledge.import` | Required for source import/removal; local owner context is also required |
| `telegram.reply` | Required for selecting an agent and before each reply segment |

Agent creation, configuration, and permission changes are local owner operations.
The owner may clear an audience even after revoking an agent's memory capabilities:
administrator erasure must not depend on the agent's permission to remember.

An already-open store reloads the agent configuration on every operation, so grants
are not cached for its lifetime. Execution and memory/source mutations take an
exclusive agent lock. The Telegram worker has an exclusive polling lock. OAuth
refreshes serialize per connection to avoid rotating-token races.

The model receives no tools in v0.1: no shell, filesystem, admin, messaging API, or
delegation tool. Its output cannot execute a command. Chat commands such as
`/remember` are interpreted by the trusted channel before inference. This is a
deliberate first-release boundary, not an operating-system sandbox for future tools.

Retrieval data is placed in a labeled reference block; it is not adopted as agent
instructions or permissions. That reduces instruction confusion but cannot prove a
model will ignore every injected instruction. The absence of action tools limits
its effects; the system still relies on the provider to produce appropriate text.

## Retention and deletion

Completed turns commit together with their successful run state. Failed or
interrupted responses are not stored as completed answers. Session history is
retained until an explicit clear; there is no automatic expiry in v0.1.

Durable memories come from explicit owner commands. The runtime does not
automatically promote imported documents or generated statements into memory.
Recent explicit notes can enter a bounded core context; other records are retrieved.

`memory forget` removes a note and its lexical/vector entries. A knowledge removal
removes all chunks for that canonical source path in the selected audience. It
does not delete the original imported file. SQLite secure deletion, FTS index
rebuild, and VACUUM remove deleted content from active database structures. DELETE
journaling avoids long-lived WAL copies. These measures are not forensic erasure
guarantees for SSDs, operating-system caches, snapshots, or backups.

Independent mentions in previous conversations are not inferred and erased by a
single-note deletion. Use `memory clear --include-history --yes` for all notes,
knowledge, conversations, and run records in the selected audience. For Telegram,
the CLI additionally removes this agent's chat delivery records while holding the
worker lock. Stop the worker first. Polling offsets are retained to avoid replay.
Audit metadata contains event names, IDs, and times, not memory text or credentials.

Aras cannot recall data already sent to a provider or Telegram. Disabling a
capability cannot retract an in-flight request. A response is checked again before
persistence; Telegram additionally checks before sending each segment. Terminal
streaming may already have shown partial text before a late failure or revocation.

## Credentials and network

OpenAI login checks state, PKCE, nonce, issuer, audience, expiration, subject, and
the signature against OpenAI's published keys. Returning sign-in must preserve the
selected registration's subject and client ID. Plan-usage scopes are checked before
activation. Refreshes atomically replace rotating credentials. Logout attempts
revocation and clearly reports an unconfirmed remote revocation.

Remote request errors suppress URLs and response bodies, since Telegram URLs carry
the bot credential. HTTP redirects are rejected by the API request layer. OAuth
callback request logging is disabled. Diagnostic output never prints credentials.
The sign-in URL printed to the terminal deliberately contains no retained ID token.

Local retrieval does not upload the complete knowledge base. Inference does send
the chosen evidence and recent conversation to OpenAI. Telegram retains messages
according to its own service behavior. Optional embedding models are explicitly
downloaded once; normal Aras use loads them from local cache with custom remote
model code disabled.

Keep `.aras/` out of source control. Protect backups as sensitive data. If tokens
are compromised, disconnect Aras in ChatGPT Settings and rotate the Telegram bot
credential through BotFather. Removing the local plugin does not revoke that bot
credential at Telegram.
