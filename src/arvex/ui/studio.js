import { byId, text } from "/api.js";

const colors = { history: "#6577f2", recall: "#ac70dc", knowledge: "#43ae9c" };
const minimum = 250;
const digits = (number) => number.toLocaleString();
const total = (volumes) => volumes.reduce((sum, volume) => sum + volume.size, 0);
let settings;
let context;

function action(label, callback) {
  const button = text("button", label);
  button.type = "button";
  button.className = "quiet";
  button.addEventListener("click", callback);
  return button;
}

function numberField(label, value, min, max, callback) {
  const field = text("label", label);
  const input = document.createElement("input");
  input.type = "number";
  input.min = min;
  input.max = max;
  input.step = "1";
  input.value = value;
  input.addEventListener("change", () => {
    if (!input.validity.valid || !Number.isInteger(input.valueAsNumber)) input.value = value;
    else callback(input.valueAsNumber);
  });
  field.append(input);
  return field;
}

function layout() {
  return context || settings.context_default;
}

function updateContext(next) {
  context = next;
  renderContext();
}

function resizeCapacity(capacity) {
  const volumes = layout().volumes;
  const allocated = total(volumes);
  const budget = capacity - settings.context_reserve;
  if (allocated <= budget) {
    updateContext({ capacity, volumes });
    return;
  }
  const floor = minimum * volumes.length;
  const ratio = (budget - floor) / (allocated - floor);
  updateContext({ capacity, volumes: volumes.map(({ kind, size }) => ({ kind, size: minimum + Math.floor((size - minimum) * ratio) })) });
}

function resizeVolume(kind, size) {
  const { capacity, volumes } = layout();
  updateContext({ capacity, volumes: volumes.map((volume) => volume.kind === kind ? { kind, size } : volume) });
}

function renderContext() {
  const root = byId("context-editor");
  const { capacity, volumes } = layout();
  const allocated = total(volumes);
  const available = capacity - settings.context_reserve - allocated;
  const disk = document.createElement("div");
  disk.className = "capacity-disk";
  disk.setAttribute("aria-label", "Context allocation disk");
  const center = document.createElement("div");
  center.className = "capacity-center";
  center.append(text("strong", digits(capacity)), text("small", "Characters"));
  disk.append(center);
  const segments = [];
  let angle = 0;
  for (const volume of volumes) {
    const start = angle;
    angle += volume.size / capacity * 360;
    segments.push(`${colors[volume.kind]} ${start}deg ${angle}deg`);
    const grip = action("", () => {});
    grip.className = "disk-grip";
    const name = settings.context_sources[volume.kind].label;
    grip.setAttribute("aria-label", "Resize " + name + " on disk");
    grip.title = "Resize " + name;
    grip.style.setProperty("--angle", angle + "deg");
    grip.style.setProperty("--volume", colors[volume.kind]);
    const maximum = volume.size + available;
    let drag;
    const bearing = (event, box) => Math.atan2(event.clientX - box.left - box.width / 2, box.top + box.height / 2 - event.clientY);
    grip.addEventListener("pointerdown", (event) => {
      if (event.button !== 0) return;
      const box = disk.getBoundingClientRect();
      drag = { box, last: bearing(event, box), size: volume.size };
      grip.setPointerCapture(event.pointerId);
    });
    grip.addEventListener("pointermove", (event) => {
      if (!drag) return;
      const currentAngle = bearing(event, drag.box);
      const turn = Math.atan2(Math.sin(currentAngle - drag.last), Math.cos(currentAngle - drag.last));
      drag.last = currentAngle;
      drag.size = Math.min(maximum, Math.max(minimum, drag.size + turn / (Math.PI * 2) * capacity));
      grip.style.setProperty("--angle", angle + (drag.size - volume.size) / capacity * 360 + "deg");
      center.lastChild.textContent = digits(Math.round(drag.size)) + " allotted";
    });
    grip.addEventListener("pointerup", () => { if (drag) resizeVolume(volume.kind, Math.round(drag.size)); });
    grip.addEventListener("pointercancel", renderContext);
    grip.addEventListener("keydown", (event) => {
      if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key)) return;
      event.preventDefault();
      const direction = ["ArrowRight", "ArrowUp"].includes(event.key) ? 250 : -250;
      resizeVolume(volume.kind, Math.min(maximum, Math.max(minimum, volume.size + direction)));
      root.querySelectorAll(".disk-grip")[volumes.indexOf(volume)]?.focus();
    });
    disk.append(grip);
  }
  segments.push(`var(--line) ${angle}deg 360deg`);
  if (segments.length > 1) disk.style.backgroundImage = "conic-gradient(" + segments.join(", ") + ")";
  const capacities = document.createElement("div");
  capacities.className = "studio-fields";
  capacities.append(disk, numberField("Total capacity", capacity, 16000, 256000, resizeCapacity),
    text("p", digits(capacity - allocated) + " characters reserved for required context."));
  const list = document.createElement("div");
  list.className = "volume-list";
  for (const item of volumes) {
    const detail = settings.context_sources[item.kind];
    const row = document.createElement("section");
    row.className = "volume-row";
    row.style.borderLeftColor = colors[item.kind];
    const remove = action("Remove", () => updateContext({ capacity, volumes: volumes.filter(({ kind }) => kind !== item.kind) }));
    remove.setAttribute("aria-label", "Remove " + detail.label + " volume");
    row.append(numberField(detail.label + " characters", item.size, minimum, available + item.size,
      (size) => resizeVolume(item.kind, size)), remove);
    list.append(row);
  }
  const addable = Object.keys(settings.context_sources).filter((kind) => !volumes.some((volume) => volume.kind === kind));
  if (addable.length) {
    const select = document.createElement("select");
    select.setAttribute("aria-label", "Source to add");
    for (const kind of addable) {
      const entry = text("option", settings.context_sources[kind].label);
      entry.value = kind;
      select.append(entry);
    }
    const add = action("Add volume", () => updateContext({ capacity, volumes: [...volumes, { kind: select.value, size: Math.min(available, 4000) }] }));
    add.disabled = available < minimum;
    const tools = document.createElement("div");
    tools.className = "volume-row";
    tools.append(select, add);
    list.append(tools);
  }
  list.append(action("Use automatic allocation", () => { context = null; renderContext(); }));
  root.replaceChildren(capacities, list);
}

