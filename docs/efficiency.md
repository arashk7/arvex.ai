# Efficient agent execution

Arvex bounds what each model request sees, exposes large MCP schemas selectively,
and records actual usage when a provider reports it. These features reuse the
shared file tools, conversation memory, workflow SQLite database, and sandbox
worker. They add no dependency or classification-model request.

## Configuration and workbench

In an agent's **Configuration → How this agent works**, set:

| Setting | Default | Range | Meaning |
| --- | --- | --- | --- |
| `context_limit` | 64000 | 16000–256000 | Character budget including instructions, selected messages, draft, schema and framing. This is not a token count or a guarantee about a model's context window. |
| `max_model_calls` | 32 | 1–32 | Upper bound on model calls for this agent turn, including an existing memory recap call. Existing smaller tool/worker step limits still apply. |

The authenticated administration API accepts these settings through
`PATCH /v1/agents/NAME/config`. Python callers use
`update_configuration(agent, context_limit=48000, max_model_calls=16)`.
They can also be saved in the agent's `agent.json`.

Workers inherit the smaller parent/template context and call limits, and retain
their existing 12-step limit. Each worker has its own budget; this is not a
project-wide spending limit. With a one-call budget, memory uses its existing
local recap fallback instead of spending the only call on a recap.

In **Activity → Usage and context**, inspect recent model requests, their model,
duration, selected context size and omitted-message count. The request details
load when this section is opened. `GET /v1/agents/NAME/execution` provides this
report to administrators.

The workbench header shows the project total. Constellation nodes show each
agent's combined total and each worker's own count. **Activity** breaks the
combined total into the agent's own usage and the usage of all its workers.
Totals retain the usage of archived and deleted workers and keep accumulating
as old request details expire. On upgrade, Arvex starts from the request
records it still has. `GET /v1/workbench/usage` returns these totals to
administrators.

Available input, output, cached-input and cache-creation counters come from the
provider response. Totals use a provider's reported total when available.
Otherwise they add input and output, plus Claude's separate cache-read and
cache-creation counters. The OpenAI input counter already includes cached
input. The GUI marks partial totals when some calls lack usage data.

## Context and tool evidence

`ContextBuilder` runs before each model request. It preserves the current user
request, mandatory instructions, loaded skill instructions, parent guidance, and
the latest result. It selects other messages from newest to oldest within the
remaining budget. Existing conversation recap and FTS/vector recall still run
between turns. Required content that cannot fit produces an explicit error;
security instructions are never silently truncated.

`ExecutionTrace` stores tool evidence separately from the chat transcript. Large
results produce a preview and artifact ID. Earlier evidence can leave the prompt
without losing the retained original. `read_artifact` retrieves up to 4000
characters at an offset; reading an artifact does not rerun its tool or command.
Artifacts describe an observation, not the current contents of a file. Obtain a
fresh digest before patching a file that may have changed.

Artifact access is restricted to the originating turn and worker. Cross-turn and
cross-worker retrieval are deliberately unavailable, including for previously
approved sensitive reads. This also prevents retrieving old evidence under a new
task's permissions. Expired or evicted evidence returns an error, never a success
claim. Local/remote filesystem permissions and local approvals still govern the
original operation; artifact access grants no filesystem or terminal operation.

Evidence and usage live in the agent-private `work.sqlite3`, using the existing
`WorkflowStore` connection and private-path protection. Tool evidence can contain
approved project data; remote results are retained on the server that already
receives them. Treat this database as private, like chat memory. At most 128
artifacts of 128000 characters each are retained per agent, with a 24-hour access
lifetime. Expired rows are removed on the next artifact insertion. Truncation
and original length/hash are explicit. Existing terminal output is still capped
at 12000 bytes: artifact retrieval cannot recover bytes the executor discarded.

At most 2000 model-call records are retained per agent for 30 days, pruned on
insertion and filtered when reporting. They contain model, worker, status,
duration, numeric context metadata and numeric usage counters; prompts,
credentials, tool output and raw provider errors are excluded. Both successful
and failed provider calls are counted, including existing memory recap requests.

## Precise filesystem tools

These operations are shared by local execution, the HTTP client, scoped workers,
and the injected rootless Docker worker:

