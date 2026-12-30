# Arvex workspace and installation

`arvex agent create --name NAME` creates a portable agent definition in the current directory. Use `--instruction` or `--instruction-file` for custom instructions, `--model` for an OpenAI model ID, `--category` for the library group, and `--max-steps` for the turn limit. An interactive terminal can prompt for a name. Defaults supply the instructions, model, category, and step limit.

`arvex agent install` copies the current definition, its Python tools, and its knowledge documents into the active Arvex registry. The library indexes the installed copy. Source changes can be installed with `--upgrade` or `--replace`. Use `arvex registry` to see the registry location.

## Open a workspace

Run `arvex gui` inside a workspace to open Constellation. Its project and agent nodes include portable placements from `arvex.json`. Select a portable agent to change its connection or open its editor.

- Use **New project** to create a project folder. Use `arvex canvas project NAME --existing` to attach an existing workspace subfolder with portable-agent connections. Click the project card to open Project Editor.
- Drag a definition from **Agent library** to place it or use its add button. The library includes installed agents and compatible source definitions in the workspace or its immediate subdirectories.
- Drag a portable agent’s link handle onto a compatible project card or manage the connection in **Properties**.
- Move a placed node to save its position. Choose **Open Agent Studio** from the agent’s actions menu. Editing a portable agent updates the shared definition.

The first project or agent placement creates `arvex.json`. It stores project IDs, placed agent references, and positions. Local references are relative to the workspace. Installed references resolve through the registry and remain tied to the same stable agent ID across upgrades. Agent code and settings are stored in the definition folders.

Use `arvex gui NAME` to open an installed agent’s editor directly. The terminal runs one agent with `arvex run NAME`; canvas placements and projects organize definitions and workspace tasks.

```sh
arvex canvas project my-app --existing
arvex canvas place local:reviewer --project my-app --x 260
arvex canvas project another-project
arvex canvas list
arvex canvas connect reviewer another-project
arvex canvas use-project reviewer another-project
arvex canvas disconnect reviewer my-app
```

An agent can have multiple connections. **Working project** selects the folder used for a run. Omit the project argument from `arvex canvas disconnect AGENT` to remove every connection. Use a node ID from `arvex canvas list` when multiple nodes share a display name.

[Agent Editor guide](agent-studio.md)
