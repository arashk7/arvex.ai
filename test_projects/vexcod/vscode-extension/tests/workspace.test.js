const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");
const { digest, prepareEdit, workspacePath } = require("../workspace");

test("diff preparation preserves the exact base and rejects stale or escaping edits", async context => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), "vexcod-test-"));
  context.after(() => fs.rm(root, { recursive: true, force: true }));
  await fs.writeFile(path.join(root, "fixture.txt"), "one\r\ntwo\r\n");
  const args = { path: "fixture.txt", base: digest("one\r\ntwo\r\n"), old: "two", new: "changed" };
  const proposal = await prepareEdit(root, args);
  assert.equal(proposal.after, "one\r\nchanged\r\n");
  assert.equal(await fs.readFile(proposal.file, "utf8"), proposal.before);
  await assert.rejects(prepareEdit(root, { ...args, base: "stale" }), /changed/);
  await assert.rejects(workspacePath(root, "../escape.txt"), /workspace-relative/);
  await fs.symlink(path.join(root, "fixture.txt"), path.join(root, "link.txt"));
  await assert.rejects(workspacePath(root, "link.txt"), /Symbolic links/);
});
