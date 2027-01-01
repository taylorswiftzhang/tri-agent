"""Offline tests for local WorkBuddy Code registration and dispatch reservations."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import uuid


class WorkBuddySessions(unittest.TestCase):
    job = "01a23b45cd"
    other = "fedcba9876"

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
        stack.enter_context(patch.dict(sys.modules))
        for name in ("desktop", "tri_sessions", "wb_sessions"):
            sys.modules.pop(name, None)
        import desktop
        import tri_sessions
        import wb_sessions

        self.d, self.s, self.w = desktop, tri_sessions, wb_sessions
        self.assertEqual(self.s.HOME, self.home)
        self.assertEqual(self.w.SESSIONS, self.home / "data/tri-agent/workbuddy/sessions")
        self.assertTrue(self.d.HOME.is_relative_to(self.home))
        self.root = self.home / "中文项目"
        self.root.mkdir()
        self.plan = self.home / "input.json"
        self.project = "示例"
        self.binding = self.d.HOME / "projects" / self.s.project_file(self.project).name

    def cli(self, *args):
        with patch.object(sys, "argv", ["desktop.py", *args]), ExitStack() as stack, redirect_stdout(
            io.StringIO()
        ) as stdout:
            self.d.main(stack)
        return json.loads(stdout.getvalue())

    def proof(self, uid, mode="resume"):
        return dict(
            session=uid,
            job=self.job,
            verified_idle=True,
            evidence="已核实任务退出及该 ID 的会话状态",
            next_mode=mode,
        )

    def test_registration_is_local_and_history_aliases_exclude_legacy(self):
        with patch("subprocess.Popen", side_effect=AssertionError), patch.object(
            self.s, "legacy_dsh_index", side_effect=AssertionError
        ):
            row = self.cli("--new-workbuddy", "--title", "实现", "--cwd", str(self.root))
            self.assertFalse(row["published"])
            self.assertEqual(row["source"], "workbuddy")
            self.assertEqual(row["mode"], "new")
            self.assertRegex(row["session"], "^wb-" + self.s.UID + "$")
            args = ("--cwd", str(self.root), "--id", row["session"][:10], "--title", "实")
            results = self.cli("--history", "workbuddy", *args)
            self.assertEqual(results, self.cli("--history", "dsh", *args))
            self.assertEqual(results["total"], 1)
            self.assertEqual(results["matches"][0]["state"], "ready")
            self.assertFalse(self.binding.exists())
            self.assertFalse(self.d.HOME.exists())
            self.assertEqual(list(self.root.iterdir()), [])
            ref = {key: row[key] for key in ("session", "cwd", "title")}
            self.d.write(self.plan, {"dsh": ref})
            selected = self.cli("--select", str(self.plan), "--project", self.project)
            self.assertEqual(selected["workers"], {"dsh": ref})
            self.assertTrue(self.d.check_project(self.project)["ok"])
            self.assertEqual(self.d.bindings_for_queue(self.project), {"dsh": ref})
            self.cli("--unbind", "dsh", "--project", self.project, "--id", ref["session"])
            self.assertFalse(self.binding.exists())
            self.assertEqual(self.cli("--history", "workbuddy"), results)

    def test_bad_registration_and_ambiguous_selection(self):
        args = ("--new-workbuddy", "--title", "实现", "--cwd", str(self.root))
        for bad in (
            args[:-2],
            args + ("--check",),
            args + ("--project", "x"),
            args + ("--title", "其他"),
            args + ("--cwd", str(self.home)),
        ):
            with self.subTest(bad=bad), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.cli(*bad)
        for bad in ("", " ", " 实现", "a\nb"):
            with self.assertRaises(ValueError):
                self.w.create(bad, self.root)
        for bad in ("relative", r"\\server\share\project", self.home / "absent", self.root / ".."):
            with self.assertRaises(ValueError):
                self.w.create("实现", bad)
        with patch.object(self.w.ctypes.windll.kernel32, "GetDriveTypeW", return_value=4), patch.object(
            Path, "is_dir", side_effect=AssertionError
        ), self.assertRaises(ValueError):
            self.w.create("实现", self.root)
        self.assertFalse(self.w.SESSIONS.exists())
        ref = self.w.create("实现", self.root)
        with self.assertRaises(ValueError):
            self.w.create("实现", self.root)
        self.w.create("实现", self.home)
        self.assertEqual(self.d.resolve("dsh", ref)["session"], ref["session"])
        for bad in (
            dict(ref, session=ref["session"].upper()),
            dict(ref, cwd=str(self.home)),
            dict(ref, title="其他"),
            dict(session=ref["session"], title=ref["title"]),
        ):
            with self.assertRaises(ValueError):
                self.d.resolve("dsh", bad)

    def test_old_project_is_read_only_for_dsh_and_keeps_agy(self):
        old = dict(session="session-" + str(uuid.uuid4()), title="实现", cwd=str(self.root))
        agy = dict(session=str(uuid.uuid4()), title="审核", cwd=str(self.root))
        legacy_dir = self.home / ".dsh/sessions/batch" / old["session"]
        legacy_dir.mkdir(parents=True)
        cache = self.home / ".dsh/storages/session_projcache/sessions" / (old["session"] + ".json")
        identity = dict(sessionId=old["session"], createdAt=1700000000000, cwd=old["cwd"])
        self.d.write(cache, {"record": dict(identity=identity, rows={"title": {"val": "实现"}})})
        before = cache.read_bytes()
        self.assertEqual(self.cli("--history", "dsh")["total"], 0)
        self.assertEqual(self.cli("--history", "legacy-dsh")["matches"][0]["session"], old["session"])
        self.assertTrue(self.s.record_id("dsh", old["session"]))
        self.assertFalse(self.s.valid_id("dsh", old["session"]))
        with self.assertRaises(ValueError):
            self.w.reserve(old["session"], self.job)
        self.d.write(self.binding, dict(project=self.project, workers=dict(agy=agy, dsh=old)))
        self.assertEqual(self.d.bindings_for_queue(self.project), {"agy": agy})
        self.assertEqual(self.cli("--projects")[0]["workers"]["dsh"], old)
        with patch.object(self.s, "agy_index", return_value=[dict(agy, blocked="")]):
            checks = self.d.check_project(self.project)
            self.assertFalse(checks["ok"])
            self.assertTrue(checks["workers"]["agy"]["ok"])
            self.assertFalse(checks["workers"]["dsh"]["ok"])
            self.d.write(self.plan, {"agy": {}})
            self.cli("--plan", str(self.plan), "--project", self.project, "--check")
        bound = self.binding.read_bytes()
        new = self.w.create("实现", self.root)
        for ref in (old, new):
            self.d.write(self.plan, {"dsh": ref})
            with self.assertRaises(ValueError):
                self.cli("--select", str(self.plan), "--project", self.project)
            with self.assertRaises(ValueError):
                self.cli("--plan", str(self.plan), "--project", self.project, "--check")
        self.assertEqual(self.binding.read_bytes(), bound)
        self.cli("--unbind", "dsh", "--project", self.project, "--id", old["session"])
        self.assertEqual(self.d.bindings_for_queue(self.project), {"agy": agy})
        self.cli("--select", str(self.plan), "--project", self.project)
        self.assertEqual(self.d.bindings_for_queue(self.project), {"agy": agy, "dsh": new})
        self.assertEqual(cache.read_bytes(), before)
        self.assertTrue(legacy_dir.is_dir())
        with self.assertRaises(ValueError):
            self.d.resolve("dsh", old)

    def test_concurrent_reservations_have_one_owner_and_resume_only_after_success(self):
        ref = self.w.create("并发", self.root)
        uid = ref["session"]
        barrier = threading.Barrier(2)

        def attempt(job):
            barrier.wait(timeout=5)
            try:
                return job, self.w.reserve(uid, job)
            except ValueError:
                return job, None

        with ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(attempt, [self.job, self.other]))
        ((winner, row),) = [(k, v) for k, v in outcomes if v]
        (loser,) = [k for k, v in outcomes if v is None]
        self.assertEqual(row, dict(ref, mode="new"))
        with self.assertRaises(ValueError):
            self.d.resolve("dsh", ref)
        with self.assertRaises(ValueError):
            self.w.finish(uid, loser, True)
        with self.assertRaises(ValueError):
            self.w.finish(uid, winner, 1)
        self.w.finish(uid, winner, True)
        self.assertEqual(self.w.reserve(uid, loser), dict(ref, mode="resume"))
        self.w.finish(uid, loser, False)
        with self.assertRaises(ValueError):
            self.w.recover(dict(self.proof(uid, "new"), job=loser))

    def test_failed_or_interrupted_run_needs_exact_manual_proof_and_idle_locks(self):
        for crashed in (False, True):
            ref = self.w.create("中断" if crashed else "失败", self.root)
            uid = ref["session"]
            proof = self.proof(uid, "new" if crashed else "resume")
            self.w.reserve(uid, self.job)
            if not crashed:
                self.w.finish(uid, self.job, False)
            row = self.cli("--history", "workbuddy", "--id", uid)["matches"][0]
            self.assertEqual(row["state"], "running" if crashed else "uncertain")
            self.assertEqual(row["job"], self.job)
            with self.assertRaises(ValueError):
                self.w.reserve(uid, self.other)
            for bad in (
                dict(proof, verified_idle=1),
                dict(proof, evidence=" "),
                dict(proof, job=self.other),
                dict(proof, next_mode="auto"),
            ):
                with self.assertRaises(ValueError):
                    self.w.recover(bad)
            for tag in (
                "desktop-queue",
                "dsh/" + uid,
                "status/" + self.job,
                "workbuddy-run/" + uid,
                "workbuddy-state/" + uid,
            ):
                with self.s.hold(tag), self.assertRaises(self.s.LockBusy):
                    self.w.recover(proof)
            self.d.write(self.plan, proof)
            result = self.cli("--recover-workbuddy", str(self.plan))
            self.assertFalse(result["published"])
            with self.assertRaises(ValueError):
                self.w.recover(proof)
            self.assertEqual(self.w.reserve(uid, self.other), dict(ref, mode=proof["next_mode"]))

    def test_invalid_or_unwritable_metadata_keeps_reservation_closed(self):
        ref = self.w.create("锁", self.root)
        uid = ref["session"]
        path = self.w.SESSIONS / (uid + ".json")
        self.w.reserve(uid, self.job)
        before = path.read_bytes()
        with patch.object(Path, "replace", side_effect=PermissionError), self.assertRaises(
            PermissionError
        ):
            self.w.finish(uid, self.job, True)
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse(list(path.parent.glob("*.tmp")))
        row = self.d.read(path)
        for bad in (
            dict(row, state="ready"),
            dict(row, state="unknown"),
            dict(row, job=None),
            dict(row, session="wb-" + str(uuid.uuid4())),
            dict(row, mode="auto"),
        ):
            self.d.write(path, bad)
            with self.assertRaises(ValueError):
                self.w.reserve(uid, self.other)
            with self.assertRaisesRegex(ValueError, "索引不完整"):
                self.d.resolve("dsh", ref)
        path.write_text('{"state":"ready","state":"running"}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "重复字段"):
            self.w.reserve(uid, self.other)


if __name__ == "__main__":
    unittest.main()
