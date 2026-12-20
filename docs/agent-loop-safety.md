# Agent loop safety

Every live chat turn checks cancellation and a 240-second deadline independently
of planning and delegation. Checks run before and after model calls, before tool
dispatch, after approval waits, and before saving the final answer. These checks
are cooperative: an in-flight model request or external operation may finish
before control returns. Cancellation cannot undo an operation already executed.

Local file and terminal operations recheck the agent's permissions, cancellation,
and sandbox policy after approval, immediately before execution. Sandbox tools
also recheck after sandbox startup. MCP calls recheck cancellation, connection
availability, and permissions after approval. Remote clients refresh the server's
tool permissions and check their local policy before executing, including after
local approval. Subagent file operations also recheck their current access limits.
If permissions changed while an operation was pending, the operation is refused
and must be requested again under the current permissions.

For requests carrying a `message_id`, actions that can change state are recorded
durably in the agent's private workflow database **before dispatch**. This record
is independent of the transcript transaction. If a later model request fails,
the process stops, or the tool's outcome is uncertain, retrying that message ID
is blocked before inference or tool execution. Inspect the actual outcome before
submitting a new request with a new ID. This is conservative: an attempted action
that was denied or never reached the tool can also block replay.

Successful turns retain their existing cached-answer behavior. Failures before
any state-changing action can be retried safely. Requests without a message ID
are separate requests and cannot be deduplicated. This protection does not
provide exactly-once execution across external services or undo partial changes.

Enabling sandboxing grants autonomous commands, code execution, tests, and file
changes inside the isolated project copy. These operations need no per-action
approval, even with `approval_mode=ask`; permitted subagent writes also need no
task approval in the sandbox. Tool enablement, file access limits, subagent
scopes, cancellation checks, and resource limits still apply. Enabling sandbox
network access requires a separate approval once per session, and applying saved
changes to the original project requires local review and approval. External MCP
tools retain their own approval rules. The sandbox policy's legacy
`approval_mode` field remains accepted for compatibility and does not add
per-action prompts inside the copy.

Sandboxing remains an explicit local setting. When it is disabled, an approved
terminal command runs with the host process's permissions. Schema validation,
approvals, scopes, and cancellation checks do not replace process isolation.
