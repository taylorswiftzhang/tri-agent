"""Windows-only offline cycle CLI acceptance test. Requires Python 3.9+ and Node 22+.

Run python -I -B -X utf8 tests/test_end_to_end.py [scripts] --rounds 50
for 50 implementations, 50 reviews and one extra review after explicit recovery.
The fake WorkBuddy CLI, AGY host and Python judge never execute generated content.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess as sp
import sys
import tempfile
import time
import uuid
from contextlib import closing


HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "plugins/tri-agent/skills/tri-dispatch/scripts"
PYTHON = [sys.executable, "-I", "-B", "-S", "-X", "utf8"]
PACKAGE = Path(
    "local/tri-agent/runtimes/workbuddy-code-2.192.0/node_modules/@tencent-ai/codebuddy-code"
)

# Inspect atomic queue publications before the receiver can consume them. Only
# permit the sandbox CLI as a model process, even if runtime discovery regresses.
OFFLINE = """
import json, os, re, runpy, subprocess, sys
from pathlib import Path
root = Path.cwd().resolve()
nonce, node, entry = sys.argv[1:4]
assert (root / "sandbox").read_text() == nonce
assert Path(entry).resolve(strict=True).is_relative_to(root)
pending = root / "local/tri-agent/v3/pending"
worker = Path(sys.argv[4]).with_name("wb_worker.py")
worker_cmd = subprocess.list2cmdline([sys.executable, "-I", "-B", "-X", "utf8", worker])
client_cmd = subprocess.list2cmdline([node, entry])
def audit(event, args):
    if event == "subprocess.Popen":
        exe, command, cwd, env = args
        if re.fullmatch(re.escape(worker_cmd) + " [0-9a-f]{10}", command):
            assert exe is None or Path(exe) == Path(sys.executable)
        else:
            assert exe is None or Path(exe) == Path(node)
            assert command.startswith(client_cmd + " "), command
        for key in ("USERPROFILE", "LOCALAPPDATA", "APPDATA"):
            assert env is None or env[key] == os.environ[key]
    elif event in ("socket.connect", "socket.getaddrinfo", "os.system"):
        raise AssertionError(event)
    elif event == "os.rename" and Path(args[1]).parent == pending:
        record = json.loads(Path(args[0]).read_text(encoding="utf-8"))
        assert list(record["workers"]) == ["agy"], "WorkBuddy was routed through a desktop queue"
