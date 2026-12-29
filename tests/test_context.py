import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from agent_studio.context import FIELDS, Context, session_history, tokens
from agent_studio.desktop import new_agent
from agent_studio.event_bus import EventBus, EventType
from agent_studio.mcp_tools import alias
from agent_studio.runtime import REACT, Runtime
from agent_studio.storage import SessionStore
from agent_studio.trace_view import context_view


def history(n, width):
    return [
        msg
        for i in range(n)
        for msg in [
            {"role": "user", "content": str(i) + "目标"},
            {"role": "assistant", "content": "字" * width},
        ]
    ]


class ContextTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.store = SessionStore(self.root, "a" * 32, "b" * 32, ["secret"])
        self.bus = EventBus()
        self.events = {}
        self.bus.subscribe(None, lambda k, v: self.events.update({k: v}))
        self.rt = Runtime(
            {**new_agent("test", REACT), "context_k": 32}, {"code": "custom"}, ["clock"], self.bus
        )
        self.summary = json.dumps({k: ["进展"] for k in FIELDS})
        self.rt.request_summary = AsyncMock(return_value={"content": self.summary})
        self.messages = [{"role": "system", "content": "约束"}, {"role": "user", "content": "当前问题"}]

    async def test_interrupted_history_and_legacy_offsets(self):
        turns = [
            {"query": status, "answer": "partial-private", "error": "private-error", "status": status}
            for status in ("已超时", "已停止", "运行失败", "待接续")
        ]
        turns.append({"query": "offline", "answer": "offline", "status": "已完成", "offline": True})
        turns.extend({"query": str(i), "answer": "完成" * 200, "status": "已完成"} for i in range(3))
        messages, indices = session_history(turns, False)
        self.assertEqual(indices, {0, 1, 2})
        self.assertEqual(len(messages), 12)
        self.assertIn("取消", messages[3]["content"])
        for word in ("private", "offline", "待接续"):
            self.assertNotIn(word, str(messages))
        self.assertEqual(len(session_history(turns, True)[0]), 2)
        ctx = Context(self.rt, self.store, messages, "q", indices)
        old = self.store.put("summary", {"until": 1, "last": 3, "summary": {"facts": ["old"]}})
        await ctx.load(old, None)
        self.assertEqual(ctx.until, 0)
        await ctx.periodic("q", "a")
        self.rt.request_summary.assert_not_awaited()
        await ctx.periodic("q2", "a2")
        self.rt.request_summary.assert_awaited_once()
        restored = Context(self.rt, self.store, ctx.history, "next", indices)
        await restored.load(json.loads(self.events[EventType.SUMMARY]), None)
        self.assertEqual(restored.until, 5)

    def test_legacy_model_limit_ignored(self):
        self.rt.cfg["context_k"] = 32
        self.rt.agent["context_k"] = 256
        ctx = Context(self.rt, self.store, [], "q")
        self.assertEqual(ctx.limit, 256 * 1024)
        self.assertEqual(ctx.task_limit, ctx.limit * 10)

    async def test_periodic_and_restore(self):
        ctx = Context(self.rt, self.store, history(4, 500), "q")
        await ctx.periodic("q", "a")
        ref = json.loads(self.events[EventType.SUMMARY])
        self.assertEqual(ctx.until, 2)
        restored = Context(self.rt, self.store, ctx.history, "new")
        await restored.load(ref, None)
        built = await restored.build(self.messages, [], 0)
        self.assertEqual(len(built), 9)
        self.assertNotIn("0目标", str(built))
        self.assertIn("2目标", str(built))
        self.assertIn("进展", str(built))
        self.assertEqual(len(ctx.history), 10)

    async def test_high_water_and_failure(self):
        self.rt.request_summary.return_value = {"content": "broken"}
        ctx = Context(self.rt, self.store, history(9, 3400), "q")
        built = await ctx.build(self.messages, [], 0)
        self.assertLess(tokens(built), ctx.limit * 0.61)
        self.assertIn("8目标", str(built))
        self.assertEqual(ctx.until, 0)
        self.assertEqual(len(ctx.history), 18)
        self.assertNotIn(EventType.SUMMARY, self.events)
        self.assertEqual(built[-1], self.messages[-1])
        self.assertEqual(built[0], self.messages[0])

    async def test_high_water_summary(self):
        ctx = Context(self.rt, self.store, history(7, 4200), "q")
        built = await ctx.build(self.messages, [], 0)
        self.assertIn("进展", str(built))
        self.assertIn("6目标", str(built))
        self.assertNotIn("0目标", str(built))

    async def test_files_caps_and_revocation(self):
        ctx = Context(self.rt, self.store, [], "q")
        out = json.loads(await ctx.offload("clock", "字" * 4200 + "secret" + "字" * 2000))
        raw = json.dumps({"result_id": out["result_id"], "offset": 4200})
        page = json.loads(await ctx.read(raw))
        self.assertNotIn("secret", page["text"])
        self.assertIn("已隐藏", page["text"])
        self.assertNotIn("secret", next(self.root.rglob("*.json")).read_text("utf8"))
        self.assertIn("工具错误", await ctx.read('{"result_id":"../test"}'))
        self.rt.allowed.clear()
        self.assertIn("工具错误", await ctx.read(raw))
        with self.assertRaises(ValueError):
            self.store.directory("../bad")
        self.assertEqual(len(await ctx.offload("clock", "ok")), 2)

    async def test_invalid_checkpoint_and_failure(self):
        ctx = Context(self.rt, self.store, [], "q")
        with patch.object(self.store, "put", side_effect=OSError):
            with self.assertRaisesRegex(ValueError, "写入失败"):
                await ctx.checkpoint()
        self.assertNotIn(EventType.CHECKPOINT, self.events)
        await ctx.checkpoint()
        ref = json.loads(self.events[EventType.CHECKPOINT])
        next(self.root.rglob("*.json")).write_text("{}", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "检查点"):
            await ctx.load(None, ref)

    async def test_mcp_read_beyond_original_limit(self):
        tool = {"name": "long", "schema": {"type": "object"}, "description": "long"}
        server = {"id": "m", "name": "mock", "enabled": True, "tools": [tool]}
        key = alias(server, tool)
        agent = new_agent("test", REACT)
        agent["tools"] = [key]
        rt = Runtime(
            agent,
            {"code": "custom", "model": "test", "url": "http://localhost/v1", "key": ""},
            [],
            self.bus,
            [server],
        )
        response = SimpleNamespace(
            content=[SimpleNamespace(type="text", text="字" * 22000 + "尾部")], isError=False
        )
        rt.external.sessions["m"] = (
            SimpleNamespace(call_tool=AsyncMock(return_value=response)),
            {"long": tool},
        )

        async def ask(model, messages, tools, token):
            model.usage = {"total_tokens": 12}
            if messages[-1]["role"] == "user":
                name, args = key, {}
            elif messages[-1]["tool_call_id"] == key:
                self.assertLess(len(messages[-1]["content"]), 1000)
                name = "read_tool_result"
                self.assertEqual(tools[-1]["function"]["name"], name)
                args = {"offset": 22000, "result_id": json.loads(messages[-1]["content"])["result_id"]}
            else:
                return {"role": "assistant", "content": json.loads(messages[-1]["content"])["text"]}
            return {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": name, "function": {"name": name, "arguments": json.dumps(args)}}],
            }

        with patch("agent_studio.models.ChatModel.ask", ask):
            self.assertEqual(await rt.run([], "read", store=self.store), "尾部")
        self.assertEqual(rt.ctx.spent, 36)
        trace = json.loads(self.events[EventType.TRACE])
        data = trace["context"]
        self.assertEqual((data["offloads"], data["reads"], data["spent"]), (1, 1, 36))
        self.assertGreater(data["bytes"], 22000)
        self.assertEqual(len(data["samples"]), 3)
        self.assertNotIn("pending", data)
        self.assertLess(data["retained"], data["samples"][-1]["used"])
        self.assertNotIn("尾部", str(data))
        self.assertNotIn("result_id", str(data))
        for sample in data["samples"]:
            self.assertEqual(sum(sample["parts"].values()), sample["used"])
            self.assertEqual(trace["steps"][sample["step"] - 1]["kind"], "model")
        self.assertNotIn("工具结果", context_view({"trace": trace}, 0))
        self.assertIn("工具结果", context_view({"trace": trace}))

    async def test_monitor_redaction_and_missing_usage(self):
        ctx = Context(self.rt, self.store, history(7, 4200), "q")
        await ctx.build(self.messages, [], 0)
        item = ctx.stats["samples"][0]
        self.assertLess(item["used"], item["before"])
        self.assertGreater(item["new"], 0)
        self.assertNotIn("当前问题", str(ctx.stats))
        self.assertNotIn("进展", str(ctx.stats))
        turn = {"status": "已完成", "trace": {"steps": [], "context": ctx.stats}}
        self.assertIn("本次压缩", context_view(turn))
        self.assertNotIn("任务预算", context_view(turn))
        self.assertIn("未记录", context_view({"trace": {"steps": []}}))
        with self.assertRaises(ValueError):
            await ctx.build([self.messages[0], {"role": "user", "content": "字" * 33000}], [], 0)
        self.assertIn("超出容量", context_view(turn))

    async def test_tool_group_eviction_retains_latest_pair(self):
        ctx = Context(self.rt, self.store, [], "q")
        messages = self.messages.copy()
        for i in range(35):
            messages.extend(
                [
                    {"role": "assistant", "tool_calls": [{"id": str(i)}]},
                    {"role": "tool", "tool_call_id": str(i), "content": str(i) + "字" * 890},
                ]
            )
        assembled = await ctx.build(messages, [], self.rt.remaining)
        self.assertLess(tokens(assembled), ctx.limit * 0.61)
        self.assertEqual(assembled[-1]["tool_call_id"], "34")
        self.assertEqual(
            [m["tool_calls"][0]["id"] for m in assembled if "tool_calls" in m],
            [m["tool_call_id"] for m in assembled if m["role"] == "tool"],
        )
