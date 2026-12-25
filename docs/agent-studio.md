# Agent Studio

An agent definition is an editable package. A project instance points at a definition and keeps its own model selection, public arguments, channel availability, position, and run history. The project keeps Chat and Properties on each node. Open **Agent Studio** to edit the definition those instances share.

## Open and publish an agent

```sh
mkdir sentinel
cd sentinel
arvex create agent --name sentinel
arvex gui . --demo
```

A portable agent folder opens directly in Studio. In a project workbench, choose **Open Agent Studio** from an agent’s actions menu or chat panel. Each Studio section has its own view and can open in a separate browser window. **Test run** uses the actual Arvex runtime, including attached Python components. Use `--demo` for the offline model fixture.

Run `arvex install` from the agent folder when the definition is ready. An installed definition is a registry copy. Project instances using it share that copy with the installed agent’s Studio, while source folders remain distinct.

## Author and replace components

Studio’s Assembly view opens the Harness, Agent loop, Context, Memory, Knowledge, Guardrails, Tools, Routing, Tracing, and Evaluation sections. Harness edits turn limits. Memory shows allocated conversation and archived recall. Knowledge lists, previews, and edits local documents. Guardrails and Tools expose approvals and tool permissions. Routing selects a configured model tier. Tracing includes run history and an action recording setting. Evaluation saves prompt and expected-text cases and runs them in a temporary copy of the agent package.

In **Context**, set the total character capacity and allocate volumes for conversation, memory recall, knowledge, attached Context components, and skills. Add or remove volumes using the list. Resize them by dragging the ring handles, using the arrow keys on a handle, or entering a size in the list. Saving applies the limits on the next run. A removed optional volume leaves that source out of model input. The layout reserves at least 4,000 characters for required context. The runtime can trim optional input further to fit required instructions, the current request, and the latest result. Existing agents use automatic allocation until a layout is saved.

In **Agent loop**, drag nodes from the palette, move them by their headers, and drag or click an output and connect it to a highlighted input. The selected node’s settings also let you choose or disconnect each output and edit a Stop message. To require approval for model-selected actions, connect the Model step’s **Tool action** output to **Human review** and wire its **Approved** and **Denied** outputs. Each reachable output needs a compatible destination. **Save loop** applies the routes on the next run. The **Workflow** section manages channel and capability wiring separately.

Use **New Python component** in a section. In Agent loop you can also drop its template onto the section’s component area. The generated `run(request)` function receives a JSON request with `settings`, `payload`, and `arguments`. Edit and save the source and settings in the inspector, then choose **Attach**. In Agent loop you can also drag a component from the library to **Section components**. Detaching preserves the source and settings. Attaching a new Harness, Loop, Memory, or Routing component replaces the existing custom attachment in that section. Other sections can stack components.

You can create a Python file outside the GUI in `components/<section>/<name>.py`. A valid `run(request)` function appears in that section’s library when Studio loads. For example, put a loop component in `components/loop/stop_early.py`. Installed agent packages include these files. Components run in the same data-only isolated worker as Python plugins. The core retains permission enforcement, structured model output, and cancellation. [Plugin contracts](plugins.md)

| Section | Starter template behavior |
| --- | --- |
| Harness | Lower the turn’s model-call ceiling. |
| Agent loop | Stop after a configured number of steps. |
| Context | Add bounded reference text to the prompt. |
| Memory | Select the most recent exchanges. |
| Knowledge | Return source-tagged passages for a matching query. |
| Guardrails | Request human approval when the input contains a configured phrase. |
| Tools | Expose a structured text transformer. |
| Routing | Suggest a configured model tier for a matching task. |
| Tracing | Add a label and model-call count to the run trace. |
| Evaluation | Check that an evaluation answer contains the expected text. |

## Deploy into a project

Publish fields from **Public arguments**. A field has a stable key, type, label, and default. Supported types are text, number, toggle, and choice. The runtime exposes public values to components and includes them as data in the model prompt.

```sh
arvex create project --name analysis-project
arvex gui ./analysis-project
```

Open **Agent library** in the project controls. It lists installed agents and portable definitions found in added directories. Add a directory containing an `agent.json` directly, or add a parent with agent folders. Drag a definition onto the canvas or click the plus button. You can place multiple instances of the same definition. A project can contain several instances and can be created beside other projects under a shared parent directory.

Use **Properties** on a project node to choose a model from the configured tiers, set public argument values, and select which project channels the instance accepts. Those changes apply to the instance’s next run. Use **Project settings → Channels** to manage available channels, and **Connections** in Studio to configure the provider and model tiers. Telegram pairing is per project instance. Project nodes can chat and open the definition editor explicitly.
