"""Offline WorkBuddy handoff tests. Never start an application or read a real profile."""
from contextlib import ExitStack
from copy import deepcopy
import codecs
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch


class FileHandoff(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        home = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="wb-test-"))).resolve()
        stack.enter_context(
            patch.dict(
                os.environ,
                USERPROFILE=str(home),
                HOME=str(home),
                LOCALAPPDATA=str(home / "local"),
                APPDATA=str(home / "roaming"),
                DSH_HOME=str(home / "dsh"),
                CODEX_HOME=str(home / "codex"),
            )
        )
        stack.enter_context(patch.dict(sys.modules))
        for name in ("autodispatch", "desktop", "handoff", "tri_sessions", "wb_files", "wb_sessions"):
            sys.modules.pop(name, None)
        stack.enter_context(patch.object(sys, "path", sys.path[:]))
        scripts = Path(__file__).resolve().parents[1] / "plugins/tri-agent/skills/tri-dispatch/scripts"
        sys.path.insert(0, str(scripts))
        import autodispatch as auto
        import wb_files as wb

        for path in (auto.ROOT, auto.handoff.STORE, auto.sessions.STATE, auto.sessions.HOME):
            if not path.is_relative_to(home):
                raise RuntimeError("没有隔离用户资料")
        cls.home, cls.auto, cls.wb = home, auto, wb

    def setUp(self):
        self.root = self.home / self._testMethodName
        self.root.mkdir()
        self.job = {
            "id": "cdef123456",
            "expires": (datetime.now().astimezone() + timedelta(minutes=5)).isoformat(),
        }

    def worker(self, inputs=(), outputs=()):
        snapshots = {}
        scope = self.auto.scope(
            {"dsh": {"cwd": str(self.root)}},
            {"dsh": {"inputs": list(inputs), "outputs": list(outputs)}},
            input_snapshots=snapshots,
        )["dsh"]
        self.item = {
            "root": str(self.root),
            "scope": scope,
            "readonly": {n: d for n, d in snapshots.get("dsh", {}).items() if n not in outputs},
            "token": "abcdef123456",
            "session": "session-unique-id",
            "title": "private-title",
        }

    def start(self, task="按要求实现", previous=None):
        prompt, self.guard = self.wb.prepare(self.job, self.item, task, previous)
        return prompt

    def finish(self, raw):
        return self.wb.deliver(self.job, self.item, self.guard, raw)

    @staticmethod
    def response(files, answer="交付完成"):
        return json.dumps({"answer": answer, "files": files}, ensure_ascii=False)

    def test_authorized_only_and_new_files(self):
        (self.root / "in.md").write_bytes("只读要求".encode())
        (self.root / "private").write_bytes(b"unlisted-secret")
        name = "子目录/a.py"
        self.worker(["in.md"], [name, "b.md"])
        prompt = self.start()
        for private in (
            self.item["session"],
            self.item["title"],
            self.item["token"],
            str(self.root),
            self.job["id"],
            "unlisted-secret",
            self.item["readonly"]["in.md"],
        ):
            self.assertNotIn(private, prompt)
        self.assertIn("只读要求", prompt)
        raw = self.response({"b.md": "OK", name: "raise Exception('不执行')\n"})
        self.assertEqual(self.finish("```JSON\n" + raw + "\n```"), "交付完成")
        self.assertEqual((self.root / name).read_bytes(), "raise Exception('不执行')\n".encode())
        self.assertEqual((self.root / "b.md").read_bytes(), b"OK")
        self.assertEqual((self.root / "in.md").read_bytes(), "只读要求".encode())
        with self.assertRaises(ValueError):
            self.finish(raw)

    def test_edit_existing_output_and_in_place(self):
        a, b = self.root / "a", self.root / "b"
        a.write_bytes(codecs.BOM_UTF8 + b"old-a\r\n")
        b.write_bytes(b"old-b\n")
        self.worker(["b"], ["a", "b"])
        prompt = self.start()
        self.assertIn("old-a", prompt)
        self.assertEqual(prompt.count("old-b"), 1)
        self.finish(self.response({"a": "new-a\n", "b": "new-b\r\n"}))
        self.assertEqual(a.read_bytes(), codecs.BOM_UTF8 + b"new-a\r\n")
        self.assertEqual(b.read_bytes(), b"new-b\n")
        self.assertEqual(set(self.root.iterdir()), {a, b})

    def test_plain_text_and_blocked(self):
        self.worker()
        self.assertIn("先前答复", self.start(previous="先前答复"))
        self.assertEqual(self.finish(" 简短答复\r\n第二行 "), "简短答复\n第二行")
        self.assertEqual(self.finish(self.response({}, "已检查")), "已检查")
        self.worker(outputs=["a"])
        self.start()
        for text in ("BLOCKED 原因", "**blocked** 原因", "权限不足"):
            self.assertEqual(self.finish(text), text)
            self.assertEqual(self.finish(self.response({}, text)), text)
        with self.assertRaises(ValueError):
            self.finish(self.response({"a": "partial"}, "BLOCKED 缺少依据"))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_reject_bad_responses_before_writing(self):
        self.worker(outputs=["a", "b"])
        self.start()
        files = {"a": "x", "b": "y"}
        for raw in (
            "",
            "已处理",
            "{",
            "[]",
            "```json\n{}\n``` trailing",
            '{"answer":"ok","answer":"no","files":{"a":"x","b":"y"}}',
            '{"answer":"ok","files":{"a":"x","b":"y","a":"z"}}',
            '{"answer":"ok","files":{"a":"x","b":"y"},"extra":true}',
            self.response(files, " "),
            self.response(files, "\u200bBLOCKED"),
            self.response(files, "x\u2028y"),
            self.response(files, "z" * 8001),
            self.response(files, None),
            self.response({"a": "x"}),
            self.response({**files, "../extra": "z"}),
            self.response({"A": "x", "b": "y"}),
            self.response({"a": "x", "b": 42}),
            self.response({"a": "x", "b": "x\0"}),
            self.response({"a": "x", "b": "x" * 65537}),
            "x" * (self.wb.PACKET_LIMIT + 1),
            self.response([]),
        ):
            with self.subTest(sample=repr(raw)[:50]), self.assertRaises(ValueError):
                self.finish(raw)
            self.assertEqual(list(self.root.iterdir()), [])

    def test_changed_scopes_and_snapshots(self):
        a = self.root / "a"
        a.write_bytes(b"v1")
        self.worker(["a"], ["b"])
        a.write_bytes(b"v2")
        with self.assertRaises(ValueError):
            self.start()
        a.write_bytes(b"v1")
        self.start()
        original = deepcopy(self.item)
        for change in ("root", "session", "readonly", "output"):
            self.item = deepcopy(original)
            if change == "output":
                self.item["scope"]["outputs"]["x"] = None
            else:
                self.item[change] = {} if change == "readonly" else "changed"
            with self.assertRaises(ValueError):
                self.finish(self.response({"b": "new"}))
        self.item = original
        a.write_bytes(b"v3")
        with self.assertRaises(ValueError):
            self.finish(self.response({"b": "new"}))
        self.assertFalse((self.root / "b").exists())
        self.worker(outputs=["a"])
        self.start()
        with self.assertRaises(ValueError):
            self.finish(self.response({"a": "v3"}))
        a.write_bytes(b"user")
        with self.assertRaises(ValueError):
            self.finish(self.response({"a": "new"}))
        self.assertEqual(a.read_bytes(), b"user")

    def test_reject_unsafe_materials(self):
        a = self.root / "a"
        for data in (
            b"\xff",
            b"x\x00",
            b"x" * 65537,
            b"abcdef123456",
            b"session-unique-id",
            str(self.root).encode(),
        ):
            a.write_bytes(data)
            self.worker(inputs=["a"])
            with self.assertRaises(ValueError):
                self.start()
        for name in (
            "../outside",
            "CON",
            "NUL.txt",
            "COM0",
            "dir/COM¹.log",
            "a:secret",
            ".git/config",
            ".workbuddy/auth.json",
            ".codebuddy/state",
            ".env",
            ".tri-agent/reply",
        ):
            self.worker()
            self.item["scope"]["outputs"] = {name: None}
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.start()

    def test_total_limit_and_expiry(self):
        names = list("abcd")
        self.worker(outputs=names)
        self.start()
        with self.assertRaises(ValueError):
            self.finish(self.response({name: "x" * 65536 for name in names}))
        self.assertEqual(list(self.root.iterdir()), [])
        for name in names:
            (self.root / name).write_bytes(b"x" * 65536)
        self.worker(inputs=names)
        with self.assertRaises(ValueError):
            self.start()
        self.worker(outputs=["new"])
        self.job["expires"] = (datetime.now().astimezone() - timedelta(seconds=5)).isoformat()
        self.start()
        with self.assertRaises(ValueError):
            self.finish(self.response({"new": "late"}))
        self.assertFalse((self.root / "new").exists())

    def test_reject_redirected_parent(self):
        import _winapi

        self.worker(outputs=["dir/a"])
        self.start()
        outside = self.root / "other"
        outside.mkdir()
        junction = self.root / "dir"
        _winapi.CreateJunction(str(outside), str(junction))
        self.addCleanup(junction.rmdir)
        with self.assertRaises(ValueError):
            self.finish(self.response({"dir/a": "no"}))
        self.assertEqual(list(outside.iterdir()), [])

    def test_race_to_create_and_rollback(self):
        a, b = self.root / "a", self.root / "b"
        a.write_bytes(b"original")
        names = ["a", "nested/sub/file", "b"]
        self.worker(outputs=names)
        self.start()
        original_rename = Path.rename

        def racing(path, destination):
            if destination == b and path.suffix == ".tmp":
                b.write_bytes(b"user")
            return original_rename(path, destination)

        with patch.object(Path, "rename", racing), self.assertRaises(FileExistsError):
            self.finish(self.response(dict.fromkeys(names, "change")))
        self.assertEqual(a.read_bytes(), b"original")
        self.assertEqual(b.read_bytes(), b"user")
        self.assertEqual(set(self.root.iterdir()), {a, b})

    def test_readonly_target_is_never_replaced(self):
        path = self.root / "readonly"
        path.write_bytes(b"original")
        self.worker(outputs=[path.name])
        self.start()
        path.chmod(stat.S_IREAD)
        self.addCleanup(path.chmod, stat.S_IWRITE)
        with self.assertRaises(ValueError):
            self.finish(self.response({path.name: "change"}))
        with self.assertRaises(ValueError):
            self.start()
        self.assertEqual(path.read_bytes(), b"original")

    def test_rollback_preserves_concurrent_in_place_edit(self):
        a, b = self.root / "a", self.root / "b"
        a.write_bytes(b"original")
        self.worker(outputs=["a", "b"])
        self.start()
        original_rename = Path.rename

        def racing(path, destination):
            if destination == b:
                a.write_bytes(b"subsequent user edit")
                raise PermissionError("synthetic failure")
            return original_rename(path, destination)

        with patch.object(Path, "rename", racing), self.assertRaisesRegex(ValueError, "并发"):
            self.finish(self.response({"a": "first", "b": "second"}))
        self.assertEqual(a.read_bytes(), b"subsequent user edit")
        self.assertFalse(b.exists())
        self.assertEqual([p.read_bytes() for p in self.root.glob(".wb-*.bak")], [b"original"])
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_cannot_redirect_output_directory_during_publish(self):
        folder = self.root / "dir"
        folder.mkdir()
        self.worker(outputs=["dir/a"])
        self.start()
        original_rename = Path.rename

        def racing(path, destination):
            with self.assertRaises(PermissionError):
                original_rename(folder, self.root / "moved")
            return original_rename(path, destination)

        with patch.object(Path, "rename", racing):
            self.finish(self.response({"dir/a": "saved"}))
        self.assertEqual((folder / "a").read_bytes(), b"saved")


if __name__ == "__main__":
    unittest.main()
