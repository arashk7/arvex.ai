# Structured output and schema validation

Every live provider requests one JSON step using the schema selected for that
call. OpenAI and ChatGPT use the Responses API's `text.format` with
`type: "json_schema"` and `strict: true`. Claude Console uses
`output_config.format`; Claude account uses Claude Code's `--json-schema`.
For these connections, an unsupported model or schema produces an error; Arvex
does not fall back to unconstrained JSON or prose.

[Other LLM APIs and local models](llm-connections.md) request the same schema, but
some servers cannot enforce one. Arvex then asks for plain JSON and describes the
schema in the prompt. For these connections only, it removes a leading `<think>`
block or a Markdown fence around the whole reply, fills in an omitted `path` or
`content` on a reply that runs no tool, and allows one correction request per step.
Every reply must still pass the local validation below before anything runs.

The shared step schemas require all declared fields and prohibit extra fields.
Chat and memory summaries use `status` and `text`. Calls with tools also require
`path` and `content`, and the runner builds the operation enum for the current
turn. Each provider validates its result against that exact schema before
returning it. Claude's documented enum casing variations are normalized only
for `status`, before validation.

Local validation is independent of the provider's output constraints. Refusals,
incomplete responses, missing fields, wrong types, extra fields, and unknown
operations cannot execute tools. JSON parsing rejects duplicate object keys,
non-finite numbers, Markdown fences, and trailing prose. ChatGPT progress
commentary is ignored unless the entire message is a valid structured step.
Only the first accepted assistant step is used, so later output cannot assume
an action has already run.

The chat runner repeats schema validation for Python provider adapters and
enforces message/path size limits and nonempty chat replies. For compatibility,
custom Python adapters may return two-field final/draft steps when tools are
available; the runner supplies empty `path` and `content`. Live provider
responses must satisfy the full requested schema. An invalid memory recap uses
the existing history-based fallback without losing searchable history.

External MCP arguments are checked against the tool's `inputSchema` before
approval and execution. Successful results with an advertised `outputSchema`
must include matching `structuredContent`. Tool errors remain errors and do
not have to match the success schema. Local `$defs` references work; validation
does not fetch external references. Schemas without `$schema` use JSON Schema
Draft 2020-12; unsupported explicit dialects fail closed. JSON Schema `format`
remains an annotation. Schema validation does not replace the existing tool
permissions, approvals, sandbox policy, or operation-specific checks.

See [agent loop safety](agent-loop-safety.md) for cancellation, permission
revalidation, and protection against replaying interrupted actions.

Protocol references: [OpenAI Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs?api-mode=responses),
[Claude Structured Outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs),
and [MCP tools](https://modelcontextprotocol.io/specification/2025-11-25/server/tools).
