# arvexclient

An independent HTTP client for Arvex agents. It includes file and terminal
tools that run directly in Python on the client machine, without MCP, model
SDKs, or server dependencies. Agent creation and editing belong to the server.
This is a standalone Python project and does not depend on the `arvex`
package or the repository's root project. Its version is set in this
directory's `pyproject.toml`, and it has its own `uv.lock`.

From this directory, install with `pip install .` or `uv sync`. Build later
with `uv build`; the client wheel and source distribution go into this
directory's `dist/`.

```sh
pip install .
cd /path/to/local/work
export ARVEX_CLIENT_TOKEN=CLIENT_TOKEN_PRINTED_BY_THE_SERVER
arvexclient init http://SERVER_IP:8000 --file-access write --terminal
arvexclient agents
arvexclient chat aras -m "Read notes.txt and run the project's tests"
```

Run the installation command from `packages/arvexclient/`. Each working
directory is initialized separately. Permissions default to read-only files
and no terminal; use `--file-access none` to disable files. Tool access must
also be enabled on the server's agent. The client stores its connection in
`.arvexclient/config.json` with private file permissions.

```python
from arvexclient import initialize, Client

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
