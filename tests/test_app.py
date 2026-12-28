import asyncio
import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from agent_studio.desktop import Window, new_agent
from agent_studio.models import validate
from agent_studio.runtime import PLAN, REACT, TOOLS, Runtime, calculate, execute


class DemoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.w = Window(self.root)
        self.addCleanup(self.w.close)

    def wait(self):
        end = time.monotonic() + 6
        while self.w.worker and time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.005)
        self.assertIsNone(self.w.worker)
        return self.w.session["turns"][-1]

    def add_test_agent(self, name, strategy):
        self.w.edit_agent(-1)
        self.w.name.setText(name)
        self.w.strategy.setCurrentText(strategy)
        self.w.save_agent()

    def configure(self):
        w = self.w
        w.provider.setCurrentIndex(w.provider.findData("custom"))
        w.url.setText("http://localhost:11434/v1")
        w.model.setText("test")
        w.apply_model()

    def test_offline(self):
        w = self.w
        self.add_test_agent("本地", REACT)
        w.provider.setCurrentIndex(w.provider.findData("offline"))
        w.apply_model()
        self.assertTrue(w.connection_fields.isHidden())
        self.assertTrue(w.test.isHidden())
        with patch("agent_studio.runtime.httpx.AsyncClient", side_effect=AssertionError("network")):
            w.input.setPlainText("计算 15*8")
            w.send()
            self.assertIn("120", self.wait()["answer"])
            w.strategy.setCurrentText(PLAN)
            w.save_agent()
            w.tool_checks["calculator"].setChecked(False)
            w.input.setPlainText("计算 1+2")
            w.send()
            turn = self.wait()
            self.assertIn("未授权", turn["answer"])
            self.assertIn("制定计划", turn["log"][1])
        restored = Window(self.root)
        self.addCleanup(restored.close)
        self.assertEqual(restored.active_model["code"], "offline")
        restored.history.setCurrentRow(0)
        self.assertEqual(restored.trace_turn.count(), 2)
        self.assertEqual(restored.tokens.text(), "0")
        self.assertIn("运行失败", restored.trace.toPlainText())
        restored.trace_turn.setCurrentIndex(0)
        restored.trace_group.button(2).click()
        self.assertIn("120", restored.trace.toPlainText())
        self.assertNotEqual(restored.elapsed.text(), "—")
        w.strategy.setCurrentText(REACT)
        w.save_agent()
        self.configure()
        with patch("agent_studio.runtime.ChatModel.ask", return_value={"role": "assistant", "content": "OK"}) as ask:
            w.input.setPlainText("新问题")
            w.send()
            self.assertEqual(self.wait()["answer"], "OK")
            self.assertNotIn("15*8", str(ask.call_args))

    def test_model_setup(self):
        w = self.w
        self.assertEqual(w.provider.findData("demo"), -1)
        self.assertIsNone(w.active_model)
        self.assertFalse(w.submit.isEnabled())
        w.setup_model.click()
        self.assertEqual(w.stack.currentIndex(), 3)
        state = w.state.copy()
        state.update(active="demo", profiles={"demo": {}})
        w.path.parent.mkdir(exist_ok=True)
        w.path.write_text(json.dumps(state), "utf8")
        restored = Window(self.root)
        self.addCleanup(restored.close)
        self.assertIsNone(restored.state["active"])
        self.assertNotIn("demo", restored.state["profiles"])
        self.add_test_agent("助手", REACT)
        self.assertFalse(w.submit.isEnabled())
        self.configure()
        self.assertTrue(w.submit.isEnabled())

    def test_empty_and_migration(self):
        self.configure()
        w = self.w
        self.assertEqual(w.selector.count(), 0)
        self.assertFalse(w.submit.isEnabled())
        self.assertEqual(w.messages.currentWidget(), w.empty)
        self.add_test_agent("通用助手", REACT)
        self.assertTrue(w.submit.isEnabled())
        self.assertEqual(w.messages.currentWidget(), w.welcome)
        state = json.loads(w.path.read_text("utf8"))
        state.pop("agent_defaults_removed")
        state["agents"].extend([new_agent("任务规划师", PLAN), new_agent("我的助手", REACT)])
        w.path.write_text(json.dumps(state), "utf8")
        restored = Window(self.root)
        self.addCleanup(restored.close)
        self.assertEqual(restored.selector.count(), 1)
        self.assertEqual(restored.selector.currentText(), "我的助手")

    def test_desktop(self):
        self.configure()

        async def ask(model, messages, tools=None, token=None):
            content = messages[-1]["content"]
            if "JSON" in content:
                return {"role": "assistant", "content": '["计算"]'}
            if content == "时间":
                await asyncio.sleep(10)
            if content == "计算 1+2":
                self.assertNotIn("calculator", [t["function"]["name"] for t in tools])
                result = "未授权"
            elif any(m["content"] == "上一轮问题" for m in messages):
                result = messages[1]["content"]
            else:
                result = "168"
            return {"role": "assistant", "content": result}

        mock = patch("agent_studio.runtime.ChatModel.ask", ask)
        mock.start()
        self.addCleanup(mock.stop)
        self.add_test_agent("测试助手A", REACT)
        w = self.w
        w.edit_agent(-1)
        w.name.setText("测试助手")
        w.strategy.setCurrentText(PLAN)
        w.save_agent()
        self.assertEqual(w.selector.currentText(), "测试助手")
        w.input.setPlainText("计算 (18+6)*7")
        w.submit.click()
        t = self.wait()
        self.assertIn("168", t["answer"])
        self.assertIn("制定计划", t["log"][1])
        w.input.setPlainText("上一轮问题")
        w.send()
        self.assertIn("18+6", self.wait()["answer"])
        w.new_chat()
        w.selector.setCurrentIndex(0)
        w.tool_checks["calculator"].setChecked(False)
        w.input.setPlainText("计算 1+2")
        w.send()
        self.assertIn("未授权", self.wait()["answer"])
        w.input.setPlainText("时间")
        w.send()
        w.cancel()
        self.assertEqual(self.wait()["status"], "已停止")
        restored = Window(self.root)
        self.addCleanup(restored.close)
        self.assertEqual(restored.history.count(), 2)
        restored.history.setCurrentRow(1)
        self.assertIn("168", restored.chat.toPlainText())
        self.assertNotIn("calculator", restored.state["enabled"])

    def test_controls(self):
        self.add_test_agent("A", REACT)
        self.add_test_agent("B", PLAN)
        self.w.selector.setCurrentIndex(0)
        w = self.w
        w.resize(990, 640)
        w.show()
        self.app.processEvents()
        w.selector.showPopup()
        QTest.qWaitForWindowExposed(w.selector.view().window(), 1500)
        self.assertTrue(w.selector.view().isVisible())
        QTest.keyClick(w.selector.view(), Qt.Key_Down)
        QTest.keyClick(w.selector.view(), Qt.Key_Return)
        self.assertEqual(w.detail.text(), PLAN)
        self.assertIsNone(w.findChild(QPushButton, "sample"))
        self.assertIsNone(w.worker)
        w.navigate(2)
        switch = w.tool_checks["clock"]
        switch.setFocus()
        QTest.keyClick(switch, Qt.Key_Space)
        self.assertNotIn("clock", w.state["enabled"])

    def test_keys(self):
        w = self.w
        w.provider.setCurrentIndex(w.provider.findData("custom"))
        w.model.setText("mock")
        w.url.setText("https://example.org/v1")
        w.key.setText("TEST_ONLY_SECRET")
        w.apply_model()
        self.assertNotIn("TEST_ONLY_SECRET", w.path.read_text("utf8"))
        with patch.dict("os.environ", {}, clear=True):
            restored = Window(self.root)
            self.addCleanup(restored.close)
            self.assertIsNone(restored.active_model)
            self.assertFalse(restored.submit.isEnabled())
        w.url.setText("https://other.example.org/v1")
        self.assertIsNone(w.form_config())
        with self.assertRaises(ValueError):
            validate({"code": "custom", "model": "x", "url": "http://example.org", "key": "a"})

    def test_tools(self):
        self.assertEqual(calculate("3*(4+5)"), "27")
        with self.assertRaises(ValueError):
            calculate("open('a')")
        with self.assertRaises(ValueError):
            execute("clock", {}, [])
        self.assertIn("2 行", execute("text_stats", {"text": "A\nB"}, TOOLS))

    def test_react(self):
        self.exercise(REACT)

    def test_plan(self):
        self.exercise(PLAN)

    def exercise(self, strategy):
        cfg = {
            "code": "custom",
            "model": "mock",
            "url": "http://localhost/v1",
            "key": "",
            "stream": True,
        }
        seen = []

        def handle(req):
            body = json.loads(req.content)
            seen.append(body)

            def plain(text):
                return httpx.Response(
                    200, json={"choices": [{"message": {"role": "assistant", "content": text}}]}
                )

            if not body.get("tools"):
                return plain('["核算"]')
            if not any(m["role"] == "tool" for m in body["messages"]):
                calls = [
                    {
                        "index": 0,
                        "id": "id",
                        "type": "function",
                        "function": {"name": "calculator", "arguments": '{"expression":"4+5"}'},
                    }
                ]
                if not body["stream"]:
                    return httpx.Response(
                        200,
                        json={
                            "choices": [
                                {"message": {"role": "assistant", "content": None, "tool_calls": calls}}
                            ]
                        },
                    )
                deltas = [{"tool_calls": calls}]
            else:
                if not body["stream"]:
                    return plain("9")
                deltas = [{"content": "等于"}, {"content": "9"}]
            stream = "".join("data: " + json.dumps({"choices": [{"delta": d}]}) + "\n\n" for d in deltas)
            return httpx.Response(
                200, headers={"Content-Type": "text/event-stream"}, text=stream + "data: [DONE]\n\n"
            )

        agent = new_agent("test", strategy)
        events = []
        runtime = Runtime(agent, cfg, TOOLS, lambda *args: events.append(args))
        client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        with patch("agent_studio.runtime.httpx.AsyncClient", return_value=client):
            self.assertEqual(asyncio.run(runtime.run([], "4+5")), "等于9")
        self.assertEqual(len(seen), 4 if strategy == PLAN else 2)
        self.assertIn(("token", "9"), events)
        self.assertTrue(any(m["role"] == "tool" and m["content"] == "9" for m in seen[-1]["messages"]))


if __name__ == "__main__":
    unittest.main()
