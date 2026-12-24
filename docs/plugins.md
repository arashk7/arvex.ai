# Arvex plugin API 1

Create a package with `arvex create plugin --name source_ranker`. `plugin.json` declares its matching `id` and `name`, semantic `version`, `api_version`, `capabilities`, `entry_points`, `dependencies`, `permissions`, and any `tools` schemas. `pyproject.toml` and `src/<package>/` use the conventional Python source layout. Each entry point names a synchronous top-level function as `package.module:function`.

The loader reads and validates the manifest without importing code in the host process. Installing registers a snapshot of the package. `arvex plugin enable NAME --agent AGENT --version VERSION --settings PATH` pins an installed version and stores the settings object in the agent manifest. Plugin enablement also works from the workbench. Changing settings takes effect on the next run.

## Hook contracts

The worker passes a single JSON object with `api_version`, `stage`, `settings`, and `payload`. Type definitions live in `arvex.plugin`; the wire format only requires Python’s standard library. The isolated runner returns bounded JSON. Active tool and hook names appear in run traces.

| Capability | Payload | Result |
| --- | --- | --- |
| `before_run`, `after_run` | Channel and run status where applicable | JSON acknowledgement |
| `harness` | Core model-call and context ceilings | `max_model_calls` and `context_limit` integers. The core only accepts tighter limits |
| `input`, `output`, `tool_action` | Message, answer, or structured operation with path and content | `{"decision":"allow"}`, `{"decision":"deny"}`, or `{"decision":"approve"}` |
| `context` | Current message | Up to 4,000 characters, included as quoted evidence |
| `retrieve` | Query | Up to ten `source` and `text` passage objects per plugin |
| `rerank` | Query and passages | Distinct zero-based passage indices in the desired order |
| `route` | Current message and available model tiers | A permitted tier or `null`. A fixed Model selection or cost cap takes precedence |
| `tool` | Tool name and schema-validated `arguments` | JSON value returned as a tool observation |
| `observe` | Channel, model-call count, and estimated usage cost | JSON acknowledgement |
| `evaluate` | Evaluation case and answer | Boolean pass or fail |

A single package can implement multiple hooks. Each invocation gets a fresh worker and receives the relevant inputs explicitly. Use agent memory and approved host runtime features for durable storage. Hook failures fail the relevant step or run, with bounded diagnostic messages. Python exceptions are kept inside the worker. The core controls inference, cancellation, limits, and all host action dispatch. A plugin can request approval before a tool action and cannot use its return value to increase permissions.

## Isolation and dependencies

Linux workers use Bubblewrap, the system Python, and libseccomp. They mount installed plugin resources and system libraries read-only, start with a cleared environment, isolate process and network namespaces, and apply syscall and resource limits before importing plugin code. A worker lacks the agent workspace, provider credentials, and runtime databases. Worker startup fails closed if the isolation prerequisites are unavailable. The Docker sandbox for agent tools is configured separately.

Manifest permissions are explicit boolean requests for `filesystem`, `network`, `subprocess`, and `external_actions`. API 1 supports data-only activation with all four set to `false`. A package that requests ambient permissions can be inspected but cannot be activated. Put read-only supporting resources under `src/` and supply inputs through the API. Package dependencies may be bundled as pure-Python `*-none-any.whl` files under `vendor/` and listed by filename in `dependencies`. The installer performs no network dependency resolution and runs no host build code.

Keep secrets out of plugin settings. Agent `secret_refs` supports `{"openai_api_key":"env:YOUR_KEY_VARIABLE"}`. The provider resolves it at runtime, and the value is excluded from plugin inputs and workbench settings responses.

## Extension coverage

The reference runtime includes SQLite lexical and vector retrieval, a replay-protected model loop, persistent preflight approvals, tools, structured traces, and deterministic eval fixtures. Plugins can add retrieval, reranking, guards, routing suggestions, context, and evaluation logic. Full replacement harnesses, automatic retries across state-changing effects, workflow branch schedulers, cross-workspace handoffs, and delegated ambient permissions would require additional runtime protocols.
