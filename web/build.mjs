import { copyFile, mkdir, writeFile, readFile } from "node:fs/promises";

const output = new URL("../src/arvex_server/gui_assets/", import.meta.url);
await mkdir(output, { recursive: true });
await copyFile(new URL("index.html", import.meta.url), new URL("index.html", output));

const packages = ["react", "react-dom", "scheduler", "lucide-react", "tailwindcss"];
const licenses = await Promise.all(packages.map(async (name) => {
  const license = await readFile(new URL(`node_modules/${name}/LICENSE`, import.meta.url), "utf8");
  return `${name}\n${license.trim()}`;
}));
await writeFile(new URL("THIRD_PARTY_LICENSES.txt", output), licenses.join("\n\n"));
