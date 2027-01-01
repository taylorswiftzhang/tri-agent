// Test-only AGY callback. All work and replies use fixed sandbox paths.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import {pathToFileURL} from "node:url";

const [src, nonce] = process.argv.slice(2);
const root = fs.realpathSync(process.cwd());
const read = file => fs.readFileSync(file, "utf8");
const project = path.join(root, "project");
const file = name => path.join(project, name);
assert(Number(process.versions.node.split(".")[0]) >= 22, "Node.js 22+ required");
assert.match(path.basename(root), /^tri-agent-e2e-/);
assert.match(nonce, /^[0-9a-f]{32}$/);
assert.equal(read("sandbox"), nonce);
for (const [name, folder] of Object.entries({
  LOCALAPPDATA: "local", HOME: "home", USERPROFILE: "home", APPDATA: "roaming",
  TEMP: "temp", TMP: "temp",
})) {
  const expected = path.join(root, folder);
  assert.equal(process.env[name], expected);
  assert.equal(fs.realpathSync(expected), expected);
}
assert(!process.env.NODE_OPTIONS);
const {targets} = JSON.parse(read("plan.json"));
for (const target of Object.values(targets)) assert.equal(target.cwd, project);
const {start} = await import(pathToFileURL(path.join(src, "receivers/antigravity/receiver.mjs")));

function review(cases) {
  const totals = JSON.parse(read(file("totals.json")));
  assert.equal(totals.length, cases.length);
  assert.equal(read(file("count.txt")), String(cases.length));
  const failures = [];
  for (const [i, row] of cases.entries()) {
    let expected = 0;
    for (const n of row) expected += n;
    if (totals[i] !== expected) failures.push(i + 1);
  }
  return failures.length ? "求和错误的组号 " + failures.join(",") : "数量和逐组求和均正确";
}

async function receive(session, text, assertCurrent) {
  try {
    await assertCurrent();
    assert.equal(session, targets.agy.session);
    const [, id] = text.match(/^【Tri-Agent ([0-9a-f]{10})-agy】/) ?? [];
    assert(id);
    const request = JSON.parse(read(path.join("local/tri-agent/v3/pending", id + ".json")));
    assert.deepEqual(Object.keys(request.workers), ["agy"]);
    const folder = file(".tri-agent/" + id + "-agy");
    assert.equal(fs.realpathSync(folder), folder);
    const reply = path.join(folder, "reply.txt");
    assert.equal(read(path.join(folder, "task.txt")), text);
    assert(text.includes(reply));
    const [, token] = text.match(/首行写 ([a-f0-9]{12})/) ?? [];
    assert(token);
    // Compare the delivered permissions, not just the saved job metadata.
    const scope = JSON.parse(text.match(/\{\s*"可读"[^{}]+\}/u)?.[0]);
    assert.deepEqual(scope["可读"].sort(), ["cases.json", "count.txt", "totals.json"]);
    assert.deepEqual(scope["允许新增或修改"], []);
    const cases = JSON.parse(read(file("cases.json")));
    const answer = review(cases);
    fs.appendFileSync("events.log", "agy " + id + "\n");
    fs.writeFileSync(reply, token + "\n" + answer, {flag: "wx"});
  } catch (error) {
    // Surface failed assertions even though receivers catch host exceptions.
    console.error(error);
    process.exit(1);
  }
}

const stop = await start("agy", receive, () => true);
process.stdin.on("end", () => stop());
process.stdin.resume();
