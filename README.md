# Arvex

Arvex is an Apache-2.0 Python toolkit for building, organizing, and running Python agents locally.

An agent is a directory with `agent.json`, `instructions.md`, and any registered Python tools. The terminal and local browser edit the same definition. A run shows which tools were called, their arguments and results, and why execution stopped.

## Install from this repository

Use Python 3.11 or newer. Linux is the tested platform. Python's SQLite build needs FTS5 and loadable extension support for conversation memory and local knowledge. Installation downloads Python dependencies. A browser is optional. The offline demo needs no model account. Live runs use your Claude account, a ChatGPT account, a Claude Console profile, or an OpenAI API key.

From the repository root in a fresh environment:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
arvex --version
```

For live runs, connect one account for all your agents:

```sh
arvex setup --user --claude-account   # or --openai for ChatGPT, or --claude for Claude Console
```

To use a model on your own computer or any other LLM API, run `arvex setup --user --llm` and choose from the list, or name it directly:

```sh
arvex setup --user --llm ollama --model llama3.2
arvex setup --user --llm openrouter --model VENDOR/MODEL
arvex setup --user --llm custom --url http://127.0.0.1:8000/v1 --model MODEL
```

In the browser, open **General settings** and choose **Local model** or **Other LLM API**. See [Connect any LLM](docs/llm-connections.md).

To use an OpenAI API key, set `OPENAI_API_KEY` or run `arvex setup --prompt-key`. Connections are stored in private settings outside the agent directory. Model IDs are set per agent, and a connected account uses its own default model when the agent names a model from another provider.

## Start from a ready-made agent

`arvex agent templates` lists eight agent types. Each one is a complete agent with instructions, working Python tools, approval rules, and a test case. You can change all of it.

| Template | What it does |
| --- | --- |
| `coding` | Reads a project, edits files, and runs its tests |
| `research` | Collects evidence from files and web pages and cites every claim |
| `data` | Profiles CSV, TSV, and JSON tables and answers questions with read-only SQL |
| `writing` | Drafts and edits documents in your voice |
| `planner` | Manages a calendar, finds free time, and prevents clashes |
| `assistant` | Remembers context, tracks tasks, and prepares short briefs |
| `support` | Answers from your own help documents in `knowledge/` |
| `manager` | Splits work between a researcher, an analyst, and a reviewer |

```sh
mkdir my-analyst && cd my-analyst
arvex agent create --template data --name my-analyst
arvex run --workspace ~/reports -m 'Which region sold the most in sales.csv?'
```

In the browser, choose **New agent** and pick a type. In a workspace, `arvex canvas create NAME --template TYPE` does the same from the terminal. Writing files, running commands, and opening web pages need your approval by default. Planner and assistant agents keep their own `calendar.json` and `tasks.json` in the workspace without asking.

## Try the image counter

Start at the repository root with the installed command in your path. These commands create an isolated registry, install the example, and run it from a different directory.

```sh
repo="$PWD"
demo="$(mktemp -d)"
export ARVEX_REGISTRY="$demo/registry"
mkdir -p "$demo/agent" "$demo/outside/photos/nested" "$demo/outside/empty"
touch "$demo/outside/photos/beach.JPG" "$demo/outside/photos/tree.png"
touch "$demo/outside/photos/notes.txt" "$demo/outside/photos/nested/child.webp"

cd "$demo/agent"
arvex agent create --name image-counter --instruction-file "$repo/examples/image-counter/instructions.md"
cp -R "$repo/examples/image-counter/tools" .
arvex config --tools "$repo/examples/image-counter/tools.json" --show
arvex agent install

