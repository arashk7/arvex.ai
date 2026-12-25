# Agent Studio implementation plan

1. Separate authoring from use. Launch an agent directory directly into Agent Studio. From a project, open Studio explicitly while keeping chat and public properties on the project canvas.
2. Build authoring sections for the runtime, loop, context, memory, knowledge, policy, tools, routing, observability, and evaluation. Give each section a searchable library, canvas, and inspector. Keep the existing typed workflow editor for wiring the agent as a whole.
3. Generate an editable Python component from a working template for each section. Store source with the agent package, validate saves, and use existing worker isolation to execute attached components. Allow replacement on single-component slots and stacking where the runtime supports it.
4. Publish typed public arguments and a model choice for each project instance. Discover reusable agents from the registry and user-selected directories. Place them on the project canvas without copying their internals, and isolate instance histories and settings.
5. Verify the clean directory and installed-agent flows, source editing, deployment, runtime effects, and Studio interaction. Benchmark a portable sample agent against Codex on identical fresh tasks and report elapsed time, verified outputs, edit scope, and available token usage.

The Studio is the first deliverable. Project changes cover discovery, placement, and instance configuration. General cross-project navigation and deployment orchestration can follow after the authoring and instance contracts settle.
