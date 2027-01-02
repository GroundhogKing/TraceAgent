import asyncio
import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from PySide6.QtWidgets import QApplication

from agent_studio import code_executor as py
from agent_studio.desktop import Window, initial, new_agent
from agent_studio.event_bus import EventBus, EventType
from agent_studio.execution_view import Approval, ApprovalDialog, Select
from agent_studio.runtime import PLAN, REACT, REFLECTION, Runtime
from agent_studio.state_machine import RunEvent, RunState
from tests.test_strategies import CONFIG


def call(code):
    fn = {"name": py.NAME, "arguments": json.dumps({"code": code})}
    return {"role": "assistant", "tool_calls": [{"id": "run", "type": "function", "function": fn}]}


def runtime(strategy=REACT, enabled=True, grant=True, cfg=CONFIG, automatic=True, approve=None):
    agent = dict(new_agent("test", strategy), tools=[py.NAME] if grant else [])
    return Runtime(
        agent,
        cfg,
        [py.NAME] if enabled else [],
        EventBus(),
        execution={"automatic": automatic},
        approve=approve,
    )


OK = {"success": True, "stdout": "secret-result", "stderr": "", "exit_code": 0}
ERROR = {"success": False, "stdout": "", "stderr": "ZeroDivisionError", "exit_code": 1}


