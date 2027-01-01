"""No desktop API is called in this suite."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "plugins/tri-agent/skills/tri-dispatch/scripts")
)
import doubao_ui as ui


class TestDoubao(unittest.TestCase):
    def test_only_exact_selected_model(self):
        for x in ["DeepSeek V4.1 Flash 最高", "DeepSeek-V4.1-Flash", "DeepSeek V4.1 Flash"]:
            self.assertTrue(ui.exact(x))
        for x in [
            "DeepSeek V4.1 Pro",
            "DeepSeek V4 Flash",
            "自动",
            "DeepSeek V4.1 Flash Plus",
            "DeepSeek V4.1 Flash paid",
            None,
        ]:
            self.assertFalse(ui.exact(x))

    def test_binds_only_persistent_doubao_conversations(self):
        digest = ui.conversation("chrome://doubao-chat/chat/12345678912345678")
        self.assertRegex(digest, "^[0-9a-f]{64}$")
        self.assertNotEqual(digest, ui.conversation("chrome://doubao-chat/chat/12345678912345679"))
        for value in [
            "",
            "chrome://doubao-chat/chat/",
            "https://www.doubao.com/chat/12345678912345678",
            "chrome://doubao-chat/chat/123?redirect=bad",
        ]:
            with self.assertRaises(ValueError):
                ui.conversation(value)

    def test_ignore_history_and_reject_sibling_task(self):
        tag = "TA9b218cd75f"
        body = {"ticket": tag, "answer": "42", "files": {"a.txt": "value"}}
        reply = json.dumps(body)
        self.assertIsNone(ui.extract(["old", reply], tag))
        self.assertIsNone(ui.extract([tag + " 请完成", "still working"], tag))
        self.assertIsNone(ui.extract([tag + " 请完成", reply.replace(tag, "wrong")], tag))
        self.assertEqual(json.loads(ui.extract([tag + " 请完成", "json", reply], tag))["answer"], "42")
        self.assertIsNone(ui.extract([tag + " 请完成", reply, "other user"], tag))
        self.assertIsNone(ui.extract([tag + " 请完成", reply, reply], tag))
        self.assertIsNone(ui.extract([tag + " 请完成", reply[:-1] + ',"answer":"x"}'], tag))

    def test_limit_and_protocol(self):
        data = {"task": "test", "outputs": ["a.txt"], "materials": {"a.txt": "prev\nvalue"}}
        packet = ui.format_request("guide\n" + json.dumps(data), "TA9b218cd75f")
        self.assertNotIn("\n", packet)
        self.assertIn("prev", packet)
        data["materials"]["a.txt"] = "x" * 36000
        with self.assertRaises(ValueError):
            ui.format_request("guide\n" + json.dumps(data), "TA9b218cd75f")

    def test_changing_target_after_submit_never_means_unsent(self):
        from unittest.mock import Mock

        host = Mock()
        view = {"conversation": "b" * 64, "model": "DeepSeek V4.1 Flash 最高"}
        host.locate.return_value = view
        host.stage.return_value = view
        host.collect.side_effect = ui.Unsent("window changed")
        ref = {
            **view,
            "deadline": 4102444800000,
            "instance": ui.instance(view["conversation"], view["model"]),
        }
        with patch.object(ui, "Windows", return_value=host), self.assertRaises(ui.Unknown):
            ui.infer(ref, 'prefix\n{"task":"test"}', 10)
        host.submit.assert_called_once()

    def test_no_draft_if_other_conversation_or_mode_selected(self):
        from unittest.mock import Mock

        host = Mock()
        host.locate.return_value = {"conversation": "c" * 64, "model": "DeepSeek V4.1 Flash 最高"}
        ref = {"conversation": "b" * 64, "instance": ui.instance("b" * 64, "DeepSeek V4.1 Flash 最高")}
        with patch.object(ui, "Windows", return_value=host), self.assertRaises(ui.Unsent):
            ui.infer(ref, 'prefix\n{"task":"test"}', 10)
        host.stage.assert_not_called()
        host.submit.assert_not_called()

    def test_busy_input_refused(self):
        from unittest.mock import Mock

        host = object.__new__(ui.Windows)
        host.text = Mock(return_value=[ui.PLACEHOLDER])
        editor = Mock(CurrentIsKeyboardFocusable=True, CurrentIsEnabled=True)
        with self.assertRaises(ui.Unsent):
            host.ready(
                dict(
                    editor=editor,
                    buttons=["停止生成"],
                    model="DeepSeek V4.1 Flash 最高",
                    conversation="b" * 64,
                )
            )

    def test_unstable_reply_cannot_be_confirmed(self):
        from unittest.mock import Mock

        host = object.__new__(ui.Windows)
        view = dict(
            handle=1,
            model="DeepSeek V4.1 Flash 最高",
            conversation="b" * 64,
            editor="box",
            scope="history",
            buttons=[],
            packet="TA123 test",
        )
        host.elements = Mock(return_value=view)
        data = json.dumps({"ticket": "TA123", "answer": "ok", "files": {}})
        host.completed = Mock(return_value=True)
        replies = iter([["TA123 test", data], ["TA123 test", data, "partial"], ["TA123 test", data]])
        host.text = lambda r: [ui.PLACEHOLDER] if r == "box" else next(replies)
        ticks = [0]

        def step(_):
            ticks[0] += 0.6

        with patch.object(ui.time, "monotonic", side_effect=lambda: ticks[0]), patch.object(
            ui.time, "sleep", side_effect=step
        ):
            with self.assertRaises(ui.Unknown):
                host.collect(view, "TA123", 1.6)


if __name__ == "__main__":
    unittest.main()
