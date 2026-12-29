import asyncio
import json
import unittest
from unittest.mock import patch

import httpx

from agent_studio.context import tokens
from agent_studio.desktop import new_agent
from agent_studio.event_bus import EventBus, EventType
from agent_studio.models import ChatModel
from agent_studio.run_trace import RunTrace, usage_counts
from agent_studio.runtime import REACT, REFLECTION, Runtime
from agent_studio.state_machine import RunController, RunState
from agent_studio.trace_view import aggregate, current_context, summary, timeline

CFG = {"code": "custom", "url": "http://localhost/v1", "key": "", "model": "test", "stream": True}


class TraceTests(unittest.IsolatedAsyncioTestCase):
    async def test_stream_and_regular_usage(self):
        snapshots = []
        bus = EventBus()
        bus.subscribe(EventType.TRACE, lambda _, data: snapshots.append(json.loads(data)))
        agent = new_agent("测试", REFLECTION)

        def respond(request):
            usage = {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9}
            body = json.loads(request.content)
            if not body["stream"]:
                msg = {"role": "assistant", "content": "private"}
                return httpx.Response(200, json={"choices": [{"message": msg}], "usage": usage})
            self.assertTrue(body["stream_options"]["include_usage"])
            frames = [
                {"choices": [{"delta": {"content": "ok"}}]},
                {"choices": [], "usage": usage},
            ]
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                text="".join("data: " + json.dumps(f) + chr(10) * 2 for f in frames) + "data: [DONE]",
            )

        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        with patch("agent_studio.runtime.httpx.AsyncClient", return_value=client):
            result = await Runtime(agent, CFG, [], bus).run([], "private")
        self.assertEqual(result, "ok")
        trace = snapshots[-1]
        self.assertEqual(summary(trace, False), ("27", "输入 21  ·  输出 6"))
        self.assertEqual(len(trace["steps"]), 3)
        self.assertTrue(all(s["duration"] >= 0 for s in trace["steps"]))
        self.assertNotIn("private", str(snapshots))
        retained = [
            {"role": "system", "content": agent["prompt"]},
            {"role": "user", "content": "private"},
            {"role": "assistant", "content": "ok"},
        ]
        self.assertEqual(current_context(trace)[0], tokens(retained) + tokens([]))
        self.assertEqual(aggregate([{"trace": trace}])["peak"], 7)

    def test_context_sources(self):
        trace = {
            "steps": [{"kind": "model", "input": 9000}, {"kind": "model"}],
            "context": {"samples": [{"step": 2, "used": 400}]},
        }
        self.assertEqual(current_context(trace)[0], 400)
        trace["steps"][1]["input"] = 450
        self.assertEqual(current_context(trace)[0], 450)
        trace["context"]["pending"] = 120
        self.assertEqual(current_context(trace)[0], 570)
        trace["context"]["retained"] = 95
        self.assertEqual(current_context(trace)[0], 95)
        combined = aggregate([{"trace": trace}])
        self.assertEqual(combined["peak"], 450)
        self.assertFalse(combined["estimated"])

    async def test_rejected_stream_option(self):
        requests = []

        def respond(request):
            body = json.loads(request.content)
            requests.append("stream_options" in body)
            if requests[-1]:
                return httpx.Response(400, text="unsupported stream_options")
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            model = ChatModel(CFG, client)
            for _ in range(2):
                await model.ask([], token=lambda text: None)
                self.assertIsNone(model.usage)
        self.assertEqual(requests, [True, False, False])

    async def test_timeout_cancel_and_failure(self):
        for error, status in [
            (TimeoutError, "已超时"),
            (asyncio.CancelledError, "已停止"),
            (ValueError, "运行失败"),
        ]:
            engine = Runtime(new_agent("测试", REACT), CFG, [], EventBus(), controller=RunController())
            with (
                patch("agent_studio.runtime.ChatModel.ask", side_effect=error),
                self.assertRaises(error),
            ):
                await engine.run([], "test")
            self.assertEqual(engine.trace.steps[-1]["status"], status)
            self.assertIn("duration", engine.trace.steps[-1])

    def test_pause_clock(self):
        trace = RunTrace(EventBus())
        with patch("agent_studio.run_trace.time.monotonic", return_value=1) as now:
            trace.transition(RunState.RUNNING)
            trace.begin("model", "生成回答")
            now.return_value = 2
            trace.transition(RunState.PAUSED)
            now.return_value = 22
            self.assertEqual(trace.elapsed(), 1000)
            trace.transition(RunState.RUNNING)
            now.return_value = 23
            trace.transition(RunState.COMPLETED)
            self.assertEqual(trace.steps[0]["duration"], 2000)

    def test_missing_and_partial(self):
        calls = [{"kind": "model", "status": "已完成"}]
        trace = {"steps": calls}
        self.assertEqual(summary(trace, False)[0], "—")
        calls.append({"kind": "model", "status": "已完成", "total": 44})
        self.assertEqual(summary(trace, False), ("44", "部分用量 · 已统计 1/2 次"))
        self.assertEqual(usage_counts({"prompt_tokens": 3, "completion_tokens": 4})["total"], 7)
        self.assertEqual(usage_counts({"total_tokens": -1}), {})
        self.assertNotIn("旧日志", timeline({"log": ["旧日志"]}))

    def test_combined_trace(self):
        samples = [{"step": 1, "used": 100}, {"step": 2, "used": 160}, {"step": 0, "used": 999}]
        turn = {
            "trace": {
                "steps": [{"kind": "model", "total": 300, "status": "已完成"}],
                "elapsed": 1575,
                "context": {"samples": samples},
            }
        }
        combined = aggregate([turn, turn, {"offline": True, "trace": {"steps": [], "elapsed": 50}}, {}])
        self.assertEqual(combined["elapsed"], 3200)
        self.assertEqual(summary(combined, False)[0], "600")
        self.assertEqual(combined["by_turn"], [(1, 160, False), (2, 160, False)])
        self.assertEqual(combined["peak"], 160)
        self.assertEqual(combined["missing_context"], 1)
        self.assertEqual(combined["missing_time"], 1)
