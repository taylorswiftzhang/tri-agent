"""Prove a rejected provider response leaves authorized files intact. No account or external process."""
from contextlib import ExitStack
from pathlib import Path
import io
import json
import os
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid


class FailClosed(unittest.TestCase):
    def setUp(self):
        guard = ExitStack()
        self.addCleanup(guard.close)
        root = Path(guard.enter_context(tempfile.TemporaryDirectory())).resolve()
        guard.enter_context(
            patch.dict(
                os.environ,
                HOME=str(root),
                USERPROFILE=str(root),
                LOCALAPPDATA=str(root / "local"),
                DSH_HOME=str(root / ".dsh"),
                CODEX_HOME=str(root / "codex"),
                APPDATA=str(root / "roaming"),
            )
        )
        scripts = Path(__file__).resolve().parents[1] / "plugins/tri-agent/skills/tri-dispatch/scripts"
        guard.enter_context(patch.object(sys, "path", [str(scripts), *sys.path]))
        guard.enter_context(patch.dict(sys.modules))
        for name in (
            "autodispatch",
            "tri_sessions",
            "desktop",
            "handoff",
            "wb_runtime",
            "wb_worker",
            "wb_files",
            "wb_sessions",
        ):
            sys.modules.pop(name, None)
        guard.enter_context(
            patch.object(subprocess, "Popen", side_effect=AssertionError("no child process"))
        )
        import autodispatch as a, wb_worker as worker, wb_sessions as catalog

        self.a, self.worker, self.catalog = a, worker, catalog
        self.assertTrue(all(p.is_relative_to(root) for p in (a.ROOT, a.wb.BASE, catalog.SESSIONS)))
        self.h = root / "test"
        self.h.mkdir()
        self.source = self.h / "note.txt"
        self.source.write_bytes(b"original")
        self.target = catalog.create("local", str(self.h))
        self.task = {
            "workbuddy": dict(self.target, task="revise", inputs=["note.txt"], outputs=["note.txt"])
        }
        self.args = SimpleNamespace(ttl=100, check=False, project=None)
        self.health = {
            "ready": True,
            "instance": str(uuid.uuid4()),
            "model": a.wb.MODEL,
            "provider": a.wb.PROVIDER,
        }
        guard.enter_context(patch.object(a.wb, "health", return_value=self.health))

        class Pipe(io.BytesIO):
            def close(inner):
                self.ticket = json.loads(inner.getvalue())
                super().close()

        guard.enter_context(patch.object(worker, "stage", return_value=SimpleNamespace(stdin=Pipe())))

    def test_paid_variant_cannot_be_saved_or_replayed(self):
        job = self.a.submit(self.args, tasks=self.task)
        sid = self.target["session"][3:]
        content = json.dumps({"answer": "ok", "files": {"note.txt": "MUST NOT BE WRITTEN"}})
        events = [
            dict(session_id=sid, type="system", subtype="init", model=self.a.wb.MODEL),
            dict(
                session_id=sid,
                type="assistant",
                message={
                    "model": self.a.wb.MODEL + "-paid",
                    "role": "assistant",
                    "content": [{"type": "text", "text": content}],
                },
            ),
            dict(
                session_id=sid,
                type="result",
                is_error=False,
                subtype="success",
                modelUsage={self.a.wb.MODEL: {}},
                result=content,
            ),
        ]
        with patch.object(self.a.wb, "common", return_value=["fake"]), patch.object(
            subprocess,
            "run",
            return_value=SimpleNamespace(
                returncode=0, stdout=b"\n".join(json.dumps(x).encode() for x in events)
            ),
        ) as command:
            self.assertEqual(self.worker.execute(job["id"], self.ticket), 1)
            with self.assertRaises(FileExistsError):
                self.worker.execute(job["id"], self.ticket)
            self.assertEqual(command.call_count, 1)
        self.assertTrue(self.a.check(job))
        self.assertFalse(job["ok"])
        self.assertEqual(job["workers"]["dsh"]["reason"], "model_mismatch")
        self.assertEqual(next(self.catalog.index())["state"], "uncertain")
        self.assertEqual(self.source.read_bytes(), b"original")
        self.assertFalse(list((self.a.ROOT / "pending").glob("*.json")))

    def test_material_change_before_cli_start_never_consumes_context(self):
        job = self.a.submit(self.args, tasks=self.task)
        self.source.write_bytes(b"user edit")
        with patch.object(self.a.wb, "infer") as model:
            self.assertEqual(self.worker.execute(job["id"], self.ticket), 1)
            model.assert_not_called()
        self.assertTrue(self.a.check(job))
        self.assertFalse(job["ok"])
        self.assertEqual(self.source.read_bytes(), b"user edit")
        row = next(self.catalog.index())
        self.assertEqual((row["state"], row["mode"]), ("ready", "new"))

    def test_corrupt_or_unregistered_alias_cannot_bypass_preflight(self):
        with self.assertRaises(ValueError):
            self.a.submit(self.args, tasks=dict(self.task, dsh=self.task["workbuddy"]))
        with self.assertRaises(ValueError):
            self.a.submit(
                self.args,
                tasks={
                    "workbuddy": dict(self.task["workbuddy"], session="session-" + str(uuid.uuid4()))
                },
            )
        self.assertFalse(self.a.OUT.exists())


if __name__ == "__main__":
    unittest.main()
