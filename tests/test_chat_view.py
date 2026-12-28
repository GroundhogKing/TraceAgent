import unittest

from PySide6.QtWidgets import QApplication

from agent_studio.chat_view import ChatView, normalize_bold
from agent_studio.trace_view import logs, overview, timeline


class ChatViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.view = ChatView()
        self.addCleanup(self.view.close)
        self.turn = {"name": "助手", "query": "**用户原文**", "answer": "", "status": "运行中"}

    def test_markdown_and_history(self):
        answer = "## 工具\n\n**已完成 **\n\n|名称|数量|\n|---|---|\n|`get_chunk`|8|\n\n- 读取\n- 汇总"
        self.turn.update(answer=answer, status="已完成")
        self.view.display([self.turn, self.turn])
        text = self.view.toPlainText()
        self.assertEqual(text.count("**用户原文**"), 2)
        self.assertNotIn("**已完成", text)
        self.assertNotIn("##", text)
        self.assertEqual(self.turn["answer"], answer)
        tables = self.view.document().rootFrame().childFrames()
        self.assertEqual(len(tables), 2)
        self.assertEqual(tables[0].columns(), 2)
        self.assertEqual(tables[0].rows(), 2)

    def test_incremental_replacement(self):
        self.view.display([{**self.turn, "answer": "上一轮"}, self.turn])
        for text in ["**开始", "**开始**", "|a|b|\n|-|-|\n|c|d|", "", "## 标题\n\n正文"]:
            self.view.stream(text)
            self.view.flush()
        result = self.view.toPlainText()
        self.assertEqual(result.count("上一轮"), 1)
        self.assertEqual(result.count("助手"), 2)
        self.assertNotIn("开始", result)
        self.assertIn("标题", result)
        self.assertFalse(self.view.document().rootFrame().childFrames())

    def test_code_and_html(self):
        code = "```py\n**literal **\n```"
        self.assertEqual(normalize_bold(code), code)
        self.view.display([{**self.turn, "answer": code + "\n\n<b>raw</b>"}])
        self.assertIn("**literal **", self.view.toPlainText())
        self.assertIn("<b>raw</b>", self.view.toPlainText())

    def test_summary_separates_steps_and_log(self):
        step = {"kind": "tool", "name": "MCP · TraceRAG / get_chunk", "duration": 42, "status": "已完成"}
        turn = {"trace": {"steps": [step] * 8}, "log": ["测试日志"]}
        result = overview(turn)
        self.assertEqual(result.count("get_chunk"), 1)
        self.assertIn("336 ms", result)
        self.assertNotIn("测试日志", result)
        self.assertEqual(timeline(turn).count("get_chunk"), 8)
        self.assertIn("测试日志", logs(turn))
