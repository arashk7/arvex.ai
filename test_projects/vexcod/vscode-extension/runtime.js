const { execFile } = require("node:child_process");
const { X_OK } = require("node:fs").constants;
const fs = require("node:fs/promises");
const path = require("node:path");
const { promisify } = require("node:util");

const execute = promisify(execFile);

function managedRuntime(context) {
  let installation;
  return () => {
    installation ??= install(context).catch(error => {
      installation = undefined;
      throw error;
    });
    return installation;
  };
}

async function install(context) {
  if (process.platform !== "linux" || process.arch !== "x64") {
    throw new Error("This Arvexer build supports Linux x64.");
  }
  const bundled = context.asAbsolutePath("runtime/python/bin/python3.12");
  const storage = path.join(context.globalStorageUri.fsPath, "runtime", context.extension.packageJSON.version);
  try {
    await fs.access(bundled, X_OK);
  } catch (error) {
    if (error.code !== "EACCES") throw new Error("Arvexer's bundled Python is missing. Reinstall Arvexer from its Linux x64 VSIX.");
    await fs.chmod(bundled, 0o755);
  }
  try {
    await execute(bundled, ["-I", "-B", context.asAbsolutePath("provision.py"), storage],
      { cwd: context.extensionPath, timeout: 90000, maxBuffer: 128 * 1024 });
  } catch (error) {
    throw new Error("Arvexer could not set up its bundled Arvex runtime. See the Arvexer output channel for details.", { cause: error });
  }
  return path.join(storage, ".venv", "bin", "python");
}

module.exports = { managedRuntime };
