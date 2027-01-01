"""Desktop rendering regression tests. No real UI, queue or model calls."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "plugins/tri-agent/skills/tri-dispatch/scripts")
)
import doubao_ui as ui


class Folded(unittest.TestCase):
    tag = "TA4bf295a31a"
    packet = tag + " " + "测试任务" * 160
    reply = json.dumps({"ticket": tag, "answer": "费用", "files": {"out.txt": "0,7"}}, ensure_ascii=False)

    def test_request_json_survives_chat_rendering(self):
        sample = {
            "task": "read",
            "materials": {
                "in.json": '{"units":[-1,0,1]}\n',
                "description": "abc\\",
                "other": 'pre\\"end\\"\n',
            },
            "outputs": ["out.txt"],
        }
        packet = ui.format_request("header\n" + json.dumps(sample), self.tag)
        body = packet.split("数据 ", 1)[-1]
        self.assertEqual(json.loads(body), sample)
        self.assertNotIn('\\"', body)
        self.assertNotIn("\\\\", body)

    def test_fold_label_allowed_only_between_complete_prompt_and_reply(self):
        self.assertEqual(
            json.loads(ui.extract([self.packet, "展开全部", self.reply], self.tag))["files"]["out.txt"],
            "0,7",
        )
        for seq in [
            ["展开全部", "展开全部", self.reply],
            ["其他内容", self.reply],
            [self.reply, "展开全部"],
            [self.reply, "另一个答复"],
            [self.reply, self.reply],
            ["展开全部", self.packet, self.reply],
            ["展开全部", self.reply.replace(self.tag, "wrong")],
            ["展开全部", self.reply.replace("0,7", '0","out.txt":"7')],
        ]:
            self.assertIsNone(ui.extract([self.packet] + seq, self.tag), seq)

    def items(self, seq):
        return [SimpleNamespace(CurrentControlType=x, CurrentName=s) for x, s in seq]

    def test_toolbar_must_be_after_real_answer_in_same_snapshot(self):
        app = object.__new__(ui.Windows)
        app.x = Mock()
        app.find = Mock()
        view = {"scope": "test"}
        txt = 50020
        btn = 50000
        base = [(txt, self.packet), (txt, "展开全部")]
        result = (txt, self.reply)
        first = base + [result, (btn, "朗读")]
        app.find.return_value = self.items(first)
        self.assertTrue(app.completed(view, self.packet, [self.packet, "展开全部", self.reply]))
        for seq in [
            base + [(btn, "复制"), result],
            base + [(btn, "复制")],
            first + [(txt, "新消息")],
            first + [(txt, self.packet)],
            [(txt, self.packet + "x"), result, (btn, "复制")],
        ]:
            app.find.return_value = self.items(seq)
            self.assertFalse(app.completed(view, self.packet, [self.packet, "展开全部", self.reply]))
        app.find.return_value = self.items(first)
        self.assertFalse(
            app.completed(view, self.packet, [self.packet, "展开全部", self.reply.replace("费用", "其他")])
        )


if __name__ == "__main__":
    unittest.main()
