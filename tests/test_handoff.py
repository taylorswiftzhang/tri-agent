"""Windows 离线交接检查，只使用临时项目和模拟的桌面元数据。"""
from contextlib import contextmanager, redirect_stdout
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
import uuid
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parent), *sys.path]):
    from queue_fixtures import OfflineQueue


class HandoffTests(OfflineQueue):
    def setUp(self):
        super().setUp()
        self.args = SimpleNamespace(plan=self.home / "plan.json", ttl=60)
        self.tasks = {
            "agy": dict(
                session=str(uuid.uuid4()),
                title="合成",
                cwd=str(self.root),
                task="测试",
            )
        }
        self.resolve = self.stack.enter_context(
            patch.object(
                self.d,
                "resolve",
                side_effect=lambda key, spec: {n: spec[n] for n in ("session", "title", "cwd")},
            )
        )

    def submit(self):
        self.h.desktop.write(self.args.plan, self.tasks)
        job = self.h.submit(self.args)
        worker = job["workers"]["agy"]
        return job, worker, Path(worker["folder"]) / "reply.txt"

    def test_reply_paths_use_the_original_unicode_name(self):
        for name in ("ascii name", "简易 项目", "café", "data-\U0001f4c1"):
            with self.subTest(name=name):
                folder = self.root / name
                folder.mkdir()
                self.tasks["agy"]["cwd"] = str(folder)
                job, worker, path = self.submit()
                path.write_text(worker["token"] + "\n完好", encoding="utf-8")
                self.assertTrue(self.h.check(job))
                self.assertEqual(worker["answer"], "完好")

    def test_status_reads_latest_report_inside_lock(self):
        job, worker, reply = self.submit()
        reply.write_text(worker["token"] + "\n原文", encoding="utf-8")
        record = self.h.STORE / (job["id"] + ".json")

        @contextmanager
        def competing_reader(tag):
            self.assertTrue(self.h.check(job))
            self.h.desktop.write(record, job)
            reply.write_text(worker["token"] + "\n替换", encoding="utf-8")
            yield

        with patch.object(self.h.sessions, "hold", competing_reader), patch.object(
            sys, "argv", ["handoff.py", "--status", job["id"]]
        ), redirect_stdout(io.StringIO()) as out:
            self.h.main()
        self.assertEqual(json.loads(out.getvalue())["workers"]["agy"]["answer"], "原文")
        self.assertEqual(self.h.desktop.read(record)["workers"]["agy"]["answer"], "原文")

    def test_answers_frozen_after_delivery_checks(self):
        job, worker, reply = self.submit()
        reply.write_text(worker["token"] + "\nBLOCKED 原文", encoding="utf-8")
        self.assertTrue(self.h.check(job))
        reply.write_text(worker["token"] + "\n替换", encoding="utf-8")
        for status in ("received", "blocked", "missing_output", "changed_after_receipt"):
            with self.subTest(status=status):
                worker["status"] = status
                before = deepcopy(job)
                self.assertEqual(self.h.check(job), status == "received")
                self.assertEqual(job, before)

    def test_partial_reply_can_finish(self):
        job, worker, reply = self.submit()
        token = worker["token"].encode()
        for partial in (b"", token[:3], token, token + b"\r\n", token + b"\n\xe4\xb8"):
            with self.subTest(partial=partial):
                reply.write_bytes(partial)
                self.assertFalse(self.h.check(job))
                self.assertEqual(worker["status"], "waiting")
        reply.write_bytes(b"other\nwrong")
        self.assertFalse(self.h.check(job))
        self.assertEqual(worker["status"], "invalid")
        reply.unlink()
        self.assertFalse(self.h.check(job))
        self.assertEqual(worker["status"], "waiting")
        reply.write_bytes(b"\xef\xbb\xbf" + token + "\r\n中文\r\n    内容".encode())
        self.assertTrue(self.h.check(job))
        self.assertEqual(worker["answer"], "中文\n    内容")

    def test_busy_reply_is_retried_until_expiry(self):
        job, worker, reply = self.submit()
        reply.write_text(worker["token"] + "\n原文", encoding="utf-8")
        for error in (PermissionError, FileNotFoundError):
            with self.subTest(error=error), patch.object(Path, "open", side_effect=error):
                self.assertFalse(self.h.check(job))
                self.assertEqual(worker["status"], "waiting")
        with patch.object(Path, "open", side_effect=PermissionError), patch.object(
            self.h, "now", return_value=self.h.dt.datetime.fromisoformat(job["expires"])
        ):
            self.assertFalse(self.h.check(job))
            self.assertEqual(worker["status"], "expired")
        self.assertTrue(self.h.check(job))

    def test_changed_during_open_is_not_frozen(self):
        job, worker, reply = self.submit()
        reply.write_bytes((worker["token"] + "\n原文").encode())
        opener = Path.open

        def append_before_open(path, *args, **kwargs):
            with opener(path, "ab") as f:
                f.write(b"new")
            return opener(path, *args, **kwargs)

        with patch.object(Path, "open", append_before_open):
            self.assertFalse(self.h.check(job))
        self.assertEqual(worker["status"], "waiting")
        self.assertNotIn("answer", worker)
        self.assertTrue(self.h.check(job))
        self.assertEqual(worker["answer"], "原文new")

    def test_bounded_read_and_limits(self):
        job, worker, reply = self.submit()
        prefix = (worker["token"] + "\n").encode()
        reply.write_bytes(prefix.ljust(8193, b"x"))
        with self.assertRaises(ValueError):
            self.h.check(job)
        reply.write_bytes(prefix.ljust(8192, b"x"))
        reads = []
        opener = Path.open

        @contextmanager
        def observe_read(path, *args, **kwargs):
            with opener(path, *args, **kwargs) as stream:
                read = stream.read

                def observed(size=-1):
                    reads.append(size)
                    return read(size)

                with patch.object(stream, "read", observed):
                    yield stream

        with patch.object(Path, "open", observe_read):
            self.assertTrue(self.h.check(job))
        self.assertEqual(len(reads), 1)
        self.assertTrue(0 < reads[0] <= 8193, reads)

    def test_reply_changed_during_read_is_retried(self):
        job, worker, reply = self.submit()
        reply.write_bytes((worker["token"] + "\n原文").encode())
        opener = Path.open

        @contextmanager
        def append_after_read(path, *args, **kwargs):
            with opener(path, *args, **kwargs) as stream:
                read = stream.read

                def append(size=-1):
                    data = read(size)
                    with opener(path, "ab") as writer:
                        writer.write(b"next")
                    return data

                with patch.object(stream, "read", append):
                    yield stream

        with patch.object(Path, "open", append_after_read):
            self.assertFalse(self.h.check(job))
        self.assertNotIn("answer", worker)
        self.assertTrue(self.h.check(job))
        self.assertEqual(worker["answer"], "原文next")

    def test_ttl_uses_one_clock_sample(self):
        dt = self.h.dt
        t = dt.datetime(2026, 5, 1, 1, 2, 3, 999999, tzinfo=dt.timezone.utc)
        with patch.object(self.h, "now", side_effect=[t, t + dt.timedelta(seconds=1)]):
            job, _, _ = self.submit()
        elapsed = dt.datetime.fromisoformat(job["expires"]) - dt.datetime.fromisoformat(job["created"])
        self.assertEqual(elapsed.total_seconds(), self.args.ttl)

    def test_programmatic_ttl_matches_cli(self):
        for ttl in (True, 29, 901, 30.5):
            with self.subTest(ttl=ttl), self.assertRaises(ValueError):
                self.args.ttl = ttl
                self.submit()
        self.assertFalse((self.root / ".tri-agent").exists())

    def test_file_time_window_includes_both_endpoints(self):
        dt = self.h.dt
        job, worker, reply = self.submit()
        reply.write_bytes((worker["token"] + "\n原文").encode())
        cutoff = dt.datetime.fromisoformat(job["expires"])
        end = int(cutoff.timestamp()) * 10**9
        start = end - self.args.ttl * 10**9
        for stamp, expected in (
            (start - 100, "invalid"),
            (start, "received"),
            (end, "received"),
            (end + 100, "late"),
        ):
            with self.subTest(stamp=stamp, expected=expected):
                os.utime(reply, ns=(stamp, stamp))
                self.assertEqual(reply.stat().st_mtime_ns, stamp)
                sample = deepcopy(job)
                self.assertEqual(self.h.check(sample), expected == "received")
                self.assertEqual(sample["workers"]["agy"]["status"], expected)
        os.utime(reply, ns=(end, end))
        with patch.object(self.h, "now", return_value=cutoff + dt.timedelta(minutes=1)):
            self.assertTrue(self.h.check(job))

    def test_second_target_collision_preserves_existing_data(self):
        uid = "1" * 10
        self.tasks["dsh"] = dict(self.tasks["agy"], session="wb-" + self.tasks["agy"]["session"])
        existing = self.root / ".tri-agent" / (uid + "-dsh")
        existing.mkdir(parents=True)
        keep = existing / "task.txt"
        keep.write_bytes(b"previous")
        with patch.object(self.h.secrets, "token_hex", return_value=uid), self.assertRaises(
            FileExistsError
        ):
            self.submit()
        self.assertEqual(keep.read_bytes(), b"previous")
        self.assertEqual(list(existing.parent.iterdir()), [existing])
        self.assertFalse((self.h.STORE / (uid + ".json")).exists())

    def test_failed_store_preserves_unrelated_files(self):
        self.h.desktop.write(self.args.plan, self.tasks)

        def fail_store(path, state):
            dest = Path(state["workers"]["agy"]["folder"])
            (dest / "keep.txt").write_bytes(b"unrelated")
            raise OSError("synthetic store failure")

        with patch.object(self.h.desktop, "write", fail_store), self.assertRaisesRegex(
            OSError, "synthetic store failure"
        ):
            self.h.submit(self.args)
        files = list((self.root / ".tri-agent").glob("*/*"))
        self.assertEqual([p.name for p in files], ["keep.txt"])
        self.assertEqual(files[0].read_bytes(), b"unrelated")

    def test_failed_task_write_removes_partial_file(self):
        self.h.desktop.write(self.args.plan, self.tasks)
        opener = Path.open

        @contextmanager
        def failed_write(path, *args, **kwargs):
            with opener(path, *args, **kwargs) as stream:
                if path.name == "task.txt":
                    write = stream.write

                    def partial(text):
                        write(text[:5])
                        raise OSError("synthetic incomplete write")

                    with patch.object(stream, "write", partial):
                        yield stream
                else:
                    yield stream

        with patch.object(Path, "open", failed_write), self.assertRaisesRegex(
            OSError, "synthetic incomplete write"
        ):
            self.h.submit(self.args)
        self.assertFalse((self.root / ".tri-agent").exists())

    def test_old_id_in_another_project_cannot_be_overwritten(self):
        job, _, _ = self.submit()
        old = self.h.STORE / (job["id"] + ".json")
        before = old.read_bytes()
        other = self.root / "other"
        other.mkdir()
        self.tasks["agy"]["cwd"] = str(other)
        with patch.object(self.h.secrets, "token_hex", return_value=job["id"]), self.assertRaises(
            FileExistsError
        ):
            self.submit()
        self.assertEqual(old.read_bytes(), before)
        self.assertFalse((other / ".tri-agent").exists())

    def test_cleanup_does_not_delete_a_replacement(self):
        folder = self.root / ".tri-agent"
        folder.mkdir()
        self.h.desktop.write(self.args.plan, self.tasks)
        alternate = self.root / "other.txt"
        alternate.write_bytes(b"unrelated")

        def fail_store(path, state):
            alternate.replace(Path(state["workers"]["agy"]["folder"]) / "task.txt")
            raise OSError("synthetic store failure")

        with patch.object(self.h.desktop, "write", fail_store), self.assertRaises(OSError):
            self.h.submit(self.args)
        files = list(folder.glob("*/task.txt"))
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].read_bytes(), b"unrelated")

    def test_automatic_publication_does_not_leave_a_manual_request(self):
        import autodispatch as auto

        self.assertIs(auto.handoff, self.h)
        self.assertTrue(auto.OUT.is_relative_to(self.root.parent))
        self.args.project = None
        self.args.check = False
        self.beat()
        data = auto.submit(self.args, tasks=self.tasks)
        self.assertTrue(data["published"])
        self.assertTrue((auto.OUT / (data["id"] + ".json")).is_file())
        task = Path(data["workers"]["agy"]["folder"]) / "task.txt"
        self.assertIn("Tri-Agent", task.read_text(encoding="utf-8"))
        self.assertNotIn("launch", data["workers"]["agy"])
        self.assertFalse(self.h.STORE.exists())
        job, worker, _ = self.submit()
        self.assertIn("launch", worker)
        self.assertEqual(self.h.desktop.read(self.h.STORE / (job["id"] + ".json")), job)

    def test_automatic_workbuddy_task_has_no_manual_handoff_or_pending_message(self):
        request = dict(self.tasks["agy"], session="wb-" + str(uuid.uuid4()))
        self.args.project = None
        self.args.check = False
        job = self.a.submit(self.args, tasks={"dsh": request})
        row = job["workers"]["dsh"]
        self.assertTrue(job["published"])
        self.assertNotIn("launch", row)
        self.assertFalse(self.h.STORE.exists())
        self.assertFalse((self.a.ROOT / "pending").exists())
        self.assertFalse((self.a.ROOT / "routes.json").exists())
        self.assertEqual(
            (Path(row["folder"]) / "task.txt").read_text(encoding="utf-8"), request["task"]
        )
        self.stage.assert_called_once()
        self.assertEqual(self.stage.call_args.args[0], job["id"])
        self.release.assert_called_once_with(self.stage.return_value, job, request["task"], None)

    def test_mismatched_locked_target_is_rejected_before_writing(self):
        target = self.resolve("agy", self.tasks["agy"])
        for change in (
            dict(key="dsh"),
            dict(session="different"),
            dict(title="wrong"),
            dict(cwd=str(self.root.parent)),
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.h.submit(self.args, prepared=self.tasks, locked={"agy": dict(target, **change)})
        self.assertFalse((self.root / ".tri-agent").exists())
        self.assertFalse((self.root.parent / ".tri-agent").exists())

    def test_malformed_handoff_cannot_count_as_complete(self):
        job, worker, _ = self.submit()
        worker["status"] = "received"
        for change in (
            dict(workers={}),
            dict(workers={"other": worker}),
            dict(id="wrong"),
            dict(workers={"agy": worker}),
            dict(workers={"agy": None}),
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.h.check(dict(job, **change))

    def test_normal_preserves_missing_and_redirect_errors(self):
        path = self.root / "plain"
        with self.assertRaises(FileNotFoundError):
            self.h.normal(path)
        path.mkdir()
        self.assertIs(self.h.normal(path), path)
        tag = self.h.stat.FILE_ATTRIBUTE_REPARSE_POINT
        with patch.object(Path, "is_symlink", return_value=False), patch.object(
            Path, "lstat", return_value=SimpleNamespace(st_file_attributes=tag)
        ), self.assertRaises(ValueError):
            self.h.normal(path)

    def test_two_writes_must_not_freeze_first_letter_of_blocked(self):
        job, worker, reply = self.submit()
        reply.write_bytes((worker["token"] + "\nB").encode())
        with patch.object(self.h.time, "time_ns", return_value=reply.stat().st_mtime_ns):
            self.assertFalse(self.h.check(job))
        self.assertEqual(worker["status"], "waiting")
        self.assertNotIn("answer", worker)
        with reply.open("ab") as writer:
            writer.write(b"LOCKED no access")
        self.assertTrue(self.h.check(job))
        self.assertEqual(worker["answer"], "BLOCKED no access")

    def test_single_letter_can_be_the_final_answer(self):
        job, worker, reply = self.submit()
        reply.write_bytes((worker["token"] + "\nB").encode())
        written = reply.stat().st_mtime_ns
        with patch.object(self.h.time, "time_ns", return_value=written):
            self.assertFalse(self.h.check(job))
        with patch.object(self.h.time, "time_ns", return_value=written + 1_000_000_000):
            self.assertTrue(self.h.check(job))
        self.assertEqual(worker["answer"], "B")

    def test_open_writer_is_pending_even_after_a_pause(self):
        job, worker, reply = self.submit()
        with reply.open("wb") as writer:
            writer.write((worker["token"] + "\npart").encode())
            writer.flush()
            later = reply.stat().st_mtime_ns + 2_000_000_000
            with patch.object(self.h.time, "time_ns", return_value=later):
                self.assertFalse(self.h.check(job))
            self.assertEqual(worker["status"], "waiting")
            self.assertNotIn("answer", worker)
            writer.write(b" two")
        self.assertTrue(self.h.check(job))
        self.assertEqual(worker["answer"], "part two")

    def test_change_during_settling_is_retried(self):
        job, worker, reply = self.submit()
        reply.write_bytes((worker["token"] + "\nhello").encode())

        def write_more(delay):
            self.assertGreater(delay, 0)
            self.assertLessEqual(delay, 0.2)
            with reply.open("ab") as writer:
                writer.write(b" world")

        with patch.object(self.h.time, "time_ns", return_value=reply.stat().st_mtime_ns), patch.object(
            self.h.time, "sleep", write_more
        ):
            self.assertFalse(self.h.check(job))
        self.assertEqual(worker["status"], "waiting")
        self.assertNotIn("answer", worker)
        self.assertTrue(self.h.check(job))
        self.assertEqual(worker["answer"], "hello world")

    def test_short_answer_at_cutoff_can_still_finish(self):
        job, worker, reply = self.submit()
        cutoff = self.h.dt.datetime.fromisoformat(job["expires"])
        stamp = int(cutoff.timestamp()) * 10**9
        reply.write_bytes((worker["token"] + "\nB").encode())
        os.utime(reply, ns=(stamp, stamp))
        with patch.object(self.h.time, "time_ns", return_value=stamp), patch.object(
            self.h, "now", return_value=cutoff
        ):
            self.assertTrue(self.h.check(job))
        self.assertEqual(worker["answer"], "B")

    def test_automatic_dispatch_does_not_accept_incomplete_refusal(self):
        import autodispatch as auto

        self.assertIs(auto.handoff, self.h)
        self.assertTrue(auto.ROOT.is_relative_to(self.root.parent))
        self.args.project = None
        self.args.check = False
        self.beat()
        job = auto.submit(self.args, tasks=self.tasks)
        worker = job["workers"]["agy"]
        self.receipt(job, "agy")
        reply = Path(worker["folder"]) / "reply.txt"
        reply.write_bytes((worker["token"] + "\nB").encode())
        with patch.object(self.h.time, "time_ns", return_value=reply.stat().st_mtime_ns):
            self.assertFalse(auto.check(job))
        self.assertFalse(job["ok"])
        with reply.open("ab") as writer:
            writer.write(b"LOCKED no access")
        self.assertTrue(auto.check(job))
        self.assertFalse(job["ok"])
        worker = job["workers"]["agy"]
        self.assertEqual(worker["status"], "blocked")
        self.assertEqual(worker["answer"], "BLOCKED no access")


if __name__ == "__main__":
    unittest.main()
