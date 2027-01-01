"""Offline provider selection and resume checks for goal cycles."""
from contextlib import redirect_stderr, redirect_stdout
import copy
import hashlib
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import goal_fixtures as fixtures


def setUpModule():
    global c, a, d, home, host
    c, a, d, home, host = fixtures.module_setup("tri-cycle-choice-")


class CycleChoice(unittest.TestCase):
    def setUp(self):
        root = home / uuid.uuid4().hex
        root.mkdir()
        resolve = patch.object(
            d,
            "resolve",
            side_effect=lambda key, ref: {k: ref[k] for k in ("title", "cwd", "session")},
        )
        resolve.start()
        self.addCleanup(resolve.stop)
        self.plan = dict(goal="求和", criteria=["空列表为零"])
        self.path = root / "plan.json"
        self.project = root.name
        self.binding = d.HOME / "projects" / c.sessions.project_file(self.project).name
        self.refs = {
            key: dict(title=key, cwd=str(root), session=prefix + str(uuid.uuid4()))
            for key, prefix in (("workbuddy", "wb-"), ("doubao", "db-"), ("agy", ""))
        }
        self.bind()
        d.write(self.path, self.plan)

    def bind(self):
        workers = dict(dsh=self.refs["workbuddy"], doubao=self.refs["doubao"], agy=self.refs["agy"])
        d.write(self.binding, dict(project=self.project, workers=workers))

    def targets(self, name):
        return {name: self.refs[name], "agy": self.refs["agy"]}

    def cli(self, *args):
        with patch.object(sys, "argv", ["cycle.py", *args, "--wait", "0"]), redirect_stdout(
            io.StringIO()
        ) as out, redirect_stderr(io.StringIO()):
            self.assertEqual(c.main(), 0)
        return json.loads(out.getvalue())

    def test_choice_by_target_or_plan(self):
        for name, provider in (("doubao", "doubao-desktop"), ("workbuddy", "workbuddy-code")):
            manual = dict(self.plan, targets=self.targets(name))
            via_alias = dict(self.plan, targets=dict(dsh=self.refs[name], agy=self.refs["agy"]))
            project = dict(self.plan, provider=name)
            for spec, binding in ((manual, None), (via_alias, None), (project, self.project)):
                with self.subTest(name=name, binding=binding):
                    state = c.create(spec, binding, 60)
                    self.assertEqual(
                        state["implementation"], dict(provider=provider, model=fixtures.MODEL)
                    )
                    self.assertEqual(state["targets"], dict(dsh=self.refs[name], agy=self.refs["agy"]))

    def test_conflicting_and_ambiguous_choices_do_not_resolve_or_send(self):
        wb = self.targets("workbuddy")
        for spec, binding, choice in (
            (self.plan, self.project, None),
            (dict(self.plan, provider="doubao"), self.project, "workbuddy"),
            (dict(self.plan, targets=wb), None, "doubao"),
            (dict(self.plan, targets=wb, provider="doubao"), None, None),
            (dict(self.plan, targets=self.refs), None, None),
            (dict(self.plan, targets=dict(wb, dsh=self.refs["workbuddy"])), None, None),
            (dict(self.plan, targets=dict(wb, workbuddy=self.refs["doubao"])), None, None),
            (dict(self.plan, targets=wb, provider=None), None, None),
            (dict(self.plan, targets=wb, provider="agy"), None, None),
        ):
            with self.subTest(spec=spec, choice=choice), self.assertRaises(ValueError):
                c.create(spec, binding, 60, provider=choice)
        d.resolve.assert_not_called()

    def test_cli_check_and_start_pin_selection_against_dual_project(self):
        opts = ("--project", self.project, "--provider", "doubao")
        with patch.object(a, "check_sequence", return_value=dict(ok=True, published=False)) as check:
            result = self.cli("--check", str(self.path), *opts)
        self.assertEqual(check.call_args.args[0]["dsh"]["session"], self.refs["doubao"]["session"])
        self.assertEqual(result["implementation"]["provider"], "doubao-desktop")
        self.assertFalse(result["published"])
        with patch.object(c, "advance", return_value=None) as advance:
            result = self.cli("--start", str(self.path), *opts)
            resume = ("--resume", result["id"])
            state = d.read(Path(result["record"]))
            self.assertEqual(state["implementation"], result["implementation"])
            self.refs["workbuddy"]["session"] = "wb-" + str(uuid.uuid4())
            self.bind()
            self.assertEqual(self.cli(*resume)["targets"], state["targets"])
            self.assertEqual(advance.call_count, 2)
            for key in ("doubao", "agy"):
                self.refs[key]["title"] += "已更改"
                self.bind()
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, "项目绑定"):
                    self.cli(*resume)
                self.refs[key]["title"] = key
            self.assertEqual(advance.call_count, 2)

    def test_cli_rejects_duplicate_or_late_selection(self):
        with patch.object(c, "advance") as advance:
            for options in (
                ("--resume", "a" * 16),
                ("--show", "a" * 16),
                ("--check", str(self.path), "--provider", "doubao"),
            ):
                with self.subTest(options=options), self.assertRaises(SystemExit):
                    self.cli(*options, "--provider", "workbuddy")
            advance.assert_not_called()

    def resume_workbuddy_with_dual_binding(self):
        workers = dict(dsh=self.refs["workbuddy"], agy=self.refs["agy"])
        d.write(self.binding, dict(project=self.project, workers=workers))
        state = c.create(self.plan, self.project, 60)
        c.save(state)
        self.bind()
        d.write(
            a.ROOT / "agy.json",
            dict(key="agy", version=3, available=True, instance=str(uuid.uuid4()), at=a.now()),
        )
        result = self.cli("--resume", state["id"])
        for key in c.ROLES:
            self.assertEqual(result["phase"], "waiting_" + key)
            job = d.read(a.OUT / (result["current"][key + "_job"] + ".json"))
            row = job["workers"][key]
            self.assertEqual(row["session"], workers[key]["session"])
            (Path(row["folder"]) / "reply.txt").write_text(row["token"] + "\nOK", encoding="utf8")
            host.receipt(job, key)
            result = self.cli("--resume", state["id"])
        self.assertEqual(result["phase"], "judge")
        self.assertEqual(
            result["implementation"], dict(provider=fixtures.PROVIDER, model=fixtures.MODEL)
        )
        return d.read(Path(result["record"]))

    def test_workbuddy_34_cycle_resumes_when_doubao_added_later(self):
        self.resume_workbuddy_with_dual_binding()

    def test_revising_cannot_reroute_by_changing_both_session_and_provider(self):
        state = self.resume_workbuddy_with_dual_binding()
        c.decide(
            state,
            dict(
                action="revise",
                review_job=state["rounds"][0]["agy_job"],
                checks=[dict(criterion=1, passed=False, evidence="缺少空列表测试")],
                assessment="需要补充测试",
                unresolved=["空列表"],
                prompt="补充空列表测试",
            ),
        )
        state["targets"]["dsh"] = self.refs["doubao"]
        state["implementation"] = dict(provider="doubao-desktop", model=fixtures.MODEL)
        c.save(state)
        with patch.object(a, "check_sequence", side_effect=AssertionError("unexpected preflight")):
            with self.assertRaises(ValueError):
                self.cli("--resume", state["id"])

    def test_resume_validates_session_provider_and_model(self):
        state = c.create(dict(self.plan, targets=self.targets("doubao")), None, 60)
        with patch.object(c, "advance", return_value=None) as advance:
            for field in ("provider", "model", "session"):
                changed = copy.deepcopy(state)
                if field == "session":
                    changed["targets"]["dsh"] = self.refs["workbuddy"]
                else:
                    changed["implementation"][field] = (
                        "workbuddy-code" if field == "provider" else "other"
                    )
                c.save(changed)
                with self.subTest(field=field), self.assertRaises(ValueError):
                    self.cli("--resume", state["id"])
            advance.assert_not_called()

    def test_doubao_delivery_must_match_model_evidence(self):
        state = c.create(dict(self.plan, targets=self.targets("doubao")), None, 60)
        ident = uuid.uuid4().hex[:10]
        answer = "空列表为零"
        turn = state["rounds"][0]
        turn.update(dsh_job=ident, dsh_answer=answer, snapshot={})
        ref = state["targets"]["dsh"]
        created = c.handoff.now().isoformat(timespec="seconds")
        stamp = a.now()
        item = dict(
            title=ref["title"],
            root=ref["cwd"],
            session=ref["session"],
            folder=str(Path(ref["cwd"]) / ".tri-agent" / (ident + "-dsh")),
            provider="doubao-desktop",
            model=fixtures.MODEL,
            reported_model="DeepSeek V4.1 Flash 高",
            workbuddy_mode="resume",
            mode="resume",
            model_source="desktop_selector",
            instance=str(uuid.uuid4()),
            started=stamp,
            delivery="accepted",
            status="received",
            answer=answer,
            artifacts={},
            readonly={},
            scope=dict(inputs=[], outputs={}),
        )
        job = dict(
            id=ident,
            cycle=dict(id=state["id"], round=1, role="dsh"),
            workers=dict(dsh=item),
            published=True,
            ok=True,
            managed=True,
            created=created,
            deadline=stamp + 60000,
        )
        receipt = dict(
            id=ident,
            key="dsh",
            session=item["session"],
            instance=item["instance"],
            started=stamp,
            finished=stamp,
            status="accepted",
            provider=item["provider"],
            model=item["model"],
            reported_model=item["reported_model"],
            mode="resume",
            model_source="desktop_selector",
            artifacts={},
            answer_sha256=hashlib.sha256(answer.encode()).hexdigest(),
        )
        record = a.OUT / (ident + ".json")
        d.write(record, job)
        d.write(a.ROOT / "receipts" / (ident + "-dsh.json"), receipt)
        c.verify_evidence(state, ("dsh",))
        for key in ("reported_model", "workbuddy_mode", "mode", "model_source", "answer"):
            changed = copy.deepcopy(job)
            changed["workers"]["dsh"][key] = "changed"
            if key == "answer":
                turn["dsh_answer"] = "changed"
            d.write(record, changed)
            with self.subTest(key=key), self.assertRaises(ValueError):
                c.verify_evidence(state, ("dsh",))


if __name__ == "__main__":
    unittest.main()
