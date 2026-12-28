import asyncio
import time
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from agent_studio.desktop import Window, new_agent
from agent_studio.runtime import PLAN, REACT, REFLECTION, Runtime
from agent_studio.state_machine import RunController, RunEvent, RunState


class PauseTests(unittest.IsolatedAsyncioTestCase):
    async def test_budget_and_terminal_state(self):
        control = RunController(timeout=0.2)
        paused = asyncio.Event()

        def emit(kind, value):
            if value == RunState.PAUSED.value:
                paused.set()

        async def job():
            control.request(RunEvent.PAUSE)
            await control.checkpoint()
            return 42

        task = asyncio.create_task(control.run(job, emit))
        await asyncio.wait_for(paused.wait(), 1)
        await asyncio.sleep(0.25)
        self.assertFalse(task.done())
        self.assertFalse(control.transition(RunEvent.PAUSE))
        control.request(RunEvent.RESUME)
        self.assertEqual(await asyncio.wait_for(task, 1), 42)
        self.assertEqual(control.state, RunState.COMPLETED)
        self.assertFalse(control.transition(RunEvent.RESUME))

    async def test_timeout(self):
        control = RunController(timeout=0.04)
        with self.assertRaises(TimeoutError):
            await control.run(lambda: asyncio.sleep(2), lambda *_: None)
        self.assertEqual(control.state, RunState.TIMED_OUT)

    async def test_strategy_boundaries(self):
        for strategy in (REACT, PLAN, REFLECTION):
            with self.subTest(strategy=strategy):
                await self.check_strategy(strategy)

    async def check_strategy(self, strategy):
        paused = asyncio.Event()
        control = RunController()
        calls = []

        def emit(kind, value):
            if kind == "state" and value == RunState.PAUSED.value:
                paused.set()

        async def ask(model, messages, tools=None, token=None):
            calls.append(messages[-1]["role"])
            if len(calls) == 1:
                control.request(RunEvent.PAUSE)
                if strategy == REACT:
                    return {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "id": "a",
                                "function": {
                                    "name": "calculator",
                                    "arguments": '{"expression":"2+2"}',
                                },
                            }
                        ],
                    }
            return {
                "role": "assistant",
                "content": '["核算"]' if strategy == PLAN and len(calls) == 1 else "4",
            }

        cfg = {
            "code": "custom",
            "url": "http://localhost",
            "model": "mock",
            "key": "",
            "stream": False,
        }
        engine = Runtime(new_agent("测试", strategy), cfg, ["calculator"], emit, controller=control)
        with (
            patch("agent_studio.runtime.ChatModel.ask", ask),
            patch.object(engine, "tool", wraps=engine.tool) as tool,
        ):
            task = asyncio.create_task(engine.run([], "2+2"))
            await asyncio.wait_for(paused.wait(), 4)
            self.assertEqual(len(calls), 1)
            tool.assert_not_called()
            control.request(RunEvent.RESUME)
            self.assertEqual(await asyncio.wait_for(task, 4), "4")
            if strategy == REACT:
                tool.assert_called_once()
            self.assertEqual(len(calls), 2 if strategy == REACT else 3)


class PauseUI(unittest.TestCase):
    def test_resume_and_cancel(self):
        app = QApplication.instance() or QApplication([])

        def wait(condition):
            end = time.monotonic() + 5
            while not condition() and time.monotonic() < end:
                app.processEvents()
                time.sleep(0.005)
            self.assertTrue(condition())

        with TemporaryDirectory() as tmp:
            w = Window(tmp)
            w.resize(990, 640)
            w.show()
            try:
                w.name.setText("测试")
                w.save_agent()
                w.provider.setCurrentIndex(w.provider.findData("offline"))
                w.stream.setChecked(True)
                w.apply_model()
                w.input.setPlainText("查询时间并计算 8*9")
                w.send()
                turn = w.session["turns"][-1]
                wait(lambda: len(turn["answer"]) > 0)
                for _ in range(2):
                    w.pause.click()
                    wait(lambda: w.status.text() == "已暂停")
                    before = turn["answer"]
                    time.sleep(0.08)
                    app.processEvents()
                    self.assertEqual(before, turn["answer"])
                    w.pause.click()
                    wait(lambda before=before: len(turn["answer"]) > len(before))
                wait(lambda: not w.worker)
                self.assertIn("72", turn["answer"])
                self.assertEqual(turn["status"], "已完成")
                w.input.setPlainText("查询时间")
                w.send()
                wait(lambda: w.pause.isEnabled())
                w.pause.click()
                wait(lambda: w.status.text() == "已暂停")
                w.stop.click()
                wait(lambda: not w.worker)
                self.assertEqual(w.status.text(), "已停止")
                self.assertTrue(w.submit.isEnabled())
            finally:
                w.cancel()
                wait(lambda: not w.worker)
                w.close()
