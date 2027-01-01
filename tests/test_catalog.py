"""Offline Windows session checks using only temporary indexes and bindings."""
from contextlib import ExitStack, closing, redirect_stdout, redirect_stderr
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid


class Catalog(unittest.TestCase):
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
        self.dsh_home = self.home / ".dsh"
        self.plan = self.home / "plan.json"
        self.binding = self.d.HOME / "projects" / self.s.project_file("测试").name

    def agy(self, title="审查", *, sid=None, links=None, date=1700000000000, busy=0):
        db = self.home / ".gemini/antigravity/conversation_summaries.db"
        db.parent.mkdir(parents=True, exist_ok=True)
        uid = sid or str(uuid.uuid4())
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

    def cli(self, *args):
        with patch.object(sys, "argv", ["desktop.py", *args]), ExitStack() as stack, redirect_stdout(
            io.StringIO()
        ) as output:
            self.d.main(stack)
        return json.loads(output.getvalue())

    def save(self, **workers):
        self.d.write(self.binding, dict(project="测试", workers=workers))

    def test_rebinding_cannot_interleave_with_publication(self):
        bound, other = self.agy("旧目标"), self.agy("新目标")
        self.save(agy=bound)
        self.d.write(self.plan, {"agy": other})
        with self.s.hold("desktop-queue"), self.assertRaises(self.s.LockBusy):
            self.cli("--select", str(self.plan), "--project", "测试")
        self.assertEqual(self.d.bindings_for_queue("测试")["agy"], bound)
        self.cli("--select", str(self.plan), "--project", "测试")
        self.assertEqual(self.d.bindings_for_queue("测试")["agy"], other)

    def test_metadata_plan_matches_bound_target_even_with_explicit_fields(self):
        bound, other = self.agy(), self.agy("其他")
        check = ("--plan", str(self.plan), "--check", "--project", "测试")
        self.d.write(self.plan, {"agy": other})
        with self.assertRaises(ValueError):
            self.cli(*check)
        self.save(agy=bound)
        for wrong in (other, dict(title="其他"), dict(session=other["session"])):
            self.d.write(self.plan, {"agy": wrong})
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                self.cli(*check)
        for partial in ({}, dict(title=bound["title"]), dict(session=bound["session"])):
            self.d.write(self.plan, {"agy": partial})
            self.assertEqual(self.cli(*check)["targets"], {"agy": bound})
        self.d.write(self.plan, {"agy": other})
        self.assertEqual(self.cli(*check[:-2])["targets"], {"agy": other})
        self.cli("--select", str(self.plan), "--project", "测试")
        self.assertEqual(self.d.bindings_for_queue("测试"), {"agy": other})

    def test_history_filters_are_explicit_and_never_ignored(self):
        ref = self.agy()
        self.d.write(self.plan, {"agy": ref})
        for args in (
            ("--history", "agy", "--id", ""),
            ("--history", "agy", "--cwd", "relative"),
            ("--history", "agy", "--title", " "),
            ("--history", "agy", "--project", ""),
            ("--projects", "--limit", "2"),
            ("--select", str(self.plan), "--project", "测试", "--limit", "12"),
        ):
            with self.subTest(args=args), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.cli(*args)
        self.assertFalse(self.binding.exists())
        result = self.cli(
            "--history",
            "agy",
            "--id",
            ref["session"][:8],
            "--cwd",
            str(self.root),
            "--title",
            "查",
            "--limit",
            "1",
        )
        self.assertEqual(result["matches"][0]["session"], ref["session"])

    def legacy_dsh(self, title="实现", *, created=1700000000000, **values):
        uid = "session-" + str(uuid.uuid4())
        (self.dsh_home / "sessions" / "batch" / uid).mkdir(parents=True)
        path = self.dsh_home / "storages/session_projcache/sessions" / (uid + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        identity = dict(sessionId=uid, createdAt=created, cwd=str(self.root))
        rows = {k: {"val": v} for k, v in dict(title=title, **values).items()}
        path.write_text(json.dumps({"record": dict(identity=identity, rows=rows)}), encoding="utf8")
        return dict(session=uid, title=title, cwd=str(self.root)), path

    def test_bad_dsh_cache_is_isolated_and_invalid_turns_never_look_idle(self):
        good, _ = self.legacy_dsh()
        self.legacy_dsh("无效边界", turnBoundary=[])
        self.legacy_dsh("无效信息", sessionListMetadata=False)
        self.legacy_dsh("坏编码\udc00")
        _, broken = self.legacy_dsh("过深")
        broken.write_text("[" * 2000 + "]" * 2000, encoding="utf8")
        with redirect_stderr(io.StringIO()) as err:
            result = self.cli("--history", "legacy-dsh")
            self.assertEqual([r["session"] for r in result["matches"]], [good["session"]])
            self.assertTrue(result["matches"][0]["blocked"])
            self.assertEqual(result["matches"][0]["source"], "legacy-dsh")
            self.assertNotIn("坏编码", err.getvalue())
            self.assertEqual(self.cli("--history", "dsh")["total"], 0)
            with self.assertRaisesRegex(ValueError, "仅供查阅"):
                self.d.resolve("dsh", good)

    def test_time_zero_compact_offsets_and_cross_day_order(self):
        self.legacy_dsh("零点", sessionListMetadata={"lastPromptAt": 0})
        self.legacy_dsh("翌日", created="2025-01-01T12:00:00.125+1400")
        self.legacy_dsh("前日", created="2024-12-31T16:00:00.12-0600")
        self.legacy_dsh("非法分钟", created="2025-01-02T01:00:00+01:60")
        self.legacy_dsh("非法布尔值", created=True)
        with redirect_stderr(io.StringIO()):
            rows = self.cli("--history", "legacy-dsh")["matches"]
        self.assertEqual([r["title"] for r in rows], ["翌日", "前日", "零点"])
        self.assertEqual(rows[0]["updated"], self.s.local_date("2024-12-31T22:00:00.125Z"))
        self.assertEqual(rows[-1]["updated"], self.s.local_date("1970-01-01T00:00:00Z"))

    def test_workspace_metadata_rejects_network_device_or_ambiguous_paths(self):
        uri = self.root.as_uri()
        for i, bad in enumerate(
            (
                "file:////server/share/project",
                "file:relative",
                uri + "/%2e%2e",
                uri + "/%00",
                uri + "/%FF",
                uri + "/%GG",
                uri + "/alias.",
            )
        ):
            ref = self.agy(str(i), links=[bad])
            with self.subTest(uri=bad):
                (row,) = self.s.agy_index(ref["session"])
                self.assertTrue(row["blocked"])
                self.assertEqual(row["cwd"], "")
        valid = self.agy(links=[uri.replace(":/", "%3a/", 2).replace("file%3a", "file:")])
        self.assertEqual(self.d.resolve("agy", valid)["cwd"], str(self.root))
        ref, cache = self.legacy_dsh()
        for cwd in (r"\\server\share\project", r"\\?\C:\work", str(self.root / "..")):
            data = self.d.read(cache)
            data["record"]["identity"]["cwd"] = cwd
            self.d.write(cache, data)
            with self.subTest(cwd=cwd):
                (row,) = self.s.legacy_dsh_index()
                self.assertTrue(row["blocked"])
                self.assertEqual(row["cwd"], "")
                self.save(dsh=dict(ref, cwd=cwd))
                with self.assertRaises(ValueError):
                    self.d.bindings_for_queue("测试")

    def test_hidden_duplicate_id_or_title_still_blocks_selection(self):
        original = self.agy("项目 A")
        self.agy(b"broken", sid=original["session"])
        same_title = self.agy("项目 B")
        self.agy(" 项目 b ", date="unknown")
        mixed = self.agy("项目 C")
        self.agy("项目 C", links=[self.home.as_uri(), "untitled:doc"])
        good = self.agy("项目 D")
        for ref in (original, same_title, mixed):
            with self.subTest(ref=ref), self.assertRaises(ValueError):
                self.d.resolve("agy", ref)
        self.assertEqual(self.d.resolve("agy", good)["session"], good["session"])
        dsh = self.w.create("开发", self.root)
        self.legacy_dsh("开发", created="unknown")
        self.assertEqual(self.d.resolve("dsh", dsh)["session"], dsh["session"])
        hidden = self.w.create("别名", self.root)
        path = self.w.SESSIONS / (hidden["session"] + ".json")
        self.d.write(path, dict(self.d.read(path), title="开发", updated="unknown"))
        with self.assertRaisesRegex(ValueError, "索引不完整"):
            self.d.resolve("dsh", dsh)

    def test_check_project_reports_each_saved_worker_without_writing(self):
        agy = self.agy()
        dsh = self.w.create("实现", self.root)
        self.save(agy=agy, dsh=dsh)
        before = self.binding.read_bytes()
        args = ("--projects", "--check", "--project", "测试")
        with patch.object(self.d, "write", side_effect=AssertionError):
            result = self.cli(*args)
        self.assertTrue(result["ok"])
        self.assertFalse(result["published"])
        self.assertEqual(result["mode"], "metadata_only")
        self.assertEqual(set(result["workers"]), {"agy", "dsh"})
        self.agy()
        mixed = self.cli(*args)
        self.assertFalse(mixed["ok"])
        self.assertIn("唯一", mixed["workers"]["agy"]["error"])
        self.assertTrue(mixed["workers"]["dsh"]["ok"])
        self.assertEqual(self.binding.read_bytes(), before)
        self.assertEqual(self.cli("--projects")[0]["workers"], {"agy": agy, "dsh": dsh})
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.cli("--projects", "--check")
        with self.assertRaises(ValueError):
            self.cli("--projects", "--check", "--project", "不存在")

    def test_unbind_needs_explicit_project_role_and_exact_current_id(self):
        agy = self.agy()
        dsh, cache = self.legacy_dsh()
        self.save(agy=agy, dsh=dsh)
        before = self.binding.read_bytes()
        args = ("--unbind", "agy", "--project", "测试", "--id", agy["session"])
        for bad in (
            args[:-2],
            args[:2] + args[4:],
            args[:-1] + (agy["session"][:8],),
            args + ("--project", "测试"),
            args + ("--id", agy["session"]),
            args + ("--unbind", "agy"),
            args + ("--check",),
            args + ("--title", "审查"),
        ):
            with self.subTest(bad=bad), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.cli(*bad)
        for bad in (args[:-1] + (str(uuid.uuid4()),), args[:3] + ("其他",) + args[4:]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.cli(*bad)
        for tag in ("desktop-project/测试", "desktop-queue", "agy/" + agy["session"]):
            with self.subTest(tag=tag), self.s.hold(tag), self.assertRaises(self.s.LockBusy):
                self.cli(*args)
        self.assertEqual(self.binding.read_bytes(), before)
        with patch.object(self.d, "write", side_effect=PermissionError), self.assertRaises(
            PermissionError
        ):
            self.cli(*args)
        self.assertEqual(self.binding.read_bytes(), before)
        result = self.cli(*args)
        self.assertFalse(result["published"])
        self.assertEqual(result["remaining"], ["dsh"])
        self.assertEqual(self.d.bindings_for_queue("测试"), {})
        self.assertEqual(self.cli("--projects")[0]["workers"], {"dsh": dsh})
        self.assertFalse(self.d.check_project("测试")["workers"]["dsh"]["ok"])
        self.assertEqual(next(self.s.agy_index())["session"], agy["session"])
        with self.assertRaises(ValueError):
            self.cli(*args)
        cache.write_text("broken", encoding="utf8")
        last = self.cli("--unbind", "dsh", "--project", "测试", "--id", dsh["session"])
        self.assertEqual(last["remaining"], [])
        self.assertFalse(self.binding.exists())
        self.assertEqual(cache.read_text(encoding="utf8"), "broken")
        self.assertTrue((self.dsh_home / "sessions/batch" / dsh["session"]).is_dir())

    def test_unbind_rejects_duplicate_binding_keys(self):
        ref = self.agy()
        self.save(agy=ref)
        duplicate = '"session": "' + str(uuid.uuid4()) + '", "session":'
        raw = self.binding.read_text(encoding="utf8").replace('"session":', duplicate)
        self.binding.write_text(raw, encoding="utf8")
        with self.assertRaises(ValueError):
            self.cli("--unbind", "agy", "--project", "测试", "--id", ref["session"])
        self.assertEqual(self.binding.read_text(encoding="utf8"), raw)

    def test_unbind_never_drops_a_worker_with_unreadable_title(self):
        ref = self.agy()
        broken, _ = self.legacy_dsh()
        broken["title"] = "错误\ud800"
        self.binding.parent.mkdir(parents=True, exist_ok=True)
        value = dict(project="测试", workers=dict(agy=ref, dsh=broken))
        self.binding.write_text(json.dumps(value), encoding="utf8")
        before = self.binding.read_bytes()
        with redirect_stderr(io.StringIO()):
            self.assertEqual(self.cli("--projects"), [])
        with self.assertRaises(ValueError):
            self.cli("--unbind", "agy", "--project", "测试", "--id", ref["session"])
        self.assertEqual(self.binding.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
