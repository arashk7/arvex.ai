# Agent workflows

Open **Workflow** in Agent Studio. For portable agents, the **Workflow** link appears above the settings. The editor and CLI use `workflow/workflow.json` in the agent package. The CLI can also manage named subworkflows in `workflow/<name>.json`. Older graph files under `workflows/` open directly and save to the new location on the next edit. Opening an existing agent leaves its chat loop and files intact.

## Start from a template

```bash
arvex workflow --agent ./my-agent create --template agent
arvex workflow --agent ./my-agent validate
arvex workflow --agent ./my-agent visualize
arvex workflow --agent ./my-agent --json run --demo --inputs '{"value":"Inspect this project"}'
arvex workflow --agent ./my-agent trace RUN_ID
```

The `agent` template passes the input to the existing agent loop. The `model-tool` template exercises a bounded Model → Tool → observation cycle with the local `workflow.echo` tool. Use `--workspace PATH` to select the working directory where supported by your agent and its tool policy. `--demo` uses deterministic model responses. For live runs, configure credentials using the normal Arvex provider settings.

## Edit, review, and save

```bash
arvex workflow --agent ./my-agent edit
arvex workflow --agent ./my-agent --json inspect
arvex workflow --agent ./my-agent apply draft.json --revision REVISION
arvex workflow --agent ./my-agent layout edge observe-model '[{"x":970,"y":110},{"x":970,"y":360},{"x":220,"y":360}]'
arvex workflow --agent ./my-agent node put normalize --data '{"type":"Transform","settings":{"expression":{"ref":"input.value"}}}'
arvex workflow --agent ./my-agent edge put normalize-end --data '{"from":"normalize","out":"value","to":"end","in":"value"}'
arvex workflow --agent ./my-agent settings limits '{"steps":50,"cycle_iterations":5,"seconds":120}'
```

Use `$VISUAL` or `$EDITOR` for `edit`. Scripted changes can carry `--revision REVISION` to reject a stale snapshot. GUI saves, `edit`, and `apply` check the expected revision under the same lock. Drafts can be saved with diagnostics. A run requires a valid graph.

Click a node or link to open its properties in the Inspector, or right-click it for editing and deletion actions. Deleting a canvas node removes its connected links in the same undo step. Select an edge and double-click its line to insert a waypoint. You can also add, move, remove, or reset waypoints in the Inspector. Auto-layout arranges nodes on the canvas. Layout edits can be saved while a run is paused.

## Ports, expressions, and branches

Each edge has a stable ID and connects one named output port to a named input port. The target receives that value when the edge is taken. Give other required inputs a binding. Workflow ports use `any`, `string`, `number`, `boolean`, `object`, or `array`. References such as `{"ref":"workflow.value"}` and `{"ref":"state.previous"}` can supply bindings. An assignment such as `{"previous":{"ref":"output.value"}}` copies data to step state.

Expressions use JSON values, references, and a small set of operators. For example, `{"op":"eq","args":[{"ref":"output.done"},true]}` is an edge condition. Use `{"literal":...}` to treat a reserved expression-shaped object as data. Conditional routes require exactly one match, or use their default when no condition matches. An error edge carries an object with a `message`. Model can retry configured failed calls. Agent and Tool actions keep single-attempt execution to avoid replaying effects.

A Fan-out schedules its unconditional routes in graph order, with independent branch state. An `all` Join waits for every branch and uses the first route's incoming value. The state merge policy can reject conflicts or keep the first or last configured writer. An `any` Join takes the first arriving branch and cancels its queued siblings. Branch scheduling is deterministic and sequential. A Subworkflow references a named graph in the same agent package, with inputs and outputs matching its ports.

Workflow step, cycle, and elapsed-time limits apply independently of Agent node limits. Time spent waiting for a workflow approval is excluded from active execution time.

## Approvals and plugins

```bash
arvex workflow --agent ./my-agent approvals
arvex workflow --agent ./my-agent approve APPROVAL_ID allow
arvex workflow --agent ./my-agent --json resume RUN_ID
arvex workflow --agent ./my-agent preset normalize --node normalize
arvex workflow plugin-install ./examples/workflow-node
```

A paused approval exits with status `3`. Completed commands exit with `0`; invalid or failed runs exit with `1`. Use `--stream` to receive NDJSON run events on stderr. The GUI test panel displays those same events and can decide and resume a workflow. An approval resumes its saved checkpoint without replaying earlier nodes. The test panel uses offline mode by default.

The sample Python plugin declares typed ports and a settings schema through its `workflow_node` capability. Installed nodes appear in the palette, and package name, node type, and version identify the dependency. The existing isolated Bubblewrap worker executes data-only Python nodes. Arvex preserves unresolved dependencies in the draft and reports them before execution.

## Single-file Python nodes

Choose **New workflow node** in the palette to create an editable Python file from the text template. Files in `workflow/workflow-nodes/` appear under **Local nodes**. Open a node’s Python editor, save it, and select **Install node** to publish that version under `workflow/wnodes/` in Arvex’s user registry. The original source stays editable. An installed node is selectable under **Installed nodes**, and workflows pin its version. Bump `NODE["version"]` to publish changed code.

Choose **Delete local node** in the Python editor to delete the source file. Validation flags workflows that still reference that local node so you can replace their references. The Inspector displays settings listed in the Python node’s `NODE["settings"]["required"]`. Use the workflow CLI to edit port bindings or state assignments for Python nodes.

```bash
arvex workflow --agent ./my-agent wnode create format-text
arvex workflow --agent ./my-agent wnode list
arvex workflow --agent ./my-agent wnode install format-text
arvex workflow --agent ./my-agent wnode delete format-text
arvex workflow wnode template standalone > standalone.py
arvex workflow wnode install standalone --file ./standalone.py
```

Every Python node declares a literal `NODE` dictionary with its name, version, settings schema, and named input and output types. The generated `run(request)` reads inputs from `request["payload"]["inputs"]`, reads settings from `request["settings"]`, and returns a dictionary keyed by output port name. The editor highlights compatible inputs as soon as you drag from an output. Runtime validation checks returned names and types. Python workflow nodes run in the same data-only sandbox as workflow plugins.