| Operation | `path` | JSON `content` |
| --- | --- | --- |
| `read_range` | File | `{"start": 120, "end": 160}`; 1-based, at most 200 lines. Returns text, total lines and whole-file SHA-256. |
| `search` | File or directory | `{"query": "literal text", "offset": 0, "limit": 30}`; returns paths relative to the search directory, line/column, snippets and whole-file digests. |
| `patch` | File | `{"sha256": "digest", "old": "exact unique text", "new": "replacement"}`; requires write permission and the existing write approval. |
| `list` | Directory | `{"after": "previous next_after"}`; stable sorted pages of up to 80 entries. Empty content requests the first page. |

Search uses literal text, not an unrestricted regular expression or shell. It
does not follow links or inspect private Arvex state. Directory traversal skips known credential paths,
`.git`, `node_modules`, `.venv`, or `__pycache__`. Scoped workers additionally
filter every descendant against their existing grants. Search bounds recursion,
entries visited (2000), files scanned (200), total bytes (8 MB), file size (1 MB),
matches (at most 50 per page) and snippets (160 characters). `truncated` and
`next_offset` indicate another result page; `incomplete` indicates a scan limit,
unreadable file or skipped unsupported file. An incomplete search is not proof
that something is absent. Narrow the path when limits are reached. Pagination
rescans the directory and is an observation of its current state, not a frozen
snapshot.

Range reads and patches support UTF-8 files up to 1 MB. Returned ranges remain
limited to 12000 bytes. Patches reject a stale SHA-256, missing or repeated match,
links, oversized arguments/results, and detected changes before publication.
Replacement is atomic, but this is not a filesystem-wide transaction with
uncooperative external writers. Existing full-file reads/writes keep their
12000-byte limits. Directory listing rejects more than 10000 visible entries.

Sandbox changes still require local review/apply. The existing review bundle
automatically applies only supported text files up to 12000 bytes; a larger
patched output is marked unsupported and requires manual review/export. No
increase to host-write or review privileges is implied.

## HTTP compatibility

Protocol version 1 remains supported. An older client gets only the original
operations from `GET /v1/client/agents/NAME/tools`. Updated clients request
`?file_tools=precise` and advertise their supported `file_operations` in the chat
request only when the server acknowledges that capability. The server then
limits model-visible file operations and delegated requests to that capability.
Capabilities do not override the manifest's permissions, per-call grants, local
policy, approvals or sandbox restrictions. Updated clients also accept older
servers' original manifests.

## MCP discovery and delegation

Large MCP catalogs initially expose up to 30 short descriptions. `find_tools`
searches the catalog and returns up to 10 matches; `describe_tool` loads the
selected schema. Tiny catalogs (at most 2000 characters) include their schemas
immediately to avoid an extra discovery round trip. Connection discovery still
uses the existing MCP lifecycle; this change reduces prompt content rather than
starting connections on demand. Both schema lookup and execution revalidate
the configured connection and Internet grant. Schemas remain untrusted data and
grant no execution permission.

Within one model turn, an identical active read-only assignment can reuse its
worker when parent/template settings and instructions match. Completed results
are never automatically reused because repository contents may have changed.
Assignments share a live project view, not a frozen retrieval snapshot.

Administration requests can provide a `request_id` (1–128 letters, digits,
underscores or hyphens) when creating a subagent. GUI retries reuse their ID.
The per-agent delegation lock and a database transaction bind the ID to the
exact assignment and original task. Reusing the ID with different arguments
fails; intentionally starting new work requires a new ID. This is request
idempotency, not permission to rerun an old writable task. Existing worker
limits, scoped access, cancellation and revocation remain in force.

## Validation and next decisions

`tests/test_efficiency.py` covers bounded context, pinned instructions,
artifact isolation/expiry, usage counters, task idempotency, search privacy,
scoped access, stale patches, and schema discovery. HTTP and sandbox-worker tests
cover the same tool path across execution locations and legacy negotiation.

Automatic model routing, semantic relevance classifiers, shared retrieval
snapshots and background reviewer agents remain separate future decisions.
First compare fixed coding tasks on completion quality, provider usage, retries
and elapsed time. The current implementation deliberately keeps model choice
explicit and uses deterministic context selection with no additional inference
request.
