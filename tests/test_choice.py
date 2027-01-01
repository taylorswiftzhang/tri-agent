"""Offline tests for provider selection, one logical implementer and two catalogs."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid


class Choice(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        home = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        stack.enter_context(
            patch.dict(
                os.environ,
                USERPROFILE=str(home),
                HOME=str(home),
                LOCALAPPDATA=str(home / "data"),
                APPDATA=str(home / "roaming"),
                CODEX_HOME=str(home / "codex"),
                DSH_HOME=str(home / ".dsh"),
            )
        )
        scripts = Path(__file__).resolve().parents[1] / "plugins/tri-agent/skills/tri-dispatch/scripts"
        stack.enter_context(patch.object(sys, "path", [str(scripts), *sys.path]))
        stack.enter_context(patch.dict(sys.modules))
        for name in ("desktop", "tri_sessions", "wb_sessions"):
            sys.modules.pop(name, None)
        self.db = Mock(spec=["create", "index", "recover", "check_workspace"])
        sys.modules["doubao_sessions"] = self.db
        stack.enter_context(patch("subprocess.Popen", side_effect=AssertionError))
        import desktop
        import tri_sessions
        import wb_sessions

        self.d, self.s, self.w = desktop, tri_sessions, wb_sessions
        self.assertTrue(self.d.HOME.is_relative_to(home))
        self.assertTrue(self.w.SESSIONS.is_relative_to(home))
        self.root = home / "中文目录"
        self.root.mkdir()
        self.plan = home / "plan.json"
        self.project = "双入口"
        self.binding = self.d.HOME / "projects" / self.s.project_file(self.project).name
        self.wb = self.w.create("实现", self.root)
        self.ref = dict(self.wb, session="db-" + str(uuid.uuid4()))
        self.agy = dict(self.wb, session=str(uuid.uuid4()), title="审查")
        self.db.create.return_value = self.ref
        self.row = dict(self.ref, source="doubao", blocked="", updated="2026-12-31T10:00:00+08:00")
        self.db.index.return_value = [self.row]
        stack.enter_context(
            patch.object(self.s, "agy_index", return_value=[dict(self.agy, blocked="")])
        )

    def cli(self, *args):
        with patch.object(sys, "argv", ["desktop.py", *args]), ExitStack() as stack, redirect_stdout(
            io.StringIO()
        ) as stdout, redirect_stderr(io.StringIO()):
            self.d.main(stack)
        return json.loads(stdout.getvalue())

    def select(self, **workers):
        self.d.write(self.plan, workers)
        return self.cli("--select", str(self.plan), "--project", self.project)["workers"]

    def test_catalogs_and_recovery_are_separate(self):
        created = self.cli("--bind-doubao", "--title", "实现", "--cwd", str(self.root))
        self.db.create.assert_called_once_with("实现", self.root)
        self.assertFalse(created["published"])
        self.assertEqual(created["source"], "doubao")
        self.assertEqual(created["mode"], "resume")
        self.assertEqual(created["session"], self.ref["session"])
        self.assertFalse(self.binding.exists())
        result = self.cli("--history", "doubao", "--title", "实", "--id", "db-", "--cwd", str(self.root))
        self.assertEqual(result["matches"], [self.row])
        for source in ("dsh", "workbuddy"):
            self.assertEqual(self.cli("--history", source)["matches"][0]["session"], self.wb["session"])
        proof = dict(
            session=self.ref["session"],
            job="0123456789",
            verified_idle=True,
            evidence="已核实任务结束",
            next_mode="resume",
        )
        self.db.recover.return_value = dict(proof, published=False)
        self.d.write(self.plan, proof)
        self.assertFalse(self.cli("--recover-doubao", str(self.plan))["published"])
        self.db.recover.assert_called_once_with(proof)
        with self.assertRaises(ValueError):
            self.cli("--recover-workbuddy", str(self.plan))
        self.d.write(self.plan, dict(proof, session=self.wb["session"]))
        with self.assertRaises(ValueError):
            self.cli("--recover-doubao", str(self.plan))
        self.db.recover.assert_called_once_with(proof)
        with self.assertRaises(SystemExit):
            self.cli("--bind-doubao", "--title", "缺目录")
        with self.assertRaises(SystemExit):
            self.cli("--recover-doubao", str(self.plan), "--title", "多余参数")

    def test_prefix_checked_at_logical_and_registration_boundaries(self):
        for name, ref in (("workbuddy", self.wb), ("doubao", self.ref)):
            self.assertTrue(self.s.valid_id("dsh", ref["session"]))
            self.assertEqual(self.d.logical_keys({name: ref}), {"dsh": ref})
            self.assertEqual(self.d.provider_for({"dsh": ref}), name)
            other = "doubao" if name == "workbuddy" else "workbuddy"
            for bad in ({other: ref}, {name: ref, other: {}}, {"dsh": ref, name: {}}):
                with self.subTest(plan=bad), self.assertRaises(ValueError):
                    self.d.logical_keys(bad)
            for key in ("dsh", name):
                with self.assertRaises(ValueError):
                    self.d.logical_keys({key: ref}, provider=other)
            with self.assertRaises(ValueError):
                self.select(**{other: ref})
            with self.assertRaises(ValueError):
                self.d.resolve(other, ref)
        self.db.index.assert_not_called()
        self.assertFalse(self.binding.exists())
        with self.assertRaisesRegex(ValueError, "wb-UUID"):
            self.w.reserve(self.ref["session"], "0123456789")

    def test_both_bindings_choose_one_without_switching_or_losing_agy(self):
        saved = self.select(workbuddy=self.wb, doubao=self.ref, agy=self.agy)
        self.assertEqual(saved, {"dsh": self.wb, "doubao": self.ref, "agy": self.agy})
        self.assertEqual(self.cli("--projects")[0]["workers"], saved)
        self.assertTrue(self.d.check_project(self.project)["ok"])
        self.assertEqual(self.select(dsh=self.ref), saved)
        with self.assertRaisesRegex(ValueError, "workbuddy.*doubao"):
            self.d.bindings_for_queue(self.project)
        with self.assertRaises(ValueError):
            self.d.bindings_for_queue(self.project, "unknown")
        self.assertEqual(self.d.bindings_for_queue(self.project, "agy"), {"agy": self.agy})
        check = ("--plan", str(self.plan), "--check", "--project", self.project)
        for name, ref in (("workbuddy", self.wb), ("doubao", self.ref)):
            expected = {"dsh": ref, "agy": self.agy}
            self.assertEqual(self.d.bindings_for_queue(self.project, name), expected)
            self.d.write(self.plan, {name: {}, "agy": {}})
            self.assertEqual(self.cli(*check)["targets"], expected)
        self.d.write(self.plan, {"dsh": {}})
        with self.assertRaises(ValueError):
            self.cli(*check)
        self.d.write(self.plan, {"agy": {}})
        self.assertEqual(self.cli(*check)["targets"], {"agy": self.agy})
        before = self.binding.read_bytes()
        with self.s.hold("dsh/" + self.ref["session"]), self.assertRaises(self.s.LockBusy):
            self.cli("--unbind", "doubao", "--project", self.project, "--id", self.ref["session"])
        self.assertEqual(self.binding.read_bytes(), before)
        self.cli("--unbind", "doubao", "--project", self.project, "--id", self.ref["session"])
        self.assertEqual(self.d.bindings_for_queue(self.project), {"dsh": self.wb, "agy": self.agy})
        self.assertEqual(self.d.bindings_for_queue(self.project, "doubao"), {"agy": self.agy})

    def test_rebinding_is_atomic_and_unbinding_requires_the_matching_provider(self):
        saved = self.select(dsh=self.wb, agy=self.agy)
        self.assertEqual(self.select(doubao=self.ref), dict(saved, doubao=self.ref))
        before = self.binding.read_bytes()
        changed = self.w.create("新会话", self.root)
        with self.assertRaises(ValueError):
            self.select(workbuddy=changed, doubao=dict(self.ref, title="已失效"))
        with self.assertRaises(ValueError):
            self.select(dsh=self.ref, doubao=self.ref)
        for name, ref in (("workbuddy", self.ref), ("doubao", self.wb)):
            with self.assertRaises(SystemExit):
                self.cli("--unbind", name, "--project", self.project, "--id", ref["session"])
        self.assertEqual(self.binding.read_bytes(), before)
        self.cli("--unbind", "workbuddy", "--project", self.project, "--id", self.wb["session"])
        self.assertEqual(self.d.bindings_for_queue(self.project), {"dsh": self.ref, "agy": self.agy})
        self.assertEqual(self.d.bindings_for_queue(self.project, "workbuddy"), {"agy": self.agy})

    def test_legacy_binding_is_preserved_and_never_used_for_dispatch(self):
        legacy = dict(self.wb, session="session-" + str(uuid.uuid4()))
        self.d.write(self.binding, dict(project=self.project, workers={"dsh": legacy}))
        self.assertEqual(self.select(doubao=self.ref), {"dsh": legacy, "doubao": self.ref})
        self.assertEqual(self.d.bindings_for_queue(self.project), {"dsh": self.ref})
        self.assertEqual(self.d.bindings_for_queue(self.project, "workbuddy"), {})
        with self.assertRaises(ValueError):
            self.select(workbuddy=self.wb)
        with self.assertRaises(ValueError):
            self.d.logical_keys({"dsh": legacy})
        self.cli("--unbind", "dsh", "--project", self.project, "--id", legacy["session"])
        self.assertEqual(self.d.bindings_for_queue(self.project), {"dsh": self.ref})

    def test_resolve_validates_identity_workspace_and_busy_state(self):
        with patch.object(self.w, "index", side_effect=AssertionError):
            self.assertEqual(self.d.resolve("dsh", self.ref), dict(self.ref, key="dsh"))
            self.db.check_workspace.assert_called_once_with(str(self.root))
            for bad in (
                dict(self.ref, title="错误"),
                dict(self.ref, cwd=str(self.root.parent)),
                dict(self.ref, session="db-" + str(uuid.uuid4())),
            ):
                with self.assertRaises(ValueError):
                    self.d.resolve("dsh", bad)
            for rows in ([dict(self.row, blocked="占用")], [self.row, self.row]):
                self.db.index.return_value = rows
                with self.assertRaises(ValueError):
                    self.d.resolve("dsh", self.ref)

    def test_wrong_prefix_in_saved_project_fails_closed(self):
        for key, ref in (("doubao", self.wb), ("dsh", self.ref)):
            self.d.write(self.binding, dict(project=self.project, workers={key: ref}))
            with self.assertRaises(ValueError):
                self.d.bindings_for_queue(self.project)


if __name__ == "__main__":
    unittest.main()
