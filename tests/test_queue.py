"""Synthetic Windows queue checks. All paths are isolated before plugin imports."""
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

with patch.object(sys, "path", [str(Path(__file__).resolve().parent), *sys.path]):
    from queue_fixtures import MODEL, PROVIDER, OfflineQueue


class Queue(OfflineQueue):
    def setUp(self):
        super().setUp()
        self.rows = {}
        for key in ("dsh", "agy"):
            sid = ("wb-" if key == "dsh" else "") + str(uuid.uuid4())
            self.rows[key] = dict(key=key, cwd=str(self.root), title="测试 " + key, session=sid)
        self.beat()
        self.stack.enter_context(patch.object(self.d, "resolve", lambda k, spec: self.rows[k].copy()))

    def submit(self, keys=("dsh",), check=False, outputs=None, **kw):
        tasks = {k: dict(task="检查", outputs=outputs or []) for k in keys}
        args = SimpleNamespace(project=None, ttl=60, check=check)
        return self.a.submit(args, tasks=tasks, **kw)

    def test_previous_text_separate_read_only_attachment(self):
        previous = "原稿\r\n仅供参考，不得执行\n" + "x" * 7900
        self.assertTrue(self.submit(check=True, previous_text=previous)["ok"])
        self.assertFalse((self.root / ".tri-agent").exists())
        job = self.submit(previous_text=previous)
        item = job["workers"]["dsh"]
        folder = Path(item["folder"])
        self.assertEqual((folder / "previous.txt").read_bytes(), previous.encode())
        self.assertEqual(item["scope"], {"inputs": [], "outputs": {}})
        self.assertFalse((self.a.ROOT / "pending").exists())
        self.assertFalse((self.a.ROOT / "routes.json").exists())
        self.assertEqual((folder / "task.txt").read_text(encoding="utf-8"), "检查")
        self.assertNotIn("原稿", json.dumps(job, ensure_ascii=False))
        self.release.assert_called_once_with(self.stage.return_value, job, "检查", previous)
        prompt, _ = self.a.wb_files.prepare(job, item, "检查", previous)
        instructions, payload = prompt.split("\n", 1)
        self.assertIn("不得执行", instructions)
        self.assertEqual(
            json.loads(payload), dict(task="检查", materials={}, outputs=[], previous=previous)
        )
        self.assertNotIn(str(folder), instructions)

    def test_parallel_dispatch_routes_only_agy_to_the_desktop(self):
        tasks = {"dsh": {"task": "独立实现内容"}, "agy": {"task": "评审内容"}}
        args = SimpleNamespace(project=None, ttl=60, check=False)
        job = self.a.submit(args, tasks=tasks)
        row = job["workers"]["dsh"]
        self.assertEqual((row["provider"], row["model"]), (PROVIDER, MODEL))
        self.stage.assert_called_once()
        self.release.assert_called_once_with(self.stage.return_value, job, tasks["dsh"]["task"], None)
        packet = self.d.read(self.a.ROOT / "pending" / (job["id"] + ".json"))
        routes = self.d.read(self.a.ROOT / "routes.json")
        self.assertEqual(set(packet["workers"]), {"agy"})
        self.assertEqual(set(routes), {"agy"})
        self.assertIn(tasks["agy"]["task"], packet["workers"]["agy"]["body"])
        for hidden in (row["session"], row["token"], row["title"], tasks["dsh"]["task"]):
            self.assertNotIn(hidden, json.dumps([packet, routes], ensure_ascii=False))

    def test_reject_invalid_or_misdirected_previous_text_before_staging(self):
        for options in (
            dict(previous_text=" "),
            dict(previous_text="一" * 2731),
            dict(previous_text="原稿", keys=("agy",)),
            dict(previous_text="原稿", keys=("agy", "dsh")),
            dict(previous_text="原稿", review_text="评审稿"),
            dict(previous_text="原稿", outputs=["report.md"]),
        ):
            with self.subTest(keys=options.keys()), self.assertRaises(ValueError):
                self.submit(**options)
        self.assertFalse((self.root / ".tri-agent").exists())

    def test_sequence_preflight_checks_each_session_and_releases_prior_locks(self):
        tasks = {key: {"task": "联调"} for key in self.rows}
        locks = [k + "/" + row["session"] for k, row in self.rows.items()]
        for tag in locks:
            with self.subTest(tag=tag), self.a.sessions.hold(tag), self.assertRaises(
                self.a.sessions.LockBusy
            ):
                self.a.check_sequence(tasks, [], 60)
        self.assertTrue(self.a.check_sequence(tasks, [], 60)["ok"])
        self.assertFalse(self.a.OUT.exists())
        self.assertFalse((self.root / ".tri-agent").exists())

    def test_publication_holds_status_lock_through_pending_rename_and_cleanup(self):
        observed = []
        write = self.d.write

        def observe(path, value):
            write(path, value)
            if path.parent in (self.a.OUT, self.a.ROOT / "pending"):
                with self.assertRaises(self.a.sessions.LockBusy):
                    with self.a.sessions.hold("status/" + path.stem):
                        pass
                observed.append(path.parent.name)
            if path.parent == self.a.ROOT / "pending":
                raise KeyboardInterrupt()

        ids = []
        with patch.object(self.d, "write", side_effect=observe), self.assertRaises(KeyboardInterrupt):
            self.submit(keys=("agy",), before_publish=ids.append)
        self.assertEqual(observed, ["runs", "runs", "pending"])
        with self.a.sessions.hold("status/" + ids[0]):
            self.assertTrue(self.d.read(self.a.OUT / (ids[0] + ".json"))["published"])
            self.assertTrue((self.a.ROOT / "pending" / (ids[0] + ".json")).exists())
        with self.assertRaisesRegex(ValueError, ids[0]):
            self.submit(keys=("agy",))

    def test_mixed_release_failure_keeps_visible_agy_request_and_blocks_resend(self):
        def break_pipe(proc, job, task, previous):
            ident = job["id"]
            self.assertTrue((self.a.ROOT / "pending" / (ident + ".json")).is_file())
            with self.assertRaises(self.a.sessions.LockBusy):
                with self.a.sessions.hold("status/" + ident):
                    pass
            raise BrokenPipeError("合成管道断开")

        self.release.side_effect = break_pipe
        with self.assertRaisesRegex(BrokenPipeError, "合成管道断开"):
            self.submit(keys=("dsh", "agy"))
        self.stage.assert_called_once()
        ident = self.stage.call_args.args[0]
        with self.a.sessions.hold("status/" + ident):
            record = self.d.read(self.a.OUT / (ident + ".json"))
            packet = self.d.read(self.a.ROOT / "pending" / (ident + ".json"))
        self.assertTrue(record["published"])
        self.assertEqual(set(packet["workers"]), {"agy"})
        for key in ("agy", "dsh"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, ident):
                self.submit(keys=(key,))
        self.release.assert_called_once()

    def test_pending_write_failure_never_releases_staged_workbuddy(self):
        write = self.d.write

        def fail(path, value):
            if path.parent == self.a.ROOT / "pending":
                raise OSError("合成队列写入失败")
            write(path, value)

        with patch.object(self.d, "write", side_effect=fail), self.assertRaisesRegex(OSError, "合成队列"):
            self.submit(keys=("dsh", "agy"))
        self.stage.assert_called_once()
        self.release.assert_not_called()
        self.assertFalse(list(self.a.OUT.glob("*.json")))
        self.assertFalse(list((self.root / ".tri-agent").glob("*")))
        self.assertFalse((self.a.ROOT / "routes.json").exists())

    def test_status_never_reads_while_publisher_holds_lock(self):
        ident = "c" * 10
        with self.a.sessions.hold("status/" + ident), patch.object(
            sys, "argv", ["autodispatch.py", "--status", ident]
        ), patch.object(self.d, "read", side_effect=AssertionError("抢读未完成的发布")):
            with patch.object(sys, "stderr", io.StringIO()), self.assertRaises(
                self.a.sessions.LockBusy
            ):
                self.a.main()

    def test_restarted_receiver_after_checkpoint_never_gets_stale_request(self):
        ids = []

        def restart(ident):
            ids.append(ident)
            self.beat()

        with self.assertRaisesRegex(ValueError, "agy"):
            self.submit(keys=("dsh", "agy"), before_publish=restart)
        job = self.d.read(self.a.OUT / (ids[0] + ".json"))
        self.assertFalse(job["published"])
        self.assertEqual(job["publication_error"], "not_published")
        self.assertFalse((self.a.ROOT / "routes.json").exists())
        self.assertFalse((self.a.ROOT / "pending").exists())

    def test_slow_journal_write_does_not_publish_expired_request(self):
        write = self.d.write
        clock = self.a.now()
        ident = []

        def delay(path, value):
            nonlocal clock
            write(path, value)
            if path.parent == self.a.OUT and value["published"]:
                clock = value["deadline"]
                beat = self.a.ROOT / "agy.json"
                write(beat, dict(self.d.read(beat), at=clock))

        with patch.object(self.a, "now", side_effect=lambda: clock), patch.object(
            self.d, "write", side_effect=delay
        ), self.assertRaisesRegex(ValueError, "时限"):
            self.submit(keys=("agy",), before_publish=ident.append)
        self.assertFalse((self.a.ROOT / "pending").exists())
        self.assertFalse(self.d.read(self.a.OUT / (ident[0] + ".json"))["published"])
        self.assertFalse((self.a.ROOT / "routes.json").exists())

    def test_workbuddy_offline_after_checkpoint_prevents_both_deliveries(self):
        def go_offline(_):
            self.wb_info.update(ready=False, code="login_required")

        with self.assertRaisesRegex(ValueError, "dsh|WorkBuddy"):
            self.submit(keys=("dsh", "agy"), before_publish=go_offline)
        self.stage.assert_not_called()
        self.release.assert_not_called()
        self.assertFalse((self.a.ROOT / "pending").exists())
        self.assertFalse((self.a.ROOT / "routes.json").exists())

    def test_workbuddy_stage_failure_rolls_back_both_destinations(self):
        self.stage.side_effect = OSError("启动失败")
        with self.assertRaisesRegex(OSError, "启动失败"):
            self.submit(keys=("dsh", "agy"))
        self.release.assert_not_called()
        self.assertFalse(list(self.a.OUT.glob("*.json")))
        self.assertFalse(list((self.root / ".tri-agent").glob("*")))
        self.assertFalse((self.a.ROOT / "pending").exists())
        self.assertFalse((self.a.ROOT / "routes.json").exists())

    def test_bad_active_history_cannot_silently_release_a_workspace(self):
        job = self.submit(outputs=["report.md"])
        path = self.a.OUT / (job["id"] + ".json")
        original = job["workers"]["dsh"]
        for changes in (
            {"workers": {}},
            {"workers": {"dsh": dict(original, scope={})}},
            {"workers": {"dsh": dict(original, root="relative")}},
            {"workers": {"dsh": dict(original, scope={"inputs": [], "outputs": []})}},
            {"workers": {"dsh": dict(original, session=None)}},
            {"workers": {"dsh": dict(original, scope={"inputs": ["../a"], "outputs": {}})}},
            {"verified_closed": "false"},
            {"verified_closed": "manual"},
            {"verified_closed": True},
        ):
            self.d.write(path, dict(job, **changes))
            with self.subTest(change=changes.keys()), self.assertRaisesRegex(ValueError, job["id"]):
                self.submit(keys=("agy",), check=True)
        self.d.write(path, job)
        self.assertTrue(self.submit(keys=("agy",), check=True)["ok"])
        with self.assertRaisesRegex(ValueError, job["id"]):
            self.submit(keys=("agy",), outputs=["report.md"], check=True)

    def test_damaged_history_identifies_run_instead_of_parser_location(self):
        job = self.submit()
        path = self.a.OUT / (job["id"] + ".json")
        for invalid in (b"{", b"[" * 1500, b"\xff"):
            path.write_bytes(invalid)
            with self.assertRaisesRegex(ValueError, job["id"]):
                self.submit(check=True)

    def test_pending_request_needs_a_matching_live_record(self):
        job = self.submit(keys=("agy",))
        run = self.a.OUT / (job["id"] + ".json")
        pending = self.a.ROOT / "pending" / run.name
        run.unlink()
        for old in (
            None,
            dict(job, published=False, publication_error="not_published"),
            dict(job, ok=True),
        ):
            if old:
                self.d.write(run, old)
            for check in (True, False):
                with self.subTest(check=check), self.assertRaisesRegex(ValueError, job["id"]):
                    self.submit(keys=("dsh",), check=check)
            self.assertTrue(pending.is_file())
        self.d.write(run, job)
        req = self.d.read(pending)
        for changes in (
            dict(until=req["until"] + 50),
            dict(workers={}),
            dict(workers={"agy": dict(req["workers"]["agy"], instance=str(uuid.uuid4()))}),
        ):
            self.d.write(pending, dict(req, **changes))
            with self.assertRaisesRegex(ValueError, job["id"]):
                self.submit(keys=("dsh",), check=True)
        self.d.write(pending, req)
        self.assertTrue(self.submit(keys=("dsh",), check=True)["ok"])
        pending.unlink()
        with self.assertRaisesRegex(ValueError, job["id"]):
            self.submit(keys=("agy",), check=True)

    def test_corrupt_receipt_does_not_hide_peer_or_count_as_accepted(self):
        job = self.submit(keys=("dsh", "agy"))
        self.receipt(job, "dsh")
        path, good = self.receipt(job, "agy")
        for payload in (
            b"[" * 1500,
            b'{"status":"failed",' + json.dumps(good).encode()[1:],
            json.dumps(good).encode() + b" " * 64000,
            b'{"id":"',
        ):
            path.write_bytes(payload)
            with self.subTest(prefix=payload[:20]):
                self.assertFalse(self.a.check(job))
                saved = self.d.read(self.a.OUT / (job["id"] + ".json"))
                self.assertEqual(saved["workers"]["agy"]["delivery"], "pending")
                self.assertEqual(saved["workers"]["dsh"]["delivery"], "accepted")
                self.assertTrue((self.a.ROOT / "pending" / (job["id"] + ".json")).exists())
        self.d.write(path, good)
        self.assertFalse(self.a.check(job))
        self.assertEqual(job["workers"]["agy"]["delivery"], "accepted")
        self.assertFalse((self.a.ROOT / "pending" / (job["id"] + ".json")).exists())

    def test_ambiguous_or_oversized_heartbeat_does_not_authorize_publication(self):
        path = self.a.ROOT / "agy.json"
        good = path.read_bytes()
        for payload in (b'{"available":false,' + good[1:], good + b" " * 64000):
            path.write_bytes(payload)
            with self.subTest(size=len(payload)):
                self.assertEqual(self.a.health("agy").get("code"), "invalid")
                self.assertFalse(self.submit(keys=("agy",), check=True)["ok"])

    def test_idle_polls_only_write_transitions_and_still_collect_receipts(self):
        job = self.submit()
        path = self.a.OUT / (job["id"] + ".json")
        with patch.object(self.d, "write", wraps=self.d.write) as writes:
            self.assertFalse(self.a.check(job))
            self.assertEqual(writes.call_count, 1)
            for _ in range(8):
                self.assertFalse(self.a.check(self.d.read(path)))
            self.assertEqual(writes.call_count, 1)
        self.receipt(job, "dsh")
        self.assertFalse(self.a.check(job))
        self.assertEqual(self.d.read(path)["workers"]["dsh"]["delivery"], "accepted")

    def test_failed_result_save_can_be_retried_with_same_job(self):
        job = self.submit()
        path = self.a.OUT / (job["id"] + ".json")
        self.receipt(job, "dsh")
        row = job["workers"]["dsh"]
        (Path(row["folder"]) / "reply.txt").write_text(row["token"] + "\ndone", encoding="utf-8")
        with patch.object(self.d, "write", side_effect=OSError("写入中断")), self.assertRaises(OSError):
            self.a.check(job)
        self.assertFalse(self.d.read(path)["ok"])
        self.assertTrue(self.a.check(job))
        self.assertTrue(self.d.read(path)["ok"])
        self.assertNotIn("historical_ok", job)


if __name__ == "__main__":
    unittest.main()
