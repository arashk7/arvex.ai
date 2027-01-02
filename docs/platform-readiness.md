# Arvex platform readiness plan

Arvex provides a local runtime and a workbench for building and operating agents. Each supported extension point needs a runnable starter, a documented contract, and a way to test and install a builder’s implementation.

## Delivery order

1. **Extension authoring.** Start with `arvex tool create` for schema 2 agents. Complete the same create, edit, validate, and install journey for tools, skills, loop nodes, workflow nodes, and supported plugin hooks in the workbench. Publish the input, output, settings, and permissions contract for each extension point. Show which run modes support it.
2. **Testing and provider checks.** Let builders run an individual component with fixture inputs and inspect its output and errors. Add repeatable checks for approvals, context limits, and tool failures. Provide an opt-in smoke test for the configured live provider and model.
3. **Portable releases.** Validate the full agent and its dependencies before installation. Record exact dependency versions and external requirements. Verify installation into a clean registry, upgrades, and rollback.
4. **Unattended operation.** Add durable schedules and run history with timezone handling, explicit overlap behavior, and cancellation. Verify restart recovery and prevent replay of actions that may already have taken effect.

## Delivered so far

- Schema 2 tools can be scaffolded with `arvex tool create` or from **Create a Python tool** in Agent Studio. Both paths register the starter with review required by default.
- `arvex tool check TOOL FIXTURE.json` validates a saved argument fixture against the registered tool’s schema. `arvex tool test TOOL FIXTURE.json --workspace DIR` exercises the actual tool and its approval policy without a live model.

- Project skills have a guided Markdown starter. Portable project agents have a plugin draft editor with saved-source validation, fixture execution, and installation. The CLI exposes the same plugin starters and isolated fixture runner.
- Loop and workflow nodes can run typed fixtures. The live provider probe is opt-in. Workflow preflight reports resolved dependencies, and installed agent versions can be reactivated after validation.
- Daily local workflow schedules have timezone-aware due times, a durable occurrence ledger, pause/resume and cancellation, and explicit handling of interrupted runs.

See the [extension authoring guide](extension-authoring.md) for the runtime support matrix and commands.

## Acceptance projects

| Scenario | What the platform must support |
| --- | --- |
| Coding | A builder registers a workspace tool, tests it on a fixture repository, approves a write, and inspects the actual result. |
| Scheduling | A builder schedules a workflow across a timezone change, sees its run history, and can disable or cancel it. |
| Research | A builder plugs in a retrieval tool and verifies that the output identifies sources and handles unavailable sources. |
| Assistance | A builder exposes selected Properties, runs a conversation with bounded context, and controls which tools need review. |
| Management | A builder connects several agents in a workflow, reviews a proposed action, and resumes the run from its checkpoint. |

For each project, start from a shipped template (`arvex agent templates`), replace at least one piece with builder-authored code, validate its behavior, then install and run it from a clean workspace.

## Build an agent for long-running projects

1. Keep **Retain conversation memory** enabled. In Agent Studio’s **Context capacity**, allocate space to both **Conversation** and **Memory recall**. Conversation holds recent exchanges. Memory recall retrieves archived decisions and the running recap after automatic compaction or `/compact`.
2. Give the agent workspace tools to read and update a project checkpoint, such as `PROJECT_STATE.md`. Keep writes reviewable. Add these instructions to the agent:

   > Before resuming a project, read its checkpoint and verify the referenced files. After completing a milestone, update the checkpoint with the current objective, agreed constraints, decisions and their rationale, completed work and verification, blockers, and the next concrete action. Keep original requirements and evidence at their source and reference them by file path or decision ID.

3. Use a Workflow with explicit checkpoints and approval nodes for actions that span several stages or require human review. Keep the project checkpoint in the workspace so a new conversation can pick up the work. [Workflow guide](workflows.md)

To check a custom agent, record a decision with a unique ID, discuss several unrelated details, run `/compact`, then reopen the agent. Ask it to retrieve the decision and resume from the checkpoint. Verify the decision, working folder, and next action before permitting a write.

## Acceptance evidence and release limits

- Coding and management fixtures install builder-authored packages in clean registries and verify a guarded write and an approval checkpoint without replay.
- Research fixtures exercise source-tagged retrieval in the isolated worker. The workbench authoring flow supports creating, fixture-testing, and installing that starter.
- Assistance fixtures verify the agent author can expose model controls and block updates to hidden properties.
- The long-project fixture fills a small Conversation volume, archives turns across 22 additional discussions, and runs `/compact`. A fresh process then recovers an early release decision and reads the saved project checkpoint through the installed agent’s tool. The fixture uses a deterministic provider.
- Scheduling fixtures cover daylight-saving gaps and folds, restarting without duplicate execution, paused-run overlap, and approval cancellation.

These checks cover the local platform. Live provider verification is an explicit command. Scheduling requires the local worker or an external timer. The current schedule cadence is once per local day. A cancellation takes effect at a workflow boundary after any in-flight call finishes.
