# Sandboxed tool execution

Sandboxing is an opt-in, machine-local execution policy shared by `arvex` and
the standard-library-only `arvex-clt` package. Existing projects keep their
current approval-gated host tools until sandboxing is enabled. An enabled
sandbox never falls back to host execution if Docker or a security control
is unavailable.

## Setup

The GUI can enable and configure the same policy in **General settings →
Project sandbox**. Turn on **Enable sandboxing**, choose the trusted image and
resource limits, then click **Save sandbox settings**. Host Docker provisioning
is still required. Changes affect local project tools on the Arvex host;
remote clients retain their independent machine-local policy.

Provision **Linux rootless Docker with cgroup v2, systemd delegation, and
seccomp**. Arvex checks these capabilities and reads the container's actual
CPU, memory and PID limits before accepting tool requests. Docker documents
why rootless resource restrictions require cgroup v2 and systemd in its
[rootless guidance](https://docs.docker.com/engine/security/rootless/tips/).
The engine must expose an owned, non-public Unix socket at
`/run/user/$(id -u)/docker.sock`. Rootful Docker, remote Docker daemons and
Docker Desktop are not accepted by this backend.

Install a trusted Python 3.11+ image in that rootless engine yourself, for example:

```sh
docker --host "unix:///run/user/$(id -u)/docker.sock" pull python:3.12-slim
arvex sandbox init --image python:3.12-slim
arvex sandbox check
```

For a remote agent's local tools, run these instead **on the client machine**:

```sh
arvex-clt sandbox init --image python:3.12-slim
arvex-clt sandbox check
```

Initialization writes `.arvex/sandbox.json` for local agents or
`.arvexclient/sandbox.json` for HTTP clients. It never overwrites an existing
policy. Both files are read only in the current project; parent directories
and server-supplied settings are not consulted. Policy files must be owned
by the local user, regular files with one hard link, and not writable by
other users. Symlinks and malformed or unknown settings fail closed.

Sandbox startup never pulls images, builds project Dockerfiles, or installs
dependencies on the host. Startup resolves the configured local image to its immutable image
ID, overrides its entrypoint, disables health checks, and refuses image-defined
volumes. Use a digest-pinned image when provisioning reproducible deployments.
Build language runtimes and test dependencies into a trusted image ahead of
time, or let the agent install temporary dependencies into writable sandbox
directories when network access is permitted. Runtime networking is off by default.

## Architecture and reuse

```mermaid
flowchart LR
  Agent[Agent turn on server] --> Router[ToolRouter]
  Router -->|project tools over existing HTTP protocol| Client[Client LocalTools]
  Router -->|local project tools| Local[PluginServices / LocalTools]
  Router -->|registered internet tools| MCP[Server HTTP MCP connection]
  Client --> Permission[PermissionManager on executing machine]
  Local --> Permission
  Permission --> Executor[ToolExecutor]
  Executor --> Manager[SandboxManager]
  Manager --> Docker[Rootless Docker backend]
  Docker --> Worker[Existing FileManager and terminal executor]
  Manager --> Review[Private audit and review bundles]
```

The reusable components live in `arvex_clt.sandbox` so a remote client needs no
server installation, Docker Python SDK, MCP runtime, or additional dependency:

| Component | Responsibility |
| --- | --- |
| `ToolRouter` | Fixed routing for project operations and explicitly registered server internet services. A model cannot choose an execution location. |
| `PermissionManager` | Intersect local sandbox policy, agent/client permissions and delegated scope; validate paths and preserve separate network and host-application approvals. |
| `SandboxManager` | Lazily prepare a filtered project copy, start and monitor the backend, serialize access, save review checkpoints, enforce session lifetime, and clean up resources. |
| `ToolExecutor` | Return `{ok, result/error, sandbox_id}`; legacy adapters unwrap results and preserve their existing API shapes. |
| `SandboxBackend` | A Python protocol for `start`, `execute`, `status`, and `terminate`. `register_backend(name, factory)` installs a trusted implementation without loading code from configuration or a server request. |

Local `PluginServices` and HTTP `Client` both use `LocalTools`. The existing
HTTP manifest, bounded request validation, turn/call IDs, result replay checks,
and narrower client/agent permission intersection remain in place. Delegated
file requests use the same local authorization and sandbox, with their existing
hard scope restrictions. Subagents still cannot execute commands or MCP tools.

Enabling the sandbox grants autonomous work in its disposable project copy.
Commands, scripts, tests, and file creation, edits, and deletion run without
per-operation approval, including in `ask` mode and without an approval callback.
Permitted subagent writes in the sandbox also need no task approval. This does
not expand file access limits, enable disabled tools, or widen delegated scopes.
Network access is approved once per sandbox session, and applying saved changes
to the original project still requires local review and approval. Host tools and
external MCP services retain their separate approval rules.

Local workbench agents can display PNG, JPEG, and WebP output using
`show_image` with the image's workspace path. The image is copied into the
assistant's chat reply before sandbox cleanup, so charts and screenshots remain
viewable and downloadable even after the container closes. Replies support up
to three images of at most 2 MiB each. Displaying an image uses the existing
file permissions and does not apply the file to the original project.

The worker reuses the existing descriptor-based `FileManager`,
`ScopedFileManager`, approval types, command classification and terminal output
limits. Trusted worker code is injected in memory with Python `-I -S` and empty
package search paths, preventing imports from the project or its `sitecustomize`.
No executable worker file is left in the writable project. The terminal's
bounded process-group runner is also reused for argv-only Docker CLI control.

Portable agents and workflow tools follow the policy of the project they work
in: when a run's folder or one of its parents has an enabled `sandbox.json`, their
registered Python functions run in the same kind of copy. They never fall back to
the host. Desktop control is separate. It acts on your real desktop, so a sandbox
does not limit it.

## Configuration

Each agent has an **Internet access** switch in its Configuration tab, saved as
`"internet_access": true/false` in `agents/NAME/agent.json`. It defaults to `false`
for new and existing agents that have no saved setting. The CLI and Python API
expose the same option:

```sh
arvex config NAME --internet
arvex config NAME --no-internet
```

```python
from arvex_server.configuration import update_configuration
update_configuration(agent, internet_access=True)
```

Off hides and disables registered server internet/search tools and forces that
agent's sandbox networking to `none`. On allows those server tools and requests
sandbox networking **within the executing machine's policy**: its local
`sandbox.json` must permit `"network": "bridge"`, and the local user must still
approve the sandbox network request. A remote agent cannot raise a client's
local network limit. Both the HTTP manifest and each tool request carry this
boolean, and replay checks bind it to the request ID. Missing metadata means off.
Changing the setting recreates the sandbox on the next project tool operation,
so an existing online container is not reused for an offline request.

Model-provider and HTTP client/server connections remain available with this
switch off. Legacy host execution is not network-isolated: use sandboxing to
enforce network restrictions for project commands.

Example policy (omitted settings retain these defaults, except `enabled`,
which defaults to `false`):

```json
{
  "enabled": true,
  "backend": "docker",
  "image": "python:3.12-slim",
  "network": "none",
  "cpus": 1.0,
  "memory_mb": 512,
  "pids": 128,
  "timeout": 30,
  "session_seconds": 1800,
  "workspace_mb": 256,
  "project_mb": 128,
  "max_files": 10000,
  "file_access": "write",
  "terminal_access": true,
  "approval_mode": "ask",
  "include": [],
  "exclude": ["node_modules", ".venv", "__pycache__", "dist"]
}
```

| Setting | Meaning and hard range |
| --- | --- |
| `file_access` | `none`, `read`, or `write`; caps both project exposure and filesystem requests. Terminal-only agents with `none` receive an empty project copy. |
| `terminal_access` | Independently enable or disable command execution. Code execution and project tests use this existing command tool. |
| `include` | Optional explicit relative files or directories to expose; empty means the filtered project. Prefer a small allowlist for sensitive repositories. |
| `exclude` | Relative files/directories omitted from the copy. Ancestors are pruned. These never override mandatory private-path exclusions. |
| `network` | Local network ceiling: `none` by default; `bridge` permits agent Internet access requests, with separate local approval per sandbox session, even in `always` mode. Host networking and arbitrary networks are forbidden. |
| `cpus` | 0.1–16 cores, enforced by cgroups. |
| `memory_mb` | 64–16384 MiB. Swap allowance equals the memory limit, disabling additional swap. |
| `pids` | 16–1024 container tasks. Open file descriptors are separately capped at 256 per process. |
| `timeout` | 0.1–120 seconds per tool execution. A timed-out command is stopped with everything it started, and the copy stays available. If a descendant cannot be stopped, the whole container is removed. |
| `session_seconds` | 1–3600 seconds total container lifetime; default 1800. Docker PID 1 exits at this deadline, including after a client crash. |
| `workspace_mb` | 16–4096 MiB tmpfs limit for a writable copy; must be below `memory_mb`. `/tmp` has a separate 32 MiB noexec tmpfs, charged to the same container memory budget. |
| `project_mb` | 1–1024 MiB maximum copied source data; must not exceed `workspace_mb`. |
| `max_files` | 1–10000 copied filesystem entries, including directories. |
| `approval_mode` | Legacy `ask`/`always` field, accepted for compatibility. Neither value adds per-action prompts inside the sandbox. Network enablement and applying changes to the host always require separate approval. |

Paths must be relative, with no traversal, NUL or backslashes. Copying walks
directory descriptors and refuses link swaps. Symlinks, multiply linked files,
devices, sockets and FIFOs are omitted. Mandatory exclusions include Git
metadata, agent directories, private Arvex state, detected custom credential
directories, common credential directories, `.env*`, credential files and
private-key extensions. These exclusions cannot be relaxed by an agent,
scope, approval, include list, or remote server.

Only project copies are implemented. An existing Git worktree can be used as
the input project, but `.git` metadata is excluded and Arvex does not create
worktrees, run Git hooks or modify the source repository to make a sandbox.

## Isolation and placement

Writable copies are imported once into a size-limited container tmpfs owned
by UID/GID 65534. No host directory is mounted writable. Read-only projects
receive only a read-only bind mount of the **filtered temporary copy**, never
the original project. The container runs as UID/GID 65534 with a read-only
root filesystem, no Linux capabilities, no-new-privileges, private cgroup/IPC
namespaces and the daemon's seccomp profile. See Docker's
[run reference](https://docs.docker.com/reference/cli/docker/container/run/)
for the underlying controls.

Docker sockets, host home directories, devices, credentials and host environment
variables are never mounted or forwarded. The control client pins the owned
rootless Unix socket and uses an empty private Docker configuration and a small
environment, ignoring `DOCKER_HOST`, contexts, automatic proxy settings and
API-key variables. Every container process starts with a cleared environment.

LLM requests, HTTP client/server communication, approval dialogs and internet
MCP connections stay **outside** the sandbox. Therefore disabling sandbox
networking does not disconnect the agent or prevent server web searches.
Existing HTTP MCP services supply internet/search capabilities; there is no
second search implementation or network proxy inside the sandbox.

Server administrators explicitly register internet services in `agent.json`:

```json
{
  "internet_access": true,
  "mcp_servers": {
    "web": {
      "transport": "http",
      "url": "https://your-trusted-search-service.example/mcp",
      "execution": "server"
    }
  }
}
```

`execution: server` is an administrator grant allowing client-token turns to
call that service on the server while this agent's Internet access is enabled.
In Configuration, select **Server internet service** for the HTTP connection
to save this grant. Register only trusted internet/search
services under this grant: HTTP transport alone does not prove a service is
read-only or safe. Ordinary stdio/HTTP connections without this grant retain
their existing behavior in legacy local sessions, remain absent from remote
turns, and are refused in sandboxed local sessions. Local sandboxed sessions
also require approval for external MCP calls. No remote request can start a
server stdio process or bypass the client's local project permissions.

## Reviewing changes and cleanup

Tools change the isolated copy. They **do not automatically update original
files**. At the end of each tool-using turn, and on normal session close,
Arvex checkpoints supported changes into private local review bundles:

```sh
arvex sandbox list
arvex sandbox diff SESSION_ID
arvex sandbox apply SESSION_ID
arvex sandbox discard SESSION_ID

# For the remote client's directory:
arvex-clt sandbox list
arvex-clt sandbox diff SESSION_ID
arvex-clt sandbox apply SESSION_ID
arvex-clt sandbox discard SESSION_ID
```

The workbench lists the same change sets for a project, with **Apply to project** and
**Discard**.

Unapplied changes continue into the next sandbox, so an agent finds the files it
wrote in an earlier turn or run. A newer change set replaces the ones it
contains. If you edited the same file in the project meanwhile, your version
wins in the new copy, and the earlier change set stays saved for you to review.
Discarding a change set stops it from continuing and leaves the project as it is.

Application is a local user action with no model or HTTP tool route. It validates
the bundle, current policy, paths, SHA-256 content hashes and source conflicts
before writing, then asks approval for each host operation. Host writes reuse
`FileManager`'s symlink and hard-link protections. It is not a multi-file
transaction: denial or an error during application can leave earlier approved
files applied. New directories are approved separately. Binary files and long
text files up to 16 MiB each are saved and applied too. Links, empty
directories and files over that limit are not applied.

Audit logs are `.arvex-sandbox/logs/SESSION_ID.jsonl`; review bundles are
`.arvex-sandbox/changes/SESSION_ID.json`, with binary and long files saved
beside them. State directories use mode 0700 and
files use 0600. Logs record authorization hashes, operation names, duration,
exit codes, failures and lifecycle events, without command bodies, file contents
or raw Docker diagnostics. Review bundles intentionally contain proposed source
changes and should be treated as private. Neither logs nor bundles enter copies
or are sent to the server.

Normal close and exceptions terminate containers and remove temporary copies.
The lifetime supervisor disables process dumping/ptrace so same-UID project code
cannot rewrite its timer through `/proc` on hosts with permissive ptrace settings.
`--rm` plus the bounded PID 1 lifetime cleans containers even after abrupt
client death. Stale host copies are reclaimed on the next sandbox session or
with `arvex sandbox cleanup` / `arvex-clt sandbox cleanup`. Audit/review files
remain for inspection. Network outages or daemon failures can delay removal
until Docker recovers; Arvex never retries the operation on the host.

## Python and efficiency

```python
from arvex_clt.sandbox import SandboxConfig, ToolExecutor
from arvex_clt.tools.permissions import console_approval

policy = SandboxConfig.parse({"enabled": True, "include": ["src", "tests", "pyproject.toml"]})
with ToolExecutor("/path/to/project", policy, confirm=console_approval) as tools:
    # Dependencies must already be in the trusted image.
    result = tools.execute("execute", ".", "python3 -m pytest")
    print(result)
    tools.checkpoint()
    print(tools.manager.status())
```

`Client(..., sandbox=policy)` also accepts a validated config or a config dict.
Use `with Client(...) as client:` or `client.close()` to close Python sessions;
the client CLI closes them automatically. File-based policies are reloaded
locally before every tool operation. Changing policy closes the old sandbox;
expired sessions reopen lazily, without falling back to host tools.

Only the first authorized project tool creates a container. A session reuses
its container and copied files across tool calls and chat turns; LLM-only and
server-internet-only turns do not create one. Worker code is cached in memory,
Docker uses CLI argv rather than a shell/SDK, and there is no image build,
dependency installation, file synchronization or stats polling in the normal
tool loop. Review checkpoints hash the copy once per mutating turn, export
only changed files, and cap bundles at 4 MB, apart from binary and long files. Use narrow `include`
paths, exclude dependency/build directories and choose an image with dependencies
preinstalled to reduce copy, startup and checkpoint work.

## Security tests and limits

```sh
python -m unittest discover -s tests -p test_sandbox.py -v

# In a provisioned Linux rootless Docker environment:
ARVEX_SANDBOX_DOCKER_TESTS=1 python -m unittest discover -s tests -p test_sandbox.py -v
```

The default tests cover authorization, traversal, link races, secret exclusion,
autonomous sandbox work in both approval modes, separate network and host-application approvals, scope restrictions, HTTP client routing,
replay, MCP placement/revocation, resource flag validation, failure cleanup and
review conflicts. They use a clearly marked backend fixture for orchestration
and exercise the actual worker bootstrap separately. The opt-in runtime test
checks a real container's UID, capabilities, credentials, network and host-write
boundaries. It must not be reported as passed when Docker is unavailable.

This backend shares the host Linux kernel and is not a VM or a defense against
an unpatched kernel/runtime exploit. Keep Docker/runc and the kernel patched.
Image provisioning, the host user and locally installed backend extensions are
trusted. Filename filtering cannot discover every secret embedded in source:
use allowlists and keep secrets outside exposed project paths. Enabling bridge
networking allows outbound disclosure of copied data and access to reachable
services after local approval. A crash or expired container can lose changes
since the last successful checkpoint; resource cleanup cannot recover them.
