# Claude account and Claude Console

Arvex offers two distinct Claude connections:

| Workbench choice | Runtime | Authentication and usage |
| --- | --- | --- |
| Claude account · subscription | Official Claude Code runtime | Your own signed-in Claude plan; runtime-enforced plan access and limits. |
| Claude Console · API billing | Official `ant` CLI and Messages API | A Console workspace and its API billing. Existing configurations keep this behavior. |

Anthropic's [current account/SDK guidance](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan)
describes `claude -p` usage with a Claude plan. The account connection invokes
that official runtime rather than copying a subscription token into API requests.
It does not register an Arvex OAuth application or create a remote agent/bot.

## Install and connect

Install the optional account runtime in the same environment as Arvex:

```sh
uv sync --extra claude-account
uv run --extra claude-account arvex gui
```

For a published installation, use `pip install 'arvex[claude-account]'`.
`claude-agent-sdk` wheels bundle Claude Code, so this mode does not require `ant`
or a separate Go installation. An existing native `claude` on PATH is also
accepted, and so is the program inside the Claude Code extension for VS Code and
its variants. The bundled runtime takes precedence, then PATH. Keep the extra enabled during
later `uv sync`/`uv run` operations to retain it in the environment.

In **General settings → LLM connection**, choose **Claude account · subscription**
and click **Connect Claude**. Continue in the browser; if Claude returns a code,
paste it into the workbench. The native CLI may also open a browser on the host.
Restart an existing Arvex server after installing the extra or updating assets.

Terminal and Python setup are also available:

```sh
uv run --extra claude-account arvex setup --claude-account
uv run --extra claude-account arvex --agent NAME -m "Hello"
```

```python
import arvex
arvex.setup(claude_account=True)
```

The API provider identifier is `claude_account`; the original `claude` identifier
and `--claude` CLI option continue to mean Console. No credentials appear in
connection status responses or project configuration.

## Account reuse and model selection

The `default` label reuses the native host login in `CLAUDE_CONFIG_DIR`, or
`~/.claude` when that variable is unset. Named labels use shared directories
under `$XDG_CONFIG_HOME/arvex/claude-accounts/` (normally
`~/.config/arvex/claude-accounts/`). Connections from different projects reuse
these same stores. A per-account lock prevents simultaneous logins.

Arvex probes the official CLI's JSON authentication status and requires a
`claude.ai` login. API keys and cloud-provider logins are rejected for this mode.
Saved-credential failures do not silently start a replacement login. **Reconnect**
explicitly reauthorizes the same account directory.

Model selectors show the runtime aliases `haiku`, `sonnet`, and `opus`, labelled
as aliases rather than a Console entitlement list. Actual model access is
enforced by the Claude plan. A usage limit, missing model, or expired login
produces an error; Arvex never falls back to separately billed API credentials.

## Execution boundary

Claude Code acts only as the model adapter. Arvex still owns the conversation,
planning, delegation and tool routing. Each request runs from a private temporary
directory with built-in tools disabled, MCP tools denied, an empty strict MCP
configuration, no project/user setting sources, hooks disabled, slash commands
disabled, browser integration disabled, and session persistence disabled.
Native tool permissions are never bypassed. Native credentials stay with the
CLI and are protected from Arvex file tools and sandbox copies, including custom
credential directories located inside a project.

The subprocess receives a restricted environment that excludes API keys,
OAuth-token overrides and cloud-provider selection variables. Instructions use
a private temporary file and conversation input uses stdin; neither is put in
the command arguments. Output and execution time are bounded, raw CLI failures
remain private, and temporary files/processes are cleaned up. A model response
must match the existing structured Arvex step protocol before any Arvex tool runs.

Provider usage is reported when the runtime supplies it. One Arvex provider step
is one bounded CLI invocation; the native runtime can make internal structured
output attempts within its three-turn limit. The GUI's model-call count therefore
counts CLI invocations for this provider, not an exact number of underlying API
requests or a billing cap. Files, terminal commands and tests continue through
the existing local/client sandbox and approval paths.
