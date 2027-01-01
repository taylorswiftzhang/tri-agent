"""Exercise the two desktop routes offline, including the real worker pipe and file broker."""
from contextlib import ExitStack, redirect_stdout
from functools import partial
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid


class DoubaoPipeline(unittest.TestCase):
    project = "双入口"
    label = "DeepSeek V4.1 Flash 最高"
    task = dict(task="归纳豆包专用材料", inputs=["原文.txt"], outputs=["结果.txt"])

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
                ANTIGRAVITY_EXECUTABLE_DATA_DIR="",
                TRI_AGENT_DSH_EXE="",
            )
        )
        scripts = Path(__file__).resolve().parents[1] / "plugins/tri-agent/skills/tri-dispatch/scripts"
        stack.enter_context(patch.object(sys, "path", [str(scripts), *sys.path]))
        stack.enter_context(patch.dict(sys.modules, win32gui=None, win32process=None, comtypes=None))
        for name in (
            "autodispatch",
            "desktop",
            "handoff",
            "tri_sessions",
            "wb_worker",
            "wb_files",
            "wb_runtime",
            "wb_sessions",
            "doubao_sessions",
            "doubao_ui",
        ):
            sys.modules.pop(name, None)
        for name in (
            "subprocess.Popen",
            "os.system",
            "socket.socket.connect",
            "socket.getaddrinfo",
        ):
            guard = stack.enter_context(patch(name, side_effect=AssertionError(name)))
            self.addCleanup(guard.assert_not_called)

        import doubao_ui as ui

        host = self.host = Mock(spec_set=ui.Windows)
        self.ui = ui
        self.view = dict(
            handle=1,
            conversation=ui.conversation("chrome://doubao-chat/chat/123456789012"),
            model=self.label,
            buttons=[],
            scope="history",
            editor=SimpleNamespace(CurrentIsEnabled=True, CurrentIsKeyboardFocusable=True),
        )
        self.other = ui.conversation("chrome://doubao-chat/chat/987654321098")
        self.history = ["以前的消息"]
        host.locate.side_effect = lambda expected: dict(self.view)
        host.ready.side_effect = partial(ui.Windows.ready, host)
        host.stage.side_effect = lambda view, packet: dict(view, packet=packet)
        host.submit.side_effect = self.reply
        host.elements.side_effect = self.elements
        host.completed.return_value = True
        host.text.side_effect = lambda node: self.history if node == "history" else [ui.PLACEHOLDER]
        host.collect.side_effect = partial(ui.Windows.collect, host)
        stack.enter_context(patch.object(ui, "Windows", return_value=host))
        # Exercise the real stable-response polling logic without waiting on a desktop.
        self.ticks = 0
        clock = SimpleNamespace(time=time.time, monotonic=lambda: self.ticks, sleep=self.tick)
        stack.enter_context(patch.object(ui, "time", clock))

        import autodispatch as auto
        import wb_worker as worker

        self.auto, self.worker, self.db = auto, worker, worker.doubao_sessions
        self.assertEqual(auto.sessions.HOME, home)
        for path in (auto.ROOT, auto.wb.BASE, self.db.SESSIONS, worker.wb_sessions.SESSIONS):
            self.assertTrue(path.is_relative_to(home))
        self.root = home / "项目"
        self.root.mkdir()
        (self.root / "原文.txt").write_bytes("输入内容".encode())
        self.output = self.root / "结果.txt"
        self.ref = self.db.create("实现", self.root)
        self.uid = self.ref["session"]
        self.wb = worker.wb_sessions.create("实现", self.root)
        plan = home / "绑定.json"
        auto.desktop.write(plan, dict(doubao=self.ref, workbuddy=self.wb))
        argv = ["desktop.py", "--select", str(plan), "--project", self.project]
        with patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()), ExitStack() as locks:
            auto.desktop.main(locks)
        self.reserve_wb = worker.wb_sessions.reserve
        for target, name in (
            (auto.wb, "health"),
            (auto.wb, "infer"),
            (worker.wb_sessions, "reserve"),
            (auto.sessions, "legacy_dsh_index"),
            (auto.sessions, "agy_index"),
        ):
            guard = stack.enter_context(patch.object(target, name, side_effect=AssertionError(name)))
            self.addCleanup(guard.assert_not_called)
        self.tickets = {}
        self.stage = stack.enter_context(patch.object(worker, "stage", side_effect=self.pipe))
        self.writes = stack.enter_context(patch.object(auto.desktop, "write", wraps=auto.desktop.write))
        self.addCleanup(self.check_queue)
        self.args = SimpleNamespace(project=self.project, check=False, ttl=120, provider=None)

    def tick(self, seconds):
        self.ticks += seconds

    def elements(self, handle, expected):
        if handle != self.view["handle"] or expected != self.view["conversation"]:
            raise self.ui.Unsent("已切换窗口")
        return dict(self.view)

    def reply(self, view, packet):
        tag = packet.split(" ", 1)[0]
        data = dict(ticket=tag, answer="已归纳", files={"结果.txt": "新文本\n"})
        self.history.extend([packet, json.dumps(data, ensure_ascii=False)])

    def pipe(self, ident, cleanup):
        class Pipe(io.BytesIO):
            def close(stream):
                self.tickets[ident] = json.loads(stream.getvalue())
                super().close()

        return SimpleNamespace(stdin=Pipe())

    def check_queue(self):
        # Check every publication, even packets removed by status collection.
        pending = self.auto.ROOT / "pending"
        for call in self.writes.call_args_list:
            path, data = call.args
            if path.parent == pending:
                self.assertEqual(set(data["workers"]), {"agy"})
                for private in (self.uid, self.wb["session"], self.task["task"]):
                    self.assertNotIn(private, str(data))
        for path in pending.glob("*.json"):
            self.assertEqual(set(self.auto.read(path)["workers"]), {"agy"})
        self.assertFalse(self.auto.handoff.STORE.exists())

    def publish(self):
        job = self.auto.submit(self.args, tasks={"doubao": self.task})
        self.assertTrue(job["published"])
        self.assertEqual(set(job["workers"]), {"dsh"})
        self.assertEqual(job["workers"]["dsh"]["session"], self.uid)
        self.assertEqual(self.tickets[job["id"]]["task"], self.task["task"])
        self.assertFalse((self.auto.ROOT / "pending").exists())
        return job

    def collect(self, job, status="accepted"):
        ident = job["id"]
        self.assertEqual(self.worker.execute(ident, self.tickets[ident]), int(status != "accepted"))
        receipt = self.auto.read(self.auto.ROOT / "receipts" / (ident + "-dsh.json"))
        self.assertEqual(receipt["status"], status)
        self.assertTrue(self.auto.check(job))
        item = job["workers"]["dsh"]
        self.assertEqual(item["delivery"], status)
        self.assertEqual(job["ok"], status == "accepted")
        self.assertEqual(self.auto.read(self.auto.OUT / (ident + ".json")), job)
        self.assertEqual(receipt["provider"], item["provider"])
        self.assertEqual(receipt["session"], item["session"])
        if status != "accepted":
            self.assertFalse(self.output.exists())
            self.assertFalse((Path(item["folder"]) / "reply.txt").exists())
        return receipt

    def test_bound_chat_preflight_send_receive_and_hash(self):
        self.args.check, self.args.provider = True, "doubao"
        preview = self.auto.submit(self.args, tasks={"dsh": self.task})
        self.assertTrue(preview["ok"])
        self.assertFalse(preview["published"])
        self.assertEqual(preview["targets"]["dsh"]["session"], self.uid)
        self.assertEqual(preview["receivers"]["dsh"]["selected_model"], self.label)
        self.stage.assert_not_called()
        self.host.stage.assert_not_called()
        self.args.check = False
        job = self.publish()
        receipt = self.collect(job)
        item = job["workers"]["dsh"]
        self.host.submit.assert_called_once()
        view, packet = self.host.submit.call_args.args
        self.assertEqual(view["conversation"], self.db.target(self.uid)["conversation"])
        self.assertIn("输入内容", packet)
        for private in (self.uid, item["token"], str(self.root), view["conversation"]):
            self.assertNotIn(private, packet)
        self.assertEqual(self.output.read_bytes(), "新文本\n".encode())
        self.assertEqual((self.root / "原文.txt").read_bytes(), "输入内容".encode())
        self.assertEqual(item["answer"], "已归纳")
        self.assertEqual(item["status"], "received")
        self.assertNotIn("workbuddy_mode", item)
        self.assertEqual(
            item["artifacts"], {"结果.txt": hashlib.sha256(self.output.read_bytes()).hexdigest()}
        )
        for row in (item, receipt):
            self.assertEqual(row["provider"], "doubao-desktop")
            self.assertEqual(row["mode"], "resume")
            self.assertEqual(row["reported_model"], self.label)
            self.assertEqual(row["model_source"], "desktop_selector")
        self.assertEqual(self.db.target(self.uid)["state"], "ready")

    def test_wrong_chat_or_model_never_publishes(self):
        original = dict(self.view)
        for change in (
            dict(conversation=self.other),
            dict(model="DeepSeek V4.1 Pro"),
            dict(model="DeepSeek V4.1 Flash 高"),
        ):
            with self.subTest(change=change):
                self.view = dict(original, **change)
                result = self.auto.submit(self.args, tasks={"doubao": self.task})
                self.assertFalse(result["published"])
                self.assertFalse(result["receivers"]["dsh"]["ready"])
        self.assertFalse(self.auto.OUT.exists())
        self.stage.assert_not_called()
        self.host.stage.assert_not_called()
        self.host.submit.assert_not_called()

    def test_window_switch_between_health_check_and_release(self):
        def switch(ident):
            self.view.update(conversation=self.other)

        with self.assertRaises(ValueError):
            self.auto.submit(self.args, tasks={"doubao": self.task}, before_publish=switch)
        self.stage.assert_not_called()
        self.host.stage.assert_not_called()
        self.host.submit.assert_not_called()
        (record,) = self.auto.OUT.glob("*.json")
        self.assertFalse(self.auto.read(record)["published"])

    def test_worker_refuses_wrong_chat_before_draft(self):
        job = self.publish()
        self.view.update(conversation=self.other)
        self.assert_unsent(job)

    def test_worker_pinned_to_original_registration_after_release(self):
        job = self.publish()
        # The replacement and visible chat agree with each other, but not with the ticket.
        self.view.update(conversation=self.other)
        row = dict(self.db.target(self.uid), conversation=self.other)
        self.auto.desktop.write(self.db.SESSIONS / (self.uid + ".json"), row)
        with self.assertRaises(ValueError):
            self.db.target(self.uid)
        self.host.locate.reset_mock()
        self.collect(job, "failed")
        self.host.locate.assert_not_called()
        self.host.stage.assert_not_called()
        self.host.submit.assert_not_called()

    def test_worker_refuses_changed_model_before_draft(self):
        job = self.publish()
        self.view.update(model="DeepSeek V4.1 Pro")
        self.assert_unsent(job)

    def assert_unsent(self, job):
        receipt = self.collect(job, "failed")
        self.assertEqual(receipt["reason"], "doubao_unsent")
        self.host.stage.assert_not_called()
        self.host.submit.assert_not_called()
        self.assertEqual(self.db.target(self.uid)["state"], "ready")

    def test_switch_after_submit_blocks_replay_and_new_dispatch(self):
        job = self.publish()
        self.host.submit.side_effect = lambda *args: self.view.update(conversation=self.other)
        receipt = self.collect(job, "unconfirmed")
        self.assertEqual(receipt["reason"], "doubao_unconfirmed")
        row = self.db.target(self.uid)
        self.assertEqual((row["state"], row["job"]), ("uncertain", job["id"]))
        self.view.update(conversation=row["conversation"])
        with self.assertRaises(FileExistsError):
            self.worker.execute(job["id"], self.tickets[job["id"]])
        with self.assertRaises(ValueError):
            self.auto.submit(self.args, tasks={"doubao": self.task})
        self.host.submit.assert_called_once()
        self.stage.assert_called_once()

    def test_changed_model_during_reply_prevents_delivery(self):
        job = self.publish()

        def change_model(view, packet):
            self.reply(view, packet)
            self.view.update(model="DeepSeek V4.1 Pro")

        self.host.submit.side_effect = change_model
        receipt = self.collect(job, "unconfirmed")
        self.assertEqual(receipt["reason"], "doubao_unconfirmed")
        self.assertEqual(self.db.target(self.uid)["state"], "uncertain")
        self.host.submit.assert_called_once()

    def test_tampered_receipt_cannot_be_accepted(self):
        job = self.publish()
        ident = job["id"]
        self.assertEqual(self.worker.execute(ident, self.tickets[ident]), 0)
        path = self.auto.ROOT / "receipts" / (ident + "-dsh.json")
        receipt = self.auto.read(path)
        for change in (
            dict(provider="workbuddy-code"),
            dict(reported_model="DeepSeek V4.1 Pro"),
            dict(model_source="cli"),
            dict(mode="new"),
        ):
            with self.subTest(change=change):
                self.auto.desktop.write(path, dict(receipt, **change))
                with self.assertRaises(ValueError):
                    self.auto.check(job)
                self.assertFalse(job["ok"])
        self.auto.desktop.write(path, receipt)
        self.assertTrue(self.auto.check(job))
        self.assertTrue(job["ok"])

    def test_explicit_switch_to_workbuddy_keeps_separate_receipts(self):
        first = self.collect(self.publish())
        self.args.provider = "workbuddy"
        wb = self.auto.wb
        health = dict(ready=True, provider=wb.PROVIDER, model=wb.MODEL, instance=str(uuid.uuid4()))
        with patch.object(self.ui, "Windows", side_effect=AssertionError) as windows, patch.object(
            wb, "health", return_value=health
        ), patch.object(wb, "infer", return_value=("独立答复", wb.MODEL)) as infer, patch.object(
            self.worker.wb_sessions, "reserve", self.reserve_wb
        ):
            job = self.auto.submit(self.args, tasks={"dsh": dict(task="独立任务")})
            second = self.collect(job)
            infer.assert_called_once()
            windows.assert_not_called()
        self.assertEqual(first["provider"], "doubao-desktop")
        self.assertEqual(second["provider"], "workbuddy-code")
        self.assertEqual(second["session"], self.wb["session"])
        self.assertEqual(second["mode"], "new")
        self.assertNotIn("model_source", second)
        self.assertEqual(job["workers"]["dsh"]["answer"], "独立答复")
        self.host.submit.assert_called_once()

    def test_mixed_dispatch_only_routes_agy_to_desktop_inbox(self):
        agy = dict(session=str(uuid.uuid4()), title="复核", cwd=str(self.root))
        self.auto.desktop.write(
            self.auto.ROOT / "agy.json",
            dict(key="agy", version=3, instance=str(uuid.uuid4()), at=self.auto.now(), available=True),
        )
        self.args.project = None
        tasks = dict(doubao=dict(self.task, **self.ref), agy=dict(agy, task="独立复核"))
        with patch.object(self.auto.sessions, "agy_index", return_value=[dict(agy, blocked="")]):
            job = self.auto.submit(self.args, tasks=tasks)
        packet = self.auto.read(self.auto.ROOT / "pending" / (job["id"] + ".json"))
        self.assertEqual(set(packet["workers"]), {"agy"})
        self.assertEqual(set(self.auto.read(self.auto.ROOT / "routes.json")), {"agy"})
        self.assertEqual(self.tickets[job["id"]]["task"], self.task["task"])


if __name__ == "__main__":
    unittest.main()
