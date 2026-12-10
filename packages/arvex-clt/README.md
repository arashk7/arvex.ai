# arvex-clt

The standalone HTTP client for Arvex agents. It uses the Python standard
library and includes filesystem and terminal tools that run on the client
machine. Install `arvex` on the machine that hosts your agents. It
installs this client alongside the server.

From this directory, install with `pip install .`. From the repository
root, build the client with `uv build --package arvex-clt`.

On the host, run `arvex --server` or `arvex gui --server` in the agent project.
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

# In a later process in that same directory:
client = Client.from_directory()
print(client.history("aras"))
```

The model and chat memory stay on the server. Tool requests travel over HTTP,
execute in the client's directory, and return their results to the model.
Only requested tool results are sent; the directory is not uploaded.
Project dotfiles are supported; file tools protect private Arvex state and refuse
links. Outside paths require per-operation approval. Server project tools are
never executed by client chat.

Terminal commands start inside the initialized directory and run with the
client user's permissions; this is not an operating-system sandbox. Each prompt
shows the exact operation, absolute path, and command or proposed contents.
Potentially hazardous commands always show a warning and require confirmation.
Only simple literal shell builtins are classified as known safe; arbitrary
programs, project scripts, substitutions, and redirections require review.

`--approval-mode always` skips file and known safe command prompts only when the
server agent also uses `approval_mode=always`. It never skips hazardous command
verification or enables a tool disabled by either side.

Python applications must provide `confirm_tool_access=callback` to `Client()`,
`initialize()`, or `Client.from_directory()` to approve protected operations.
The callback receives an `ApprovalRequest` and must return exactly `True` for
one action. Without it, writes, outside access, and commands fail closed in the
default `ask` mode. Interactive applications can pass
`arvex_clt.tools.permissions.console_approval`.

Agents can plan and delegate tasks in parallel. Delegated file requests still
execute here, with the client's own permission limits and approval prompts.
Each child request carries specific file or directory grants; this client
enforces them locally and refuses delegated shell commands, hidden paths,
known credential/key files, links, and private configuration. No MCP support
is added to this package.
