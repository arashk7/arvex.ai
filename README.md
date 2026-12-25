# Arvex.ai

Arvex is a CLI-first Python platform for creating, installing, and running AI agents. An agent is a directory you can edit with a text editor. The optional workbench opens that same agent as a visual graph with chat, instructions, plugins, approvals, and run activity.

## Install Arvex

From this checkout, run `uv sync`. The examples assume `arvex` is on your `PATH`. Use `uv run arvex` from the checkout or activate its `.venv` before moving to another directory.

For a live model, run `arvex setup --user --prompt-key` to configure the user provider, or use `OPENAI_API_KEY`. The user provider also supports ChatGPT and Claude connections. An existing Arvex installation can reuse a provider configuration by setting `config_dir` to its absolute directory in `agent.json`.

## Create, install, and run

```sh
mkdir research-assistant
cd research-assistant
arvex create agent --name research_assistant \
  --instruction 'Summarize supplied documents and cite your sources.'
# Edit instructions.md and agent.json as needed.
arvex run . --demo -m 'Summarize the purpose of this agent.'
arvex install
arvex list agents
arvex inspect agent research_assistant
arvex run research_assistant -m 'Summarize the materials in my knowledge collection.'
```

`arvex create agent` prompts for a name in an interactive terminal. Use `--name` in scripts. Use `--instruction-file PATH` for long instructions, or omit both instruction flags for an editable starter. Scaffolding protects existing files. A bare target name selects an installed agent. Use `.` or an explicit path such as `./research-assistant` to run a local directory.

| Package path | Purpose |
| --- | --- |
| `agent.json` | Stable ID, name, version, schema version, model, budgets, tool permissions, and plugin versions and settings |
| `instructions.md` | System instructions, goals, constraints, and completion criteria |
| `knowledge/` | Optional UTF-8 documents for local retrieval |
| `workflows/default.json` | Optional typed graph. Save from the GUI or edit the same file by hand |
| `evals/cases.json` | Optional evaluation cases |
| `skills/` | Optional reusable Markdown skills |
| `memory/memory.sqlite` | Generated in runtime storage for transcript, durable memory, and knowledge indexes |
| `state/` | Generated in runtime storage for run traces, action receipts, locks, and approvals |

`arvex registry` prints the user registry path. On Linux it defaults to `$XDG_DATA_HOME/arvex` or `~/.local/share/arvex`. `ARVEX_REGISTRY` can point at a separate private registry. Installed definitions are published atomically under `packages/`. Data lives under `runtime/` by workspace and stable agent ID. A local checkout and an installed agent have separate runtime data. An installed agent retains runtime data across upgrades. `persistent_memory: false` uses temporary runtime storage for that process.

For a package update, edit its version and run `arvex install --upgrade`. Use `--replace` for deliberate reinstall or version replacement. Package validation and staged copying finish before the active version changes. Installed plugins remain available at pinned versions. A new agent ID cannot replace an existing package of the same name.

## Install and try a plugin

```sh
cd ..
mkdir source-ranker
cd source-ranker
arvex create plugin --name source_ranker
arvex install
arvex list plugins
arvex inspect plugin source_ranker
arvex plugin enable source_ranker --agent research_assistant --settings example-config.json
arvex run research_assistant --demo --stream \
  -m '/tool source_ranker/rank {"query":"coastal", "sources":["Budget", "Coastal research findings"]}'
```

The offline run returns `Coastal research findings` first. The same tool is available to a live model through structured tool calls. The generated `plugin.json`, Python entry point, and `pyproject.toml` form an authoring example. Use `arvex plugin disable source_ranker --agent research_assistant` to remove the activation. [Plugin API and isolation](docs/plugins.md)

## Open the workbench

```sh
arvex gui research_assistant --demo
```

An agent directory opens directly into **Agent Studio**. Use **Test run** to send the same `/tool` message. Studio provides individual section editors, editable Python component templates, published arguments, workflow wiring, and run traces. In a project workbench, use **Agent library** to drag an installed agent or a definition from an added directory onto the canvas. Use **Properties** for instance arguments, an available model, and channels. Chat remains on the project canvas. [Studio guide](docs/agent-studio.md)

Run `arvex gui research_assistant` for live model use or `arvex gui .` from a local agent directory. The GUI listens on loopback by default. [Workflow and Telegram guide](docs/agent-platform.md)

## Runtime capabilities

- **Harness and context** — Structured model steps, bounded history, summaries, model-call and time limits, and durable action receipts. `--stream` emits live step events on stderr. Streaming provider responses are assembled and validated before dispatching actions or presenting the final answer.
- **Knowledge** — Place UTF-8 `.md`, `.txt`, `.csv`, `.json`, or `.rst` files in `knowledge/`. The default SQLite index combines FTS5 with local hashed vectors and returns cited passages. Document changes refresh the index. Retrieval and reranking hooks can supply alternatives.
- **Approvals** — Live tools use the existing confirmation surfaces. A plugin input guard can persist a pause before effects occur. For a terminal pause, record a decision with `arvex approvals research_assistant --decide ID --allow`, then repeat the exact prompt with `arvex run research_assistant --message-id MESSAGE_ID -m '…'`. The workbench can approve and resume these requests in chat. Interrupted turns with possible side effects use the existing replay protection.
- **Costs and traces** — Use `arvex runs NAME` for traces and `arvex runs NAME --usage` for usage. Configure `max_cost_usd` with `pricing.input_per_million` and `pricing.output_per_million` for an estimated cost threshold. The runtime stops starting model calls once the estimate reaches the threshold. A single provider request can cross it, and unreported usage stops further calls under that limit. Pricing is supplied by the operator. [Run safety](docs/agent-loop-safety.md)
- **Evaluation and benchmarking** — Run `arvex eval research_assistant --demo` against `evals/cases.json`. Its `cases` array contains `name`, `message`, and `contains` strings. `arvex benchmark research_assistant --samples 5` compares manifest startup and offline runs with plugin activation disabled and enabled on temporary fixtures.
- **Sandboxing** — Agent filesystem and terminal tools are optional. Use `arvex sandbox --agent NAME init` or the workbench to enable the Docker sandbox for an installed agent. The local policy stays with that agent across updates. Python plugins use a separate isolated worker whenever enabled. [Optional agent tool sandbox](docs/sandbox.md)

Built-in planning, subagents, and typed workflows remain available. Arbitrary workflow branching, generalized agent handoffs, and knowledge-graph retrieval are extension or future work. The reference plugin runner provides one-shot process isolation and data-only plugins. It does not grant ambient filesystem, network, subprocess, or external-action requests.

## Migrate an existing agent

From an empty directory, export an existing definition with `arvex migrate /path/to/project/agents/NAME`. This copies instructions and supported model, budget, and workflow settings. Review the new `agent.json`, add resources if needed, and run `arvex install`. The new package starts with its own runtime storage. Legacy projects can still be opened with `arvex gui` from their project directory.

[Provider connections](docs/claude-account.md) · [Structured model output](docs/structured-output.md) · [Versions](VERSIONS.md)
