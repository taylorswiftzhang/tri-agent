"""Offline Windows parallel dispatch with an AGY callback and an in-process WorkBuddy worker."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch
import uuid

MOCK_HOST = r"""
import assert from 'node:assert/strict';
import {pathToFileURL} from 'node:url';
import {setTimeout as delay} from 'node:timers/promises';
import fs from 'node:fs';
import path from 'node:path';
const [src, nonce] = process.argv.slice(2);
const root = fs.realpathSync('.');
assert.match(path.basename(root), /^tri-agent-test-/);
assert.match(nonce, /^[0-9a-f]{32}$/);
assert.equal(fs.readFileSync('sandbox', 'utf8'), nonce);
for (const [key, dir] of Object.entries({LOCALAPPDATA:'data', HOME:'home', USERPROFILE:'home'})) {
  assert.equal(process.env[key], path.join(root, dir));
}
assert(!process.env.NODE_OPTIONS);
const {start} = await import(pathToFileURL(path.join(src,'receivers/antigravity/receiver.mjs')));
const agy = JSON.parse(fs.readFileSync('agy.json','utf8'));
assert.equal(agy.cwd, path.join(root,'review'));
const stop = await start('agy', async (sid,text,assertCurrent) => {
  try {
    await assertCurrent();
    assert.equal(sid, agy.session);
    const id = text.match(/^【Tri-Agent ([0-9a-f]{10})-agy】/)[1];
    const token = text.match(/首行写 ([a-f0-9]{12})/)[1];
    const folder = path.join(agy.cwd,'.tri-agent',id+'-agy');
    fs.appendFileSync('agy.log',id+' '+Date.now()+'\n');
    assert.equal(fs.realpathSync(folder), folder);
    assert(text.includes(agy.task));
    const end = Date.now()+10000;
    while (!fs.existsSync('go')) {
      assert(Date.now()<end, 'parallel dispatch stalled');
      await delay(20);
    }
    await assertCurrent();
    fs.writeFileSync(path.join(folder,'reply.txt'), token+'\nagy-MOCK',{flag:'wx'});
  } catch (err) {
    console.error(err);
    process.exit(1);
  }
}, () => true);
process.stdin.on('end', () => stop());
process.stdin.resume();
"""

DEFAULT_SCRIPTS = Path(__file__).resolve().parents[1] / "plugins/tri-agent/skills/tri-dispatch/scripts"


def run(src, work, node, nonce):
    import autodispatch as a
    import desktop as d
    import wb_runtime as wb
    import wb_sessions
    import wb_worker

    assert all(
        path.resolve().is_relative_to(work)
        for path in (a.ROOT, a.OUT, a.handoff.STORE, a.sessions.STATE, wb.BASE, wb_sessions.SESSIONS)
    )
    assert Path.home() == a.sessions.HOME == work / "home"
    assert (work / "sandbox").read_text() == nonce
    agy = dict(title="Synthetic review", session=str(uuid.uuid4()), cwd=str(work / "review"))
    target = wb_sessions.create("Synthetic implementation", work / "implementation")
    task = {
        "agy": dict(agy, task="Review-only " + uuid.uuid4().hex),
        "dsh": dict(target, task="WorkBuddy-only " + uuid.uuid4().hex, outputs=["result.txt"]),
    }
    d.write(work / "plan.json", task)
    d.write(work / "agy.json", task["agy"])
    (work / "mock.mjs").write_text(MOCK_HOST, encoding="utf-8")
    agy_log, go = work / "agy.log", work / "go"

    def issue():
        return a.submit(SimpleNamespace(plan=work / "plan.json", ttl=120, project=None, check=False))

    def wait(fn):
        end = time.monotonic() + 8
        while not fn():
            assert child.poll() is None, "mock host exited early"
            if time.monotonic() >= end:
                raise TimeoutError("parallel dispatch stalled")
            time.sleep(0.03)

    def infer(ref, prompt, timeout):
        assert ref == dict(target, mode="new") and timeout > 0
        assert json.loads(prompt.split("\n", 1)[1]) == {
            "task": task["dsh"]["task"],
            "materials": {},
            "outputs": ["result.txt"],
        }
        assert task["agy"]["task"] not in prompt
        (work / "dsh.started").write_text(str(a.now()), encoding="ascii")
        wait(go.exists)
        return json.dumps({"answer": "dsh-MOCK", "files": {"result.txt": "done"}}), wb.MODEL + "-free"

    # Exercise the real release ticket, atomic claim and delivery. Replace only
    # the process pipe so the worker inherits the test's in-memory model stub.
    class Pipe:
        def write(self, data):
            self.ticket = json.loads(data)
            return len(data)

        def close(self):
            self.future = pool.submit(wb_worker.execute, self.ident, self.ticket)

    pipe = Pipe()

    def stage(ident, cleanup):
        pipe.ident = ident
        return SimpleNamespace(stdin=pipe)

    with ExitStack() as stack:
        stack.enter_context(patch.object(a.sessions, "agy_index", return_value=[dict(agy, blocked="")]))
        stack.enter_context(
            patch.object(wb, "client", side_effect=AssertionError("real CLI forbidden"))
        )
        available = dict(
            ready=True, instance=str(uuid.uuid4()), at=a.now(), provider=wb.PROVIDER, model=wb.MODEL
        )
        health = stack.enter_context(patch.object(wb, "health", return_value=available))
        model = stack.enter_context(patch.object(wb, "infer", side_effect=infer))
        start = stack.enter_context(patch.object(wb_worker, "stage", side_effect=stage))
        assert not issue()["published"]
        health.return_value = {"ready": False}
        child = stack.enter_context(
            sp.Popen(
                [node, "mock.mjs", src, nonce],
                cwd=work,
                stdin=sp.PIPE,
                creationflags=sp.CREATE_NO_WINDOW,
            )
        )
        stack.enter_context(patch.object(sp, "Popen", side_effect=AssertionError("unexpected process")))
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=1))
        try:
            wait(lambda: a.health("agy")["ready"])
            assert not issue()["published"]
            start.assert_not_called()
            assert not list((a.ROOT / "pending").glob("*.json"))
            assert not list(a.OUT.glob("*.json"))
            print("Missing receivers blocked before publication")
            health.return_value = available
            job = issue()
            ident = job["id"]
            assert pipe.ident == ident and job["published"]
            start.assert_called_once()
            pending = a.ROOT / "pending" / (ident + ".json")
            orig = d.read(pending)
            routes = d.read(a.ROOT / "routes.json")
            assert set(orig["workers"]) == {"agy"} and set(routes) == {"agy"}
            packet = json.dumps([orig, routes], ensure_ascii=False)
            for private in (*target.values(), task["dsh"]["task"], job["workers"]["dsh"]["token"]):
                assert json.dumps(private, ensure_ascii=False)[1:-1] not in packet
            assert not (a.ROOT / "dsh.json").exists()

            # Neither side can finish before both callbacks have actually begun.
            wait(lambda: agy_log.exists() and (work / "dsh.started").exists())
            receipts = a.ROOT / "receipts"
            for key in task:
                assert d.read(receipts / (ident + "-" + key + ".json"))["status"] == "claim"
            try:
                wb_worker.execute(ident, pipe.ticket)
            except FileExistsError:
                pass
            else:
                raise AssertionError("duplicate WorkBuddy ticket escaped the exclusive claim")
            go.touch()
            assert pipe.future.result(timeout=8) == 0
            wait(lambda: a.check(job))
            assert job["ok"] and not pending.exists()
            for key in task:
                item = job["workers"][key]
                assert item["answer"] == key + "-MOCK" and item["delivery"] == "accepted"
                receipt = d.read(receipts / (ident + "-" + key + ".json"))
                assert receipt["session"] == task[key]["session"] and receipt["id"] == ident
                assert receipt["status"] == "accepted"
                if key == "dsh":
                    assert receipt["provider"] == "workbuddy-code"
                    assert receipt["model"] == "deepseek-v4.1-flash"
                    assert receipt["reported_model"] == "deepseek-v4.1-flash-free"
                    assert receipt["answer_sha256"] == hashlib.sha256(b"dsh-MOCK").hexdigest()
                    assert receipt["artifacts"] == {"result.txt": hashlib.sha256(b"done").hexdigest()}
                    assert (work / "implementation/result.txt").read_bytes() == b"done"
            print("Parallel AGY and WorkBuddy delivery validated")

            try:
                wb_worker.execute(ident, pipe.ticket)
            except wb.Failure as exc:
                assert exc.code == "stale_job"
            else:
                raise AssertionError("completed WorkBuddy ticket was replayed")
            d.write(pending, orig)
            for changed in ("expired", "instance", "title"):
                new_id = uuid.uuid4().hex[:10]
                altered = json.loads(json.dumps(orig).replace(ident, new_id))
                if changed == "expired":
                    altered["until"] = a.now() - 1000
                else:
                    altered["workers"]["agy"][changed] = "other"
                d.write(pending.parent / (new_id + ".json"), altered)
            time.sleep(1.8)
            assert child.poll() is None, "mock host exited early"
            lines = agy_log.read_text().splitlines()
            assert len(lines) == 1 and lines[0].split()[0] == ident, lines
            assert {p.name for p in receipts.glob("*.json")} == {
                ident + "-" + k + ".json" for k in task
            }
            model.assert_called_once()
            print("Replay, expiry, stale instance and mismatched target caused no additional sends")
            started = int((work / "dsh.started").read_text())
            print("Isolated mock send gap (ms)", abs(int(lines[0].split()[1]) - started))
        finally:
            go.touch()
            child.stdin.close()
            try:
                child.wait(timeout=5)
            except sp.TimeoutExpired:
                child.kill()
                raise
        assert child.returncode == 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scripts", nargs="?", type=Path, default=DEFAULT_SCRIPTS)
    src = parser.parse_args().scripts.resolve()
    node = shutil.which("node.exe")
    if not (src / "autodispatch.py").is_file():
        parser.error(f"Missing autodispatch.py in {src}")
    if not __debug__ or os.name != "nt" or not node:
        parser.error("Requires Windows, Node.js and Python without -O")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(src))
    with tempfile.TemporaryDirectory(prefix="tri-agent-test-") as tmp:
        work = Path(tmp).resolve()
        assert work.name.startswith("tri-agent-test-") and not any(work.iterdir())
        for name in ("data", "home", "roaming", "temp", "review", "implementation"):
            (work / name).mkdir()
        nonce = uuid.uuid4().hex
        (work / "sandbox").write_text(nonce, encoding="ascii")
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR")}
        env.update(
            LOCALAPPDATA=str(work / "data"),
            APPDATA=str(work / "roaming"),
            USERPROFILE=str(work / "home"),
            HOME=str(work / "home"),
            TEMP=str(work / "temp"),
            TMP=str(work / "temp"),
            PATH=os.pathsep.join(map(str, (Path(sys.prefix) / "Library/bin", Path(node).parent))),
        )
        with patch.dict(os.environ, env, clear=True):
            run(src, work, str(Path(node).resolve()), nonce)


if __name__ == "__main__":
    main()
