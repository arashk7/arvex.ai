# Arvex and Codex benchmark

[December 24 portable Agent Studio comparison](studio-comparison.md)

Run both agents on fresh copies of three small Python tasks with the same model
ID and wall-clock limit. An independent verifier checks the resulting files
against inputs the agents never see.

| Case | What the verifier checks |
| --- | --- |
| `repair-inventory` | Repair an existing function while preserving its interface and input data. |
| `csv-report` | Create and run a CLI that aggregates CSV rows using exact decimal arithmetic. Verify the generated report and check how the CLI handles invalid data. |
| `five-programs` | Create five scripts and record their example outputs. Run each script again on unseen inputs. The prompt asks agents with delegation support to start five independent workers. |

## Run locally

Use the project’s Python environment, a signed-in Codex CLI, and an Arvex
OpenAI connection that supports your chosen model. Provision `python:3.12-slim`
in [rootless Docker](../docs/sandbox.md) before running.

```sh
.venv/bin/python benchmarks/compare.py \
  --arvex-config /path/to/project/.arvex \
  --model gpt-6-luna \
  --output /tmp/arvex-codex-benchmark.jsonl
```

Provide a new report path on each run. Use `--case five-programs` to select a
single task or `--agent arvex` to check Arvex on its own. By default each agent
has 180 seconds per task. Arvex uses its local chat engine with up to five
subagents and offline rootless Docker tools. Codex uses an ephemeral
workspace-write session with medium reasoning and tool networking disabled.
Verification runs in separate offline containers.

## Read the results

- **Pass or fail** comes from the independent checks. The report marks quota
  limits as **blocked** and records agent errors and timeouts separately.
- **Seconds** measures the agent run, including tools and model requests.
- **Reported tokens** sums provider-reported input and output tokens. Arvex
  includes workers and records model calls with and without usage data. Codex
  reports tokens from completed turn events. Use these totals for comparisons
  only when their coverage is comparable.
- **Tool and worker activity** helps diagnose delegation and command execution.
  Arvex records workers created and completed. Codex records tool events
  exposed by its CLI. Artifact checks can pass after direct implementation or
  successful delegation, so check the activity alongside the score.

## First pilot

On December 12, 2026, Codex CLI `0.176.0-alpha.10` passed all three tasks
with `gpt-6-luna`. Arvex’s ChatGPT Subscription Sharing connection reached
its usage limit before any tool calls in all three trials.

| Case | Arvex | Codex | Codex time |
| --- | --- | --- | ---: |
| `repair-inventory` | Blocked | Pass | 17.94 s |
| `csv-report` | Blocked | Pass | 34.65 s |
| `five-programs` | Blocked | Pass | 19.02 s |

The Codex event stream showed command execution and no delegation for
`five-programs`. Later that day, the same Arvex connection served requests
again. Arvex passed inventory repair in 17.56 s and CSV reporting in 39.19 s.
After a fix to handle ChatGPT progress messages, Arvex passed `five-programs`
in 50.91 s with all five subagents completing.

## Delegation update

The leader can launch a batch of independent assignments in one model call. A
worker with a single-file grant can finish after a successful write. The
five-program task went from 24 to eight Arvex model calls, with three for the
leader and one for each of the five workers in the final run.

| Case | Arvex prior | Arvex updated | Codex prior | Codex latest |
| --- | ---: | ---: | ---: | ---: |
| Inventory repair | 17.56 s | 20.53 s | 17.94 s | 25.46 s |
| CSV report | 39.19 s | 45.69 s | 34.65 s | 35.56 s |
| Five programs | 50.91 s | 36.53 s | 19.02 s | 21.77 s |

All six trials in the final paired run passed the output checks. On
`five-programs`, Arvex completed five delegated assignments and Codex used
direct execution. In the intermediate run after the batch change, the same
task took 49.46 s for Arvex and 55.32 s for Codex. That intermediate Arvex run
passed inventory repair and encountered an invalid model step on the CSV
task.

This pilot covers core editing, execution and delegation workflows. Use
repeated paired runs to distinguish a reproducible regression from variation
across model responses. [Terminal-Bench](https://hub.harborframework.com/orgs/terminal-bench/datasets/terminal-bench?tab=leaderboard)
offers a broader public comparison for terminal agents.
