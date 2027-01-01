// Copied into exactly one temporary WorkBuddy package by test_end_to_end.py.
// No model or file tools. Only the real Python delivery path writes project files.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {randomUUID} = require("node:crypto");
const {createInterface} = require("node:readline");

const nonce = "__TRI_AGENT_NONCE__";
assert.match(nonce, /^[0-9a-f]{32}$/);
const root = path.dirname(process.env.LOCALAPPDATA);
assert.match(path.basename(root), /^tri-agent-e2e-/);
assert.equal(fs.realpathSync(root), root);
const local = name => path.join(root, name);
const read = name => fs.readFileSync(local(name), "utf8");
assert.equal(read("sandbox"), nonce);
const entry = local("local/tri-agent/runtimes/workbuddy-code-2.192.0/node_modules/@tencent-ai/codebuddy-code/bin/codebuddy");
assert.equal(fs.realpathSync(__filename), entry);
assert.equal(process.env.LOCALAPPDATA, local("local"));
assert.equal(process.env.USERPROFILE, local("home"));
assert(!process.env.NODE_OPTIONS);
assert(!Object.keys(process.env).some(key => /(?:API_KEY|AUTH_TOKEN|ACCESS_TOKEN|SECRET_KEY)$/i.test(key)));
const cwd = fs.realpathSync(process.cwd());
assert(cwd.startsWith(root + path.sep) && !cwd.startsWith(local("project")));
const args = process.argv.slice(2);
const model = "deepseek-v4.1-flash";
assert.equal(args[args.indexOf("--effort")+1],"max");
const send = obj => process.stdout.write(JSON.stringify(obj) + "\n");

async function probe() {
  let initialized = false;
  for await (const line of createInterface({input: process.stdin, crlfDelay: Infinity})) {
    const {method, id, jsonrpc} = JSON.parse(line);
    assert.equal(jsonrpc, "2.0");
    if (id === undefined) continue;
    let result;
    if (method === "initialize") {
      assert(!initialized);
      initialized = true;
      result = {protocolVersion: 1};
    } else {
      assert(initialized);
      assert.equal(method, "session/new");
      result = {
        sessionId: randomUUID(),
        configOptions: [{id:"thought_level",currentValue:"max",options:[{value:"max"}]}],
        models: {currentModelId: model, availableModels: [{modelId: model, name: "DeepSeek-V4.1-Flash"}]},
      };
      fs.appendFileSync(local("probes.log"), result.sessionId + "\n");
    }
    send({jsonrpc, id, result});
  }
}

function implement(prompt, retry) {
  const payload = JSON.parse(prompt.slice(prompt.indexOf("\n") + 1));
  assert.deepEqual(Object.keys(payload).sort(), ["materials", "outputs", "task"]);
  const {task, materials, outputs} = payload;
  const names = ["cases.json", "count.txt", "totals.json"];
  assert.deepEqual(Object.keys(materials).sort(), retry ? names : ["cases.json"]);
  assert.deepEqual(outputs.sort(), retry ? ["totals.json"] : ["count.txt", "totals.json"]);
  const cases = JSON.parse(materials["cases.json"]);
  const files = {};
  let totals;
  if (!retry) {
    // Keep a deliberate defect after the first group. Each revision fixes one.
    totals = cases.map((xs, i) => xs.reduce((s, x) => s + (i ? Math.abs(x) : x), 0));
    files["count.txt"] = String(cases.length);
  } else {
    assert.equal(materials["count.txt"], String(cases.length));
    const [, group] = task.match(/修正第(\d+)组的负数处理/) ?? [];
    assert(group && cases[group - 1], "missing targeted correction");
    totals = JSON.parse(materials["totals.json"]);
    totals[group - 1] = cases[group - 1].reduce((s, x) => s + x, 0);
  }
  files["totals.json"] = JSON.stringify(totals);
  return JSON.stringify({answer: "已交付 " + totals.length + " 组结果，请逐组复算", files});
}

async function run() {
  const {session} = JSON.parse(read("plan.json")).targets.dsh;
  const sid = session.slice(3);
  const registration = JSON.parse(read("local/tri-agent/workbuddy/sessions/" + session + ".json"));
  assert.equal(registration.session, session);
  assert.equal(registration.state, "running");
  assert.match(registration.job, /^[0-9a-f]{10}$/);
  assert.equal(cwd, local("local/tri-agent/workbuddy/sandboxes/" + session));
  const retry = fs.existsSync(local("events.log"));
  assert.equal(registration.mode, retry ? "resume" : "new");
  assert(args.includes("-p"));
  assert.equal(args[args.indexOf("--model") + 1], model);
  assert.equal(args[args.indexOf(retry ? "--resume" : "--session-id") + 1], sid);
  assert(!args.includes(retry ? "--session-id" : "--resume"));
  assert(!fs.existsSync(local("local/tri-agent/v3/pending/" + registration.job + ".json")));
  process.stdin.setEncoding("utf8");
  let prompt = "";
  for await (const chunk of process.stdin) prompt += chunk;
  assert(!prompt.includes(session) && !prompt.includes(root) && !prompt.includes("【Tri-Agent"));
  const text = implement(prompt, retry);
  fs.appendFileSync(local("events.log"), "dsh " + registration.job + "\n");
  send({type: "system", subtype: "init", session_id: sid, model, tools: [], mcp_servers: []});
  send({
    type: "assistant", session_id: sid,
    message: {role: "assistant", model: model + "-free", content: [{type: "text", text}]},
  });
  send({
    type: "result", session_id: sid, subtype: "success", is_error: false,
    modelUsage: {[model]: {}}, result: text,
  });
}

(args.includes("--acp") ? probe() : run()).catch(error => {
  console.error(error);
  process.exitCode = 1;
});