export function renderStudio(next) {
  settings = next;
  context = next.context_layout;
  renderContext();
}

export function studioChanges() {
  return { evaluations: cases, context_layout: context };
}

let cases = [];
let savedCases = [];
let useCase;

export function renderEvaluations(initial, runCase) {
  savedCases = initial;
  cases = structuredClone(initial);
  useCase = runCase;
  drawCases();
}

function drawCases() {
  const editor = byId("eval-cases");
  editor.replaceChildren();
  for (const [index, item] of cases.entries()) {
    const row = document.createElement("fieldset");
    row.className = "studio-fields";
    row.append(text("legend", "Case " + (index + 1)));
    for (const [key, label, max] of [["name", "Name", 80], ["message", "Prompt", 4000], ["contains", "Expected text", 1000]]) {
      const field = text("label", label);
      const input = document.createElement(key === "message" ? "textarea" : "input");
      input.value = item[key];
      input.required = true;
      input.maxLength = max;
      input.addEventListener("input", () => {
        item[key] = input.value;
        run.disabled = !savedCases.some((saved) => JSON.stringify(saved) === JSON.stringify(item));
      });
      field.append(input);
      row.append(field);
    }
    const group = document.createElement("div");
    group.className = "actions";
    const run = action("Run saved case", () => useCase(item.name));
    run.disabled = !savedCases.some((saved) => JSON.stringify(saved) === JSON.stringify(item));
    group.append(run, action("Remove case", () => { cases.splice(index, 1); drawCases(); }));
    row.append(group);
    editor.append(row);
  }
  editor.append(action("Add evaluation case", () => {
    if (cases.length < 24) { cases.push({ name: "", message: "", contains: "" }); drawCases(); }
  }));
}

export async function openKnowledge(request, selected = null, editing = false) {
  const root = byId("knowledge-editor");
  const status = text("p", "Loading documents…");
  status.setAttribute("role", "status");
  root.replaceChildren(status);
  try {
    const data = await request("/api/knowledge");
    const list = document.createElement("div");
    list.className = "actions";
    list.append(action("New document", () => openKnowledge(request, "", true)));
    for (const item of data.documents) list.append(action(item.name, () => openKnowledge(request, item.name)));
    const pane = document.createElement("div");
    pane.className = "studio-fields";
    root.replaceChildren(list, pane, status);
    status.textContent = "";
    if (!selected && !editing) {
      if (!data.documents.length) pane.append(text("p", "No documents"));
      return;
    }
    const documentData = selected ? await request("/api/knowledge?name=" + encodeURIComponent(selected)) : { text: "", revision: null };
    if (!editing) {
      pane.append(text("pre", documentData.text));
      if (documentData.revision) pane.append(action("Edit document", () => openKnowledge(request, selected, true)));
      return;
    }
    const form = document.createElement("form");
    const label = text("label", "File name");
    const name = document.createElement("input");
    name.value = selected;
    name.required = true;
    name.maxLength = 120;
    name.readOnly = Boolean(selected);
    label.append(name);
    const content = text("label", "Document text");
    const body = document.createElement("textarea");
    body.rows = 7;
    body.maxLength = 12000;
    body.value = documentData.text;
    content.append(body);
    const save = text("button", "Save document");
    save.type = "submit";
    form.append(label, content, save);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      save.disabled = true;
      try {
        const updated = await request("/api/knowledge", { name: name.value.trim(), text: body.value, revision: documentData.revision });
        await openKnowledge(request, updated.name);
      } catch (error) {
        status.textContent = error.message;
        save.disabled = false;
      }
    });
    pane.append(form);
  } catch (error) { status.textContent = error.message; }
}
