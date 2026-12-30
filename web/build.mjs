import { copyFile, mkdir, writeFile, readFile } from "node:fs/promises";

const lock = JSON.parse(await readFile(new URL("package-lock.json", import.meta.url), "utf8"));
const permittedLicenses = new Set(["MIT", "ISC", "BSD-3-Clause", "Apache-2.0"]);
for (const [name, dependency] of Object.entries(lock.packages)) {
  if (name && !permittedLicenses.has(dependency.license)) {
    throw new Error(`Review the license for ${name}: ${dependency.license || "missing license metadata"}`);
  }
}

const output = new URL("../src/arvex_server/gui_assets/", import.meta.url);
await mkdir(output, { recursive: true });
await copyFile(new URL("../media/arvex_icons/arvex_dark_icon.png", import.meta.url), new URL("arvex.png", output));
await copyFile(new URL("index.html", import.meta.url), new URL("index.html", output));
await copyFile(new URL("node_modules/@xyflow/react/dist/style.css", import.meta.url), new URL("workflow-flow.css", output));

const packages = [
  "react", "react-dom", "scheduler", "lucide-react", "tailwindcss", "@xyflow/react", "@xyflow/system",
  "zustand", "use-sync-external-store", "classcat", "d3-color", "d3-dispatch", "d3-drag", "d3-ease",
  "d3-interpolate", "d3-selection", "d3-timer", "d3-transition", "d3-zoom",
  "@codemirror/autocomplete", "@codemirror/commands", "@codemirror/lang-python", "@codemirror/language",
  "@codemirror/state", "@codemirror/streamparser", "@codemirror/view", "@lezer/common", "@lezer/highlight",
  "@lezer/lr", "@lezer/python", "@marijn/find-cluster-break", "crelt", "style-mod", "w3c-keyname",
];
const licenses = await Promise.all(packages.map(async (name) => {
  const file = name === "classcat" ? "LICENSE.md" : "LICENSE";
  const license = await readFile(new URL(`node_modules/${name}/${file}`, import.meta.url), "utf8");
  return `${name}\n${license.trim()}`;
}));
await writeFile(new URL("THIRD_PARTY_LICENSES.txt", output), licenses.join("\n\n"));
