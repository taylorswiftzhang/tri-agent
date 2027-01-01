"""Offline goal workflow regression tests with synthetic jobs and no desktop access."""
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import goal_fixtures as fixtures


def setUpModule():
    global c, a, d, home, host
    c, a, d, home, host = fixtures.module_setup("tri-goal-")


class GoalCycle(unittest.TestCase):
    def setUp(self):
        fake = patch.object(
            d,
            "resolve",
            lambda key, spec: {field: spec[field] for field in ("title", "session", "cwd")},
        )
        fake.start()
        self.addCleanup(fake.stop)
        self.new_workspace()
        self.plan = dict(
            goal="交付报告",
            criteria=["数据可复查"],
            inputs=["spec.txt"],
            outputs=["report.txt", "data.txt"],
            targets={},
        )
        self.new_targets()
        d.write(
            a.ROOT / "agy.json",
            dict(key="agy", version=3, available=True, instance=str(uuid.uuid4()), at=a.now()),
        )

    def new_workspace(self):
        self.root = home / uuid.uuid4().hex
        self.root.mkdir()
        (self.root / "spec.txt").write_text("spec")

    def new_targets(self):
        for key in c.ROLES:
            self.plan["targets"][key] = dict(
                title=key,
                cwd=str(self.root),
                session=("wb-" if key == "dsh" else "") + str(uuid.uuid4()),
            )

    def start(self, **options):
        self.new_targets()
        state = c.create(dict(self.plan, **options), None, 60)
        c.advance(state, 0)
        return state

    def job_path(self, state, key):
        return a.OUT / (state["rounds"][-1][key + "_job"] + ".json")

    def reply(self, state, key):
        job = d.read(self.job_path(state, key))
        row = job["workers"][key]
        for name in row["scope"]["outputs"]:
            (self.root / name).write_text(job["id"])
        (Path(row["folder"]) / "reply.txt").write_text(row["token"] + "\nOK")
        host.receipt(job, key)

    def judge(self, state=None):
        if state is None:
            state = self.start()
        for key in c.ROLES:
            if state["phase"] == "waiting_" + key:
                self.reply(state, key)
                c.advance(state, 0)
        self.assertEqual(state["phase"], "judge")
        return state

    def verdict(self, state, **changes):
        decision = dict(
            action="accept",
            review_job=state["rounds"][-1]["agy_job"],
            checks=[dict(criterion=1, passed=True, evidence="已核对数据")],
            assessment="复查完毕",
            unresolved=[],
        )
        return dict(decision, **changes)

    def recovery(self, state, **changes):
        last = state["rounds"][-1]
        return dict(
            dict(
                action="review",
                job=last.get("agy_job", last["dsh_job"]),
                verified_idle=True,
                evidence="已核对工作区和任务状态",
            ),
            **changes,
        )

    def test_strict_decisions(self):
        state = self.judge()
        for value in (True, 1.0):
            decision = self.verdict(state)
            decision["checks"][0]["criterion"] = value
            with self.subTest(value=repr(value)), self.assertRaises(ValueError):
                c.decide(copy.deepcopy(state), decision)
        for field in ({"write": []}, {"prompt": "新指令"}, {"target": "other"}):
            with self.subTest(field=field), self.assertRaises(ValueError):
                c.decide(copy.deepcopy(state), self.verdict(state, **field))
        decision = self.verdict(state)
        decision["checks"][0]["action"] = "revise"
        with self.assertRaises(ValueError):
            c.decide(copy.deepcopy(state), decision)

    def test_strict_recovery(self):
        state = self.judge()
        c.decide(state, self.verdict(state, action="pause"))
        for record in (
            [],
            self.recovery(state, write=["data.txt"]),
            self.recovery(state, action="revise", prompt="修复", write=["data.txt", "data.txt"]),
            self.recovery(state, checks=[]),
        ):
            with self.subTest(record=record), self.assertRaises(ValueError):
                c.recover(copy.deepcopy(state), record)
        c.recover(state, self.recovery(state))
        self.assertEqual(state["phase"], "review")

    def revision(self, state, prompt, **changes):
        decision = self.verdict(state, action="revise", prompt=prompt, unresolved=["需补数据"], **changes)
        decision["checks"][0]["passed"] = False
        return decision

    def revise_and_review(self, state, prompt, **changes):
        c.decide(state, self.revision(state, prompt, **changes))
        c.advance(state, 0)
        return self.judge(state)

    def test_aba_revision(self):
        state = self.judge()
        self.revise_and_review(state, "方案 甲")
        self.revise_and_review(state, "方案 乙")
        with self.assertRaises(ValueError):
            c.decide(copy.deepcopy(state), self.revision(state, " 方案\n 甲 "))
        c.decide(state, self.verdict(state, action="pause"))
        with self.assertRaises(ValueError):
            c.recover(copy.deepcopy(state), self.recovery(state, action="revise", prompt="方案 甲"))
        c.recover(state, self.recovery(state, action="revise", prompt="方案 丙"))
        self.assertEqual(state["rounds"][-1]["revision"], "方案 丙")

    def test_recovery_scope(self):
        state = self.judge()
        self.revise_and_review(state, "仅改报告", write=["report.txt"])
        c.decide(state, self.verdict(state, action="pause"))
        record = self.recovery(state, action="revise", prompt="补全报告")
        with self.assertRaises(ValueError):
            c.recover(copy.deepcopy(state), dict(record, write=["data.txt"]))
        clone = copy.deepcopy(state)
        c.recover(clone, record)
        self.assertEqual(c.build(clone, "dsh")["outputs"], ["report.txt"])
        c.recover(state, self.recovery(state))
        c.advance(state, 0)
        self.judge(state)
        c.decide(state, self.verdict(state, action="pause"))
        c.recover(state, self.recovery(state, action="revise", prompt="补全报告"))
        self.assertEqual(c.build(state, "dsh")["outputs"], ["report.txt"])

    def test_recovery_cannot_adopt_changed_read_only_output(self):
        state = self.judge()
        self.revise_and_review(state, "只改报告", write=["report.txt"])
        c.decide(state, self.verdict(state, action="pause"))
        (self.root / "data.txt").write_text("changed")
        with self.assertRaises(ValueError):
            c.recover(state, self.recovery(state))

    def test_round_limit(self):
        for n in (True, 0, -1, 1.5, "2", None):
            with self.subTest(n=n), self.assertRaises(ValueError):
                c.create(dict(self.plan, max_rounds=n), None, 60)
        state = self.judge(self.start(max_rounds=1))
        accepted = copy.deepcopy(state)
        c.decide(accepted, self.verdict(accepted))
        self.assertEqual(accepted["phase"], "accepted")
        decision = self.revision(state, "补充报告", write=["report.txt"])
        c.decide(state, decision)
        with patch.object(c, "publish") as publish:
            c.advance(state, 0)
            publish.assert_not_called()
        self.assertEqual(state["phase"], "paused")
        self.assertEqual(state["rounds"][0]["codex"], decision)
        self.assertEqual(len(state["rounds"]), 1)
        record = self.recovery(state, action="revise", prompt="补充报告")
        for extra in (
            {},
            {"max_rounds": 2},
            {"max_rounds": 1, "budget_evidence": "同意"},
            {"max_rounds": 2.5, "budget_evidence": "同意"},
        ):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                c.recover(copy.deepcopy(state), dict(record, **extra))
        c.recover(state, dict(record, max_rounds=2, budget_evidence="用户同意加一轮"))
        self.assertEqual(state["max_rounds"], 2)
        self.assertEqual(state["rounds"][-1]["write"], ["report.txt"])
        c.advance(state, 0)
        self.judge(state)
        c.decide(state, self.verdict(state, action="pause"))
        with self.assertRaises(ValueError):
            c.recover(state, self.recovery(state))
        c.recover(state, self.recovery(state, max_rounds=3, budget_evidence="同意复核"))
        self.assertEqual(len(state["rounds"]), 3)
        self.assertEqual(state["phase"], "review")

    def test_wrong_delivery_scope(self):
        for key, field in (
            ("dsh", "outputs"),
            ("dsh", "inputs"),
            ("agy", "inputs"),
            ("agy", "outputs"),
        ):
            with self.subTest(key=key, field=field):
                # A malformed pending job must keep its own exclusive workspace.
                self.new_workspace()
                state = self.start()
                if key == "agy":
                    self.reply(state, "dsh")
                    self.assertTrue(c.poll(state, "dsh"))
                    c.publish(state, "agy")
                self.reply(state, key)
                path = self.job_path(state, key)
                job = d.read(path)
                scope = job["workers"][key]["scope"]
                if key == "agy" and field == "outputs":
                    scope[field]["data.txt"] = None
                else:
                    if field == "inputs":
                        scope[field].pop()
                    else:
                        scope[field].pop("data.txt")
                d.write(path, job)
                with patch.object(a, "check", wraps=a.check) as check:
                    c.poll(state, key)
                    check.assert_not_called()
                self.assertEqual(state["phase"], "blocked")
                self.assertNotIn(key + "_answer", state["rounds"][-1])

    def test_incomplete_artifact_manifest(self):
        state = self.start()
        self.reply(state, "dsh")

        def partial(job):
            result = real_check(job)
            job["workers"]["dsh"]["artifacts"].pop("data.txt")
            return result

        real_check = a.check
        with patch.object(a, "check", partial):
            c.poll(state, "dsh")
        self.assertEqual(state["phase"], "blocked")

    def test_changed_workbuddy_delivery_before_first_poll_never_reaches_review(self):
        for target in ("report.txt", "reply.txt"):
            with self.subTest(target=target):
                self.new_workspace()
                state = self.start()
                self.reply(state, "dsh")
                job = d.read(self.job_path(state, "dsh"))
                row = job["workers"]["dsh"]
                if target == "report.txt":
                    (self.root / target).write_text("different output")
                else:
                    (Path(row["folder"]) / target).write_text(row["token"] + "\ndifferent answer")
                with patch.object(a, "submit") as submit:
                    c.advance(state, 0)
                submit.assert_not_called()
                self.assertEqual(state["phase"], "blocked")
                self.assertNotIn("agy_job", state["rounds"][-1])
                self.assertNotIn("dsh_answer", state["rounds"][-1])

    def test_recover_validates_job_before_modifying_queue(self):
        for key in c.ROLES:
            with self.subTest(key=key):
                self.new_workspace()
                self.check_recovery_queue(key)

    def check_recovery_queue(self, key):
        state = self.start()
        if key == "agy":
            self.reply(state, "dsh")
            c.advance(state, 0)
        self.assertEqual(state["phase"], "waiting_" + key)
        state.update(phase="blocked", reason="操作已中断")
        record = self.recovery(state, action="revise", prompt="补图表")
        path = self.job_path(state, key)
        pending = a.ROOT / "pending" / path.name
        original = d.read(path)
        released = host.released.copy()
        for field in ("id", "session", "title", "root", "verified_closed", "published"):
            with self.subTest(field=field):
                job = copy.deepcopy(original)
                if field in ("session", "title", "root"):
                    job["workers"][key][field] = "wrong"
                elif field == "published":
                    job[field] = False
                else:
                    job[field] = "bad"
                d.write(path, job)
                copy_state = copy.deepcopy(state)
                with self.assertRaises(ValueError):
                    c.recover(copy_state, record)
                self.assertEqual(copy_state, state)
                if key == "agy":
                    self.assertTrue(pending.is_file())
                else:
                    self.assertFalse(pending.exists())
                    self.assertEqual(released[original["id"]], state["targets"]["dsh"]["session"])
                self.assertEqual(host.released, released)
                self.assertEqual(job, d.read(path))
        d.write(path, original)
        c.recover(state, record)
        self.assertFalse(pending.exists())
        self.assertEqual(host.released, released)
        self.assertEqual(d.read(path)["verified_closed"], state["id"])
        self.assertEqual(state["phase"], "implement")

    def test_broken_run_blocks_and_resumes_with_restored_record(self):
        state = self.start()
        path = self.job_path(state, "dsh")
        job = d.read(path)
        path.unlink()
        with patch.object(a, "submit") as submit:
            c.advance(state, 0)
            submit.assert_not_called()
        saved = d.read(c.BASE / (state["id"] + ".json"))
        self.assertEqual(saved["phase"], "blocked")
        self.assertIn(job["id"], saved["reason"])
        d.write(path, job)
        c.recover(saved, self.recovery(saved, action="revise", prompt="重新生成报告"))
        self.assertEqual(saved["phase"], "implement")

    def test_missing_text_submission_blocks_without_replay(self):
        state = self.start(outputs=[])
        self.reply(state, "dsh")
        c.advance(state, 0)
        self.reply(state, "agy")
        row = d.read(self.job_path(state, "agy"))["workers"]["agy"]
        (Path(row["folder"]) / "submission.txt").unlink()
        with patch.object(a, "submit") as submit:
            c.advance(state, 0)
            c.advance(state, 0)
            submit.assert_not_called()
        self.assertEqual(state["phase"], "blocked")
        c.recover(state, self.recovery(state))
        self.assertEqual(state["phase"], "review")

    def test_late_reply_with_pending_claim(self):
        state = self.start()
        self.reply(state, "dsh")
        job = d.read(self.job_path(state, "dsh"))
        host.receipt(job, "dsh", "claim")
        reply = Path(job["workers"]["dsh"]["folder"]) / "reply.txt"
        os.utime(reply, (a.now() / 1000, a.now() / 1000 + 120))
        c.advance(state, 0)
        self.assertEqual(state["phase"], "blocked")
        self.assertNotIn("dsh_answer", state["rounds"][-1])

    def cli(self, state, mode="--show"):
        with patch.object(
            sys, "argv", ["cycle.py", mode, state["id"], "--wait", "0"]
        ), contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            code = c.main()
        return code, json.loads(out.getvalue())

    def test_reject_corrupt_history(self):
        state = self.judge()
        self.revise_and_review(state, "再验算")
        c.decide(state, self.verdict(state))
        self.assertEqual(self.cli(state)[1]["phase"], "accepted")
        for broken in (
            "round",
            "duplicate",
            "decision",
            "missing",
            "criteria",
            "failed",
            "write",
            "phase",
        ):
            damaged = copy.deepcopy(state)
            first, last = damaged["rounds"]
            if broken == "round":
                first["round"] = True
            elif broken == "duplicate":
                last["agy_job"] = first["agy_job"]
                last["codex"]["review_job"] = first["agy_job"]
            elif broken == "decision":
                last["codex"]["review_job"] = first["agy_job"]
            elif broken == "missing":
                last.pop("codex")
            elif broken == "criteria":
                damaged["criteria"] = ["替换的标准"]
            elif broken == "failed":
                last["codex"]["checks"][0]["passed"] = False
            elif broken == "write":
                last["write"] = ["unknown.txt"]
            elif broken == "phase":
                damaged["phase"] = "implement"
            c.save(damaged)
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                self.cli(damaged)

    def test_no_republish_after_history_regression(self):
        state = self.start()
        state["phase"] = "implement"
        c.save(state)
        with patch.object(
            c, "publish", side_effect=AssertionError("duplicate dispatch")
        ), self.assertRaises(ValueError):
            self.cli(state, "--resume")

    def test_resume_rejects_missing_or_changed_implementation_before_sending(self):
        state = c.create(self.plan, None, 60)
        self.assertEqual(
            state["implementation"], dict(provider=fixtures.PROVIDER, model=fixtures.MODEL)
        )
        for field in ("provider", "model", None):
            changed = copy.deepcopy(state)
            if field:
                changed["implementation"][field] = "changed"
            else:
                changed.pop("implementation")
            c.save(changed)
            with self.subTest(field=field), patch.object(c, "advance") as advance:
                with self.assertRaises(ValueError):
                    self.cli(changed, "--resume")
                advance.assert_not_called()

    def test_show_repeated_review(self):
        state = self.judge()
        c.decide(state, self.verdict(state, action="pause"))
        c.recover(state, self.recovery(state))
        self.assertEqual(self.cli(state)[1]["phase"], "review")
        c.advance(state, 0)
        self.judge(state)
        c.decide(state, self.verdict(state))
        self.assertEqual(self.cli(state)[1]["phase"], "accepted")

    def test_resume_checks_review_manifest_against_plan(self):
        state = self.start()
        self.reply(state, "dsh")
        c.poll(state, "dsh")
        state["review_files"] = ["spec.txt"]
        c.save(state)
        with patch.object(
            a, "submit", side_effect=AssertionError("wrong review scope")
        ), self.assertRaises(ValueError):
            self.cli(state, "--resume")

    def test_resume_checks_authorised_revision(self):
        state = self.judge()
        c.decide(state, self.revision(state, "补报告", write=["report.txt"]))
        state = d.read(c.BASE / (state["id"] + ".json"))
        state["rounds"][-1]["write"].append("data.txt")
        c.save(state)
        with patch.object(a, "submit", side_effect=AssertionError("expanded scope")), self.assertRaises(
            ValueError
        ):
            self.cli(state, "--resume")

    def test_accepted_history_reports_material_drift(self):
        state = self.judge()
        c.decide(state, self.verdict(state))
        record = c.BASE / (state["id"] + ".json")
        original = record.read_bytes()
        code, result = self.cli(state)
        self.assertEqual(code, 0)
        self.assertIs(result.get("materials_current"), True)
        (self.root / "spec.txt").write_text("new spec")
        (self.root / "data.txt").unlink()
        with patch.object(a, "submit") as submit:
            for mode in ("--show", "--resume"):
                code, result = self.cli(state, mode)
                self.assertEqual(code, 1)
                self.assertEqual(result["phase"], "accepted")
                self.assertIs(result["materials_current"], False)
                self.assertEqual(set(result["changed_files"]), {"data.txt", "spec.txt"})
                self.assertIn("warning", result)
            submit.assert_not_called()
        self.assertEqual(record.read_bytes(), original)

    def test_unreadable_accepted_materials(self):
        state = self.judge()
        c.decide(state, self.verdict(state))
        with patch.object(c, "snapshot", side_effect=PermissionError("redacted")):
            code, result = self.cli(state)
        self.assertEqual(code, 1)
        self.assertIsNone(result["materials_current"])
        self.assertEqual(result["phase"], "accepted")
        self.assertNotIn("redacted", result["warning"])

    def test_truncated_criterion_and_modified_tasks(self):
        state = self.judge(self.start(criteria=["criterion 1234"]))
        self.revise_and_review(state, "重新核对", write=["data.txt"])
        c.decide(state, self.verdict(state, action="pause"))
        c.recover(state, self.recovery(state))
        c.advance(state, 0)
        self.judge(state)
        self.assertEqual(self.cli(state)[1]["phase"], "judge")
        for index, key in ((0, "dsh"), (1, "dsh"), (1, "agy"), (2, "agy"), (None, None)):
            changed = copy.deepcopy(state)
            if key:
                changed["rounds"][index][key + "_prompt"] += "额外要求"
            else:
                changed["criteria"] = ["criterion 1"]
            c.save(changed)
            with self.subTest(index=index, key=key), self.assertRaises(ValueError):
                self.cli(changed, "--resume")

    def project_state(self):
        binding = copy.deepcopy(self.plan["targets"])
        lookup = patch.object(d, "bindings_for_queue", return_value=binding)
        lookup.start()
        self.addCleanup(lookup.stop)
        plan = {k: v for k, v in self.plan.items() if k != "targets"}
        return c.create(plan, "synthetic", 60), binding

    def test_rebound_project_stops_resume_and_review(self):
        state, binding = self.project_state()
        c.advance(state, 0)
        self.reply(state, "dsh")
        original = copy.deepcopy(state["targets"])
        binding["agy"]["session"] = str(uuid.uuid4())
        with patch.object(a, "submit", wraps=a.submit) as submit:
            with self.assertRaisesRegex(ValueError, "项目绑定"):
                self.cli(state, "--resume")
            submit.assert_not_called()
        self.assertEqual(self.cli(state)[1]["phase"], "waiting_dsh")
        self.assertEqual(state["targets"], original)
        binding.update(copy.deepcopy(original))
        c.poll(state, "dsh")
        binding["dsh"]["title"] = "rebound"
        with self.assertRaisesRegex(ValueError, "项目绑定"):
            c.publish(state, "agy")
        self.assertEqual(state["phase"], "review")
        binding.update(copy.deepcopy(original))
        c.advance(state, 0)
        self.assertEqual(state["phase"], "waiting_agy")

    def test_recovery_rechecks_both_project_targets(self):
        state, binding = self.project_state()
        c.advance(state, 0)
        self.judge(state)
        c.decide(state, self.verdict(state, action="pause"))
        saved = copy.deepcopy(state)
        binding["dsh"]["cwd"] = str(self.root / "another")
        with self.assertRaisesRegex(ValueError, "项目绑定"):
            c.recover(state, self.recovery(state))
        self.assertEqual(state, saved)
        binding.pop("dsh")
        with self.assertRaisesRegex(ValueError, "项目绑定"):
            c.recover(state, self.recovery(state))

    def test_submit_keeps_explicit_targets_and_project(self):
        state, binding = self.project_state()
        with patch.object(a, "submit", wraps=a.submit) as submit:
            c.advance(state, 0)
            self.judge(state)
        self.assertEqual(submit.call_count, 2)
        for key, call in zip(c.ROLES, submit.call_args_list):
            self.assertEqual(call.args[0].project, "synthetic")
            for field in ("title", "session", "cwd"):
                self.assertEqual(call.kwargs["tasks"][key][field], binding[key][field])

    def test_plan_preflights_review_paths_before_missing_outputs_exist(self):
        files = [f"{i}.txt" for i in range(15)]
        self.plan.update(inputs=[], outputs=files)
        for depth in (100, 135):
            deep = self.root / ("x" * depth)
            deep.mkdir()
            self.plan["targets"]["dsh"]["cwd"] = str(deep)
            self.plan["targets"]["agy"]["cwd"] = str(self.root)
            if depth == 100:
                state = c.create(self.plan, None, 60)
                self.assertEqual(len(state["review_files"]), 15)
                self.assertTrue(all(value is None for value in state["baseline"].values()))
            else:
                with self.assertRaisesRegex(ValueError, "复核.*清单"):
                    c.create(self.plan, None, 60)

    def test_status_contention_is_transient_and_does_not_send_twice(self):
        state = self.start()
        before = copy.deepcopy(state)
        self.reply(state, "dsh")
        original = state["rounds"][0]["dsh_job"]
        with c.sessions.hold("status/" + original):
            c.advance(state, 0)
            self.assertEqual(state, before)
            self.assertEqual(d.read(c.BASE / (state["id"] + ".json")), before)
        self.judge(state)
        self.assertEqual(state["rounds"][0]["dsh_job"], original)
        self.assertEqual(len(state["rounds"]), 1)

    def test_windows_spelling_does_not_change_the_bound_project(self):
        state, bound = self.project_state()
        for ref in bound.values():
            ref["cwd"] = Path(ref["cwd"]).as_posix().upper() + "/"
        with patch.object(d, "bindings_for_queue", return_value=bound):
            c.check_project(state)
            c.advance(state, 0)
        self.assertEqual(state["phase"], "waiting_dsh")

    def test_job_from_another_goal_cannot_be_adopted(self):
        previous = self.start(outputs=[])
        self.reply(previous, "dsh")
        self.assertTrue(c.poll(previous, "dsh"))
        self.assertEqual(previous["phase"], "review")
        current = c.create(dict(self.plan, outputs=[], goal="第二个不同目标"), None, 60)
        c.advance(current, 0)
        current["rounds"][0]["dsh_job"] = previous["rounds"][0]["dsh_job"]
        c.poll(current, "dsh")
        self.assertEqual(current["phase"], "blocked")
        self.assertNotIn("dsh_answer", current["rounds"][0])

    def test_review_identity_cannot_be_stripped_or_changed(self):
        state = self.start()
        self.reply(state, "dsh")
        c.advance(state, 0)
        self.reply(state, "agy")
        job = d.read(self.job_path(state, "agy"))
        for owner in (
            None,
            {"id": state["id"], "round": True, "role": "agy"},
            {"id": state["id"], "round": 1, "role": "dsh"},
            {"id": state["id"], "round": 2, "role": "agy"},
        ):
            modified = copy.deepcopy(job)
            if owner is None:
                modified.pop("cycle", None)
            else:
                modified["cycle"] = owner
            d.write(self.job_path(state, "agy"), modified)
            trial = copy.deepcopy(state)
            c.poll(trial, "agy")
            with self.subTest(owner=owner):
                self.assertEqual(trial["phase"], "blocked")
        d.write(self.job_path(state, "agy"), job)
        c.poll(state, "agy")
        self.assertEqual(state["phase"], "judge")

    def test_stored_evidence_must_match_the_review_at_decision_time(self):
        state = self.judge()
        state["rounds"][-1]["agy_answer"] = "未经审核的替换答复"
        with self.assertRaises(ValueError):
            c.decide(state, self.verdict(state))

    def legacy_record(self, state, status):
        # Reconstruct the old on-disk format only after a synthetic publication.
        state.pop("implementation")
        state.pop("job_binding", None)
        session = "session-" + str(uuid.uuid4())
        state["targets"]["dsh"]["session"] = session
        c.save(state)
        job = d.read(self.job_path(state, "dsh"))
        job.pop("cycle", None)
        job.pop("managed", None)
        row = job["workers"]["dsh"]
        row["session"] = session
        row.pop("provider")
        row.pop("model")
        d.write(self.job_path(state, "dsh"), job)
        task = Path(row["folder"]) / "task.txt"
        prompt = state["rounds"][-1]["dsh_prompt"]
        task.write_text(
            f"【Tri-Agent {job['id']}-dsh】原桌面会话的独立任务：{prompt} 工作区 {row['root']}。",
            encoding="utf8",
        )
        d.write(
            a.ROOT / "receipts" / (job["id"] + "-dsh.json"),
            dict(
                id=job["id"],
                key="dsh",
                session=session,
                instance=row["instance"],
                status=status,
                started=a.now(),
            ),
        )
        return task

    def test_upgrade_validates_an_unlinked_legacy_inflight_prompt(self):
        state = self.start()
        self.reply(state, "dsh")
        task = self.legacy_record(state, "accepted")
        record = c.BASE / (state["id"] + ".json")
        before = record.read_bytes()
        self.assertEqual(self.cli(state)[1]["phase"], "waiting_dsh")
        with patch.object(c, "advance") as advance, self.assertRaisesRegex(ValueError, "旧版"):
            self.cli(state, "--resume")
        advance.assert_not_called()
        self.assertEqual(record.read_bytes(), before)
        original = task.read_bytes()
        task.write_bytes(original.replace("交付报告".encode(), "旧任务".encode()))
        probe = copy.deepcopy(state)
        c.poll(probe, "dsh")
        self.assertEqual(probe["phase"], "blocked")
        task.write_bytes(original)
        c.poll(state, "dsh")
        self.assertEqual(state["phase"], "review")

    def test_checkpointed_but_unpublished_job_allows_only_explicit_recovery(self):
        import wb_worker

        state = c.create(self.plan, None, 60)
        with patch.object(wb_worker, "release", side_effect=OSError("failed pipe")), self.assertRaises(
            OSError
        ):
            c.advance(state, 0)
        c.advance(state, 0)
        self.assertEqual(state["phase"], "blocked")
        old = state["rounds"][-1]["dsh_job"]
        self.assertIn(old, host.staged)
        self.assertNotIn(old, host.released)
        self.assertIs(d.read(self.job_path(state, "dsh"))["published"], False)
        self.assertFalse((a.ROOT / "pending" / (old + ".json")).exists())
        c.recover(state, self.recovery(state, action="revise", prompt="重新提交未发布的任务"))
        self.assertEqual(state["phase"], "implement")
        c.advance(state, 0)
        self.assertNotEqual(state["rounds"][-1]["dsh_job"], old)
        self.assertEqual(state["phase"], "waiting_dsh")
        self.assertIn(state["rounds"][-1]["dsh_job"], host.released)

    def test_checkpointed_but_unpublished_desktop_review_requires_recovery(self):
        state = self.start()
        self.reply(state, "dsh")
        self.assertTrue(c.poll(state, "dsh"))
        write = d.write

        def interrupt(path, value):
            if path.parent == a.ROOT / "pending":
                raise OSError("failed last write")
            write(path, value)

        with patch.object(d, "write", side_effect=interrupt), self.assertRaises(OSError):
            c.advance(state, 0)
        c.advance(state, 0)
        self.assertEqual(state["phase"], "blocked")
        old = state["rounds"][-1]["agy_job"]
        self.assertFalse((a.ROOT / "pending" / (old + ".json")).exists())
        c.recover(state, self.recovery(state))
        self.assertEqual(state["phase"], "review")
        c.advance(state, 0)
        self.assertNotEqual(state["rounds"][-1]["agy_job"], old)
        self.assertEqual(state["phase"], "waiting_agy")

    def test_rechecking_a_previous_round_does_not_reopen_it(self):
        state = self.judge()
        files = [self.job_path(state, k) for k in c.ROLES]
        original = [p.read_bytes() for p in files]
        self.revise_and_review(state, "第二次修订")
        for path, raw in zip(files, original):
            job = d.read(path)
            self.assertTrue(a.check(job))
            self.assertFalse(job["ok"])
            self.assertTrue(job["historical_ok"])
            self.assertEqual(path.read_bytes(), raw)
        self.revise_and_review(state, "第三次修订")

    def test_changed_during_review_cannot_be_adopted_as_the_original_output(self):
        state = self.start()
        self.reply(state, "dsh")
        c.advance(state, 0)
        self.reply(state, "agy")
        report = self.root / "report.txt"
        clean = report.read_bytes()
        report.write_text("edited after review started")
        c.advance(state, 0)
        self.assertEqual(state["phase"], "blocked")
        with self.assertRaises(ValueError):
            c.recover(state, self.recovery(state))
        report.write_bytes(clean)
        c.recover(state, self.recovery(state))
        self.assertEqual(state["phase"], "review")

    def test_full_checkpoint_rollback_cannot_resend_a_completed_role(self):
        state = c.create(dict(self.plan, inputs=[], outputs=[]), None, 60)
        c.save(state)
        checkpoint = copy.deepcopy(state)
        c.advance(state, 0)
        self.judge(state)
        c.decide(state, self.verdict(state))
        before = set(a.OUT.iterdir())
        c.save(checkpoint)
        with self.assertRaises(ValueError):
            c.advance(checkpoint, 0)
        self.assertEqual(set(a.OUT.iterdir()), before)

    def test_legacy_cycle_job_cannot_be_closed_as_standalone(self):
        state = self.start()
        self.legacy_record(state, "failed")
        path = self.job_path(state, "dsh")
        job = d.read(path)
        with self.assertRaises(ValueError):
            a.close_unresolved(dict(job=job["id"], verified_idle=True, evidence="已核实"))
        self.assertNotIn("verified_closed", d.read(path))
        c.advance(state, 0)
        self.assertEqual(state["phase"], "blocked")
        c.recover(state, self.recovery(state, action="revise", prompt="检查后重发"))
        self.assertEqual(state["phase"], "implement")

    def test_crash_before_checkpoint_never_occupies_a_session(self):
        state = c.create(self.plan, None, 60)
        c.save(state)
        write = d.write
        existing_pending = set((a.ROOT / "pending").glob("*.json"))
        staged = host.staged.copy()

        def stop_after_run(path, value):
            write(path, value)
            if path.parent == a.OUT:
                raise KeyboardInterrupt()

        with patch.object(d, "write", side_effect=stop_after_run), self.assertRaises(KeyboardInterrupt):
            c.advance(state, 0)
        self.assertEqual(set((a.ROOT / "pending").glob("*.json")), existing_pending)
        self.assertEqual(host.staged, staged)
        state = d.read(c.BASE / (state["id"] + ".json"))
        self.assertEqual(state["phase"], "implement")
        c.advance(state, 0)
        self.assertEqual(state["phase"], "waiting_dsh")
        owned = [d.read(p) for p in a.OUT.glob("*.json")]
        owned = [x for x in owned if x.get("cycle", {}).get("id") == state["id"]]
        self.assertEqual([x["id"] for x in owned if x["published"]], [state["rounds"][0]["dsh_job"]])

    def dry_run(self):
        plan = self.root / "plan.json"
        d.write(plan, dict(self.plan, max_rounds=4))
        with patch.object(sys, "argv", ["cycle.py", "--check", str(plan)]), contextlib.redirect_stdout(
            io.StringIO()
        ) as out:
            code = c.main()
        return code, json.loads(out.getvalue())

    def test_goal_preflight_reports_both_endpoints_without_creating_work(self):
        def ids():
            return {
                p
                for p in (c.BASE, a.OUT, a.ROOT / "pending", self.root / ".tri-agent")
                if p.exists()
                for p in p.iterdir()
            }

        before = ids()
        staged = host.staged.copy()
        code, result = self.dry_run()
        self.assertEqual(code, 0)
        self.assertTrue(result["ok"])
        self.assertFalse(result["published"])
        self.assertEqual(result["max_rounds"], 4)
        self.assertEqual(set(result["receivers"]), {"dsh", "agy"})
        self.assertNotIn("instance", result["receivers"]["dsh"])
        self.assertEqual(result["receivers"]["dsh"]["provider"], fixtures.PROVIDER)
        self.assertEqual(result["receivers"]["dsh"]["model"], fixtures.MODEL)
        self.assertEqual(result["outputs"], ["report.txt", "data.txt"])
        self.assertNotIn("id", result)
        offline = dict(host.health(), ready=False, code="login_required")
        with patch.object(a.wb, "health", return_value=offline):
            code, result = self.dry_run()
            self.assertNotEqual(code, 0)
            self.assertFalse(result["published"])
            self.assertEqual(result["receivers"]["dsh"]["code"], "login_required")
            self.assertTrue(result["receivers"]["agy"]["ready"])
        (a.ROOT / "agy.json").unlink()
        code, result = self.dry_run()
        self.assertNotEqual(code, 0)
        self.assertFalse(result["published"])
        self.assertEqual(result["receivers"]["agy"]["code"], "missing")
        self.assertEqual(ids(), before)
        self.assertEqual(host.staged, staged)

    def test_goal_preflight_detects_a_review_session_already_in_use(self):
        from types import SimpleNamespace

        req = {"agy": dict(self.plan["targets"]["agy"], task="another task")}
        other = a.submit(SimpleNamespace(project=None, check=False, ttl=60), tasks=req)
        with self.assertRaisesRegex(ValueError, other["id"]):
            self.dry_run()


if __name__ == "__main__":
    unittest.main()
