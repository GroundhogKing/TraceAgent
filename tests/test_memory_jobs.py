import asyncio
import json
import time
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from PySide6.QtWidgets import QApplication

from agent_studio.desktop import Window, new_agent
from agent_studio.event_bus import EventBus, EventType
from agent_studio.memory import MemoryStore
from agent_studio.memory_jobs import binding, mark_turn, next_batch, process_batch
from agent_studio.memory_search import Retriever
from agent_studio.run_trace import RunTrace
from agent_studio.runtime import PLAN, REACT, REFLECTION, Runtime
from agent_studio.state_machine import RunController, RunState
from tests.test_memory import payload, record
from tests.test_strategies import CONFIG


def search_call(i=0, query="示例检索词"):
    return {
        "id": f"lookup-{i}",
        "type": "function",
        "function": {"name": "search_memory", "arguments": json.dumps({"query": query})},
    }


def turn(num, query="普通问题", **extra):
    t = {"id": str(num), "query": query, "answer": "普通回答", "status": "已完成", **extra}
    mark_turn(t, CONFIG, [])
    return t


class MemoryJobTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = MemoryStore(Path(folder.name) / "test.db")
        self.agent = dict(new_agent("test", REACT), memory_read=True, memory_extract=True)

    def test_triggers(self):
        cfg = binding(CONFIG)
        turns = [turn(i) for i in range(9)]
        turns.extend(
            [
                turn(12, offline=True),
                turn(13, status="已停止"),
                turn(14, parent="other"),
                turn(15, "不要记住我的信息"),
                turn(16, "记住密码=abc"),
            ]
        )
        self.assertFalse(next_batch(turns, cfg))
        self.assertEqual(len(next_batch(turns + [turn(17)], cfg)), 10)
        self.assertFalse(next_batch(turns + [turn(17)], binding(dict(CONFIG, url="https://different"))))
        for text in ("请记住我喜欢中文", "更正一下，项目已改用 Python", "不是蓝色，而是绿色"):
            self.assertEqual(len(next_batch([turn(1), turn(2, text), turn(3)], cfg)), 2)

    async def test_search(self):
        items = [
            {"id": i, "content": ("alpha " if i < 5 else "other ") + str(i), "keywords": []}
            for i in range(9)
        ]
        self.store.connect().close()
        seen = []

        def encode(texts):
            seen.append(texts)
            vectors = np.zeros((len(texts), 1024), dtype=np.float32)
            for i, text in enumerate(texts):
                vectors[i, 0] = 1 if text == "alpha" else int(text[-1]) / 10
            return vectors

        trace = RunTrace(EventBus())
        trace.transition(RunState.RUNNING)
        stats = {}
        r = Retriever(self.store, trace, lambda: asyncio.sleep(0), stats)
        with patch("agent_studio.memory_search.local_model") as load:
            model = load.return_value
            model.encode.side_effect = encode
            load.return_value = ("first", model)
            for _ in range(2):
                hits = await r.search(items, "alpha")
                self.assertEqual([x["id"] for x in hits], [8, 7, 6, 5, 0, 1, 2, 3])
            self.assertEqual(list(map(len, seen)), [1, 8, 1, 1])
            self.assertEqual(seen[-1], ["alpha"])
            load.return_value = ("changed", model)
            await r.search(items, "alpha")
            self.assertEqual(list(map(len, seen[-3:])), [1, 8, 1])
            model.encode.side_effect = ValueError
            self.assertEqual(len(await r.search(items, "alpha")), 4)
            self.assertTrue(stats["embedding_failed"])
        self.assertEqual(len(await r.search(items, "alpha")), 4)
        self.assertTrue(stats["embedding_missing"])

    async def test_local_semantics_without_network(self):
        from agent_studio.memory_search import local_model

        folder = Path(__file__).resolve().parents[1] / "data/models/bge-m3"
        if not (folder / "model_quantized.onnx").exists():
            self.skipTest("需要先安装 BGE-M3")
        trace = RunTrace(EventBus())
        trace.transition(RunState.RUNNING)
        self.store.connect().close()
        stats = {}
        r = Retriever(self.store, trace, lambda: asyncio.sleep(0), stats)
        items = [
            {"content": x, "keywords": []}
            for x in [
                "项目采用关系数据库",
                "周末喜欢游泳",
                "偏好深色界面",
                "用户每天骑车上班",
                "工作日不喝咖啡",
            ]
        ]
        with (
            patch("socket.socket.connect", side_effect=AssertionError("network")),
            patch("agent_studio.memory_search.local_model", side_effect=lambda _: local_model(folder)),
        ):
            for _ in range(2):
                hits = await r.search(items, "夜间模式的配色")
                self.assertEqual(stats["bm25_hits"], 0)
                self.assertEqual(len(hits), 4)
                self.assertEqual(hits[0], items[2])
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM memory_vectors").fetchone()[0], 5)

    async def test_runtime_both_channels(self):

        for n in range(8):
            self.store.save_extracted(
                payload(record("fact", f"示例检索词 {n}")), str(n), session_id="s", agent_id="a"
            )

        for strategy in (REACT, PLAN, REFLECTION):
            events = []
            rt = Runtime(dict(self.agent, strategy=strategy), CONFIG, [], lambda k, v: events.append(v))
            searched = False

            async def ask(model, messages, tools=None, token=None):
                nonlocal searched
                if strategy == PLAN and not tools:
                    return {"role": "assistant", "content": '["查历史"]'}
                if not searched:
                    self.assertIn("search_memory", [x["function"]["name"] for x in tools])
                    self.assertNotIn("示例检索词", str(messages))
                    searched = True
                    return {"role": "assistant", "content": "", "tool_calls": [search_call()]}
                if messages[-1]["role"] == "tool":
                    self.assertEqual(messages[-1]["content"].count("示例检索词"), 8)
                return {"role": "assistant", "content": "ok"}

            with (
                patch("agent_studio.memory_search.local_model") as load,
                patch("agent_studio.models.ChatModel.ask", ask),
            ):
                model = load.return_value
                model.encode.side_effect = lambda texts: np.ones((len(texts), 1024), dtype=np.float32)
                load.return_value = ("demo", model)
                await rt.run([], "查一下之前的决定", memory=self.store, memory_index=[])
                self.assertEqual(model.encode.call_args_list[0].args[0], ["示例检索词"])
            self.assertIn(8, [sample["search_count"] for sample in rt.ctx.stats["samples"]])
            self.assertEqual(rt.ctx.stats["semantic_hits"], 4)
            self.assertEqual(rt.ctx.stats["bm25_hits"], 4)
            self.assertEqual(rt.ctx.spent, 0)
            self.assertIn("搜索全局记忆", [step["name"] for step in rt.trace.steps])
            self.assertNotIn("示例检索词", str(events))
            self.assertNotIn("示例检索词", str(rt.ctx.records))

        with closing(self.store.connect()) as db:
            uses = db.execute("SELECT uses FROM memory_daily_usage").fetchall()
            self.assertEqual([row[0] for row in uses], [3] * 4)

    async def test_session_digest_and_no_search(self):
        self.store.save_extracted(
            payload(record("preference", "喜欢深色主题。"), record("fact", "长内容" * 200)),
            "first",
            session_id="s",
            agent_id="a",
        )
        bus = EventBus()
        indexes = []
        bus.subscribe(EventType.MEMORY_INDEX, lambda k, v: indexes.append(json.loads(v)))
        with (
            patch("agent_studio.memory_search.local_model") as load,
            patch("agent_studio.models.ChatModel.ask", return_value={"content": "ok"}) as ask,
        ):
            await Runtime(self.agent, CONFIG, [], bus).run([], "你好", memory=self.store)
            self.assertIn("喜欢深色主题", str(ask.await_args))
            self.assertIn("可检索主题", str(ask.await_args))
            self.assertNotIn("长内容", str(ask.await_args))
            self.assertNotIn("喜欢深色主题", str(indexes))
            self.store.save_extracted(
                payload(record("fact", "新增事实。")), "second", session_id="s", agent_id="a"
            )
            await Runtime(self.agent, CONFIG, [], bus).run(
                [], "继续", memory=self.store, memory_index=indexes[0]
            )
            self.assertIn("喜欢深色主题", str(ask.await_args))
            self.assertNotIn("新增事实", str(ask.await_args))
            with closing(self.store.connect()) as db, db:
                db.execute("UPDATE memories SET status='conflicted' WHERE type='preference'")
            await Runtime(self.agent, CONFIG, [], bus).run(
                [], "继续", memory=self.store, memory_index=indexes[0]
            )
            self.assertNotIn("喜欢深色主题", str(ask.await_args))
            self.assertEqual(len(indexes), 1)
            load.assert_not_called()
            self.assertEqual(ask.await_count, 3)
            with closing(self.store.connect()) as db:
                self.assertFalse(db.execute("SELECT * FROM memory_daily_usage").fetchall())

    async def test_followup_search_with_reused_call_id(self):
        calls = [
            {"role": "assistant", "tool_calls": [search_call(query=query)]} for query in ("框架", "测试")
        ]
        rt = Runtime(self.agent, CONFIG, [], EventBus())
        with (
            patch(
                "agent_studio.runtime.Retriever.search",
                side_effect=[
                    [{"content": "第一条历史记录", "id": "a"}],
                    [{"content": "第二条历史记录", "id": "b"}],
                ],
            ),
            patch("agent_studio.models.ChatModel.ask", side_effect=[*calls, {"content": "ok"}]) as ask,
        ):
            await rt.run([], "查历史", memory=self.store)
        results = [m["content"] for m in ask.await_args.args[0] if m["role"] == "tool"]
        self.assertIn("第一条历史记录", results[0])
        self.assertIn("第二条历史记录", results[1])
        self.assertEqual(rt.ctx.stats["memory_searches"], 2)

    async def test_search_limits_and_disabled(self):
        for enabled in (True, False):
            rt = Runtime(dict(self.agent, memory_read=enabled), CONFIG, [], EventBus())
            with (
                patch("agent_studio.runtime.Retriever.search", return_value=[]) as search,
                patch(
                    "agent_studio.models.ChatModel.ask",
                    side_effect=[
                        {"role": "assistant", "tool_calls": [search_call(i) for i in range(4)]},
                        {"role": "assistant", "content": "ok"},
                    ],
                ) as ask,
            ):
                await rt.run([], "测试", memory=self.store)
                self.assertEqual(search.await_count, 3 if enabled else 0)
                self.assertNotIn("search_memory", str(ask.await_args.args[1]))
                self.assertIn("工具错误", ask.await_args.args[0][-1]["content"])

    async def test_decisions_and_replay(self):
        self.store.save_extracted(
            payload(record("fact", "项目版本为 1。")), "old", session_id="s", agent_id="a"
        )
        seen = []
        bus = EventBus()
        bus.subscribe(EventType.TRACE, lambda k, data: seen.append(data))
        for action in ("REINFORCE", "MERGE", "UPDATE", "CONFLICT"):
            item = record("fact", "项目版本" + action)

            async def ask(model, messages):
                if "整合器" not in messages[0]["content"]:
                    return {"content": payload(item)}
                key = next(iter(json.loads(messages[1]["content"])[0]["existing"]))
                return {
                    "content": json.dumps(
                        {
                            "decisions": [
                                {"action": action, "target": key, "content": "项目合并后的版本。"}
                            ]
                        }
                    )
                }

            with patch("agent_studio.models.ChatModel.ask", ask):
                await process_batch(
                    bus,
                    RunController(),
                    self.store,
                    "s",
                    self.agent,
                    CONFIG,
                    [turn(action)],
                    lambda: False,
                )
            with patch("agent_studio.models.ChatModel.ask", side_effect=AssertionError("replay")):
                await process_batch(
                    bus,
                    RunController(),
                    self.store,
                    "s",
                    self.agent,
                    CONFIG,
                    [turn(action)],
                    lambda: False,
                )
            if action == "MERGE":
                self.assertEqual(self.store.entries()[0]["content"], "项目合并后的版本。")
            if action == "UPDATE":
                self.assertEqual(self.store.entries()[0]["content"], item["content"])
        self.assertFalse(self.store.entries(active=True))
        self.assertEqual(len(self.store.entries()), 2)
        self.assertNotIn("项目版本", str(seen))
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memory_versions").fetchone()[0], 3)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memory_conflicts").fetchone()[0], 1)

    async def test_invalid_target_and_cancellation(self):
        self.store.save_extracted(payload(record()), "old", session_id="s", agent_id="a")
        replies = [
            {"content": payload(record("fact", "项目新框架。"))},
            {"content": '{"decisions":[{"action":"UPDATE","target":"unknown"}]}'},
        ]
        with (
            patch("agent_studio.models.ChatModel.ask", side_effect=replies),
            self.assertRaises(ValueError),
        ):
            await process_batch(
                EventBus(),
                RunController(),
                self.store,
                "s",
                self.agent,
                CONFIG,
                [turn("new")],
                lambda: False,
            )
        self.assertFalse(self.store.completed("new"))
        with self.assertRaises(asyncio.CancelledError):
            await process_batch(
                EventBus(),
                RunController(),
                self.store,
                "s",
                self.agent,
                CONFIG,
                [turn("new")],
                lambda: True,
            )
        self.assertFalse(self.store.completed("new"))


