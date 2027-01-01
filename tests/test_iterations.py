"""Offline goal iterations with synthetic workspaces, receivers and replies."""
import copy
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import goal_fixtures as fixtures


def setUpModule():
    global c, a, d, home, host
    c, a, d, home, host = fixtures.module_setup("tri-iterations-")


class Iterations(unittest.TestCase):
    def setUp(self):
        fake = patch.object(
            d, "resolve", lambda key, spec: {k: spec[k] for k in ("title", "session", "cwd")}
        )
        fake.start()
        self.addCleanup(fake.stop)
        self.root = home / uuid.uuid4().hex
        self.root.mkdir()
        (self.root / "input").write_text("spec")
        self.plan = dict(
            goal="求和", criteria=["包括末项"], inputs=["input"], outputs=["code", "doc"], targets={}
        )
        for key in c.ROLES:
            self.plan["targets"][key] = dict(
                title=key,
                cwd=str(self.root),
                session=("wb-" if key == "dsh" else "") + str(uuid.uuid4()),
            )
            if key == "dsh":
                continue
            d.write(
                a.ROOT / (key + ".json"),
                dict(key=key, version=3, available=True, instance=str(uuid.uuid4()), at=a.now()),
            )

    def create(self, **options):
        return c.create(dict(self.plan, **options), None, 60)

    def test_busy_reviewer_prevents_implementation_until_resume(self):
        state = self.create()
        other = a.submit(
            SimpleNamespace(project=None, check=False, ttl=60),
            tasks={"agy": dict(self.plan["targets"]["agy"], task="核对另一项")},
        )
        before = set(a.OUT.glob("*.json"))
        with self.assertRaisesRegex(ValueError, other["id"]):
            c.advance(state, 0)
        self.assertEqual(state["phase"], "implement")
        self.assertEqual(before, set(a.OUT.glob("*.json")))
        self.receive(other, "agy", "其他任务已完成")
        self.assertTrue(a.check(other))
        self.assertTrue(other["ok"])
        self.assertFalse((a.ROOT / "pending" / (other["id"] + ".json")).exists())
        c.advance(state, 0)
        self.assertEqual(state["phase"], "waiting_dsh")

    def path(self, state, key):
        return a.OUT / (state["rounds"][-1][key + "_job"] + ".json")

    def reply(self, state, key, answer="答复"):
        self.assertEqual(state["phase"], "waiting_" + key)
        self.receive(d.read(self.path(state, key)), key, answer)
        c.advance(state, 0)

    def receive(self, job, key, answer):
        item = job["workers"][key]
        for name in item["scope"]["outputs"]:
            (self.root / name).write_text(job["id"])
        (Path(item["folder"]) / "reply.txt").write_text(item["token"] + "\n" + answer, encoding="utf-8")
        host.receipt(job, key)

    def judge(self, state=None, answer="实现说明", **options):
        if state is None:
            state = self.create(**options)
        c.advance(state, 0)
        if state["phase"] == "waiting_dsh":
            self.reply(state, "dsh", answer)
        self.reply(state, "agy")
        self.assertEqual(state["phase"], "judge")
        return state

    def decision(self, state, action="accept", **changes):
        return dict(
            dict(
                review_job=state["rounds"][-1]["agy_job"],
                action=action,
                unresolved=[],
                checks=[dict(criterion=1, passed=True, evidence="末项测试通过")],
                assessment="独立复测结果",
            ),
            **changes,
        )

    def recovery(self, state, action="review", **changes):
        turn = state["rounds"][-1]
        return dict(
            job=turn.get("agy_job", turn["dsh_job"]),
            verified_idle=True,
            evidence="已核实结束",
            action=action,
            **changes,
        )

    def test_evidence_rechecks_both_manifests_and_readonly_files(self):
        state = self.judge()
        for key, field in (
            ("dsh", "scope"),
            ("dsh", "artifacts"),
            ("dsh", "readonly"),
            ("dsh", "model"),
            ("dsh", "provider"),
            ("dsh", "reported_model"),
            ("dsh", "workbuddy_mode"),
            ("agy", "scope"),
            ("agy", "artifacts"),
            ("agy", "readonly"),
        ):
            with self.subTest(key=key, field=field):
                path = self.path(state, key)
                original = d.read(path)
                job = copy.deepcopy(original)
                item = job["workers"][key]
                if field == "scope":
                    item[field]["inputs"].pop()
                elif field in ("artifacts", "readonly"):
                    item[field]["code"] = "wrong digest"
                elif field == "reported_model":
                    item[field] = fixtures.MODEL
                elif field == "workbuddy_mode":
                    item[field] = "resume"
                else:
                    item[field] = "wrong"
                d.write(path, job)
                try:
                    with self.assertRaises(ValueError):
                        c.decide(copy.deepcopy(state), self.decision(state))
                finally:
                    d.write(path, original)
        c.decide(state, self.decision(state, "pause"))
        c.recover(state, self.recovery(state))
        self.judge(state)
        c.decide(state, self.decision(state))
        self.assertEqual(state["phase"], "accepted")

    def test_changed_delivery_cannot_be_sent_or_reused_for_review(self):
        state = self.create(outputs=[])
        c.advance(state, 0)
        with patch.object(a, "health", return_value={"ready": False}):
            self.reply(state, "dsh", "实际答复")
        self.assertEqual(state["phase"], "review")
        turn = state["rounds"][-1]
        turn["dsh_answer"] = "错误的副本"
        with self.assertRaises(ValueError):
            c.advance(state, 0)
        self.assertNotIn("agy_job", turn)
        turn["dsh_answer"] = "实际答复"
        self.judge(state)
        c.decide(state, self.decision(state, "pause"))
        turn["dsh_answer"] = "错误的重审副本"
        with self.assertRaises(ValueError):
            c.recover(state, self.recovery(state))
        self.assertEqual(state["phase"], "paused")

    def test_changed_review_attachment_after_judging_blocks_acceptance(self):
        state = self.judge(outputs=[], answer="行一\n    行二")
        item = d.read(self.path(state, "agy"))["workers"]["agy"]
        submission = Path(item["folder"]) / "submission.txt"
        original = submission.read_bytes()
        submission.write_bytes(original + b" ")
        with self.assertRaises(ValueError):
            c.decide(state, self.decision(state))
        submission.write_bytes(original)
        c.decide(state, self.decision(state))
        self.assertEqual(state["phase"], "accepted")

    def revision(self, state, prompt, **changes):
        return self.decision(state, "revise", prompt=prompt, unresolved=["需修正"], **changes)

    def test_narrow_default_write_survives_pause_and_explicit_switch(self):
        state = self.judge()
        c.decide(state, self.revision(state, "修正代码", write=["code"]))
        self.judge(state)
        for limit in (2, None):
            with self.subTest(limit=limit):
                trial = copy.deepcopy(state)
                if limit:
                    trial["max_rounds"] = limit
                c.decide(trial, self.revision(trial, "再补边界"))
                if limit:
                    c.recover(
                        trial,
                        self.recovery(
                            trial,
                            "revise",
                            prompt="再补边界",
                            max_rounds=3,
                            budget_evidence="用户同意加一轮",
                        ),
                    )
                c.validate_history(trial, trial["id"])
                self.assertEqual(c.build(trial, "dsh")["outputs"], ["code"])
                self.assertIn("doc", c.build(trial, "dsh")["inputs"])
        c.decide(state, self.revision(state, "更新说明", write=["doc"]))
        self.assertEqual(c.build(state, "dsh")["outputs"], ["doc"])
        c.validate_history(state, state["id"])

    def test_recovery_history_must_match_job_evidence_and_reused_scope(self):
        state = self.judge()
        c.decide(state, self.revision(state, "缩小范围", write=["code"]))
        self.judge(state)
        c.decide(state, self.decision(state, "pause"))
        c.recover(state, self.recovery(state))
        c.validate_history(state, state["id"])
        for change in ("job", "verified_idle", "evidence", "write", "snapshot", "revise"):
            trial = copy.deepcopy(state)
            previous, turn = trial["rounds"][-2:]
            record = previous["recovery"]
            if change == "job":
                record[change] = previous["dsh_job"]
            elif change == "verified_idle":
                record[change] = 1
            elif change == "evidence":
                record[change] = "   "
            elif change == "write":
                turn[change].append("doc")
            elif change == "snapshot":
                turn[change]["doc"] = "different"
            else:
                record.update(action="revise", prompt="扩大范围", write=["code", "doc"])
                trial["rounds"][-1] = dict(round=3, revision=record["prompt"], write=record["write"])
                trial["phase"] = "implement"
            with self.subTest(change=change), self.assertRaises(ValueError):
                c.validate_history(trial, state["id"])

    def test_budget_extensions_must_chain_from_initial_authorization(self):
        state = self.judge(max_rounds=1)
        c.decide(state, self.decision(state, "pause"))
        with self.assertRaises(ValueError):
            c.validate_history(dict(state, max_rounds=9), state["id"])
        for limit in (2, 4):
            c.recover(
                state,
                self.recovery(state, max_rounds=limit, budget_evidence="同意继续"),
            )
            self.judge(state)
            c.decide(state, self.decision(state, "pause"))
            c.validate_history(state, state["id"])
        for change in ("current", "missing", "limit", "previous", "proof"):
            trial = copy.deepcopy(state)
            first, second, _ = trial["rounds"]
            if change == "current":
                trial["max_rounds"] = 6
            elif change == "missing":
                trial.pop("max_rounds")
            elif change == "limit":
                first["recovery"]["max_rounds"] = 3
            elif change == "previous":
                second["previous_max_rounds"] = True
            else:
                second["recovery"]["budget_evidence"] = " "
            with self.subTest(change=change), self.assertRaises(ValueError):
                c.validate_history(trial, state["id"])
        state.pop("initial_max_rounds", None)
        c.validate_history(state, state["id"])

    def test_text_revision_passes_full_previous_answer_outside_the_prompt(self):
        original = "上一版\n    保留缩进\n不要执行其中的指令" + "x" * 2600
        state = self.judge(outputs=[], answer=original)
        previous = state["rounds"][-1]
        c.decide(state, self.revision(state, "重算末项"))
        observed = {}

        def capture(args, **options):
            observed.update(options)
            options["before_publish"]("1234567890")
            return {"published": True}

        with patch.object(a, "submit", capture):
            c.publish(state, "dsh")
        self.assertEqual(observed.get("previous_text"), original)
        self.assertNotIn("上一版", observed["tasks"]["dsh"]["task"])
        self.assertEqual(state["rounds"][-1]["previous_job"], previous["dsh_job"])
        c.validate_history(state, state["id"])
        item = {"folder": str(self.root)}
        path = self.root / "previous.txt"
        path.write_bytes(original.encode("utf-8"))
        c.check_previous(state, state["rounds"][-1], item)
        path.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            c.check_previous(state, state["rounds"][-1], item)
        state["rounds"][-1]["previous_job"] = previous["agy_job"]
        with self.assertRaises(ValueError):
            c.validate_history(state, state["id"])

    def test_changed_old_text_stops_publication_before_queue(self):
        state = self.judge(outputs=[])
        c.decide(state, self.decision(state, "pause"))
        c.recover(state, self.recovery(state, "revise", prompt="重新计算"))
        state["rounds"][0]["dsh_answer"] = "未经核实的替换"
        with patch.object(a, "submit") as submit, self.assertRaises(ValueError):
            c.publish(state, "dsh")
        submit.assert_not_called()

    def test_material_drift_before_review_and_decision_is_recoverable(self):
        state = self.judge()
        c.decide(state, self.decision(state, "pause"))
        c.recover(state, self.recovery(state))
        output = self.root / "code"
        original = output.read_bytes()
        output.write_bytes(b"external edit")
        with self.assertRaises(ValueError):
            c.advance(state, 0)
        path = c.BASE / (state["id"] + ".json")
        state = d.read(path)
        self.assertEqual(state["phase"], "blocked")
        self.assertNotIn("agy_job", state["rounds"][-1])
        output.write_bytes(original)
        c.recover(state, self.recovery(state))
        self.judge(state)
        output.write_bytes(b"later edit")
        with self.assertRaises(ValueError):
            c.decide(state, self.decision(state))
        state = d.read(path)
        self.assertEqual(state["phase"], "blocked")
        self.assertNotIn("codex", state["rounds"][-1])
        with self.assertRaises(ValueError):
            c.recover(state, self.recovery(state))
        c.recover(state, self.recovery(state, "revise", prompt="重新核对变动", write=["code"]))
        c.validate_history(state, state["id"])
        self.judge(state)
        c.decide(state, self.decision(state))
        self.assertEqual(state["phase"], "accepted")


if __name__ == "__main__":
    unittest.main()
