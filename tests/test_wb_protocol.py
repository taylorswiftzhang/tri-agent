"""Synthetic stream controls. No model is called."""
import json
import sys
from pathlib import Path
import unittest
import uuid

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "plugins/tri-agent/skills/tri-dispatch/scripts")
)
import wb_runtime as wb


class Protocol(unittest.TestCase):
    def setUp(self):
        self.sid = str(uuid.uuid4())
        self.init = dict(
            type="system",
            subtype="init",
            session_id=self.sid,
            model="deepseek-v4.1-flash",
            mcp_servers=[],
            tools=[],
        )
        self.assistant = dict(
            type="assistant",
            session_id=self.sid,
            message=dict(
                role="assistant",
                model="deepseek-v4.1-flash-free",
                content=[dict(type="text", text="verified")],
            ),
        )
        self.result = dict(
            type="result",
            session_id=self.sid,
            subtype="success",
            is_error=False,
            result="verified",
            modelUsage={"deepseek-v4.1-flash": {}},
        )

    def parse(self, events=None):
        if events is None:
            events = [self.init, self.assistant, self.result]
        return wb.parse_stream(b"\n".join(json.dumps(i).encode() for i in events), self.sid)

    def test_verify_all_model_signals(self):
        self.assertEqual(self.parse(), ("verified", "deepseek-v4.1-flash-free"))
        self.assistant["message"]["model"] = "deepseek-v4.1-flash"
        self.assertEqual(self.parse(), ("verified", "deepseek-v4.1-flash"))
        for value in [
            "deepseek-v4.1-flash-paid",
            "deepseek-v4-flash",
            "auto",
            None,
            "deepseek-v4.1-flash-free-latest",
        ]:
            self.assistant["message"]["model"] = value
            with self.assertRaises(wb.Failure):
                self.parse()

    def test_mixed_models_or_incomplete_stream(self):
        bad = dict(self.assistant, message=dict(self.assistant["message"], model="wrong"))
        for cases in [
            [self.assistant, self.result],
            [self.init, self.result],
            [self.init, bad, self.assistant, self.result],
            [self.init, self.assistant, self.result, self.result],
            [self.init, self.assistant],
            [self.init, self.assistant, dict(self.result, session_id=str(uuid.uuid4()))],
        ]:
            with self.assertRaises(wb.Failure):
                self.parse(cases)
        for fields in [
            dict(modelUsage={}),
            dict(modelUsage={"deepseek-v4.1-flash": {}, "wrong": {}}),
            dict(result="changed"),
            dict(is_error=True),
            dict(subtype="error"),
        ]:
            with self.assertRaises(wb.Failure):
                self.parse([self.init, self.assistant, dict(self.result, **fields)])

    def test_no_tool_or_subagent_execution(self):
        with self.assertRaises(wb.Failure):
            self.parse([self.init, dict(self.assistant, parent_tool_use_id="nested"), self.result])
        self.assistant["message"]["content"].append({"type": "tool_use"})
        with self.assertRaises(wb.Failure):
            self.parse()

    def test_contradictory_model_metadata_is_rejected(self):
        for bad in [
            [self.init, self.assistant, dict(self.result, model="deepseek-v4.1-flash-paid")],
            [self.init, dict(self.assistant, model="deepseek-v4.1-flash-paid"), self.result],
            [self.init, self.assistant, dict(self.result, modelUsage={"deepseek-v4.1-flash": None})],
            [
                self.init,
                dict(type="system", subtype="model_fallback", session_id=self.sid),
                self.assistant,
                self.result,
            ],
        ]:
            with self.assertRaises(wb.Failure):
                self.parse(bad)

    def test_foreign_keys_removed(self):
        env = wb.clean_env(
            dict(
                ANTHROPIC_API_KEY="bad",
                CODEBUDDY_API_KEY="bad",
                WORKBUDDY_TOKEN="bad",
                OPENAI_BASE_URL="bad",
                NODE_OPTIONS="bad",
                USERPROFILE="home",
                SYSTEMROOT="system",
            )
        )
        self.assertNotIn("bad", env.values())
        self.assertEqual(env["USERPROFILE"], "home")


if __name__ == "__main__":
    unittest.main()
