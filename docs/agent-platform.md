# Arvex agent workbench

The project constellation shows agents, subagents, and remote clients. Open an
agent’s actions menu or right-click its node and choose **Workflow**. The project
canvas zooms into the node and shows its workflow. The **Open workflow** button
in the agent panel opens the same view. Use the back arrow next to
**Project** to return to the same canvas position. Reopen the workflow to
continue editing your draft.

## Design a workflow

The large **Agent** node shows the ports for its inputs, tools, and outputs.
Drag a component from the palette onto the canvas, then drag between its
connector and a compatible Agent port. You can also drop a palette item
directly onto an Agent port to place and connect it together. Click either
connector and then its counterpart to make the same connection with a
keyboard or touch device.

| Port | Connections | Components |
| --- | --- | --- |
| Triggers | At least one | Chat, Telegram |
| Model | One required | Model tier and workflow instructions |
| Harness | One optional | Model-call, context, and turn limits |
| Context | Multiple | Memory, Skills, custom instruction blocks |
| Policy | Multiple | Tool guardrails and Human review |
| Reply | One required | Reply to the originating channel |
| Tools | Multiple | Files, Terminal, MCP tools |
| Orchestration | Multiple | Planning and Subagents |
| Run checks & tracing | Multiple | Routing checks and Tracing |

Select a component to change its settings, connect it, or remove it. Hold
Shift and press an arrow key to move a focused node. Use **Fit workflow**
to see the whole canvas. **Save workflow** applies the graph to subsequent
turns. Previous workflows open in the Agent layout with their routes,
capability connections, model settings, and instructions.

Use **Custom component** to name and configure an Instructions, Harness,
Tool guardrails, Human review, or Tracing component. Several instruction
blocks can connect to Context and are appended in the order you add them.
Connecting a new Harness replaces the existing Harness connection. Harness
settings can lower the agent’s limits for model calls, context characters,
and a turn’s cooperative deadline.

Tool components operate within the access granted in **Configuration**.
Tool guardrails can narrow the available Terminal, MCP, and Subagent routes.
Human review applies the **Ask** approval policy to host and external tools.
Isolated sandbox execution follows its sandbox policy. Disconnecting Memory
removes past turns and recalled excerpts from future model context. Chat
continues to save the transcript.

**Checks** saves routing expectations per agent. A check compares a trigger’s
connection and capabilities with your expected settings. Checks run without
calling the model. Connect **Routing checks** to enforce the saved checks for
the current trigger before each run. **Activity → Run history** shows the trigger, workflow
revision, duration, model-call count, and action status for recent runs.
**Usage and context** shows individual model requests and provider usage.
Run history keeps up to 200 runs per agent for 30 days. The trace view shows
the most recent 20. It records action names, durations, and outcomes without
including arguments or Telegram tokens. Use **Tracing** to control whether
the run records individual tool actions.

## Connect Telegram

1. Open a Telegram chat with BotFather and create a bot.
2. Add Telegram under **Project settings → Channels**. The **Telegram** tab appears for agents with Telegram enabled in **Configuration**.
3. Open the agent’s **Telegram** tab, enter the bot token, and select **Pair bot**.
4. Open the bot’s private chat and send the generated `/pair` command within ten minutes.
5. Send a message to the bot once the workbench shows **listening**.

The workbench listens only for the paired private user and chat. It keeps the
token in Arvex’s private configuration directory. The bot uses Telegram long
polling while the workbench is running. After restarting the workbench, use
**Start Telegram** to resume a paired bot. Stop the worker before changing
its pairing or editing agent configuration. Telegram uses the same connected
workflow capabilities, configured tool permissions, and sandbox as workbench
chat. For example, connect **Files** and **Terminal** to the Agent’s **Tools** port, enable
write and terminal access in **Configuration**, and ask the bot to create and
run a Python program. When a tool needs approval, review its request in your
paired chat and choose **Allow once** or **Deny**.
[Telegram Bot API](https://core.telegram.org/bots/api#inlinekeyboardbutton)

## Build order

| Order | Capability | Arvex implementation |
| --- | --- | --- |
| 1 | Harness | Reuse the model/tool loop, context budget, cancellation, and durable action receipts. |
| 2 | Orchestration | Keep planning and subagents. Run the saved workflow through typed Agent ports. |
| 3 | Guardrails and human review | Use per-operation permissions and the existing approval UI. |
| 4 | Telegram | Reuse the Bot API worker. Pair and manage its lifecycle in the per-agent workbench. |
| 5 | Evals | Save deterministic routing checks. Use the existing benchmark for model and task-level behavior. |
| 6 | Tracing and observability | Correlate trigger, workflow revision, model usage, and action outcomes in Activity. |
| Deferred | Knowledge graph | Use SQLite recall and vector search for conversation memory. Add entity and relationship storage when workflows need to query those relationships. |

The editor currently describes one model-driven turn per trigger. Conditional
routing, multi-model pipelines, and resumable scheduled runs need separate
execution semantics before adding them to the palette.
