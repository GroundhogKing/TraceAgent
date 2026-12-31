import asyncio
import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from agent_studio.desktop import Window, new_agent
from agent_studio.event_bus import EventType
from agent_studio.mcp_tools import alias
from agent_studio.models import validate
from agent_studio.runtime import PLAN, REACT, REFLECTION, TOOLS, Runtime, calculate, execute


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

    def test_strategy_preview(self):
        w = self.w
        w.navigate(1)
        w.show()
        seen = []

        def inspect_dialog():
            dialog = self.app.activeModalWidget()
            if dialog:
                try:
                    seen.append(dialog.canvas)
                finally:
                    QTest.keyClick(dialog, Qt.Key_Escape)

        with patch.object(Runtime, "run") as run:
            for name, count in [(REACT, 4), (PLAN, 10), (REFLECTION, 6)]:
                w.strategy.setCurrentText(name)
                QTimer.singleShot(0, inspect_dialog)
                QTest.keyClick(w.view_graph, Qt.Key_Space)
                canvas = seen[-1]
                self.assertEqual(canvas.strategy, name)
                self.assertEqual(set(canvas.graph.nodes), set(canvas.positions))
                self.assertEqual(len(canvas.graph.edges), count)
                for edge in canvas.graph.edges:
                    x, y = canvas.positions[edge.source]
                    a, b = canvas.positions[edge.target]
                    self.assertTrue(x == a or y == b)
            run.assert_not_called()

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

    def test_session_context_meter(self):
        self.configure()
        self.add_test_agent("测试", REACT)
        w = self.w
        meter = w.context_meter
        self.assertTrue(meter.isHidden())

        def trace(used):
            return {
                "elapsed": 50,
                "steps": [],
                "context": {
                    "limit": 32768,
                    "samples": [{"step": 1, "used": used, "before": used, "parts": {"query": used}}],
                },
            }

        turns = [
            {
                "status": "已完成",
                "query": "问题",
                "name": "测试",
                "answer": "回答",
                "log": [],
                "trace": trace(n),
            }
            for n in (1024, 4096)
        ]
        w.session = {"agent": w.state["agents"][0]["id"], "turns": turns}
        w.render()
        w.select_latest()
        w.trace_turn.setCurrentIndex(0)
        self.assertFalse(meter.isHidden())
        self.assertEqual((meter.value(), meter.maximum()), (4096, 32768))
        w.receive(EventType.TRACE, json.dumps(trace(28672)))
        self.assertIn("87.5%", meter.toolTip())
        live = trace(28672)
        live["steps"] = [{"kind": "model", "input": 30000}]
        w.receive(EventType.TRACE, json.dumps(live))
        self.assertIn("接口返回", meter.toolTip())
        self.assertIn("2,768", meter.toolTip())
        live["context"]["retained"] = 1000
        w.receive(EventType.TRACE, json.dumps(live))
        self.assertEqual(meter.value(), 1000)
        self.assertIn("会话保留内容", meter.toolTip())
        w.new_chat()
        self.assertTrue(meter.isHidden())

    def test_continue_after_mcp_auth_failure(self):
        self.configure()
        self.add_test_agent("接续", REACT)
        w = self.w
        tool = {"name": "search", "description": "检索", "schema": {"type": "object"}}
        target = "https://example.org/mcp"
        server = {
            "id": "rag",
            "name": "TraceRAG",
            "transport": "http",
            "target": target,
            "enabled": True,
            "tools": [tool],
            "credential_id": "missing",
            "credential_target": target,
        }
        key = alias(server, tool)
        w.state["mcp_servers"] = [server]
        w.state["agents"][0]["tools"] = [key]
        question = "请讲讲 TraceRAG 服务器项目的模块和架构"
        calls = []

        async def ask(model, messages, tools=None, token=None):
            calls.append(messages.copy())
            if messages[-1]["role"] == "tool":
                return {"role": "assistant", "content": "分析完成"}
            return {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": "c", "function": {"name": key, "arguments": "{}"}}],
            }

        with patch("agent_studio.runtime.ChatModel.ask", ask):
            w.input.setPlainText(question)
            w.send()
            failed = self.wait()
            self.assertEqual(failed["status"], "运行失败")
            self.assertIn("MCP 认证缺失", failed["error"])
            with patch("agent_studio.mcp_tools.ToolSessions.call", return_value="模块列表"):
                w.input.setPlainText("继续，MCP认证通过了")
                w.send()
                self.assertEqual(self.wait()["answer"], "分析完成")
        self.assertEqual(calls[1][1]["content"], question)
        self.assertIn("MCP 认证", calls[1][2]["content"])
        self.assertEqual(calls[1][-1]["content"], "继续，MCP认证通过了")
        self.assertNotIn("tool_calls", str(calls[1]))

    def test_workspace_resume(self):
        w = self.w
        self.add_test_agent("接续", REACT)
        self.configure()
        self.assertEqual(w.context_window.value(), 256)
        w.context_window.setValue(32)
        w.save_agent()
        self.assertNotIn("context_k", w.state["profiles"]["custom"])
        folder = self.root / "project"
        folder.mkdir()
        w.set_workspace(str(folder))
        calls = []

        async def ask(model, messages, tools=None, token=None):
            calls.append(messages)
            model.usage = {"total_tokens": 32 * 1024 * 9 if len(calls) == 1 else 50}
            return {"role": "assistant", "content": "进度" if len(calls) == 1 else "完成"}

        with patch("agent_studio.models.ChatModel.ask", ask):
            w.input.setPlainText("原始任务描述")
            w.send()
            first = self.wait()
            self.assertEqual(first["status"], "待接续")
            self.assertTrue(list(folder.rglob("checkpoint-*.json")))
            w.new_chat()
            self.assertFalse(w.workspace)
            self.w = restored = Window(self.root)
            self.addCleanup(restored.close)
            restored.history.setCurrentRow(0)
            self.assertEqual(restored.workspace, str(folder))
            restored.trace_group.button(2).click()
            self.assertIn("已保存任务检查点", restored.trace.toPlainText())

            restored.resume_button.click()
            second = self.wait()
            self.assertEqual(second["answer"], "完成")
            self.assertEqual(second["parent"], first["id"])
            self.assertIn("原始任务描述", str(calls[1]))
            self.assertIn("进度", str(calls[1]))
            self.assertIsNone(restored.pending_task())
            restored.trace_turn.setCurrentIndex(2)
            self.assertEqual(restored.tokens.text(), f"{32 * 1024 * 9 + 50:,}")
            self.assertIn("共 2 轮", restored.status.text())
            restored.trace_group.button(2).click()
            self.assertIn("各轮峰值", restored.trace.toPlainText())
            restored.trace_turn.setCurrentIndex(1)
            self.assertEqual(restored.tokens.text(), "50")
            self.assertTrue(restored.total_context.isHidden())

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
        self.assertEqual(restored.trace_turn.count(), 3)
        self.assertEqual(restored.tokens.text(), "0")
        self.assertIn("运行失败", restored.trace.toPlainText())
        restored.trace_turn.setCurrentIndex(0)
        restored.trace_group.button(2).click()
        self.assertNotIn("120", restored.trace.toPlainText())
        restored.trace_group.button(2).click()
        self.assertIn("离线测试", restored.trace.toPlainText())
        self.assertNotEqual(restored.elapsed.text(), "—")
        w.strategy.setCurrentText(REACT)
        w.save_agent()
        self.configure()
        with patch(
            "agent_studio.runtime.ChatModel.ask", return_value={"role": "assistant", "content": "OK"}
        ) as ask:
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

    def test_service_grant(self):
        w = self.w
        self.add_test_agent("测试", REACT)
        server = {
            "id": "rag",
            "name": "TraceRAG",
            "target": "https://example.org/mcp",
            "transport": "http",
            "enabled": True,
            "tools": [{"name": "search"}, {"name": "list"}],
        }
        w.replace_server(None, server)
        grant = w.service_grants["rag"]
        self.assertEqual(w.external_options.count(), 1)
        self.assertFalse(grant.toggle.isChecked())
        QTest.keyClick(grant.toggle, Qt.Key_Space)
        w.save_agent()
        agent = w.state["agents"][0]
        self.assertEqual(set(agent["tools"]) - set(TOOLS), set(grant.keys))
        w.toggle_server(server, False)
        self.assertFalse(grant.toggle.isEnabled())
        w.toggle_server(server, True)
        changed = {**server, "tools": [{"name": "search"}, {"name": "new"}]}
        w.replace_server(server, changed)
        grant = w.service_grants["rag"]
        self.assertIn("部分授权", grant.caption.text())
        w.save_agent()
        self.assertEqual(set(agent["tools"]) - set(TOOLS), {alias(changed, changed["tools"][0])})
        grant.toggle.click()
        w.save_agent()
        self.assertEqual(set(agent["tools"]), set(TOOLS))
        grant.toggle.click()
        w.save_agent()
        self.assertEqual(set(agent["tools"]) - set(TOOLS), set(grant.keys))
        w.edit_agent(-1)
        self.assertFalse(grant.toggle.isChecked())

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
