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
arvex-clt init http://SERVER_IP:8000 --file-access write --terminal
arvex-clt agents
arvex-clt chat aras -m "Read notes.txt and run the project's tests"
```

Run the installation command from `packages/arvex-clt/`. Each working
directory is initialized separately. Permissions default to read-only files
and no terminal; use `--file-access none` to disable files. Tool access must
also be enabled on the server's agent. The client stores its connection in
`.arvexclient/config.json` with private file permissions.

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
File operations cannot access hidden paths, symlinks, or outside files.
Terminal commands start inside the initialized directory and run with the
client user's permissions; this is not an operating-system sandbox.