cd "$demo/outside"
arvex list agents
arvex config image-counter --tool count_images --approval allow --show
arvex run image-counter --workspace "$PWD" --demo -m '/tool count_images {"directory":"photos"}'
arvex runs image-counter
```

The demo requests the tool directly. The actual Python function runs, and the trace includes these lines:

```text
Tool count_images {"directory": "photos"}
Tool count_images ok: {"directory": "photos", "count": 2}
Stopped [completed] The model returned a final answer. (...)
```

The demo answer includes the tool's returned count. The function counts regular files with case-insensitive extensions `.avif`, `.bmp`, `.gif`, `.heic`, `.jpeg`, `.jpg`, `.png`, `.svg`, `.tif`, `.tiff`, and `.webp`. It counts only the specified folder's direct entries and skips symlinked files. The empty folder returns zero. A missing folder gives a tool error with no count.

With credentials configured, ask in natural language from the same directory:

```sh
arvex config image-counter --tool count_images --approval ask --show
arvex run image-counter --workspace "$PWD" -m 'How many images are in the photos folder?'
```

At the terminal prompt, review the path and arguments before approving the call. In noninteractive mode, actions that require approval are denied. Use `--stream` for line-delimited JSON events on stderr. Use `arvex runs image-counter --id RUN_ID` to inspect a specific recorded run.

Open the same installed agent in your browser:

```sh
arvex gui --demo
```

Open **Agent library**, then drag **image-counter** onto the canvas. Select its card, open **Chat**, and enter `/tool count_images {"directory":"photos"}`. Use a natural-language request when the GUI is launched with a live model. The printed access link works with `--no-browser`.

## Workbench

`arvex gui` opens the Constellation workbench. Click a project to open Project Editor. Select an agent to open its sidebar, or choose **Open Agent Studio** from its action menu.

Use **Workflow** in the Agent Editor to edit a portable graph. The `arvex workflow` commands work with the same package files, validation, execution traces, and approval checkpoints. [Workflow guide](docs/workflows.md)

Select an agent on the canvas to open its Properties, Chat, and Profiler in the right sidebar. The profiler shows the current run stage, context usage, and local worker activity. Pin individual readings to the agent card from the Profiler tab.

Open **Agent loop** to wire the model, tool, review, and reply stages. Create, edit, or install Python loop nodes from its palette. Both graph editors use the bundled CodeMirror Python editor. [Agent Editor guide](docs/agent-studio.md)

Place portable agents from the **Agent library** in Constellation. To add an existing workspace subfolder as a project, run `arvex canvas project NAME --existing`. Drag a portable agent’s link handle onto each compatible project card, or run `arvex canvas connect AGENT PROJECT`. Use **Working project** in Properties or `arvex canvas use-project AGENT PROJECT` to choose which folder the agent uses for runs. Constellation and the terminal save these connections in `arvex.json`.

## Desktop control

An agent can use your Linux desktop through **Vexpilot**, a separate project with its own command and window. Install it in the environment that runs Arvex, then allow it for one agent:

```sh
uv pip install /path/to/vexpilot
arvex config NAME --desktop
```

It is off by default, and the agent asks you each time. `uv sync` removes packages that Arvex does not list, so use `uv sync --inexact` or install Vexpilot again afterward.

## Connect your own Python function

Run `arvex tool create format-text` in a schema 2 agent directory to create and register a starter tool. Edit `tools/format_text.py` and its registration in `agent.json` to fit your use case. The starter requires approval by default.

See the [platform readiness plan](docs/platform-readiness.md) for the authoring, testing, packaging, and scheduling milestones.

1. Create an agent with `arvex agent create --template TYPE`, or a blank one with `arvex agent create` for an interactive name prompt, or use `arvex agent create --name NAME --instruction "…"`.
2. Put a Python file under `tools/`. Write a synchronous top-level function that accepts the injected keyword-only `workspace` argument, a `pathlib.Path`, and the declared arguments. Return a JSON-serializable value.
3. Add a named entry to the `tools` object in `agent.json`, or save just the tools object to a file and run `arvex config --tools FILE --show`. Each entry specifies `entry` as `tools/file.py:function`, a `description`, and a JSON Schema `parameters` object with explicit properties and `additionalProperties: false`. Use the example's [tool registration](examples/image-counter/tools.json) and [Python source](examples/image-counter/tools/images.py) as templates.
4. Choose `ask` to review each action, `allow` to run it automatically, or `deny` to block it. `enabled: false` removes it from the agent's available tools. Defaults are enabled and ask.
5. Run `arvex agent install`. A duplicate installation fails. Use `--upgrade` with a higher agent version or `--replace` for an explicit replacement of the same stable agent. The installed definition is a copy. Source changes take effect in that copy after installation or explicit replacement.

Register only functions you trust. Python functions run as your user with a tool timeout and without the provider key in the default child environment. The workspace is passed to the function and used as its working directory. Resolve packaged resources relative to the function’s `__file__`. Arvex's approval policy controls dispatch. Your function is responsible for constraining file paths it accepts. The example rejects paths that resolve outside the workspace.

## Configure and run

- `arvex config NAME` opens interactive settings for an installed agent in a terminal. `--show` and `--json` display settings without prompting. Use `--model`, `--max-steps`, `--instruction-file`, or a tool configuration flag to make a targeted update.
- `arvex gui` opens Constellation in the current workspace. Pass a directory to open another workspace or a linked local agent folder to open its containing workspace. `arvex gui NAME` opens an installed agent directly. Put an installed name or an explicit definition directory after `run` and `config`. Omitting the target for those commands uses the local agent in the current directory.
- `max_steps` counts model calls in a turn, including responses that request a tool or return an intermediate draft. The default is 10 and the range is 1–100. Each step can dispatch at most one registered tool.
- During a run, the GUI offers an active step limit. In an interactive terminal, use `arvex run NAME --live --workspace DIR`, then `:status`, `:steps 20`, or `:steps 20 save`. Use `:approve yes` or `:approve no` for a pending action. Changes take effect before the next model step, after any current tool call finishes. If the limit is reached, the trace records `step_limit`. Save updates the manifest for future runs. Temporary edits leave the manifest alone.
- Model, instructions, tool registrations, and approval policies are read at the beginning of each run. Tool calls use that snapshot.
- Arvex condenses older context when a turn approaches its configured limit. Send `/compact` in Chat or pass it to `arvex run` to archive recent conversation turns and keep a short recap. The transcript stays available. If the required instructions and current request are too large on their own, shorten them or increase the configured budget.
- For long-running projects, give the agent memory recall and a workspace checkpoint that records decisions, verification, blockers, and the next action. [Long-running agent setup](docs/platform-readiness.md#build-an-agent-for-long-running-projects)
- Optional local `knowledge/` documents travel with the installed agent. The existing bounded retrieval indexes supported text resources locally. Set `persistent_memory` to `false` in `agent.json` for a fresh conversation on each run. Demo and live conversation memory are stored separately. Execution traces go to the private registry.

## Verification

Run the release acceptance tests from the checkout:

```sh
python -m unittest discover -s tests -v
```

The tests send natural-language prompts through a deterministic model adapter and execute the real example function against temporary directories. They cover mixed files, empty and missing folders, denied and unavailable actions, malformed calls, and increasing a live run from 10 to 20 steps with the next run still limited to 10. The demo and those fixtures exercise local runtime behavior. A live model run requires separate verification with valid credentials.

## Scope and compatibility

The workspace organizes agent definitions and projects. Each run starts one agent, which can delegate to its subagents. The terminal and browser share the same account connections. Constellation reads existing workspace layouts and includes schema 2 placements from `arvex.json`.

The new definitions use `schema_version: 2`. For a previous agent, create a new directory and copy its instructions, compatible knowledge documents, and any Python tools after registering them in the new format. Existing registries, databases, and project directories are left intact. The committed previous platform is available at the local annotated `before-simplification` tag and at commit `67537ee8888cbea2bb5e0ac4f6aa5f228c39671d`, the 0.12.0 baseline.

```sh
git show 67537ee8888cbea2bb5e0ac4f6aa5f228c39671d:README.md
```
