# Aras implementation architecture

Version 0.1 is a Python modular application with a terminal frontend and an optional
separately started Telegram polling worker. Both use the same data directory.
There is no public local HTTP control API or automatic service installer. The only
temporary local HTTP listener is the loopback OAuth callback during sign-in.

## Module ownership

| Module | Responsibility |
| --- | --- |
| `cli.py` | Menu, chat frontend, scriptable owner administration |
| `security.py` | Runtime identities, capability checks, storage validation, atomic writes, locks |
| `storage.py` | Agent registry, per-agent databases, notes, sessions, runs, deletion |
| `retrieval.py` | Ingestion, chunking, audience-filtered ranking, optional local embeddings |
| `runtime.py` | Bounded conversation execution and context assembly |
| `oauth.py` | Account registration, identity validation, refresh, logout |
| `providers.py` | OpenAI inference and explicit offline demonstration adapter |
| `network.py` | HTTP requests, redacted errors, redirect rejection |
| `telegram.py` | Pairing, authenticated routing, durable inbox/outbox, recovery |
| `plugins/telegram/` | Bundled plugin manifest and skill instructions |

Configuration lives in one versioned `platform.json` registry, updated under a
cross-process lock and replaced atomically. Each agent database has schema version
1. There is no legacy schema migration yet; future schema changes need explicit
migrations before accepting existing files. Deleting an agent is not implemented.

## Execution

```text
trusted channel context
  → immutable agent ID
  → current capability checks
  → exclusive agent execution lock
  → audience-specific session
  → last 20 messages, bounded to 20,000 characters
  → filtered retrieval, bounded to 5,000 characters
  → up to five recent explicit notes, bounded to another 2,000 characters
  → provider generation, no tools
  → completion and citation-ID checks
  → capability recheck
  → atomic user/assistant turn and completed run
  → channel delivery
```

New turns start a persisted `running` run. Failure and interruption become `failed`
and `cancelled`. When the next turn obtains the exclusive lock, abandoned running
records become failed with `InterruptedRun`. There is no background workflow resume
or model-controlled tool loop yet. The current bounded workflow is retrieve/respond.

Provider adapters accept instructions and messages and return text; they cannot
choose an audience or query storage. Test providers are injected through the runtime
constructor. The demo is an explicit command flag and is never selected as a silent
fallback after a real provider fails.

## Retrieval

Source imports produce heading-aware chunks, canonical source identity, digest,
chunk number, and timestamp. Reimport prepares all new content first, then replaces
the previous source version in one transaction. Failed imports leave old content
available. Source bytes are represented by stored text chunks; an original-file
snapshot is not currently retained in `knowledge/`.

Eligible rows are selected by audience and capability. BM25 runs over this filtered
candidate set. With a configured cached Sentence Transformer, matching-model vectors
are cosine-ranked and fused with lexical ranks. Exact phrase and recency tie-breaks
refine the order. Citation IDs identify only the context for the current turn;
stable note IDs support inspection and deletion.

The implementation maintains an FTS5 index for lexical records but currently scores
the filtered rows in Python. This favors auditability and small local collections;
large collections need SQL-filtered FTS candidate selection and an indexed vector
backend. It is not a high-volume vector service. Cross-encoder reranking, parent
document expansion, PDF/OCR parsing, automatic summaries, contradiction detection,
and a real-model evaluation corpus remain future work.

## Telegram lifecycle

```text
installed → configured → pairing requested → locally approved → explicitly enabled
```

Installation selects a bundled plugin. It does not execute downloaded third-party
code. Configuration validates a bot and refuses polling when a webhook is present.
A high-entropy pairing code expires after five minutes. The first matching request
becomes pending, consumes the code, and still requires local approval of the numeric
sender ID. The adapter accepts only that owner and that private chat.

Incoming updates are deduplicated by Telegram update ID. A transaction inserts the
authorized message before advancing the durable offset. Only one worker can poll
this data directory at a time.

```text
pending → processing → ready → sending → sent
                ↓                 ↓
              failed           uncertain
```

The outbox records a cursor after each successfully acknowledged message segment.
On restart, interrupted processing becomes failed; interrupted sending becomes
uncertain. Neither is automatically replayed. An owner can retry or dismiss it.
There is no claim of exactly-once delivery across an interrupted HTTP send. Live
processing is serial; `/cancel` cannot interrupt an in-flight Telegram inference in
this version. Stop the worker to interrupt it.

## Next development priorities

1. Validate ChatGPT sign-in and Telegram behavior with the owner's real accounts.
2. Review memory rules together: explicit facts, audience sharing, retention, and corrections.
3. Exercise a real local embedding model and build a small retrieval evaluation corpus.
4. Add migrations, managed worker lifecycle, better task cancellation, and clear recovery views.
5. Add action tools only through a capability-checked broker, with explicit destinations and scopes.
6. Add provider adapters and vetted plugin installation before considering untrusted plugin code.

The first release intentionally exposes no generic execution tool. Any future shell
or plugin capability changes the trust model and needs operating-system isolation
in addition to the current in-process permission checks.
