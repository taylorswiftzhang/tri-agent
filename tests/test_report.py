"""Use synthetic goal fixtures to verify exported acceptance reports."""
import contextlib
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_goal_cycle as helpers


def setUpModule():
    helpers.setUpModule()
    global reporter
    try:
        import acceptance_report as reporter
    except ModuleNotFoundError:
        reporter = None


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.goal = helpers.GoalCycle()
        self.goal.setUp()
        self.addCleanup(self.goal.doCleanups)
        self.assertIsNotNone(reporter, "Missing report export")

    def call(self, state, *args, root=None):
        argv = ["report", state["id"], "--workspace", str(root or self.goal.root), *args]
        with patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(reporter.main(), 0)
        return stdout.getvalue()

    def accepted(self):
        s = self.goal.judge()
        self.goal.revise_and_review(s, "仅修复报告的错误")
        verdict = self.goal.verdict(s)
        verdict["checks"][0]["evidence"] = "离线复测通过 <img src=x> [链接](https://example.org)"
        helpers.c.decide(s, verdict)
        return s

    def test_text_request_is_bound_even_when_no_files_are_listed(self):
        import _winapi

        real = self.goal.root
        alias = real.with_name(real.name + "-alias")
        other = real.with_name(real.name + "-other")
        other.mkdir()
        _winapi.CreateJunction(str(real), str(alias))
        self.addCleanup(alias.rmdir)
        self.goal.root = alias
        self.goal.new_targets()
        state = helpers.c.create(dict(self.goal.plan, inputs=[], outputs=[]), None, 60)
        original = helpers.a.submit

        def redirect(*args, **kwargs):
            alias.rmdir()
            _winapi.CreateJunction(str(other), str(alias))
            return original(*args, **kwargs)

        with patch.object(helpers.a, "submit", redirect), self.assertRaises(ValueError):
            helpers.c.advance(state, 0)
        self.assertFalse((other / ".tri-agent").exists())

    def test_report_cannot_write_into_a_pending_tasks_scope(self):
        from types import SimpleNamespace

        for key in helpers.c.ROLES:
            with self.subTest(key=key):
                self.goal.new_workspace()
                state = self.accepted()
                job = helpers.a.submit(
                    SimpleNamespace(ttl=60, project=None, check=False),
                    tasks={key: dict(state["targets"][key], task="另一个任务", outputs=["pending.md"])},
                )
                path = helpers.a.OUT / (job["id"] + ".json")
                before = path.read_bytes()
                out = self.goal.root / "pending.md"
                with self.assertRaises(ValueError):
                    self.call(state, "--output", str(out))
                self.assertFalse(out.exists())
                self.assertEqual(before, path.read_bytes())
                pending = helpers.a.ROOT / "pending" / path.name
                if key == "agy":
                    self.assertTrue(pending.is_file())
                else:
                    self.assertFalse(pending.exists())
                    self.assertIn(job["id"], helpers.host.released)

    def test_physical_workspace_is_stable_when_selected_via_a_junction(self):
        import _winapi
        import overview

        real = self.goal.root
        alias = real.with_name(real.name + "-alias")
        _winapi.CreateJunction(str(real), str(alias))
        self.addCleanup(alias.rmdir)
        self.goal.root = alias
        s = self.goal.start()
        self.assertEqual(overview.detail(s["id"], None)["job_state"], "waiting")
        self.goal.judge(s)
        helpers.c.decide(s, self.goal.verdict(s))
        self.assertEqual(overview.detail(s["id"], real)["materials"]["status"], "current")
        self.assertIn("1/1", self.call(s, root=real))
        self.assertIn("1/1", self.call(s, root=alias))
        legacy = dict(s)
        legacy.pop("physical_roots")
        self.assertEqual(overview.compare_materials(legacy, real)["status"], "current")
        self.assertEqual(overview.compare_materials(legacy, alias)["status"], "current")
        alias.rmdir()
        replacement = real.with_name(real.name + "-new")
        replacement.mkdir()
        _winapi.CreateJunction(str(replacement), str(alias))
        with self.assertRaises(ValueError):
            self.call(s, root=alias)

    def test_redacted_report_has_counts_and_no_private_payload(self):
        s = self.accepted()
        text = self.call(s)
        self.assertIn("2 轮", text)
        self.assertIn("1/1", text)
        for value in (
            s["id"],
            s["goal"],
            s["criteria"][0],
            s["targets"]["dsh"]["session"],
            str(self.goal.root),
            "离线复测通过",
            "report.txt",
            s["rounds"][1]["agy_job"],
        ):
            self.assertNotIn(value, text)

    def test_details_only_when_requested_and_never_as_active_markdown(self):
        text = self.call(self.accepted(), "--details")
        self.assertIn("离线复测通过", text)
        self.assertNotIn("<img", text)
        self.assertNotIn("[链接](", text)

    def test_refuse_changed_evidence_or_other_workspace_before_output(self):
        s = self.accepted()
        dst = self.goal.root / "review.md"
        with self.assertRaises(ValueError):
            self.call(s, "--output", str(dst), root=helpers.home)
        (self.goal.root / "report.txt").write_text("replaced")
        with self.assertRaises(ValueError):
            self.call(s, "--output", str(dst))
        self.assertFalse(dst.exists())

    def test_output_is_exclusive_and_does_not_touch_state(self):
        s = self.accepted()
        dst = self.goal.root / "验收记录.md"
        record = helpers.c.BASE / (s["id"] + ".json")
        before = record.read_bytes()
        self.call(s, "--output", str(dst))
        self.assertIn("1/1", dst.read_text("utf8"))
        with self.assertRaises(FileExistsError):
            self.call(s, "--output", str(dst))
        self.assertEqual(record.read_bytes(), before)

    def test_judge_is_not_acceptance_and_changed_receipt_is_rejected(self):
        s = self.goal.judge()
        with self.assertRaises(ValueError):
            self.call(s)
        helpers.c.decide(s, self.goal.verdict(s))
        path = self.goal.job_path(s, "agy")
        job = helpers.d.read(path)
        job["workers"]["agy"]["answer"] = "different"
        helpers.d.write(path, job)
        with self.assertRaises(ValueError):
            self.call(s)

    def test_recheck_original_host_receipts_before_deciding_or_exporting(self):
        for key in ("agy", "dsh"):
            changes = ["missing", "failed", "later"]
            if key == "dsh":
                changes.extend(
                    ("provider", "model", "reported_model", "mode", "answer_sha256", "artifacts")
                )
            for change in changes:
                self.goal.new_workspace()
                s = self.goal.judge()
                out = self.goal.root / "report.md"
                receipt = (
                    helpers.a.ROOT / "receipts" / (s["rounds"][-1][key + "_job"] + "-" + key + ".json")
                )
                clean = receipt.read_bytes()

                def alter():
                    if change == "missing":
                        receipt.unlink()
                    else:
                        data = helpers.d.read(receipt)
                        if change == "later":
                            data["started"] += 1
                            data["finished"] = max(data["finished"], data["started"])
                        elif change == "failed":
                            data["status"] = "failed"
                        elif change == "artifacts":
                            data[change]["report.txt"] = "0" * 64
                        elif change == "answer_sha256":
                            data[change] = "0" * 64
                        elif change == "reported_model":
                            # Both variants are permitted but evidence may not switch between them.
                            data[change] = helpers.fixtures.MODEL
                        elif change == "mode":
                            data[change] = "resume"
                        else:
                            data[change] = "wrong"
                        helpers.d.write(receipt, data)

                alter()
                with self.subTest(key=key, change=change), self.assertRaises(ValueError):
                    helpers.c.decide(s, self.goal.verdict(s))
                receipt.write_bytes(clean)
                if s["phase"] == "judge":
                    helpers.c.decide(s, self.goal.verdict(s))
                alter()
                with self.assertRaises(ValueError):
                    self.call(s, "--output", str(out))
                self.assertFalse(out.exists())

    def test_no_send_if_output_changed_between_planning_and_publication(self):
        work = self.goal.root
        target = work / "report.txt"
        for index, moment in enumerate(("before_scope", "after_checkpoint")):
            self.goal.new_workspace()
            work = self.goal.root
            target = work / "report.txt"
            if index:
                target.write_text("initial")
            prepare = helpers.c.save
            publish = helpers.a.submit

            def wrapping(s):
                prepare(s)
                if s["phase"] == "waiting_dsh" and moment == "after_checkpoint":
                    target.write_text("latest user edit")

            def before(*args, **kw):
                if moment == "before_scope":
                    target.write_text("latest user edit")
                return publish(*args, **kw)

            self.goal.new_targets()
            state = helpers.c.create(self.goal.plan, None, 60)
            pending = helpers.a.ROOT / "pending"
            initial = set(pending.glob("*.json"))
            staged = helpers.host.staged.copy()
            with self.subTest(moment=moment), patch.object(helpers.c, "save", wrapping), patch.object(
                helpers.a, "submit", before
            ), self.assertRaises(ValueError):
                helpers.c.advance(state, 0)
            self.assertEqual(target.read_text(), "latest user edit")
            self.assertEqual(set(pending.glob("*.json")), initial)
            self.assertEqual(helpers.host.staged, staged)


if __name__ == "__main__":
    unittest.main()
