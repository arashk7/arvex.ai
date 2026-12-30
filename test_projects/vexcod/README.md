# Arvexer

Arvexer runs the Vexcod coding agent beside your editor. It can inspect a project, propose a plan, create or edit source files, and run approved project commands. Use **Arvexer: Open Project Folder** to open an empty folder for a new project or to select an existing repository.

## Install

1. In VS Code on Linux x64, choose **Extensions → Install from VSIX** and select `dist/arvexer-0.1.7-linux-x64.vsix`.
2. Open a trusted local folder and run **Arvexer: Open Coding Workspace**. On activation, Vexcod sets up a private `.venv` in its VS Code extension storage using the Python, Arvex, and dependencies included in the VSIX. Setup and offline demo chat work without network access or an existing Python installation.
3. Vexcod starts in **Offline demo** mode. For live coding, run **Arvexer: Configure OpenAI API Key** in the VS Code Command Palette, then choose **Configured model** in Vexcod. VS Code stores the key in its secret storage. A saved Arvex ChatGPT connection or an OpenAI API key in VS Code’s environment also works. A model ID in Vexcod overrides the connection’s default.

The bundled agent is the `vexcod/` definition in this folder. To install it for CLI use, run `arvex agent install` from that directory. The default Workflow performs read-only coding review. VS Code uses the Agent Loop for its Plan and Review edits modes.

## Edit Vexcod in Arvex

From the repository root, run:

```sh
cd test_projects/vexcod
arvex gui
```

Constellation connects **vexcod** to **Vexcod VS Code extension**, whose project files are in `vscode-extension/`. Select the project to open Project Editor. Select the agent for **Properties**, **Chat**, and **Profiler**. Choose **Open Agent Studio** from the sidebar or the card’s actions menu to edit the local definition in `vexcod/`, including its instructions, Agent Loop, and Workflow. Chat and workflow runs use the connected project folder.

Drag the agent card to move it. Drag its link handle onto each project you want to connect. In **Properties**, add or disconnect individual projects and choose the **Working project** for Chat and Workflow runs. Connecting another project keeps the current working project selected. The terminal uses the same canvas file:

```sh
arvex canvas list
arvex canvas connect vexcod 'Vexcod VS Code extension'
arvex canvas use-project vexcod 'Vexcod VS Code extension'
arvex canvas disconnect vexcod 'Vexcod VS Code extension'
```

Rebuild and reinstall the VSIX to distribute the current agent definition. For local iteration without rebuilding after each agent edit, set **Arvexer: Agent Path** in VS Code user settings to the absolute path of this checkout’s `test_projects/vexcod/vexcod` directory. In either case, extension turns work in the trusted folder you open in VS Code.

## Everyday workflow

The model button beside the composer selects a configured Arvex tier, a custom model ID, the agent default, or offline demo. The permissions button controls whether edits and commands prompt for approval. Each new chat window starts with **Ask for approval**. **Allow workspace edits** applies edits from the bundled agent after checking the file and its open editor. **Allow enabled tools** also approves command requests. Plan mode retains its read-only tool set.

- **Plan** reads files and returns a proposed approach. Then switch to **Review edits** and ask Vexcod to implement it in the same conversation.
- Type `@` to find and attach a workspace file, use **Arvexer: Attach Selection to Chat** from the editor, or enable automatic selection context in settings.
- Inspect an edit with **Open diff** and approve or deny it. For an approved edit, **Workspace edits** shows its diff and offers per-file undo during that editor session. Vexcod checks for intervening file changes before undoing.
- Run commands through an explicit approval or open the workspace terminal. Use **Stop** to interrupt the running turn. Open an older conversation from the conversation selector.
- The meter above the chat input shows how much of Arvex’s context budget the latest model step used. Hover to see the character counts. The active-subagent counter shows when Vexcod’s coding reviewer is running.
- Vexcod compacts older context near the configured limit. Send `/compact` to compact the current conversation and keep its transcript.

### Long coding projects

For work that spans sessions, ask Vexcod to keep a `PROJECT_STATE.md` checkpoint. Review its diff like any other change. A checkpoint should identify the current objective, key decisions and constraints, files and checks already verified, blockers, and the next action. Vexcod loads a bounded excerpt from this file when you reopen the project, even in a new conversation. Reopen an existing conversation to also bring back its archived discussion.

Send up to 12,000 characters in a prompt, or attach a requirements document. Vexcod feeds bounded file excerpts and the checkpoint into each turn as reference data. Approved tool commands can run for up to 25 seconds. Use the VS Code terminal for builds and suites that take longer.

### Delegate a code review

In **Review edits** mode, ask Vexcod to delegate a focused review and include the relevant files. Vexcod creates a fresh instance of the bundled `vexcod-reviewer` agent. The reviewer can read files in the open workspace. Its findings return to Vexcod, which handles any edits and commands through the existing approvals.

Vexcod runs one reviewer at a time and allows up to three launches in a turn. In offline demo, `/tool review_project {"task":"Review the parser in src/parser.py"}` exercises the delegation and counter. A configured model is needed for an actual code review.

Offline demo smoke check in an empty workspace, in **Review edits** mode:

```text
/tool replace_text {"path":"hello.txt","base":"","old":"","new":"Hello from Vexcod\n"}
```

Open the proposed diff, approve it, verify the file, then choose **Undo edit**.

## Scope of the Claude Code comparison

Reviewed the documented editor flows for chat context, model and permission modes, edit review, checkpoints, conversation management, background tasks, MCP, plugins, and account usage. [Claude Code’s VS Code guide](https://code.claude.com/docs/en/vs-code-guide)

Vexcod implements local chat, explicit file and selection context, editable model ID, read-only planning, per-edit and command approvals, native diffs, and workspace-local saved conversations. Its undo applies to individual edits made in the current editor session. The Python bridge targets local Linux workspaces.

Claude cloud sessions, account and usage UI, extension-hosted MCP and plugins, voice and browser control, parallel background tasks, conversation-wide checkpoints, and specialized notebook or PR interfaces are outside this build. You can still run ordinary project commands with explicit approval.

## Build the VSIX

On a Linux x64 build machine with Python, uv, and npm, run `python3 package-extension.py` from this directory. The script bundles a checksum-pinned Python Build Standalone distribution, an Arvex wheel built from this checkout, and dependencies verified against `uv.lock`. Downloads happen at build time. The resulting platform-specific VSIX includes the Python distribution notices and dependency licenses.
