# Workflow and Agent Loop alignment

Arvex separates an outer Workflow from an Agent Loop. A Workflow Agent node runs the selected agent's own loop directly. An optional agent name picks a project or installed agent. The node stays within that agent's configured model, tool permissions, context, guardrails, and turn limits. The default Workflow uses the current agent.

## Agent package layout

```text
agent/
  agent.json
  instructions.md
  workflow/
    workflow.json
    workflow-nodes/
  loops/
    default.json
  context/
    default.json
  guardrails/
    default.json
```

Arvex keeps the existing singular `workflow/` convention. New agents create the four default JSON files and record their active references under `resources` in `agent.json`. Skills, tools, plugins, and knowledge remain optional package resources. Conversation state and persistent memory live in Arvex runtime storage.

Existing packages can still load workflow graphs from `workflows/`, old Loop graphs from `workflows/loop.json`, and inline Loop and Context settings. The editors write updated resources to the canonical locations. Legacy `workflows/default.json` remains the old agent wiring configuration when present.

Use `arvex workflow list`, `arvex workflow --name review create --template agent`, and `arvex workflow select review` for named workflows. **Workflow** in Studio opens the active graph. Use `arvex loop list`, `arvex loop --name simple create --template basic-llm`, and `arvex loop select simple` for loops. `arvex loop show`, `edit`, `validate`, `apply`, and `run` operate on the same files the Loop editor uses. The ReAct-style template is `react`. Explicit `--replace` allows a template to overwrite an existing graph.

Context files can contain a volume layout or `{"inherit": true}` for the runtime's default context behavior. The version 1 guardrail file supports denied tool names and optional `max_input_chars` and `max_output_chars` limits. Existing approval and provider policies still apply.

## Comparison with the unified architecture

| Area | Current implementation |
| --- | --- |
| Package structure and active references | Default resource files, named workflow and loop selection, and legacy loading are in place. |
| Outer Workflow | Versioned typed graphs, conditional routes, bounded cycles, subworkflows, deterministic fan-out and joins, approvals, traces, and named Agent calls. |
| Agent Loop | Uses the existing bounded model/tool loop and safety harness. It has a separate graph schema, editor, and execution path. |
| Scheduling and debugging | Workflow fan-out runs sequentially. Approval checkpoints support pause and resume. Concurrent branch execution, event scheduling, breakpoints, and step debugging remain extensions of the current architecture. |
| Library and templates | Current node types, Python workflow nodes, two Workflow templates, and two Loop templates cover a subset of the proposed catalog. |
