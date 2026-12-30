const crypto = require("node:crypto");
const fs = require("node:fs/promises");
const path = require("node:path");

const digest = value => crypto.createHash("sha256").update(value).digest("hex");

async function workspacePath(root, relative) {
  if (typeof relative !== "string" || !relative || path.isAbsolute(relative) ||
      relative.split(/[\\/]/).some(part => part === ".." || [".git", ".arvex", "node_modules", ".venv", "dist", "build", "__pycache__"].includes(part))) {
    throw new Error("Choose a workspace-relative project file.");
  }
  const real = await fs.realpath(root);
  let current = real;
  for (const part of relative.split(path.sep)) {
    current = path.join(current, part);
    try {
      if ((await fs.lstat(current)).isSymbolicLink()) throw new Error("Symbolic links cannot be edited.");
    } catch (error) {
      if (error.code !== "ENOENT") throw error;
    }
  }
  if (current === real) throw new Error("Choose a project file.");
  return current;
}

async function currentText(file) {
  try {
    const stat = await fs.stat(file);
    if (!stat.isFile() || stat.size > 256000) throw new Error("Choose a text file below 256 KB.");
    return new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(await fs.readFile(file));
  } catch (error) {
    if (error.code === "ENOENT") return null;
    throw error;
  }
}

async function prepareEdit(root, args) {
  const { path: relative, base, old, new: replacement } = args;
  const file = await workspacePath(root, relative);
  const before = await currentText(file);
  if (before === null) {
    if (base || old) throw new Error("The new file proposal has an existing-file base.");
    return { file, relative, before, after: replacement };
  }
  if (digest(before) !== base || !old || before.split(old).length !== 2) {
    throw new Error("The file changed or the excerpt is ambiguous. Ask Arvexer to read it again.");
  }
  const at = before.indexOf(old);
  return { file, relative, before, after: before.slice(0, at) + replacement + before.slice(at + old.length) };
}

module.exports = { workspacePath, currentText, prepareEdit, digest };
