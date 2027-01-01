"""Black-box queue tests with synthetic local files. No desktop hosts or model calls."""
import contextlib
import io
import json
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

with patch.object(sys, "path", [str(Path(__file__).resolve().parent), *sys.path]):
    from queue_fixtures import MODEL, PROVIDER, REPORTED_MODEL, OfflineQueue


class Dispatch(OfflineQueue):
    def setUp(self):
        super().setUp()
        self.ref = {
            "dsh": self.d.wb_sessions.create("测试 dsh", self.root),
            "agy": dict(session=str(uuid.uuid4()), title="测试 agy", cwd=str(self.root)),
        }
        self.beat()
        db = self.home / ".gemini/antigravity/conversation_summaries.db"
        db.parent.mkdir(parents=True)
        with contextlib.closing(sqlite3.connect(db)) as conn:
            conn.execute(
                """CREATE TABLE conversation_summaries (conversation_id, title,
                          last_modified_time, workspace_uris, status, not_fully_idle, parent_conversation_id)"""
            )
            conn.execute(
                "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    self.ref["agy"]["session"],
                    "测试 agy",
                    1700000000000,
                    json.dumps([self.root.as_uri()]),
                    "IDLE",
                    0,
                    "",
                ),
            )
            conn.commit()
        self.binding = self.d.HOME / "projects" / self.a.sessions.project_file("demo").name
        self.d.write(self.binding, {"project": "demo", "workers": self.ref})

    def issue(self, tasks=None, key="dsh", project=None, check=False, **kwargs):
        plan = {key: dict(self.ref[key], task="检查交付")} if tasks is None else tasks
        return self.a.submit(
            SimpleNamespace(ttl=60, project=project, check=check), tasks=plan, **kwargs
        )

    def assert_no_work(self):
        self.stage.assert_not_called()
        self.release.assert_not_called()
        for folder in (self.a.OUT, self.a.ROOT / "pending", self.root / ".tri-agent"):
            self.assertFalse(list(folder.glob("*")), folder.name)

    def reply(self, job, key="dsh", status="accepted", answer="done", **fields):
        row = job["workers"][key]
        self.receipt(job, key, status, answer=answer, **fields)
        if answer is not None:
            (Path(row["folder"]) / "reply.txt").write_text(
                row["token"] + "\n" + answer, encoding="utf-8"
            )

    def test_project_never_replaces_explicit_directory(self):
        for check in (True, False):
            tasks = {"dsh": {"cwd": str(self.home), "task": "test"}}
            with self.subTest(check=check), self.assertRaises(ValueError):
                self.issue(tasks, project="demo", check=check)
        self.assert_no_work()

    def test_project_rejects_a_different_explicit_binding(self):
        original = self.d.read(self.binding)
        original["workers"]["dsh"]["session"] = "wb-" + str(uuid.uuid4())
        self.d.write(self.binding, original)
        with self.assertRaises(ValueError):
            self.issue(project="demo")
        self.assert_no_work()

    def test_legacy_session_cannot_receive_new_tasks_even_if_bound(self):
        legacy = dict(self.ref["dsh"], session="session-" + str(uuid.uuid4()))
        self.d.write(self.binding, {"project": "demo", "workers": dict(self.ref, dsh=legacy)})
        for check in (True, False):
            with self.subTest(check=check, project=None), self.assertRaisesRegex(
                ValueError, "旧|WorkBuddy"
            ):
                self.issue({"dsh": dict(legacy, task="test")}, check=check)
            with self.subTest(check=check, project="demo"), self.assertRaisesRegex(ValueError, "绑定"):
                self.issue({"dsh": {"task": "test"}}, project="demo", check=check)
        self.health.assert_not_called()
        self.assert_no_work()

    def test_workbuddy_json_alias_selects_one_role_and_rejects_ambiguous_plans(self):
        path = self.home / "plan.json"
        args = SimpleNamespace(plan=path, project="demo", ttl=60, check=True)
        task = {"task": "只复核指定内容"}
        self.d.write(path, {"workbuddy": task})
        result = self.a.submit(args)
        self.assertTrue(result["ok"])
        self.assertEqual(set(result["targets"]), {"dsh"})
        self.assertEqual(result["targets"]["dsh"]["session"], self.ref["dsh"]["session"])
        self.d.write(path, {"dsh": task, "workbuddy": task})
        with self.assertRaises(ValueError):
            self.a.submit(args)
        path.write_text('{"workbuddy":{"task":"first"},"workbuddy":{"task":"second"}}', encoding="utf8")
        with self.assertRaises(ValueError):
            self.a.submit(args)
        self.assert_no_work()

    def test_legacy_heartbeat_cannot_authorize_workbuddy_dispatch(self):
        self.d.write(
            self.a.ROOT / "dsh.json",
            dict(key="dsh", version=3, available=True, instance=str(uuid.uuid4()), at=self.a.now()),
        )
        self.wb_info.update(ready=False, code="login_required")
        self.wb_info.pop("instance")
        for check in (True, False):
            with self.subTest(check=check):
                result = self.issue(check=check)
                self.assertFalse(result["ok"])
                self.assertFalse(result["published"])
                self.assertEqual(result["receivers"]["dsh"]["code"], "login_required")
        self.assert_no_work()

    def test_plan_is_reusable_after_resolution(self):
        tasks = {"dsh": {"task": "test"}}
        result = self.issue(tasks, project="demo", check=True)
        self.assertTrue(result["ok"])
        self.assertEqual(tasks, {"dsh": {"task": "test"}})
        self.assertEqual(result["targets"]["dsh"]["cwd"], str(self.root))
        self.assert_no_work()

    def test_preflight_refuses_a_session_with_an_active_job(self):
        first = self.issue()
        with self.assertRaisesRegex(ValueError, first["id"]):
            self.issue(check=True)
        self.assertEqual([p.stem for p in self.a.OUT.glob("*.json")], [first["id"]])

    def test_independent_submissions_cannot_race_over_one_file(self):
        (self.root / "src.txt").write_text("source")
        self.issue({"agy": dict(self.ref["agy"], task="review", inputs=["src.txt"])})
        for dry_run in (True, False):
            with self.subTest(check=dry_run), self.assertRaises(ValueError):
                self.issue(
                    {"dsh": dict(self.ref["dsh"], task="edit", outputs=["SRC.txt"])}, check=dry_run
                )
        # Two readers may share the same file in separate processes.
        self.assertTrue(
            self.issue({"dsh": dict(self.ref["dsh"], task="read", inputs=["src.txt"])})["published"]
        )

    def test_pending_output_cannot_be_another_jobs_parent_directory(self):
        self.issue({"agy": dict(self.ref["agy"], task="edit", outputs=["subdir/file.py"])})
        with self.assertRaises(ValueError):
            self.issue({"dsh": dict(self.ref["dsh"], task="edit", outputs=["subdir"])})
        self.assertTrue(
            self.issue({"dsh": dict(self.ref["dsh"], task="edit", outputs=["subdir/other.py"])})[
                "published"
            ]
        )

    def test_receiver_health_explains_offline_state_and_invalid_clock(self):
        path = self.a.ROOT / "agy.json"
        path.unlink()
        self.assertEqual(self.a.health("agy").get("code"), "missing")
        path.write_text("{")
        self.assertEqual(self.a.health("agy").get("code"), "invalid")
        for fields, reason in (
            ({"at": self.a.now() - 17000}, "stale"),
            ({"at": self.a.now() + 60000}, "clock_skew"),
            ({"at": float("nan")}, "invalid"),
            ({"version": 4}, "incompatible"),
            ({"instance": "not-a-session"}, "invalid"),
            ({"available": False}, "unavailable"),
        ):
            with self.subTest(fields=fields):
                self.beat(**fields)
                state = self.a.health("agy")
                self.assertFalse(state["ready"])
                self.assertEqual(state.get("code"), reason)
                self.assertNotIn("instance", state)
        self.beat(routesLimit=4194304)
        info = self.a.health("agy")
        self.assertTrue(info["ready"])
        self.assertEqual(info.get("routes_limit"), 4194304)
        self.beat(routesLimit=1 << 32)
        self.assertLessEqual(self.a.health("agy")["routes_limit"], 4194304)
        self.assert_no_work()

    def test_route_capacity_checked_in_bytes_before_any_task_is_created(self):
        path = self.a.ROOT / "routes.json"
        routes = {
            "agy": {str(uuid.uuid4()): {"title": "分析" * 50, "cwd": str(self.root)} for _ in range(150)}
        }
        self.d.write(path, routes)
        original = path.read_bytes()
        self.assertGreater(len(original), 64000)
        self.assertLess(len(original.decode("utf-8")), 64000)
        for check in (True, False):
            with self.subTest(check=check), self.assertRaisesRegex(ValueError, "路由"):
                self.issue(key="agy", check=check)
        self.assert_no_work()
        self.assertEqual(path.read_bytes(), original)
        self.beat(routesLimit=4194304)
        self.assertTrue(self.issue(key="agy", check=True)["ok"])
        self.assertTrue(self.issue(key="agy")["published"])
        self.assertEqual(len(self.d.read(path)["agy"]), 151)

    def test_invalid_routes_never_stage_work(self):
        path = self.a.ROOT / "routes.json"
        for malformed in ([], {"agy": []}, {"other": {}}):
            self.d.write(path, malformed)
            with self.subTest(malformed=malformed), self.assertRaisesRegex(ValueError, "路由"):
                self.issue(key="agy", check=True)
        self.assert_no_work()

    def test_dispatch_cutoff_never_exceeds_reply_deadline(self):
        import datetime as dt

        when = dt.datetime(2026, 8, 5, 8, 0, 2, 987000, tzinfo=dt.timezone.utc)
        with patch.object(self.a.handoff, "now", return_value=when), patch.object(
            self.a, "now", return_value=int(when.timestamp() * 1000)
        ):
            self.beat()
            job = self.a.submit(
                SimpleNamespace(ttl=30, project=None, check=False),
                tasks={"agy": dict(self.ref["agy"], task="work")},
            )
        cutoff = int(dt.datetime.fromisoformat(job["expires"]).timestamp() * 1000)
        self.assertLessEqual(job["deadline"], cutoff)
        request = self.d.read(self.a.ROOT / "pending" / (job["id"] + ".json"))
        self.assertEqual(request["until"], job["deadline"])

    def test_preflight_measures_the_complete_serialized_request(self):
        row = dict(self.ref["agy"], title="新" * 24000, key="agy")
        with patch.object(self.d, "resolve", return_value=row):
            self.beat(routesLimit=4194304)
            with self.assertRaisesRegex(ValueError, "长度|过长|容量"):
                self.issue(key="agy", check=True)
        self.assert_no_work()

    def test_incompatible_or_too_long_review_is_rejected_before_staging(self):
        with self.assertRaises(ValueError):
            self.issue(review_text="wrong host")
        self.assert_no_work()
        with self.assertRaises(ValueError):
            self.issue(key="agy", review_text="字" * 3000, check=True)
        self.assert_no_work()

    def test_publication_failure_leaves_neither_orphans_nor_a_changed_route(self):
        original = {"agy": {}}
        self.d.write(self.a.ROOT / "routes.json", original)
        write = self.d.write

        def interrupt(path, data):
            if path.parent == self.a.ROOT / "pending":
                raise OSError("disk offline")
            write(path, data)

        with patch.object(self.d, "write", side_effect=interrupt), self.assertRaises(OSError):
            self.issue(key="agy", review_text="only for review")
        self.assert_no_work()
        self.assertEqual(self.d.read(self.a.ROOT / "routes.json"), original)

    def test_existing_run_and_receipt_identifiers_are_never_recycled(self):
        first = "a" * 10
        second = "b" * 10
        paths = [self.a.OUT / (first + ".json"), self.a.ROOT / "receipts" / (second + "-agy.json")]
        for ident, path in zip([first, second], paths):
            self.d.write(path, {"ok": True, "id": ident})
            with patch.object(
                self.a.handoff.secrets, "token_hex", side_effect=lambda n: ident if n == 5 else "1" * 12
            ):
                with self.subTest(id=ident), self.assertRaises(FileExistsError):
                    self.issue()
            self.assertEqual(self.d.read(path), {"ok": True, "id": ident})
        self.assertFalse(list((self.root / ".tri-agent").glob("*")))

    def test_failed_publish_after_cycle_checkpoint_can_be_reconciled(self):
        ids = []
        self.stage.side_effect = OSError("workbuddy staging failed")
        with self.assertRaisesRegex(OSError, "workbuddy staging failed"):
            self.issue(before_publish=ids.append)
        self.release.assert_not_called()
        self.assertEqual(len(ids), 1)
        job = self.d.read(self.a.OUT / (ids[0] + ".json"))
        self.assertFalse(job["published"])
        self.assertTrue(self.a.check(job))
        self.assertEqual(job["workers"]["dsh"]["delivery"], "failed")
        self.assertFalse(job["ok"])
        self.assertFalse(list((self.a.ROOT / "pending").glob("*")))

    def test_read_only_input_changes_block_single_and_parallel_success(self):
        spec = self.root / "spec.md"
        spec.write_text("criteria")
        tasks = {k: dict(v, task="review", inputs=["spec.md"]) for k, v in self.ref.items()}
        job = self.issue(tasks)
        spec.write_text("new criteria")
        for k in self.ref:
            self.reply(job, k)
        self.assertTrue(self.a.check(job))
        self.assertFalse(job["ok"])
        for worker in job["workers"].values():
            self.assertEqual(worker["status"], "blocked")
            self.assertEqual(worker.get("changed_inputs"), ["spec.md"])
        # A later restoration cannot turn the old review into an approval.
        spec.write_text("criteria")
        self.assertTrue(self.a.check(job))
        self.assertFalse(job["ok"])

    def test_in_place_output_is_not_mistaken_for_a_read_only_document(self):
        for name in ("data.txt", "terms.txt"):
            (self.root / name).write_text("before")
        job = self.issue(
            {
                "dsh": dict(
                    self.ref["dsh"],
                    task="update",
                    inputs=["data.txt", "terms.txt"],
                    outputs=["data.txt"],
                )
            }
        )
        (self.root / "data.txt").write_text("after")
        self.reply(job)
        self.assertTrue(self.a.check(job))
        self.assertTrue(job["ok"])
        (self.root / "terms.txt").unlink()
        self.a.check(job)
        self.assertFalse(job["ok"])
        self.assertEqual(job["workers"]["dsh"].get("changed_inputs"), ["terms.txt"])

    def test_reply_file_does_not_end_the_wait_before_receiver_acknowledgement(self):
        job = self.issue(key="agy")
        self.reply(job, key="agy", status="claim")
        self.assertFalse(self.a.check(job))
        self.assertFalse(job["ok"])
        self.assertTrue((self.a.ROOT / "pending" / (job["id"] + ".json")).is_file())
        self.reply(job, key="agy", status="accepted")
        self.assertTrue(self.a.check(job))
        self.assertTrue(job["ok"])

    def test_workbuddy_claim_and_untrusted_receipt_cannot_accept_a_reply(self):
        job = self.issue()
        self.reply(job, status="claim")
        self.assertFalse(self.a.check(job))
        self.assertFalse(job["ok"])
        self.assertEqual(job["workers"]["dsh"]["delivery"], "claim")
        self.assertFalse((self.a.ROOT / "pending").exists())
        path, good = self.receipt(job, "dsh", mode="resume")
        for key, invalid in (
            ("mode", "start"),
            ("provider", "other"),
            ("model", "other"),
            ("reported_model", "deepseek-v4.1-flash-paid"),
        ):
            for broken in (dict(good, **{key: invalid}), {k: v for k, v in good.items() if k != key}):
                with self.subTest(field=key, value=broken.get(key)):
                    self.d.write(path, broken)
                    with self.assertRaises(ValueError):
                        self.a.check(job)
                    self.assertFalse(job["ok"])
                    self.assertEqual(job["workers"]["dsh"]["delivery"], "claim")
        self.d.write(path, good)
        self.assertTrue(self.a.check(job))
        self.assertTrue(job["ok"])
        self.assertEqual(job["workers"]["dsh"]["workbuddy_mode"], "resume")
        self.assertEqual(job["workers"]["dsh"]["reported_model"], REPORTED_MODEL)

    def test_workbuddy_rejects_changed_reply_before_first_collection(self):
        job = self.issue()
        self.reply(job, answer="原始答复")
        row = job["workers"]["dsh"]
        (Path(row["folder"]) / "reply.txt").write_bytes((row["token"] + "\n替换答复").encode())
        self.assertTrue(self.a.check(job))
        self.assertFalse(job["ok"])
        self.assertEqual(row["status"], "changed_after_receipt")

    def test_workbuddy_rejects_changed_artifact_before_first_collection(self):
        job = self.issue({"dsh": dict(self.ref["dsh"], task="更新", outputs=["result.txt"])})
        output = self.root / "result.txt"
        output.write_bytes("签收时内容".encode())
        self.reply(job)
        output.write_bytes("不同内容".encode())
        self.assertTrue(self.a.check(job))
        self.assertFalse(job["ok"])
        self.assertEqual(job["workers"]["dsh"]["status"], "changed_after_receipt")

    def test_malformed_and_future_receipts_are_not_success_or_crashes(self):
        job = self.issue()
        self.reply(job)
        path = self.a.ROOT / "receipts" / (job["id"] + "-dsh.json")
        good = self.d.read(path)
        for malformed in (
            [1],
            dict(good, status="complete"),
            dict(good, status=[]),
            dict(good, started=good["started"] + 15000),
            dict(good, finished=good["started"] - 1),
            {n: v for n, v in good.items() if n != "status"},
        ):
            with self.subTest(receipt=type(malformed).__name__):
                self.d.write(path, malformed)
                self.assertFalse(self.a.check(job))
                self.assertFalse(job["ok"])
                self.assertEqual(job["workers"]["dsh"]["delivery"], "pending")
        self.d.write(path, good)
        self.assertTrue(self.a.check(job))
        self.assertTrue(job["ok"])

    def test_failed_or_uncertain_receipt_ends_wait_without_accepting(self):
        for k, status in (("agy", "unconfirmed"), ("dsh", "failed")):
            job = self.issue(key=k)
            self.reply(job, key=k, status=status, answer=None)
            self.assertTrue(self.a.check(job))
            self.assertFalse(job["ok"])
            self.assertEqual(job["workers"][k]["delivery"], status)

    def close_request(self, job, **override):
        request = dict(job=job["id"], verified_idle=True, evidence="原任务已停止，已核实桌面回传")
        request.update(override)
        path = self.home / "close.json"
        self.d.write(path, request)
        with patch.object(
            sys, "argv", ["autodispatch.py", "--close", str(path)]
        ), contextlib.redirect_stdout(io.StringIO()) as out:
            result = self.a.main()
            self.assertEqual(result, 0)
            return json.loads(out.getvalue())

    def test_expiry_does_not_authorize_a_second_send(self):
        import datetime as dt

        job = self.issue()
        self.reply(job, status="unconfirmed", answer=None)
        self.a.check(job)
        later = self.a.handoff.now() + dt.timedelta(hours=1)
        with patch.object(self.a.handoff, "now", return_value=later):
            with self.assertRaisesRegex(ValueError, job["id"]):
                self.issue()
        for changes in (dict(verified_idle=1), dict(evidence=" "), dict(action="ok")):
            with self.assertRaises(ValueError):
                self.close_request(job, **changes)
        with self.assertRaisesRegex(ValueError, job["id"]):
            self.issue()
        receipt = self.close_request(job)
        self.assertTrue(receipt["closed"])
        self.assertFalse(receipt.get("published", False))
        old = self.d.read(self.a.OUT / (job["id"] + ".json"))
        self.assertTrue(old["verified_closed"])
        self.assertFalse(old["ok"])
        self.reply(old)
        self.a.check(old)
        self.assertFalse(old["ok"])
        self.assertNotEqual(self.issue()["id"], job["id"])

    def test_manual_closure_cannot_cancel_active_or_managed_work(self):
        for key, kwargs in (("dsh", {}), ("agy", {"before_publish": lambda j: None})):
            job = self.issue(key=key, **kwargs)
            if kwargs:
                self.reply(job, key=key, status="failed", answer=None)
                self.a.check(job)
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.close_request(job)
            original = self.d.read(self.a.OUT / (job["id"] + ".json"))
            self.assertNotIn("verified_closed", original)

    def test_status_wait_releases_lock_between_polls_and_does_not_print_markers(self):
        job = self.issue()
        sampled = []

        def receive(_):
            if sampled:
                self.fail("unexpected second sleep")
            with self.a.sessions.hold("status/" + job["id"]):
                sampled.append(True)
                self.reply(job)

        with patch.object(
            sys, "argv", ["autodispatch.py", "--status", job["id"], "--wait", "3"]
        ), contextlib.redirect_stdout(io.StringIO()) as output, contextlib.redirect_stderr(
            io.StringIO()
        ), patch.object(
            self.a, "time", wraps=self.a.time
        ) as clock:
            clock.sleep.side_effect = receive
            self.assertEqual(self.a.main(), 0)
        self.assertTrue(sampled)
        result = json.loads(output.getvalue())
        self.assertTrue(result["ok"])
        self.assertNotIn(job["workers"]["dsh"]["token"], output.getvalue())
        self.assertEqual(result["workers"]["dsh"]["answer"], "done")

    def test_unverifiable_legacy_read_only_inputs_are_flagged(self):
        source = self.root / "spec.txt"
        source.write_text("before")
        job = self.issue({"dsh": dict(self.ref["dsh"], task="review", inputs=["spec.txt"])})
        job.pop("managed")
        row = job["workers"]["dsh"]
        row["session"] = "session-" + str(uuid.uuid4())
        for key in ("provider", "model", "readonly"):
            row.pop(key)
        self.reply(job)
        source.write_text("changed")
        self.assertTrue(self.a.check(job))
        self.assertFalse(job["ok"])
        self.assertEqual(row["delivery"], "accepted")
        self.assertEqual(row.get("unverified_inputs"), ["spec.txt"])

    def test_health_distinguishes_loaded_receivers_without_exposing_instance_ids(self):
        info = self.beat(receiverVersion="3.2.0")
        with patch.object(sys, "argv", ["autodispatch.py", "--health"]), contextlib.redirect_stdout(
            io.StringIO()
        ) as out:
            self.assertEqual(self.a.main(), 0)
        visible = json.loads(out.getvalue())["receivers"]
        self.assertEqual(visible["agy"].get("receiver_version"), "3.2.0")
        self.assertEqual(visible["dsh"]["provider"], PROVIDER)
        self.assertEqual(visible["dsh"]["model"], MODEL)
        self.assertNotIn(self.wb_info["instance"], out.getvalue())
        self.assertNotIn(info["instance"], out.getvalue())


if __name__ == "__main__":
    unittest.main()
