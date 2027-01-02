# arvex-clt

The standalone HTTP client for Arvex agents. It uses the Python standard
library and includes filesystem and terminal tools that run on the client
machine. Install `arvex` on the machine that hosts your agents. It
installs this client alongside the server.

From this directory, install with `pip install .`. From the repository
root, build the client with `uv build --package arvex-clt`.

On the host, run `arvex --server` in the agent project.
Use the address and client token printed by that session.

```sh
pip install .
cd /path/to/local/work
export ARVEX_CLIENT_TOKEN=CLIENT_TOKEN_PRINTED_BY_THE_SERVER
arvex-clt init http://SERVER_IP:8000
arvex-clt agents
arvex-clt chat aras -m "Read notes.txt and run the project's tests"
arvex-clt history aras --clear
```

Run the installation command from `packages/arvex-clt/`. Each working
directory is initialized separately. The client fetches the selected agent's
tool manifest automatically and runs the supported filesystem and terminal
executors bundled here. Only this package is needed on the client machine;
The command is `arvex-clt`. Filesystem and terminal run through separate local
plugin services shared with Arvex. This package has no MCP support or dependency.

`history AGENT --clear` removes that agent's shared chat history across all
interfaces while preserving saved memory excerpts and its recap. In Python,
use `client.clear_history("AGENT")`. Clearing history does not erase memory.

By default, reads inside the initialized directory and its children are allowed.
File creation, editing, deletion, directory creation, outside reads or writes,
and terminal commands ask for verification on the client machine. Tool access
must also be enabled on the server agent. Use `--file-access read` for a hard
read-only limit, `--file-access none` to disable files, or `--no-terminal` to
disable commands. `.arvexclient/config.json` stores credentials and permissions
with private file permissions. Parent directories are never searched for config.

```python
from arvex_clt import Client, initialize

client = initialize("http://SERVER_IP:8000", "CLIENT_TOKEN", "/path/to/local/work",
                    file_access="read", terminal_access=False)
print(client.agents())
print(client.chat("aras", "Summarize notes.txt"))
print(client.work("aras"))  # plan and delegated-task progress through the client API

# In a later process in that same directory:
client = Client.from_directory()
print(client.history("aras"))
```

The model and chat memory stay on the server. Tool requests travel over HTTP,
execute in the client's directory, and return their results to the model.
Only requested tool results are sent; the directory is not uploaded.
Updated clients negotiate bounded literal search, ranged reads, paginated
directory listings and digest-checked patches. These use the same local
permissions, approvals and sandbox policy as the original file tools. Older
servers and clients retain their original tool set. Server-side context limits
and private, bounded result retention are documented in
[efficient execution](../../docs/efficiency.md).
Project dotfiles are supported; file tools protect private Arvex state and refuse
links. Outside paths require per-operation approval in legacy host mode. Project
tools stay on the client; explicitly registered HTTP internet MCP services run
on the server, without adding an MCP dependency here.

Unless sandboxing is enabled, terminal commands start inside the initialized
directory with the client user's host permissions. Each prompt
shows the exact operation, absolute path, and command or proposed contents.
Potentially hazardous commands always show a warning and require confirmation.
Only simple literal shell builtins are classified as known safe; arbitrary
programs, project scripts, substitutions, and redirections require review.

For host execution, `--approval-mode always` skips file and known safe command prompts only when the
server agent also uses `approval_mode=always`. It never skips hazardous command
verification or enables a tool disabled by either side.

Python applications must provide `confirm_tool_access=callback` to `Client()`,
`initialize()`, or `Client.from_directory()` to approve protected operations.
The callback receives an `ApprovalRequest` and must return exactly `True` for
one action. Without it, host writes, outside access, and commands fail closed in
the default `ask` mode. Sandbox operations need no per-action callback. Interactive applications can pass
`arvex_clt.tools.permissions.console_approval`.

Agents can plan and delegate tasks in parallel. Delegated file requests still
execute here, with the client's own permission limits. Host writes retain
approval prompts; sandbox writes run autonomously within their grants.
Each child request carries specific file or directory grants; this client
enforces them locally and refuses delegated shell commands, hidden paths,
known credential/key files, links, and private configuration. No MCP support
is added to this package.

## Optional rootless Docker sandbox

After provisioning Linux rootless Docker with cgroup v2, systemd delegation,
seccomp, and a trusted Python image in its local image store:

```sh
arvex-clt sandbox init --image python:3.12-slim
arvex-clt sandbox check
arvex-clt chat aras -m "Run the project's tests"
arvex-clt sandbox list
arvex-clt sandbox diff SESSION_ID
arvex-clt sandbox apply SESSION_ID
arvex-clt sandbox discard SESSION_ID
```

This writes machine-local `.arvexclient/sandbox.json`. Inside the isolated copy,
commands, tests, and file creation, edits, and deletion run without per-operation
approval, even in `ask` mode and without an approval callback. Local file access
limits, enabled tools, subagent scopes, and resource limits still cap every
request. Host operations keep their existing approval rules.
Each agent's Configuration **Internet access** switch
(also `arvex config NAME --internet` / `--no-internet`) requests connectivity;
this client's `network: none` limit still forces its sandbox offline. To permit
an enabled agent to request sandbox internet, set local `network: bridge`;
starting that network-enabled sandbox still requires local approval.
Files, commands, code and tests execute in filtered
copies with networking off, bounded CPU/memory/PIDs/time, no capabilities,
and no credential or Docker socket mounts. HTTP communication stays on the
host, outside the sandbox. Enabled sandboxing fails closed if Docker cannot
enforce its controls; it never falls back to host execution.

Changes remain in the copy until explicitly reviewed and approved for application.
Unapplied changes continue into later sessions until you apply or discard them.
Sessions reuse their container and checkpoint changed files of up to 16 MiB into
private `.arvex-sandbox/changes/` bundles. Logs omit command bodies and contents.
Normal close cleans resources, container lifetimes are bounded after crashes,
and `arvex-clt sandbox cleanup` reclaims stale copied workspaces. In Python,
use `with Client(...) as client:` or `client.close()` for deterministic cleanup.

See [architecture and configuration](../../docs/sandbox.md), including exact
limits, trusted-image requirements, server internet grants and security tests.
