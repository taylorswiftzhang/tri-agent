"""Offline Doubao registration and recovery with a fake current conversation."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, redirect_stderr
import io
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import uuid


class DoubaoSessions(unittest.TestCase):
    job = "01a23b45cd"
    other = "fedcba9876"
    digest = "a0" * 32

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        stack.enter_context(
            patch.dict(
                os.environ,
                USERPROFILE=str(self.home),
                HOME=str(self.home),
                LOCALAPPDATA=str(self.home / "data"),
                APPDATA=str(self.home / "roaming"),
                CODEX_HOME=str(self.home / "codex"),
                DSH_HOME=str(self.home / ".dsh"),
            )
        )
        scripts = Path(__file__).resolve().parents[1] / "plugins/tri-agent/skills/tri-dispatch/scripts"
        stack.enter_context(patch.object(sys, "path", [str(scripts), *sys.path]))
        self.ui = Mock(spec=["inspect_current"])
        self.current = dict(conversation=self.digest, ready=True, model="DeepSeek V4.1 Flash 高")
        self.ui.inspect_current.return_value = self.current
        stack.enter_context(patch.dict(sys.modules, doubao_ui=self.ui))
        for name in ("desktop", "tri_sessions", "wb_sessions", "doubao_sessions"):
            sys.modules.pop(name, None)
        import doubao_sessions
        import tri_sessions

        self.db, self.s = doubao_sessions, tri_sessions
        self.assertEqual(self.s.HOME, self.home)
        self.assertEqual(self.db.SESSIONS, self.home / "data/tri-agent/doubao/sessions")
        self.root = self.home / "中文项目"
        self.root.mkdir()

    def test_only_create_inspects_ui_and_only_digest_is_retained(self):
        self.current.update(url="https://example.invalid/chat/private", text="私密正文")
        ref = self.db.create("实现", self.root)
        uid = ref["session"]
        self.assertRegex(uid, "^db-" + self.s.UID + "$")
        self.assertEqual(ref, dict(session=uid, title="实现", cwd=str(self.root)))
        self.ui.inspect_current.assert_called_once()
        self.ui.inspect_current.side_effect = AssertionError
        row = self.db.target(uid)
        self.assertEqual(
            row,
            dict(
                ref,
                mode="resume",
                state="ready",
                job=None,
                conversation=self.digest,
                updated=row["updated"],
            ),
        )
        self.assertEqual(self.s.read_unique(self.db.SESSIONS / (uid + ".json")), row)
        (visible,) = self.db.index()
        self.assertEqual(visible["source"], "doubao")
        self.assertEqual(visible["blocked"], "")
        self.assertNotIn("conversation", visible)
        self.assertNotIn(self.digest, str(visible))
        self.assertEqual(
            self.db.reserve(uid, self.job),
            dict(row, job=self.job, state="running", updated=self.db.target(uid)["updated"]),
        )
        self.db.release_unsent(uid, self.job)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_invalid_input_never_binds_blank_or_unverified_chat(self):
        for title in ("", " 前导空白", "a\nb", None):
            with self.assertRaises(ValueError):
                self.db.create(title, self.root)
        for cwd in ("relative", r"\\server\share\project", self.home / "absent", self.root / ".."):
            with self.assertRaises(ValueError):
                self.db.create("实现", cwd)
        self.ui.inspect_current.assert_not_called()
        for digest in (None, "", "A" * 64, "a" * 63, "z" * 64, "https://example.invalid/chat/1"):
            self.ui.inspect_current.return_value = dict(self.current, conversation=digest)
            with self.assertRaises(ValueError):
                self.db.create("实现", self.root)
        self.ui.inspect_current.return_value = dict(self.current, ready=False)
        with self.assertRaises(ValueError):
            self.db.create("实现", self.root)
        self.ui.inspect_current.side_effect = ValueError("当前型号不符")
        with self.assertRaisesRegex(ValueError, "型号"):
            self.db.create("实现", self.root)
        self.assertFalse(self.db.SESSIONS.exists())

    def test_workspace_must_stay_local_and_available(self):
        with patch.object(
            self.db.ctypes.windll.kernel32, "GetDriveTypeW", return_value=4
        ), patch.object(Path, "is_dir", side_effect=AssertionError), self.assertRaises(ValueError):
            self.db.create("映射盘", self.root)
        self.ui.inspect_current.assert_not_called()
        uid = self.db.create("本地", self.root)["session"]
        self.root.rmdir()
        with self.assertRaises(ValueError):
            self.db.reserve(uid, self.job)
        self.assertEqual(self.db.target(uid)["state"], "ready")

    def test_ambiguous_names_never_select_the_wrong_chat(self):
        import desktop

        first = self.db.create("Worker", self.root)
        self.current["conversation"] = "b" * 64
        second = self.db.create("WORKER", self.home)
        for ref in (first, second):
            self.assertEqual(desktop.resolve("dsh", ref), dict(ref, key="dsh"))
            with self.assertRaises(ValueError):
                desktop.resolve("dsh", dict(session=ref["session"], title=ref["title"]))
        row = self.db.target(second["session"])
        self.s.write(self.db.SESSIONS / (second["session"] + ".json"), dict(row, cwd=str(self.root)))
        for ref in (first, second):
            with self.assertRaises(ValueError):
                self.db.reserve(ref["session"], self.job)

    def test_no_second_binding_even_across_projects(self):
        uid = self.db.create("Worker", self.root)["session"]
        for cwd in (self.root, self.home):
            with self.assertRaises(ValueError):
                self.db.create("不同名", cwd)
        self.current["conversation"] = "b" * 64
        with self.assertRaises(ValueError):
            self.db.create("WORKER", self.root)
        second = self.db.create("另一会话", self.home)["session"]
        row = self.db.target(second)
        self.s.write(self.db.SESSIONS / (second + ".json"), dict(row, conversation=self.digest))
        for key in (uid, second):
            with self.assertRaises(ValueError):
                self.db.target(key)
            with self.assertRaises(ValueError):
                self.db.reserve(key, self.job)
        self.assertFalse([r for r in self.db.index() if not r["blocked"]])

    def test_concurrent_reservations_keep_only_one_owner(self):
        uid = self.db.create("并发", self.root)["session"]
        barrier = threading.Barrier(2)

        def attempt(job):
            barrier.wait(timeout=5)
            try:
                return self.db.reserve(uid, job)["job"]
            except ValueError:
                return None

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(attempt, (self.job, self.other)))
        (winner,) = [job for job in results if job]
        loser = self.other if winner == self.job else self.job
        with self.assertRaises(ValueError):
            self.db.reserve(uid, winner)
        with self.assertRaises(ValueError):
            self.db.finish(uid, loser, True)
        with self.assertRaises(ValueError):
            self.db.finish(uid, winner, 1)
        with self.assertRaises(ValueError):
            self.db.release_unsent(uid, loser)
        self.db.finish(uid, winner, True)
        self.assertEqual(self.db.reserve(uid, loser)["mode"], "resume")
        self.db.release_unsent(uid, loser)
        self.assertIsNone(self.db.target(uid)["job"])

    def test_recovery_needs_verified_idle_exact_owner_and_all_locks(self):
        uid = self.db.create("中断", self.root)["session"]
        proof = dict(
            session=uid, job=self.job, evidence="已核实对话空闲", verified_idle=True, next_mode="resume"
        )
        for crashed in (False, True):
            self.db.reserve(uid, self.job)
            if not crashed:
                self.db.finish(uid, self.job, False)
            (row,) = self.db.index()
            self.assertEqual(row["state"], "running" if crashed else "uncertain")
            self.assertIn(self.job, row["blocked"])
            with self.assertRaises(ValueError):
                self.db.reserve(uid, self.other)
            for bad in (
                dict(proof, verified_idle=1),
                dict(proof, job=self.other),
                dict(proof, evidence=" "),
                dict(proof, next_mode="new"),
                dict(proof, extra=True),
            ):
                with self.assertRaises(ValueError):
                    self.db.recover(bad)
            for tag in (
                "desktop-queue",
                "dsh/" + uid,
                "status/" + self.job,
                "doubao-run/" + uid,
                "doubao-state/" + uid,
            ):
                with self.s.hold(tag), self.assertRaises(self.s.LockBusy):
                    self.db.recover(proof)
            self.assertEqual(
                self.db.recover(proof),
                dict(session=uid, job=self.job, mode="resume", published=False),
            )
            with self.assertRaises(ValueError):
                self.db.recover(proof)

    def test_invalid_or_unwritable_record_cannot_clear_a_reservation(self):
        uid = self.db.create("锁", self.root)["session"]
        for bad in (uid.upper(), uid.replace("db-", "wb-"), "../" + uid, None):
            with self.assertRaises(ValueError):
                self.db.reserve(bad, self.job)
        row = self.db.reserve(uid, self.job)
        path = self.db.SESSIONS / (uid + ".json")
        with patch.object(Path, "replace", side_effect=PermissionError), self.assertRaises(
            PermissionError
        ):
            self.db.finish(uid, self.job, True)
        self.assertEqual(self.db.target(uid), row)
        for bad in (
            dict(row, state="ready"),
            dict(row, state="unknown"),
            dict(row, job=None),
            dict(row, session="db-" + str(uuid.uuid4())),
            dict(row, mode="new"),
            dict(row, conversation=""),
            dict(row, url="private"),
            dict(row, updated="invalid"),
        ):
            self.s.write(path, bad)
            with self.assertRaises(ValueError):
                self.db.target(uid)
            seen = []
            with redirect_stderr(io.StringIO()):
                self.assertEqual(list(self.db.index(on_invalid=lambda *args: seen.append(args))), [])
            self.assertEqual(seen, [(uid, "锁")])
            with self.assertRaises(ValueError):
                self.db.create("新的名称", self.home)
        path.write_text('{"state":"ready","state":"running"}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "重复字段"):
            self.db.reserve(uid, self.other)


if __name__ == "__main__":
    unittest.main()
