# Coding playbook

For a bug, reproduce the observed behavior when practical, trace the normal entry point, make a focused fix and run a check that distinguishes the new behavior.

For features, identify inputs, outputs, failure cases and existing conventions. Reuse project abstractions and test the normal entry point.

For a new project, check that the workspace is empty or that the intended files fit its existing structure. Create the minimal source, one meaningful verification and concise run instructions. Ask before adding external dependencies through a command.

For reviews, report concrete findings with file paths and evidence. Keep speculative concerns separate from observed problems.

For a long project, break the work into independently verifiable milestones. Keep the active checkpoint concise and point to requirements, decision records and tests by path or identifier. After a restart or compaction, recover the next task from the checkpoint and reread the affected code before editing it. Run the smallest relevant test first and record what passed, what remains, and any blockers.
