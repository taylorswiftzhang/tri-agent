"""Synthetic WorkBuddy host for the offline goal, iteration and report suites."""
from contextlib import ExitStack, contextmanager
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid


SCRIPTS = Path(__file__).resolve().parents[1] / "plugins/tri-agent/skills/tri-dispatch/scripts"
PROVIDER = "workbuddy-code"
MODEL = "deepseek-v4.1-flash"
REPORTED = "deepseek-v4.1-flash-free"


class GoalHost:
    def __init__(self, auto):
        self.auto = auto
        self.instance = str(uuid.uuid4())
        self.staged = set()
        self.released = {}
        self.established = set()

    def health(self):
        return dict(
            ready=True,
            instance=self.instance,
            at=self.auto.now(),
            provider=PROVIDER,
            model=MODEL,
            cli_version=self.auto.wb.VERSION,
        )

    def stage(self, ident, cleanup):
        if ident in self.staged or not isinstance(cleanup, ExitStack):
            raise AssertionError("Duplicate or invalid WorkBuddy launch")
        self.staged.add(ident)
        return ident

    def release(self, proc, job, task, previous):
        ident = job["id"]
        if proc != ident or ident not in self.staged or ident in self.released:
            raise AssertionError("Unexpected WorkBuddy release")
        item = job["workers"]["dsh"]
        if (
            set(job["workers"]) != {"dsh"}
            or not self.auto.sessions.valid_id("dsh", item["session"])
            or item["instance"] != self.instance
            or item["provider"] != PROVIDER
            or item["model"] != MODEL
            or (self.auto.ROOT / "pending" / (ident + ".json")).exists()
            or self.auto.read(self.auto.OUT / (ident + ".json")) != job
            or job["published"] is not True
        ):
            raise AssertionError("Incorrect WorkBuddy dispatch or desktop packet")
        folder = Path(item["folder"])
        if (folder / "task.txt").read_text("utf8") != task:
            raise AssertionError("WorkBuddy task differs from its checkpoint")
        if previous is not None and (folder / "previous.txt").read_bytes() != previous.encode():
            raise AssertionError("Previous answer changed before release")
        self.released[ident] = item["session"]

    def receipt(self, job, key, status="accepted"):
        ident = job["id"]
        item = job["workers"][key]
        data = dict(
            id=ident,
            key=key,
            session=item["session"],
            instance=item["instance"],
            status=status,
            started=self.auto.now(),
        )
        pending = self.auto.ROOT / "pending" / (ident + ".json")
        if key == "dsh":
            if pending.exists() or self.released[ident] != item["session"]:
                raise AssertionError("WorkBuddy delivery must use only the released worker")
            data.update(provider=PROVIDER, model=MODEL)
            if status == "accepted":
                mode = "resume" if item["session"] in self.established else "new"
                data.update(reported_model=REPORTED, mode=mode)
                reply = (Path(item["folder"]) / "reply.txt").read_text("utf8")
                data["answer_sha256"] = hashlib.sha256(reply.split("\n", 1)[1].encode()).hexdigest()
                data["artifacts"] = {
                    name: hashlib.sha256(path.read_bytes()).hexdigest()
                    for name in item["scope"]["outputs"]
                    if (path := Path(item["root"]) / name).is_file()
                }
                self.established.add(item["session"])
        elif list(self.auto.read(pending)["workers"]) != [key]:
            raise AssertionError("Wrong desktop recipient")
        if status != "claim":
            data["finished"] = self.auto.now()
        self.auto.desktop.write(self.auto.ROOT / "receipts" / f"{ident}-{key}.json", data)


@contextmanager
def offline(prefix, scripts=SCRIPTS):
    with ExitStack() as stack:
        home = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix=prefix))).resolve()
        env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ}
        env.update(
            HOME=str(home),
            USERPROFILE=str(home),
            TEMP=str(home),
            TMP=str(home),
            LOCALAPPDATA=str(home / "local"),
            APPDATA=str(home / "roaming"),
            DSH_HOME=str(home / ".dsh"),
            CODEX_HOME=str(home / ".codex"),
            ANTIGRAVITY_EXECUTABLE_DATA_DIR=str(home / "agy"),
        )
        # Conda places sqlite3.dll outside the interpreter directory.
        dlls = Path(sys.base_prefix) / "Library/bin"
        if (dlls / "sqlite3.dll").is_file():
            env["PATH"] = str(dlls)
        stack.enter_context(patch.dict(os.environ, env, clear=True))
        stack.enter_context(patch.object(tempfile, "tempdir", str(home)))
        stack.enter_context(patch.object(sys, "path", [str(scripts), *sys.path]))
        for target in ("subprocess.Popen", "socket.socket.connect", "socket.getaddrinfo", "os.system"):
            stack.enter_context(patch(target, side_effect=AssertionError(target)))
        import cycle as c, autodispatch as a, desktop as d, wb_sessions, wb_worker

        paths = (
            c.BASE,
            a.ROOT,
            a.OUT,
            c.handoff.STORE,
            c.sessions.STATE,
            d.HOME,
            wb_sessions.SESSIONS,
            a.wb.BASE,
            a.wb.WORK,
        )
        if c.sessions.HOME != home or not all(p.resolve().is_relative_to(home) for p in paths):
            raise RuntimeError("Refuse non-test paths")
        host = GoalHost(a)
        stack.enter_context(patch.object(a.wb, "health", host.health))
        stack.enter_context(patch.object(wb_worker, "stage", host.stage))
        stack.enter_context(patch.object(wb_worker, "release", host.release))
        yield c, a, d, home, host


def module_setup(prefix):
    stack = ExitStack()
    unittest.addModuleCleanup(stack.close)
    return stack.enter_context(offline(prefix))
