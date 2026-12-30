# Extension authoring

| Extension | Starter and authoring path | Runtime contract |
| --- | --- | --- |
| Python tool | `arvex tool create NAME` or **Create a Python tool** in Agent Studio | A schema 2 tool accepts validated keyword arguments and a workspace path and returns JSON. It uses its configured approval policy. Use `arvex tool check TOOL FIXTURE.json` for input validation and `arvex tool test TOOL FIXTURE.json --workspace DIR` to exercise actual dispatch and approval offline. |
| Markdown skill | **Project settings → Skills → Add skill** | The project workbench catalogs skill metadata and loads the selected Markdown instructions through the agent’s skill tool. Enable the skill in the agent’s Skills page. |
| Loop node | **Agent loop → New Python node** | A data-only script transforms one draft, reply, or observation value. Declare its typed input and outputs in the source. |
| Workflow node | **Workflow → New workflow node** | A data-only script gets typed inputs and settings and returns a dictionary matching its declared outputs. |
| Plugin hook | **Agent Studio → Plugins → Author a Python plugin**, or `arvex plugin templates` | Portable project workbench agents can bind an installed plugin version. Each hook receives `stage`, `payload`, `settings`, and `arguments`. Hook results follow the caller’s contract. Workflow plugins declare `workflow_node` and typed ports in their manifest. |

Agent Studio and the CLI support schema 2 definitions in the portable agent runtime. Both graph editors support Python nodes. The project workbench’s skill and plugin-hook bindings use the project agent runtime. See the [package layout and compatibility guide](architecture-alignment.md).

## Subagent templates

Place a schema 2 agent package in `subagents/NAME` inside the parent package. In the parent’s `agent.json`, register a tool with `agent` set to `subagents/NAME`, a description of when to delegate, an approval policy, and a parameter schema with one required string named `task`. The Vexcod package includes a working example.

Each call through the Agent Loop creates a fresh instance with its own conversation, the parent’s model connection and workspace, and the template’s configured tools. The parent receives the result as a tool response. Package validation includes the template and its resources when installing or exporting the parent. Subagent templates support one level of delegation.

## Fixture checks

To test a Loop or Workflow node with one text port, save `{"inputs":{"value":"hello"}}` in `node-fixture.json`. Include a `settings` object when a node requires configuration without a default.

```sh
arvex workflow --agent ./my-agent wnode test format-text node-fixture.json
arvex loop --agent ./my-agent alnode test format-reply node-fixture.json
arvex check-provider --agent ./my-agent
```

The provider check sends a small live request without agent instructions, files, tools, or conversation history. It uses the configured connection and may consume provider quota.

For a retrieval plugin, the `retrieve` hook receives a string `payload.query` and returns up to ten passages with string `source` and `text` fields. The starter returns an empty list when its topic is absent. Use the same fixture in the editor or CLI.

```json
{"payload":{"query":"arvex"},"settings":{"topic":"arvex","passage":"A cited fixture passage."}}
```

```sh
arvex plugin --directory ./my-plugin create my-sources --template knowledge
arvex plugin --directory ./my-plugin validate
arvex plugin --directory ./my-plugin test retrieve retrieval-fixture.json
arvex plugin --directory ./my-plugin install
```

Plugin fixtures and Python node fixtures run in the existing isolated worker. The package validator checks permissions and bundled pure-Python wheel dependencies. Keep a versioned plugin manifest with the source when moving the package to another registry.

## Preflight and rollback

```sh
arvex workflow --agent ./my-agent preflight
arvex agent activate-version my-agent 0.1.0
```

Preflight validates the saved workflow and subworkflows and reports resolved revisions, plugin names and versions, and referenced agent fingerprints. Version activation validates the installed definition and its plugin dependencies before changing the registry’s active version. It switches the package definition. Conversation and run state use their existing storage.

## Local workflow schedules

```sh
arvex schedule add daily-review --agent ./my-agent --workflow workflow \
  --workspace . --at 09:00 --timezone Europe/Berlin --inputs '{"value":"Daily review"}'
arvex schedule serve
arvex schedule history
```

Use `--live` when creating a schedule that should use model credentials. `schedule tick` processes due schedules once, which is useful when running under a system timer. Each schedule runs at most once per local date. An ambiguous time runs on its first occurrence. A nonexistent local time is skipped. After downtime, the worker can run today’s due slot and leaves earlier dates alone.

`schedule disable NAME` prevents future starts. Use `schedule cancel ID` to stop a running occurrence before its next node or cancel an approval checkpoint. A paused occurrence blocks the next occurrence of that schedule. Decide its approval through the existing workflow approval interface, then run `schedule resume ID`. An interrupted run is recorded without replaying the occurrence. Review its workflow trace for any actions already taken.