class QueueTests(unittest.TestCase):
    def test_foreground_returns_before_extraction(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as root:
            w = Window(root)
            w.name.setText("test")
            w.memory_extract.setChecked(True)
            w.save_agent()
            w.active_model = CONFIG.copy()
            w.render()
            import threading

            release = threading.Event()

            async def ask(model, messages, tools=None, token=None):
                if "memories" in messages[0]["content"]:
                    while not release.is_set():
                        await asyncio.sleep(0.01)
                    return {"content": payload(record())}
                return {"content": "完成"}

            def pump():
                app.processEvents()
                time.sleep(0.01)

            with patch("agent_studio.models.ChatModel.ask", ask):
                w.input.setPlainText("请记住我的开发框架")
                w.send()
                deadline = time.monotonic() + 20
                try:
                    while w.worker and time.monotonic() < deadline:
                        pump()
                    self.assertIsNone(w.worker)
                    self.assertTrue(w.submit.isEnabled())
                    self.assertIsNotNone(w.memory_worker)
                    self.assertEqual(w.session["turns"][-1]["answer"], "完成")
                finally:
                    release.set()
                    while (w.worker or w.memory_worker) and time.monotonic() < deadline:
                        pump()
                    w.close()
                self.assertEqual(w.session["turns"][-1]["memory_status"], "已完成")
                self.assertEqual(len(MemoryStore(Path(root) / "data" / "memory.db").entries()), 1)

    def test_background_restart(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as root:
            w = Window(root)
            agent = dict(new_agent("test", REACT), memory_extract=True)
            w.state.update(
                active="custom",
                profiles={"custom": {k: CONFIG[k] for k in ("url", "stream", "model")}},
                agents=[agent],
                sessions=[
                    {
                        "id": "a" * 32,
                        "agent": agent["id"],
                        "title": "test",
                        "turns": [turn(i, name="test", log=[]) for i in range(10)],
                    }
                ],
            )
            w.save()
            w.close()
            seen = []

            async def ask(model, messages):
                seen.append(json.loads(messages[1]["content"]))
                return {"content": payload(record())}

            with patch("agent_studio.models.ChatModel.ask", ask):
                w = Window(root)
                w.schedule_memory()
                self.assertIsNone(w.worker)
                self.assertIsNotNone(w.memory_worker)
                deadline = time.monotonic() + 15
                while w.memory_worker and time.monotonic() < deadline:
                    app.processEvents()
                    time.sleep(0.01)
                self.assertIsNone(w.memory_worker)
                self.assertEqual(len(seen), 1)
                self.assertEqual(len(seen[0]), 10)
                turns = w.state["sessions"][0]["turns"]
                self.assertFalse(any("memory_pending" in t for t in turns))
                self.assertEqual(turns[-1]["memory_status"], "已完成")
                self.assertTrue(turns[-1]["memory_traces"])
                w.close()
