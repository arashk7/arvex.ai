# Agent Studio

Choose **New agent** to start from a ready-made type or a blank agent. Everything a type sets up can be changed here.

Right-click an agent on the Arvex canvas and choose **Edit agent**. Use the left sidebar to switch between instructions, configuration, graph editors, and testing for the selected agent. The **Project** button returns you to the canvas.

- **Model and harness.** Set instructions, the model ID, library category, maximum model calls, turn timeout, and conversation memory. Changes take effect at the start of the next run.
- **Tools.** Register Python functions and bundled subagent templates in **Tool registrations** and set each tool’s enabled flag and approval policy. Python files live in the agent’s `tools/` directory. The tool workspace is selected separately in a run.
- **Context capacity.** Set the total character budget and add, remove, or resize the Conversation, Memory recall, and Knowledge volumes. Drag a disk handle or enter a size. An explicit layout keeps required instructions, the current request, and the latest result ahead of optional sources. Use **Use automatic allocation** to restore the default.
- **Agent loop.** Drag a built-in, local, or installed node from the palette onto the canvas. Connect nodes through their ports or use the selected node’s target selectors in the inspector. **Human review** can require approval before dispatch and follow either decision to a configured route. A **Stop** node returns its configured message.
- **Knowledge documents.** Create, preview, and edit text documents in `knowledge/`. These files accompany the definition during installation.
- **Evaluations.** Save a case with its prompt and expected text, then run that saved case. It uses the current runtime and approval rules and reports whether the returned answer contains the expected text.
- **Run and trace.** Send a message, review tool calls, and inspect arguments, results, errors, and the stop reason. Only the step limit can change during an active run. Choose whether to keep the change for future runs.

Source files and installed copies can have different settings. Use `arvex agent install --upgrade` or `arvex agent install --replace` when you want to publish changes from a local source to its installed definition.

## Python loop nodes

**New Python node** creates a source file under `loops/agent-loop-nodes/`. The Python editor can save the local source and install a specific version for other agents to use. The node declares one typed input and one or more typed outputs. Connect Python nodes on a model’s draft or final-answer route, or on a tool result or observation route. The selected output supplies the next node’s value. The Inspector shows the required settings declared by the Python source.

```bash
arvex loop --agent ./my-agent alnode create format-reply
arvex loop --agent ./my-agent alnode install format-reply
arvex loop --agent ./my-agent alnode list
```

## Profiler

Select an agent on the main canvas and open **Profiler** in the sidebar. The context reading uses the character budget Arvex builds for the model request. The CPU reading tracks the local runner thread and sampled child workers. Worker memory is the resident memory of those child processes. Each reading can be pinned to the agent card and removed from the card or the sidebar.

## Agents on the main graph

Drag the link handle on an agent card onto a project. A project agent such as `python_dev` gets a project-specific instance backed by its original definition. Repeating the drop reuses the same instance. Open the project to use that instance in the project's working directory.

Main-graph chat can use other placed agents as templates. A portable agent can ask a peer a question or assign a focused task through its `ask_<name>` tool, subject to approval. Each call creates a fresh worker and returns its reply to the caller. A native template used this way contributes its instructions. Native agents use their subagent controls to launch workers, send follow-up messages, and collect replies. For existing native agents, check **Configuration → Parallel subagents** to enable delegation.