sys.addaudithook(audit)
sys.argv = sys.argv[4:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""

# Load the same local modules under the exact CLI environment. Refuse to start
# receivers or run any workflow if even one queue or session root is unexpected.
PREFLIGHT = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import cycle, autodispatch, desktop, tri_sessions, handoff, wb_sessions, wb_runtime
root = Path.cwd().resolve()
home = root / "home"
base = root / "local/tri-agent"
assert Path("sandbox").read_text() == sys.argv[2]
assert Path.home() == tri_sessions.HOME == home
assert wb_sessions.SESSIONS.resolve() == base / "workbuddy/sessions"
assert wb_runtime.WORK.resolve() == base / "workbuddy/sandboxes"
assert [Path(p).resolve(strict=True) for p in wb_runtime.client()] == [Path(p) for p in sys.argv[3:5]]
for key, name in {"HOME": "home", "USERPROFILE": "home", "LOCALAPPDATA": "local",
                  "APPDATA": "roaming", "TEMP": "temp", "TMP": "temp"}.items():
    assert Path(os.environ[key]).resolve(strict=True) == root / name
assert tri_sessions.STATE.resolve() == base / "v2"
assert desktop.HOME.resolve() == base / "desktop"
assert handoff.STORE.resolve() == base / "desktop/handoffs"
assert autodispatch.ROOT.resolve() == base / "v3"
assert autodispatch.OUT.resolve() == base / "v3/runs"
assert cycle.BASE.resolve() == base / "v3/cycles"
"""


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def synthetic_sessions(home, project, command, opts):
    result = sp.run(
        command + ["--new-workbuddy", "--title", "离线实现", "--cwd", project],
        capture_output=True,
        encoding="utf-8",
        timeout=15,
        **opts,
    )
    assert result.returncode == 0, (result.stderr, result.stdout)
    created = json.loads(result.stdout)
    assert created["published"] is False
    target = created.get("target", created)
    sid = target["session"]
    assert sid == "wb-" + str(uuid.UUID(sid[3:]))
    assert target["title"] == "离线实现" and target["cwd"] == str(project)
    aid = str(uuid.uuid4())
    stamp = int(time.time() * 1000)
    db = home / ".gemini/antigravity/conversation_summaries.db"
    db.parent.mkdir(parents=True)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute(
            """CREATE TABLE conversation_summaries
            (conversation_id, title, last_modified_time, workspace_uris,
             status, not_fully_idle, parent_conversation_id)"""
        )
        conn.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, 0, NULL)",
            (aid, "离线复核", stamp, json.dumps([project.as_uri()]), "IDLE"),
        )
        conn.commit()
    return {
        "dsh": {"session": sid, "title": "离线实现", "cwd": str(project)},
        "agy": {"session": aid, "title": "离线复核", "cwd": str(project)},
    }


def exercise(src, root, rounds, opts, host, plan, cases, python):
    queue = root / "local/tri-agent/v3"
    work = root / "project"
    data = work / "cases.json"
    original = data.read_bytes()
    seen = []
    prompts = set()

    def cli(*args, code=0, reject=False):
        result = sp.run(
            python + [src / "cycle.py", *args, "--wait", "0"],
            capture_output=True,
            encoding="utf-8",
            timeout=20,
            **opts,
        )
        assert result.returncode == code, (args, result.stderr, result.stdout)
        if reject:
            assert not result.stdout and result.stderr and "Traceback" not in result.stderr
            return
        state = json.loads(result.stdout)
        assert re.fullmatch("[0-9a-f]{16}", state["id"])
        assert Path(state["record"]) == queue / "cycles" / (state["id"] + ".json")
        assert state["targets"] == plan["targets"]
        return state

    def wait_until(ready):
        end = time.monotonic() + 12
        while not ready():
            assert host.poll() is None, "Offline receiver exited early"
            if time.monotonic() >= end:
                raise TimeoutError("Offline receiver stalled")
            time.sleep(0.025)

    def judged(state):
        # At most two completed handoffs can precede a decision. Fail on
        # repeated polling of a receipt the CLI can no longer acknowledge.
        for _ in range(2):
            if state["phase"] not in ("waiting_dsh", "waiting_agy"):
                break
            key = state["phase"][8:]
            job = state["current"][key + "_job"]
            assert re.fullmatch("[0-9a-f]{10}", job)
            receipt = queue / "receipts" / (job + "-" + key + ".json")

            def delivered():
                try:
                    return read(receipt)["status"] != "claim"
                except (FileNotFoundError, PermissionError, json.JSONDecodeError):
                    return False

            try:
                wait_until(delivered)
            except TimeoutError as exc:
                pending = (queue / "pending" / (job + ".json")).exists()
                phase = read(receipt).get("status") if receipt.exists() else "absent"
                raise TimeoutError(
                    f"Round {state['current']['round']}, {key}, pending={pending}, receipt={phase}"
                ) from exc
            state = cli("--resume", uid)
        assert state["id"] == uid and state["phase"] == "judge", state
        return state["current"]

    def verify_job(turn, key, inputs, outputs):
        job = turn[key + "_job"]
        assert re.fullmatch("[0-9a-f]{10}", job)
        assert job not in {entry[1] for entry in seen}
        seen.append((key, job))
        run = read(queue / "runs" / (job + ".json"))
        assert run["id"] == job and run["ok"] is True and list(run["workers"]) == [key]
        item = run["workers"][key]
        assert item["delivery"] == "accepted" and item["status"] == "received"
        assert item["session"] == plan["targets"][key]["session"]
        assert item["answer"] == turn[key + "_answer"]
        assert set(item["scope"]["inputs"]) == set(inputs)
        assert set(item["scope"]["outputs"]) == set(outputs)
        assert Path(item["folder"]) == work / ".tri-agent" / (job + "-" + key)
        assert turn[key + "_prompt"] in (Path(item["folder"]) / "task.txt").read_text(encoding="utf-8")
        receipt = read(queue / "receipts" / (job + "-" + key + ".json"))
        assert receipt["status"] == "accepted" and receipt["key"] == key and receipt["id"] == job
        assert receipt["instance"] == item["instance"] and receipt["session"] == item["session"]
        if key == "dsh":
            assert receipt["provider"] == "workbuddy-code"
            assert receipt["model"] == "deepseek-v4.1-flash"
            assert receipt["reported_model"] == "deepseek-v4.1-flash-free"
            registration = read(queue.parent / "workbuddy/sessions" / (item["session"] + ".json"))
            assert registration["state"] == "ready" and registration["mode"] == "resume"
            assert registration["job"] is None
        assert not (queue / "pending" / (job + ".json")).exists()

    wait_until(lambda: (queue / "agy.json").exists())

    def invoke(tool, *args):
        result = sp.run(
            python + [src / tool, *args], capture_output=True, encoding="utf-8", timeout=20, **opts
        )
        assert result.returncode == 0, (tool, result.stderr, result.stdout)
        return result.stdout

    check = json.loads(invoke("cycle.py", "--check", root / "plan.json"))
    assert check["ok"] and not check["published"]
    assert not (root / "events.log").exists() and not list((queue / "runs").glob("*.json"))
    state = cli("--start", root / "plan.json")
    uid = state["id"]
    pending = json.loads(invoke("overview.py", "--unfinished"))
    assert pending["matched"] == 1 and pending["cycles"][0]["id"] == uid
    previous = None
    expected = [sum(row) for row in cases]
    all_files = plan["inputs"] + plan["outputs"]
    for i in range(1, rounds + 1):
        turn = judged(state)
        assert turn["round"] == i
        verify_job(
            turn,
            "dsh",
            ["cases.json"] if i == 1 else ["cases.json", "count.txt"],
            plan["outputs"] if i == 1 else ["totals.json"],
        )
        verify_job(turn, "agy", all_files, [])
        assert turn["dsh_prompt"] not in prompts
        prompts.add(turn["dsh_prompt"])
        if i > 1:
            assert decision["prompt"] in turn["dsh_prompt"]
        assert data.read_bytes() == original
        actual = read(work / "totals.json")
        count = (work / "count.txt").read_text(encoding="utf-8")
        assert len(actual) == rounds and all(type(x) is int for x in actual)
        if previous is not None:
            assert [n for n in range(rounds) if actual[n] != previous[n]] == [i - 1]
        previous = actual
        wrong = [j for j, (a, b) in enumerate(zip(actual, expected), 1) if a != b]
        assert wrong == list(range(i + 1, rounds + 1))
        assert turn["agy_answer"] == ("求和错误的组号 " + ",".join(map(str, wrong)) if wrong else "数量和逐组求和均正确")
        evidence = (
            f"第{i+1}组 {cases[i]} 实际 {actual[i]}，应为 {expected[i]}"
            if wrong
            else f"Python sum 复算全部 {rounds} 组，与交付内容一致"
        )
        decision = {
            "review_job": turn["agy_job"],
            "checks": [
                {
                    "criterion": 1,
                    "passed": count == str(rounds),
                    "evidence": f"输入 {rounds} 组，计数 {count}",
                },
                {"criterion": 2, "passed": not wrong, "evidence": evidence},
            ],
            "assessment": evidence,
            "action": "revise" if wrong else "accept",
            "unresolved": [evidence] if wrong else [],
        }
        if wrong:
            decision.update(prompt=f"修正第{i+1}组的负数处理。{evidence}。其余组保持原样。", write=["totals.json"])
        if i == 1:
            for invalid in (
                dict(decision, checks=decision["checks"][:1]),
                dict(decision, action="accept", unresolved=[]),
                dict(decision, write=["cases.json"]),
            ):
                cli(
                    "--resume",
                    uid,
                    "--decision",
                    put(root / "invalid.json", invalid),
                    code=1,
                    reject=True,
                )
            assert cli("--show", uid)["current"] == turn
        if not wrong:
            # Simulate a deliberate pause and independently confirm both hosts are idle.
            paused = dict(decision, action="pause", assessment="恢复前再做一次只读复核")
            state = cli("--resume", uid, "--decision", put(root / "pause.json", paused), code=1)
            assert state["phase"] == "paused" and not list((queue / "pending").glob("*.json"))
            recovery = {
                "job": turn["agy_job"],
                "verified_idle": True,
                "action": "review",
                "evidence": "两次回执均已完成，临时队列为空，模拟宿主同步写入已结束",
            }
            state = cli("--resume", uid, "--recover", put(root / "recover.json", recovery))
            last = judged(state)
            assert last["round"] == rounds + 1 and last["dsh_job"] == turn["dsh_job"]
            verify_job(last, "agy", all_files, [])
            assert last["agy_answer"] == turn["agy_answer"]
            assert read(work / "totals.json") == expected and data.read_bytes() == original
            assert (work / "count.txt").read_text(encoding="utf-8") == str(rounds)
            cli("--resume", uid, "--decision", put(root / "old.json", decision), code=1, reject=True)
            decision["review_job"] = last["agy_job"]
        state = cli("--resume", uid, "--decision", put(root / "decision.json", decision))
        print(f"Implementation {i}/{rounds}: {len(wrong)} groups outstanding", flush=True)

    assert state["phase"] == "accepted" and state["current"]["codex"] == decision
    assert cli("--show", uid) == state
    assert cli("--resume", uid) == state
    events = (root / "events.log").read_text(encoding="utf-8").splitlines()
    assert events == [key + " " + job for key, job in seen]
    assert len(events) == 2 * rounds + 1
    assert not (queue / "dsh.json").exists()
    assert (root / "probes.log").stat().st_size > 0
    assert {p.stem for p in (queue / "runs").glob("*.json")} == {job for _, job in seen}
    assert not list((queue / "pending").glob("*.json"))
    assert {p.name for p in work.iterdir()} == set(all_files + [".tri-agent"])
    assert host.poll() is None
    assert not json.loads(invoke("overview.py", "--unfinished"))["matched"]
    assert not json.loads(invoke("overview.py", "--diagnose"))["matched"]
    details = json.loads(invoke("overview.py", "--detail", uid, "--materials", work))
    assert details["materials"]["status"] == "current"
    assert len(details["history"]) == rounds + 1
    assert details["history"][-1]["reused_implementation"]
    assert details["history"][-1]["passed"] == [1, 2]
    report = invoke("acceptance_report.py", uid, "--workspace", work)
    assert "2/2" in report and uid not in report and str(work) not in report
    assert read(work / "totals.json") == expected and data.read_bytes() == original
    assert (root / "events.log").read_text(encoding="utf-8").splitlines() == events


def run(src, root, rounds, node):
    assert root.name.startswith("tri-agent-e2e-") and root.resolve(strict=True) == root
    assert not any(root.iterdir())
    home = root / "home"
    project = root / "project"
    for name in ("local", "roaming", "temp", "home", "project"):
        (root / name).mkdir()
    nonce = uuid.uuid4().hex
    (root / "sandbox").write_text(nonce, encoding="ascii")
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR")}
    env.update(
        USERPROFILE=str(home),
        HOME=str(home),
        LOCALAPPDATA=str(root / "local"),
        APPDATA=str(root / "roaming"),
        PROGRAMFILES=str(root / "programs"),
        TEMP=str(root / "temp"),
        TMP=str(root / "temp"),
        NODE_OPTIONS="",
        PATH=os.pathsep.join(
            map(str, (Path(sys.executable).parent, Path(sys.prefix) / "Library/bin", Path(node).parent))
        ),
    )
    opts = dict(cwd=root, env=env, creationflags=sp.CREATE_NO_WINDOW)
    put(root / PACKAGE / "package.json", {"name": "@tencent-ai/codebuddy-code", "version": "2.192.0"})
    entry = root / PACKAGE / "bin/codebuddy"
    entry.parent.mkdir()
    fake = (HERE / "fake_wb_cli.cjs").read_text(encoding="utf-8")
    assert fake.count("__TRI_AGENT_NONCE__") == 1
    entry.write_text(fake.replace("__TRI_AGENT_NONCE__", nonce), encoding="utf-8")
    python = PYTHON + ["-c", OFFLINE, nonce, node, entry]
    sp.run(PYTHON + ["-c", PREFLIGHT, src, nonce, node, entry], check=True, timeout=15, **opts)
    cases = [[n, -2 * n, n % 4, 0] for n in range(1, rounds + 1)]
    put(project / "cases.json", cases)
    plan = {
        "goal": "统计 cases.json 的数组数量，并按顺序计算每组整数的和",
        "criteria": ["count.txt 只写十进制组数", "totals.json 为逐组求和数组，保留负数符号"],
        "inputs": ["cases.json"],
        "outputs": ["totals.json", "count.txt"],
        "targets": synthetic_sessions(home, project, python + [src / "desktop.py"], opts),
    }
    put(root / "plan.json", plan)
    with sp.Popen([node, HERE / "offline_host.mjs", src, nonce], stdin=sp.PIPE, **opts) as host:
        try:
            exercise(src, root, rounds, opts, host, plan, cases, python)
        finally:
            host.stdin.close()
            try:
                host.wait(timeout=5)
            except sp.TimeoutExpired:
                host.kill()
                raise
        assert host.returncode == 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scripts", type=Path, default=SCRIPTS, nargs="?")
    parser.add_argument("--rounds", type=int, default=2)
    args = parser.parse_args()
    src = args.scripts.resolve()
    node = shutil.which("node.exe")
    if not __debug__ or os.name != "nt" or not node:
        parser.error("Use Windows, Node.js 22+ and Python without -O")
    if not (src / "cycle.py").is_file() or args.rounds < 2:
        parser.error("Require scripts/cycle.py and at least two rounds")
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="tri-agent-e2e-") as tmp:
        run(src, Path(tmp).resolve(), args.rounds, str(Path(node).resolve()))
    print(
        f"Accepted after {args.rounds} implementations and {args.rounds + 1} reviews "
        f"(one recovery), {time.monotonic() - start:.1f}s"
    )


if __name__ == "__main__":
    main()
