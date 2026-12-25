# Portable Arvex agent versus Codex

On December 24, 2026, a portable Arvex sample agent and Codex CLI `0.179.0-alpha.5.1` each ran three tasks on fresh copies of the same fixtures, with `gpt-6.2-sol` and a 180-second ceiling per run. Both received the same prompt and requested file scope. An independent offline container checked the outputs on unseen inputs.

| Metric | Arvex | Codex |
| --- | ---: | ---: |
| Inventory repair | 22.89 s, pass | 28.28 s, pass |
| CSV report | 46.23 s, pass | 63.53 s, pass |
| Five Python programs | 43.59 s, pass | 56.60 s, pass |
| Inventory repair, repeat on the final runtime | 17.07 s, pass | 22.75 s, pass |
| Total elapsed time | 129.78 s | 171.16 s |
| Reliability on the fixture set | 4 of 4 verified | 4 of 4 verified |
| Focus measured by edits outside requested files | 0 | 0 |
| Provider-reported tokens | 66,499 | 529,475 |

Arvex’s total elapsed time was about 24% lower in these trials. Tokens reflect what each adapter reported, including its own session context, caching behavior, and worker accounting. The figures describe usage as reported by each adapter. Arvex used an offline rootless Docker tool workspace and Codex used its workspace-write sandbox. The same independent verifier graded both. The results describe three fixtures and four paired trials.

To reproduce, use the existing benchmark runner with an Arvex provider configuration and signed-in Codex CLI. The runner scaffolds the sample Arvex agent in the temporary project and enables just the file and terminal capabilities used by the task. [Benchmark setup](README.md)
