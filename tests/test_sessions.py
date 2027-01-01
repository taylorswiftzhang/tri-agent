"""Offline Windows session checks using only temporary indexes and bindings."""
from contextlib import ExitStack, closing, redirect_stdout, redirect_stderr
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid


class Sessions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="tri-agent-sessions-")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        env = patch.dict(
            os.environ,
            USERPROFILE=str(self.home),
            HOME=str(self.home),
            APPDATA=str(self.home / "roaming"),
            CODEX_HOME=str(self.home / "codex"),
            LOCALAPPDATA=str(self.home / "data"),
            DSH_HOME=str(self.home / ".dsh"),
        )
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(setattr, sys, "path", sys.path.copy())
        sys.path.insert(
            0,
            str(Path(__file__).resolve().parents[1] / "plugins/tri-agent/skills/tri-dispatch/scripts"),
        )
        modules = patch.dict(sys.modules)
        modules.start()
        self.addCleanup(modules.stop)
        for name in ("desktop", "tri_sessions", "wb_sessions"):
            sys.modules.pop(name, None)
        import desktop
        import tri_sessions
        import wb_sessions

        self.d, self.s, self.w = desktop, tri_sessions, wb_sessions
        self.assertEqual(self.w.SESSIONS, self.home / "data/tri-agent/workbuddy/sessions")
        self.assertEqual(self.s.HOME, self.home)
        self.assertTrue(self.d.HOME.is_relative_to(self.home))
        self.root = self.home / "中文项目"
        self.root.mkdir()

    def agy(self, title="审查", *, links=None, date=1700000000000, busy=0):
        db = self.home / ".gemini/antigravity/conversation_summaries.db"
        db.parent.mkdir(parents=True, exist_ok=True)
        uid = str(uuid.uuid4())
        if links is None:
            links = [self.root.as_uri()]
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS conversation_summaries (
                         conversation_id, title, last_modified_time, workspace_uris,
                         status, not_fully_idle, parent_conversation_id)"""
            )
            conn.execute(
                "INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?)",
                (uid, title, date, json.dumps(links), "IDLE", busy, ""),
            )
        return dict(session=uid, title=title, cwd=str(self.root))

    def test_agy_requires_one_local_workspace(self):
        uri = self.root.as_uri()
        mixed = self.agy(links=[uri, "untitled:document"])
        for collecting in (False, True):
            with self.subTest(collecting=collecting), self.assertRaisesRegex(ValueError, "唯一"):
                self.d.resolve("agy", mixed, collecting=collecting)
        broken = self.agy("字典", links={uri: True})
        with self.assertRaises(ValueError):
            self.d.resolve("agy", broken)
        combined = self.agy("混合忙碌", links=[uri, "untitled:document"], busy=1)
        with self.assertRaisesRegex(ValueError, "唯一"):
            self.d.resolve("agy", combined, collecting=True)
        busy = self.agy("忙碌", busy=1)
        with self.assertRaises(ValueError):
            self.d.resolve("agy", busy)
        self.assertEqual(self.d.resolve("agy", busy, collecting=True)["session"], busy["session"])

    def test_agy_bad_rows_do_not_hide_other_sessions(self):
        self.agy("溢出日期", date=1e300)
        self.agy(123)
        self.agy(b"bytes")
        corrupt = self.agy("编码错误")
        db = self.home / ".gemini/antigravity/conversation_summaries.db"
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute(
                "UPDATE conversation_summaries SET title=CAST(x'FF' AS TEXT) "
                "WHERE conversation_id=?",
                (corrupt["session"],),
            )
        valid = self.agy("正常")
        self.assertEqual([r["session"] for r in self.s.agy_index()], [valid["session"]])
        self.assertEqual(self.d.resolve("agy", valid)["title"], "正常")

    def binding_path(self, name):
        return self.d.HOME / "projects" / self.s.project_file(name).name

    def test_saved_binding_cannot_inject_a_task_or_drop_identity(self):
        ref = self.agy()
        path = self.binding_path("绑定")
        for bad in (
            dict(ref, task="覆盖任务"),
            dict(ref, outputs=["extra.txt"]),
            dict(ref, session="session-" + ref["session"]),
            dict(ref, title=" "),
            dict(ref, cwd="relative"),
            dict(ref, cwd=None),
            {k: v for k, v in ref.items() if k != "cwd"},
            [],
        ):
            self.d.write(path, dict(project="绑定", workers={"agy": bad}))
            with self.subTest(ref=bad), self.assertRaises(ValueError):
                self.d.bindings_for_queue("绑定")
        self.d.write(path, dict(project="绑定", workers={"agy": ref}))
        self.assertEqual(self.d.bindings_for_queue("绑定"), {"agy": ref})

    def test_overlapping_writes_do_not_steal_each_others_temp_file(self):
        target = self.root / "status.json"
        original_replace = Path.replace
        staged = []

        def interleave(path, dest):
            staged.append(path)
            if len(staged) == 1:
                self.d.write(target, {"writer": 2})
                self.assertEqual(self.d.read(target), {"writer": 2})
            return original_replace(path, dest)

        with patch.object(Path, "replace", interleave):
            self.d.write(target, {"writer": 1})
        self.assertEqual(len(set(staged)), 2)
        self.assertEqual(self.d.read(target), {"writer": 1})
        with patch.object(Path, "replace", side_effect=PermissionError), self.assertRaises(
            PermissionError
        ):
            self.d.write(target, {"writer": 3})
        self.assertEqual(self.d.read(target), {"writer": 1})
        self.assertEqual(list(self.root.iterdir()), [target])

    def legacy_dsh(self, working, title="实现"):
        uid = "session-" + str(uuid.uuid4())
        home = self.home / ".dsh"
        (home / "sessions" / "batch" / uid).mkdir(parents=True)
        identity = dict(sessionId=uid, createdAt=1700000000000, cwd=str(self.root))
        rows = dict(title={"val": title}, workingDirectory={"val": working})
        self.d.write(
            home / "storages/session_projcache/sessions" / (uid + ".json"),
            {"record": dict(identity=identity, rows=rows)},
        )
        return dict(session=uid, title=title, cwd=str(self.root))

    def cli(self, *args):
        with patch.object(sys, "argv", ["desktop.py", *args]), ExitStack() as stack, redirect_stdout(
            io.StringIO()
        ) as output:
            self.d.main(stack)
        return json.loads(output.getvalue())

    def test_legacy_cwd_history_cannot_be_used_for_selection_or_preflight(self):
        spelling = self.root.as_posix().upper() + "/"
        old = self.legacy_dsh(spelling)
        different = self.legacy_dsh(str(self.home), "不符")
        rows = {r["session"]: r for r in self.cli("--history", "legacy-dsh")["matches"]}
        self.assertEqual(rows[old["session"]]["cwd"], str(self.root))
        self.assertIn("仅供查阅", rows[old["session"]]["blocked"])
        self.assertIn("不一致", rows[different["session"]]["blocked"])
        plan = self.home / "plan.json"
        unregistered = dict(old, session="wb-" + str(uuid.uuid4()))
        for ref in (old, different, unregistered):
            self.d.write(plan, {"dsh": ref})
            with self.subTest(ref=ref), self.assertRaises(ValueError):
                self.d.resolve("dsh", ref)
            with self.assertRaises(ValueError):
                self.cli("--select", str(plan), "--project", "项目")
            with self.assertRaises(ValueError):
                self.cli("--plan", str(plan), "--check")
        self.assertFalse(self.binding_path("项目").exists())
        self.assertFalse(self.w.SESSIONS.exists())

    def test_windows_cwd_spelling_is_consistent_for_workbuddy_and_checks(self):
        spelling = self.root.as_posix().upper() + "/"
        ref = self.w.create("实现", self.root)
        self.assertEqual(self.d.resolve("dsh", dict(ref, cwd=spelling))["cwd"], str(self.root))
        plan = self.home / "plan.json"
        self.d.write(plan, {"dsh": ref})
        self.cli("--select", str(plan), "--project", "项目")
        self.d.write(plan, {"dsh": {"cwd": spelling}})
        result = self.cli("--plan", str(plan), "--check", "--project", "项目")
        self.assertEqual(result["targets"]["dsh"], ref)
        with self.assertRaises(ValueError):
            self.d.resolve("dsh", dict(ref, cwd=str(self.home)))
        self.d.write(plan, {"dsh": {"cwd": str(self.home)}})
        with self.assertRaises(ValueError):
            self.cli("--plan", str(plan), "--check", "--project", "项目")

    def test_history_orders_subseconds_and_repeated_wall_times(self):
        self.agy("中文旧", date=1700000000100)
        newer = self.agy("中文新", date=1700000000900)
        query = SimpleNamespace(history="agy", title="中文", cwd=self.root, id=None, limit=1)
        with self.subTest("同一秒"):
            self.assertEqual(self.s.history(query)["matches"][0]["session"], newer["session"])
        with self.subTest("小数秒"):
            self.assertEqual(
                self.s.local_date("2023-11-14T22:13:20.9Z"), self.s.local_date(1700000000900)
            )
        with self.subTest("夏令时结束"):
            rows = [
                dict(
                    title="中文", cwd=str(self.root), session="old", updated="2026-11-01T01:59:00-04:00"
                ),
                dict(
                    title="中文", cwd=str(self.root), session="new", updated="2026-11-01T01:01:00-05:00"
                ),
            ]
            with patch.object(self.s, "agy_index", return_value=rows):
                self.assertEqual(self.s.history(query)["matches"][0]["session"], "new")

    def test_same_title_requires_unique_directory_and_exact_id(self):
        first = self.agy("同名")
        second = self.agy("同名", links=[self.home.as_uri()])
        second["cwd"] = str(self.home)
        self.assertEqual(self.d.resolve("agy", first)["session"], first["session"])
        self.assertEqual(self.d.resolve("agy", second)["session"], second["session"])
        for wrong in (
            dict(first, session=second["session"]),
            dict(first, title="同名 "),
            dict(first, session=first["session"][:8]),
            dict(first, cwd=None),
            dict(first, cwd="中文项目"),
            dict(session=first["session"], title=first["title"]),
        ):
            with self.subTest(spec=wrong), self.assertRaises(ValueError):
                self.d.resolve("agy", wrong)
        self.agy("同名")
        with self.assertRaises(ValueError):
            self.d.resolve("agy", first)
        rows = list(self.s.agy_index())
        rows.append(dict(rows[0], cwd=str(self.home), session=second["session"], title="另一个标题"))
        with patch.object(self.s, "agy_index", return_value=iter(rows)), self.assertRaises(ValueError):
            self.d.resolve("agy", second)

    def test_catalog_isolates_damaged_and_misnamed_bindings(self):
        good = dict(project="正常", workers={"agy": self.agy()})
        self.d.write(self.binding_path("正常"), good)
        self.binding_path("损坏").write_text("{", encoding="utf-8")
        self.d.write(self.binding_path("错名"), good)
        self.d.write(self.binding_path("错误结构"), ["secret"])
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.cli("--projects"), [good])
        self.assertEqual(len(err.getvalue().splitlines()), 3)
        self.assertNotIn("secret", err.getvalue())
        for name in ("损坏", "错名", "错误结构"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.cli("--projects", "--project", name)
        self.assertEqual(self.cli("--projects", "--project", "正常"), [good])
        self.assertEqual(self.cli("--projects", "--project", "不存在"), [])


if __name__ == "__main__":
    unittest.main()
