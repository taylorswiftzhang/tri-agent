"""Validate maximum-effort selection without starting a client."""
import sys, os
import unittest
import json
import uuid
from unittest.mock import patch
from pathlib import Path

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "plugins/tri-agent/skills/tri-dispatch/scripts")
)
import wb_runtime as wb
import doubao_ui as db


class FlashEffort(unittest.TestCase):
    def test_workbuddy_passes_max_to_the_shared_argv(self):
        with patch.object(wb, "client", return_value=["node", "test-entry"]):
            args = wb.common()
        self.assertIn("--effort", args)
        self.assertEqual(args[args.index("--effort") + 1], "max")
        self.assertEqual(args[args.index("--model") + 1], "deepseek-v4.1-flash")
        self.assertNotIn("--fallback-model", args)

    def test_negotiation_cannot_silently_downgrade(self):
        enabled = {
            "id": "thought_level",
            "currentValue": "max",
            "options": [{"value": "high"}, {"value": "max"}],
        }
        wb.check_effort({"configOptions": [enabled]})
        for option in (
            [],
            [dict(enabled, currentValue="high")],
            [dict(enabled, options=[{"value": "high"}])],
            [dict(enabled, currentValue="enabled")],
            [enabled, enabled],
        ):
            with self.assertRaises(wb.Failure):
                wb.check_effort({"configOptions": option})

    def test_doubao_max_is_distinct_from_high(self):
        self.assertTrue(db.highest("DeepSeek V4.1 Flash 最高"))
        for other in (
            "DeepSeek V4.1 Flash 高",
            "DeepSeek V4.1 Pro 最高",
            "DeepSeek V4.1 Flash",
            "DeepSeek V4.1 Flash 自动",
            "豆包 最高",
            None,
        ):
            self.assertFalse(db.highest(other))
        self.assertTrue(db.exact("DeepSeek V4.1 Flash 高"))  # for old historical receipts only

    def test_explicit_downgrade_does_not_deliver_files(self):
        sid = str(uuid.uuid4())
        records = [
            dict(
                type="system", subtype="init", model=wb.MODEL, session_id=sid, reasoning_effort="high"
            ),
            dict(
                type="assistant",
                session_id=sid,
                message=dict(
                    role="assistant", model=wb.MODEL, content=[dict(type="text", text="answer")]
                ),
            ),
            dict(
                type="result",
                session_id=sid,
                subtype="success",
                is_error=False,
                result="answer",
                modelUsage={wb.MODEL: {}},
            ),
        ]
        with self.assertRaises(wb.Failure):
            wb.parse_stream(b"\n".join(json.dumps(i).encode() for i in records), sid)


if __name__ == "__main__":
    unittest.main()