class SandboxTests(unittest.IsolatedAsyncioTestCase):
    async def test_repair_all_graphs(self):
        for strategy in (REACT, PLAN, REFLECTION):
            with self.subTest(strategy=strategy):
                rt = runtime(strategy)
                events = []
                rt.bus.subscribe(None, lambda k, v: events.append(v))
                replies = [call("print(2/0)"), call("print(2/1)"), "done"]
                if strategy == PLAN:
                    replies = ['["run"]', *replies, "done"]
                if strategy == REFLECTION:
                    replies.extend(["review", "done"])

                async def ask(model, messages, tools, token):
                    item = replies.pop(0)
                    if isinstance(item, dict):
                        self.assertIn(py.SCHEMA, tools)
                        if rt.attempts:
                            self.assertIn("ZeroDivisionError", messages[-1]["content"])
                        return item
                    if messages[-1]["role"] == "tool":
                        self.assertIn("secret-result", messages[-1]["content"])
                    return {"role": "assistant", "content": item}

                with (
                    patch("agent_studio.runtime.ChatModel.ask", ask),
                    patch.object(py, "run_container", side_effect=[ERROR, OK]) as run,
                ):
                    self.assertEqual(await rt.run([], "compute"), "done")
                self.assertEqual([c.args[0] for c in run.await_args_list], ["print(2/0)", "print(2/1)"])
                steps = [step["status"] for step in rt.trace.steps if step["kind"] == "tool"]
                self.assertEqual(steps, ["运行失败", "已完成"])
                for secret in ("print(2/", "ZeroDivisionError", "secret-result"):
                    self.assertNotIn(secret, str(events) + str(rt.ctx.records))

    async def test_gates_and_rejection(self):
        self.assertNotIn(py.NAME, initial()["enabled"])
        self.assertNotIn(py.NAME, new_agent("test", REACT)["tools"])
        deny = AsyncMock(return_value=False)
        with patch.object(py, "run_container") as run:
            for rt in (
                runtime(enabled=False),
                runtime(grant=False),
                runtime(automatic=False),
                runtime(automatic=False, approve=deny),
            ):
                with patch(
                    "agent_studio.runtime.ChatModel.ask",
                    side_effect=[call("pass"), call("pass"), {"role": "assistant", "content": "done"}],
                ) as ask:
                    await rt.run([], "compute")
                    self.assertNotIn(py.SCHEMA, ask.await_args.args[1] or [])
            deny.assert_awaited_once_with("pass")
            offline = runtime(cfg={"code": "offline", "model": "offline", "stream": False})
            self.assertFalse(offline.python_enabled)
            await offline.run([], "execute_python")
            run.assert_not_awaited()

    async def test_limit_and_errors(self):
        rt = runtime()
        msg = call("pass")
        msg["tool_calls"] *= 11
        with (
            patch.object(
                py, "run_container", side_effect=[TimeoutError, OverflowError] + [OK] * 8
            ) as run,
            patch(
                "agent_studio.runtime.ChatModel.ask",
                side_effect=[msg, {"role": "assistant", "content": "done"}],
            ) as ask,
        ):
            await rt.run([], "compute")
            self.assertEqual(run.await_count, 10)
            self.assertNotIn(py.SCHEMA, ask.await_args.args[1] or [])
            content = str(ask.await_args.args[0])
            for word in ("超时", "精简", "上限"):
                self.assertIn(word, content)

    async def test_approval_and_pause(self):
        approval = Approval()
        rt = runtime(automatic=False, approve=lambda code: approval.request(rt.bus, code))
        ready = asyncio.Event()
        rt.bus.subscribe(EventType.CODE_APPROVAL, lambda *_: ready.set())
        with (
            patch.object(py, "run_container", return_value=OK) as run,
            patch(
                "agent_studio.runtime.ChatModel.ask",
                side_effect=[call("pass"), {"role": "assistant", "content": "done"}],
            ),
        ):
            job = asyncio.create_task(rt.run([], "compute"))
            await asyncio.wait_for(ready.wait(), 5)
            rt.controller.transition(RunEvent.PAUSE)
            code, reply = approval.pending
            self.assertEqual(code, "pass")
            reply.set_result(True)
            async with asyncio.timeout(3):
                while rt.controller.state != RunState.PAUSED:
                    await asyncio.sleep(0.01)
            run.assert_not_awaited()
            rt.controller.transition(RunEvent.RESUME)
            await job
            run.assert_awaited_once()

    def test_validation(self):
        for obj in (
            None,
            {},
            {"code": 1},
            {"code": " "},
            {"code": "a", "args": []},
            {"code": "汉" * 11000},
        ):
            with self.assertRaises(ValueError):
                py.parse_code(json.dumps(obj))
        self.assertEqual(
            py.Policy.load({"automatic": "yes", "memory": 9999, "seconds": -1}), py.Policy()
        )

    async def test_missing_environment(self):
        with (
            patch.object(py, "docker_path", side_effect=ValueError("未找到 Docker")),
            patch("asyncio.create_subprocess_exec") as start,
        ):
            with self.assertRaisesRegex(ValueError, "未找到"):
                await py.probe(None)
            start.assert_not_awaited()

    async def test_cli_transport_limits_and_cleanup(self):
        spawn = asyncio.create_subprocess_exec
        for scenario in ("echo", "timeout", "overflow", "cancel", "missing"):
            commands = []
            ready = asyncio.Event()

            async def fake_cli(*args, **kwargs):
                commands.append(args)
                self.assertNotIn("DEMO_SECRET", kwargs["env"])
                self.assertNotIn("DOCKER_HOST", kwargs["env"])
                script = {
                    "echo": "import sys;sys.stdout.buffer.write(sys.stdin.buffer.read())",
                    "overflow": "print('x'*1000000)",
                    "missing": "import sys;sys.exit(125)",
                }.get(scenario, "import time;time.sleep(10)")
                proc = await spawn(
                    sys.executable, "-I", "-c", script if "run" in args else "pass", **kwargs
                )
                ready.set()
                return proc

            with (
                self.subTest(scenario=scenario),
                patch.object(py, "docker_path", return_value="docker"),
                patch("asyncio.create_subprocess_exec", fake_cli),
                patch.dict(os.environ, {"DEMO_SECRET": "secret", "DOCKER_HOST": "tcp://remote"}),
            ):
                policy = py.Policy(seconds=0.1 if scenario == "timeout" else 5)
                task = asyncio.create_task(py.run_container("输入", policy))
                await asyncio.wait_for(ready.wait(), 3)
                if scenario == "echo":
                    self.assertEqual((await task)["stdout"], "输入")
                else:
                    if scenario == "cancel":
                        await asyncio.sleep(0.05)
                        task.cancel()
                    with self.assertRaises(
                        {
                            "timeout": TimeoutError,
                            "overflow": OverflowError,
                            "cancel": asyncio.CancelledError,
                            "missing": ValueError,
                        }[scenario]
                    ):
                        await task
                    if scenario != "missing":
                        self.assertEqual(
                            commands[-1][-3:], ("rm", "-f", commands[0][commands[0].index("--name") + 1])
                        )
                for arg in (
                    "--network=none",
                    "--read-only",
                    "--cap-drop=ALL",
                    "--pull=never",
                    "--user=65534:65534",
                    "--cpus=1",
                    "512m",
                ):
                    self.assertIn(arg, commands[0])
                self.assertNotIn("输入", commands[0])

    @unittest.skipUnless(os.getenv("TRACEAGENT_TEST_DOCKER") == "1", "需本地 Docker 与 Python 镜像")
    async def test_real_docker(self):
        self.assertIn("3.13", await py.probe(None))
        bad = await py.run_container("print(1/0)", py.Policy())
        self.assertIn("ZeroDivisionError", bad["stderr"])
        ok = await py.run_container(
            "import os;assert os.getuid()==65534;assert os.listdir('/sys/class/net')==['lo'];print(1/1)",
            py.Policy(),
        )
        self.assertEqual(ok["stdout"].strip(), "1.0")

    @unittest.skipUnless(
        os.getenv("TRACEAGENT_TEST_DOCKER") == "1" and os.getenv("TRACEAGENT_TEST_MODEL") == "1",
        "需显式启用真实 Docker 与在线模型测试",
    )
    async def test_live_model_repair(self):
        from agent_studio.models import profiles, validate

        root = Path(__file__).resolve().parents[1]
        state = json.loads((root / "data/workspace.json").read_text("utf8"))
        cfg = profiles(root / ".env", state["profiles"])[state["active"]]
        validate(cfg)
        self.assertNotEqual(cfg["code"], "offline")
        evidence = []

        class LiveRuntime(Runtime):
            async def _run_python(self, raw, name=py.NAME):
                result = await super()._run_python(raw, name)
                evidence.append((py.parse_code(raw), result))
                return result

        agent = dict(new_agent("验收", REACT), tools=[py.NAME], limit=6)
        rt = LiveRuntime(agent, cfg, [py.NAME], EventBus(), execution={"automatic": True})
        query = (
            "这是一次真实的 Python 沙箱自动纠错验收。请严格依次执行，不得跳过失败步骤。"
            "第一步只调用一次 execute_python，代码必须原样为 print(sum(['17', '25']))，不要先修改。"
            "等待工具返回。第二步根据实际报错修复，保留原始字符串列表，用 Python 将元素转为数字再求和，"
            "重新调用 execute_python 运行并用 print 输出。最后仅回答错误类型和第二次实际输出值。"
        )
        with TemporaryDirectory() as tmp:
            answer = await rt.run([], query, skill_root=Path(tmp))
        self.assertGreaterEqual(len(evidence), 2)
        self.assertTrue("TypeError" in evidence[0][1])
        self.assertTrue(evidence[0][0] != evidence[-1][0])
        report = json.loads(evidence[-1][1])
        self.assertTrue(report["success"] and report["stdout"].strip() == "42")
        self.assertTrue("TypeError" in answer and "42" in answer)


class SandboxViewTests(unittest.TestCase):
    def test_settings_and_confirmation(self):
        from concurrent.futures import Future

        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as root:
            w = Window(Path(root))
            try:
                w.tool_checks[py.NAME].setChecked(True)
                mode = next(
                    c for c in w.stack.widget(2).findChildren(Select) if c.accessibleName() == "执行方式"
                )
                mode.setCurrentIndex(1)
                w.name.setText("test")
                w.permissions[py.NAME].setChecked(True)
                w.save_agent()
                saved = json.loads(w.path.read_text("utf8"))
                self.assertIn(py.NAME, saved["enabled"])
                self.assertIn(py.NAME, saved["agents"][0]["tools"])
                self.assertTrue(saved["execution"]["automatic"])
                for accept in (True, False):
                    reply = Future()
                    dlg = ApprovalDialog(w, "print(1)", reply)
                    dlg.open()
                    app.processEvents()
                    dlg.accept() if accept else dlg.reject()
                    self.assertEqual(reply.result(timeout=1), accept)
            finally:
                w.close()
