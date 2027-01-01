"""Private Windows profile and simulated WorkBuddy transport for queue tests."""
from contextlib import ExitStack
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
REPORTED_MODEL = "deepseek-v4.1-flash-free"


class OfflineQueue(unittest.TestCase):
    def setUp(self):
        stack = self.stack = ExitStack()
        self.addCleanup(stack.close)
        scratch = stack.enter_context(tempfile.TemporaryDirectory(prefix="tri-queue-"))
        home = self.home = Path(scratch).resolve()
        self.root = home / "简易 项目"
        self.root.mkdir()
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
        # Keep Conda's SQLite DLL discoverable without inheriting any CLI paths or credentials.
        env.update(
            USERPROFILE=str(home),
            HOME=str(home),
            LOCALAPPDATA=str(home / "local"),
            APPDATA=str(home / "roaming"),
            DSH_HOME=str(home / ".dsh"),
            CODEX_HOME=str(home / "codex"),
            TEMP=str(home),
            TMP=str(home),
            PROGRAMFILES=str(home / "programs"),
            PATH=str(Path(sys.prefix) / "Library/bin"),
        )
        stack.enter_context(patch.dict(os.environ, env, clear=True))
        stack.enter_context(patch.object(tempfile, "tempdir", str(home)))
        for call in ("subprocess.Popen", "socket.socket.connect", "socket.getaddrinfo"):
            stack.enter_context(patch(call, side_effect=AssertionError(f"离线测试禁止调用 {call}")))
        stack.enter_context(patch.object(sys, "path", [str(SCRIPTS), *sys.path]))
        stack.enter_context(patch.dict(sys.modules))
        for name in (
            "autodispatch",
            "desktop",
            "handoff",
            "tri_sessions",
            "wb_runtime",
            "wb_worker",
            "wb_sessions",
            "wb_files",
        ):
            sys.modules.pop(name, None)
        import autodispatch as auto
        import wb_worker

        self.a, self.d, self.h = auto, auto.desktop, auto.handoff
        self.assertEqual(auto.sessions.HOME, home)
        for path in (
            auto.ROOT,
            auto.OUT,
            auto.sessions.STATE,
            self.d.HOME,
            self.h.STORE,
            self.d.wb_sessions.SESSIONS,
            auto.wb.BASE,
            auto.wb.WORK,
        ):
            self.assertTrue(path.resolve().is_relative_to(home), f"测试路径未隔离 {path}")
        self.wb_info = dict(
            ready=True,
            provider=PROVIDER,
            model=MODEL,
            cli_version=auto.wb.VERSION,
            instance=str(uuid.uuid4()),
            at=auto.now(),
        )
        self.health = stack.enter_context(
            patch.object(auto.wb, "health", side_effect=self.wb_info.copy)
        )
        self.stage = stack.enter_context(patch.object(wb_worker, "stage", autospec=True))
        self.release = stack.enter_context(patch.object(wb_worker, "release", autospec=True))
        stack.enter_context(patch.object(auto.wb, "infer", side_effect=AssertionError("禁止模型调用")))

    def beat(self, **fields):
        info = dict(key="agy", version=3, available=True, at=self.a.now(), instance=str(uuid.uuid4()))
        info.update(fields)
        self.d.write(self.a.ROOT / "agy.json", info)
        return info

    def receipt(self, job, key, status="accepted", answer="done", **fields):
        row = job["workers"][key]
        record = dict(
            key=key,
            id=job["id"],
            instance=row["instance"],
            session=row["session"],
            status=status,
            started=self.a.now(),
        )
        if key == "dsh" and row["session"].startswith("wb-"):
            record.update(provider=PROVIDER, model=MODEL)
            if status == "accepted":
                root = Path(row["root"])
                artifacts = {
                    name: hashlib.sha256((root / name).read_bytes()).hexdigest()
                    for name in row["scope"]["outputs"]
                    if (root / name).is_file()
                }
                record.update(
                    reported_model=REPORTED_MODEL,
                    mode="new",
                    artifacts=artifacts,
                    answer_sha256=hashlib.sha256(answer.encode("utf-8")).hexdigest(),
                )
        record.update(fields)
        path = self.a.ROOT / "receipts" / (job["id"] + "-" + key + ".json")
        self.d.write(path, record)
        return path, record
