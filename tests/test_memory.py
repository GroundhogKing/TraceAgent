import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPushButton

from agent_studio.desktop import Window, new_agent
from agent_studio.event_bus import EventBus, EventType
from agent_studio.memory import KINDS, MemoryStore, validate
from agent_studio.memory_jobs import process_batch
from agent_studio.runtime import REACT, Runtime
from agent_studio.state_machine import RunController
from agent_studio.storage import SessionStore
from tests.test_strategies import CONFIG

FACT = {"subject": "测试项目", "predicate": "使用", "object": "桌面开发框架"}
PREF = {"subject": "用户", "key": "语言", "value": "简体中文"}


def record(kind="fact", text="测试项目使用桌面开发框架。"):
    return {
        "type": kind,
        "content": text,
        "keywords": ["示例检索词"],
        "importance": 0.8,
        "confidence": 0.9,
    }


def payload(*items):
    return json.dumps({"memories": list(items)}, ensure_ascii=False)


class MemoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / "memory.db"
        self.agent = dict(new_agent("测试助手", REACT), memory_read=True, memory_extract=True)
        self.memory = MemoryStore(self.db, secrets=["sensitive-value"])
        self.store = SessionStore(self.root, "a" * 32, "b" * 32)

    def test_global_migration(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute(
                "CREATE TABLE memories(id,kind,fields,agent,workspace,status,pinned,source,updated)"
            )
            for uid, agent, workspace, fields, status in [
                ("private", "x", "path", PREF, "active"),
                ("shared", "", "", PREF, "active"),
                ("other", "", "path", FACT, "active"),
                ("old", "x", "", dict(FACT, subject="历史"), "archived"),
            ]:
                db.execute(
                    "INSERT INTO memories VALUES(?,?,?,?,?,?,0,'','')",
                    (
                        uid,
                        "preference" if fields == PREF else "fact",
                        json.dumps(fields, ensure_ascii=False),
                        agent,
                        workspace,
                        status,
                    ),
                )
        entries = self.memory.entries()
        self.assertEqual(
            {r["id"]: r["status"] for r in entries},
            {"shared": "active", "other": "pending", "old": "archived"},
        )
        self.assertEqual([r["id"] for r in MemoryStore(self.db).entries(active=True)], ["shared"])
        self.assertFalse({"workspace", "agent", "scope"} & entries[0].keys())

    def save(self, *items, task="first"):
        return self.memory.save_extracted(payload(*items), task, session_id="session", agent_id="agent")

    def fill(self, count):
        for offset in range(0, count, 10):
            self.save(
                *(record("fact", f"基准记忆{i}") for i in range(offset, min(count, offset + 10))),
                task=f"batch{offset}",
            )

    def test_limit_batch_and_reconfirmation(self):
        self.fill(100)
        self.assertEqual(len(self.memory.entries()), 100)
        stats = {}
        low = dict(record("fact", "价值稍低"), importance=0.76)
        high = dict(record("preference", "重要偏好"), importance=1)
        plans = [("ADD", x, None) for x in (low, high)]
        self.assertEqual(self.memory.apply(plans, "extra", "s", "a", batch=True, stats=stats), 1)
        self.assertEqual(stats["memories_forgotten"], 2)
        self.assertEqual(self.memory.apply(plans, "extra", "s", "a", batch=True), 0)
        active = MemoryStore(self.db).entries(active=True)
        self.assertEqual(len(active), 100)
        self.assertIn(high["content"], [x["content"] for x in active])
        forgotten = {r["content"]: r["id"] for r in self.memory.entries() if r["status"] == "forgotten"}
        self.assertEqual(set(forgotten), {"价值稍低", "基准记忆0"})
        self.assertFalse(self.memory.entries(active=True, ids=list(forgotten.values())))
        self.assertEqual(self.save(low, task="again"), 1)
        revived = self.memory.entries(active=True, ids=[forgotten["价值稍低"]])
        self.assertEqual(revived[0]["confirmation_count"], 2)
        self.assertEqual(len(self.memory.entries(active=True)), 100)

    def test_retention_factors_and_frequency_window(self):
        self.fill(95)
        low = dict(record("fact", "最低"), importance=0.7, confidence=0.7)
        candidates = [
            dict(low, content="高重要度", importance=0.8),
            dict(low, content="高可信度", confidence=0.8),
            dict(low, content="主动使用"),
            dict(low, content="重复确认"),
            low,
        ]
        self.save(*candidates, task="compete")
        self.save(candidates[3], task="confirm")
        ids = {x["content"]: x["id"] for x in self.memory.entries()}
        self.memory.record_access([ids["主动使用"], ids["最低"]], searched=[ids["主动使用"]] * 2)
        with closing(self.memory.connect()) as db, db:
            self.assertEqual(db.execute("SELECT SUM(uses) FROM memory_daily_usage").fetchone()[0], 1)
            db.execute(
                "INSERT INTO memory_daily_usage VALUES(?,date('now','-30 days'),100)", (ids["最低"],)
            )
        self.save(record("rule", "新要求"), task="overflow")
        self.assertEqual(
            [x["content"] for x in self.memory.entries() if x["status"] == "forgotten"], ["最低"]
        )

    def test_v3_overflow_migration(self):
        self.fill(100)
        with closing(self.memory.connect()) as db, db:
            db.execute("DROP TABLE memory_daily_usage")
            db.execute("PRAGMA user_version=3")
            db.execute("""INSERT INTO memories(id,type,content,keywords,importance,confidence,status,updated_at,access_count)
                VALUES('legacy','fact','历史低分','[]',0.1,0.1,'active','2025-01-01',999)""")
        self.assertEqual(len(self.memory.entries(active=True)), 100)
        self.assertEqual(self.memory.entries(ids=["legacy"])[0]["status"], "forgotten")

    def test_v1_migration(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("PRAGMA user_version=1")
            db.execute("CREATE TABLE memories(id,kind,fields,status,pinned,source,updated)")
            db.execute(
                "INSERT INTO memories VALUES('uid','preference',?,'active',1,'old-task','2025-01-01')",
                (json.dumps(PREF),),
            )
        old = self.memory.entries()[0]
        self.assertEqual(old["content"], "用户的语言为简体中文。")
        self.assertEqual(old["updated_at"], "2025-01-01")
        self.assertIsNone(old["created_at"])
        self.assertEqual(old["pinned"], 1)
        self.assertEqual(MemoryStore(self.db).entries(), [old])
        with closing(self.memory.connect()) as db:
            self.assertEqual(
                db.execute("SELECT source_task_id FROM memory_sources").fetchone()[0], "old-task"
            )

    def test_invalid_migration_rolls_back(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("PRAGMA user_version=1")
            db.execute("CREATE TABLE memories(id,kind,fields,status,pinned,source,updated)")
            db.execute("INSERT INTO memories VALUES('bad','fact','{}','active',0,'','')")
        with self.assertRaises(ValueError):
            self.memory.entries()
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT fields FROM memories").fetchone()[0], "{}")
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)

    def test_validation(self):
        for changes in (
            {"content": " "},
            {"source": "fake"},
            {"type": "unknown"},
            {"importance": True},
            {"confidence": 1.1},
            {"importance": float("nan")},
            {"keywords": "词"},
            {"keywords": ["sensitive-value"]},
            {"content": "密钥=123"},
        ):
            with self.assertRaises(ValueError):
                validate(dict(record(), **changes), self.memory.secrets)
        self.assertEqual(self.save(record(), dict(record(), source_task_id="fake")), 1)
        self.assertEqual(len(self.memory.keyword_matches("示例检索词")), 1)
        self.assertFalse(self.memory.keyword_matches("无关"))
        self.assertEqual(self.memory.entries()[0]["access_count"], 0)

    def test_automatic_write(self):
        self.assertEqual(self.save(record(), record(), record()), 1)
        self.assertEqual(self.save(record()), 0)
        self.assertEqual(self.memory.entries()[0]["confirmation_count"], 1)
        self.assertEqual(self.save(dict(record(), keywords=["新词"]), task="second"), 0)
        item = self.memory.entries()[0]
        self.assertEqual(item["confirmation_count"], 2)
        self.assertEqual(item["version"], 2)
        self.assertIn("新词", item["keywords"])
        self.assertEqual(item["status"], "active")
        self.assertTrue(item["created_at"])
        self.assertEqual(self.save(), 0)

    async def test_denied_and_full_context(self):
        self.save(record("preference", "用户喜欢简体中文。"))
        for agent, query in (
            (dict(self.agent, memory_read=False), "你好"),
            (dict(self.agent, context_k=32), "测" * 26500),
        ):
            rt = Runtime(dict(agent, memory_extract=False), CONFIG, [], EventBus())
            with patch("agent_studio.runtime.ChatModel.ask", return_value={"content": "完成"}) as ask:
                await rt.run([], query, store=self.store, memory=self.memory)
                self.assertNotIn("简体中文", str(ask.await_args_list))
                self.assertEqual(rt.ctx.stats["samples"][0]["memories"], 0)

        self.assertEqual(self.memory.entries()[0]["access_count"], 0)

    def test_bm25_recall(self):
        self.save(record("experience", "重要信息"), dict(record("fact", "普通信息"), importance=0.1))
        self.assertEqual(list(self.memory.keyword_matches("重要信息")), ["重要信息", "普通信息"])

    async def test_roundtrip(self):
        seen = []
        traces = []
        bus = EventBus()
        bus.subscribe(EventType.TRACE, lambda k, v: traces.append(v))

        async def ask(model, messages, tools=None, token=None):
            seen.append(json.dumps(messages, ensure_ascii=False))
            model.usage = {"total_tokens": 42}
            if len(seen) == 2:
                return {"content": payload(record("preference", "用户喜欢简体中文。"))}
            return {"content": "回答"}

        with patch("agent_studio.runtime.ChatModel.ask", ask):
            self.save(record())
            rt = Runtime(self.agent, CONFIG, [], bus)
            await rt.run([], "测试项目", store=self.store, memory=self.memory)
            self.assertEqual(rt.ctx.spent, 42)
            self.assertEqual(len(seen), 1)
            await process_batch(
                EventBus(),
                RunController(),
                self.memory,
                self.store.session_id,
                self.agent,
                CONFIG,
                [{"id": self.store.task_id, "query": "记住语言偏好", "answer": "回答"}],
                lambda: False,
            )
            self.assertIn("桌面开发框架", seen[0])
            self.assertNotIn("桌面开发框架", seen[1])
            self.assertTrue(self.memory.completed(self.store.task_id))
            self.assertIn("memory", rt.ctx.stats["samples"][0]["parts"])
            self.assertNotIn("桌面开发框架", str(traces))
            self.assertNotIn("示例检索词", seen[0])
            self.assertNotIn("importance", seen[0])
            with closing(self.memory.connect()) as db:
                source = db.execute(
                    "SELECT * FROM memory_sources WHERE source_task_id=?", (self.store.task_id,)
                ).fetchone()
                self.assertEqual(source["source_session_id"], self.store.session_id)
                self.assertEqual(source["source_agent_id"], self.agent["id"])
            reopened = MemoryStore(self.db)
            rt = Runtime(dict(self.agent, id="other", memory_extract=False), CONFIG, [], bus)
            await rt.run(
                [],
                "简体中文",
                store=SessionStore(self.root / "other", "c" * 32, "d" * 32),
                memory=reopened,
            )
            self.assertIn("简体中文", seen[-1])
            self.assertEqual(len(seen), 3)
            for entry in reopened.entries():
                self.assertEqual(entry["access_count"], 2 if entry["type"] == "fact" else 1)
                self.assertTrue(entry["last_accessed_at"])

    async def test_offline_limits_and_bad_response(self):
        self.save(record("preference", "用户喜欢简体中文。"))
        with patch.object(self.memory, "entries") as recall:
            await Runtime(self.agent, dict(CONFIG, code="offline"), [], EventBus()).run(
                [], "测试", memory=self.memory
            )
            recall.assert_not_called()
        for limit in (1, 4):
            rt = Runtime(dict(self.agent, limit=limit, memory_read=False), CONFIG, [], EventBus())
            with patch("agent_studio.runtime.ChatModel.ask", return_value={"content": "回答"}) as ask:
                self.assertEqual(await rt.run([], "测试", store=self.store, memory=self.memory), "回答")
                self.assertEqual(ask.await_count, 1)
                self.assertNotIn("简体中文", str(ask.await_args_list))
        self.assertEqual(len(self.memory.entries()), 1)


class MemoryUITests(unittest.TestCase):
    def test_read_only_list(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as root:
            w = Window(root)
            w.navigate(4)
            m = w.memory_page
            self.assertFalse(m.items)
            self.assertIn("记忆管理", w.nav[4].text())
            for n, kind in enumerate(KINDS):
                m.store.save_extracted(
                    payload(record(kind, f"这是一条测试记忆{n}。")),
                    "task",
                    session_id="session",
                    agent_id="agent",
                )
            m.load()
            self.assertEqual(len(m.items), 5)
            self.assertEqual(w.stack.widget(4).findChildren(QLineEdit), [m.search])
            self.assertEqual({w.text() for w in m.area.widget().findChildren(QLabel)}, set(m.items))
            m.search.setText("示例检索词")
            self.assertFalse(m.area.widget().findChildren(QLabel, "memoryText"))
            m.search.setText("记忆2")
            self.assertEqual(
                [w.text() for w in m.area.widget().findChildren(QLabel, "memoryText")],
                ["这是一条测试记忆2。"],
            )
            self.assertEqual(len(m.store.entries(active=True)), 5)
            self.assertFalse(m.area.widget().findChildren(QPushButton))
            w.close()
            restored = Window(root)
            restored.navigate(4)
            self.assertEqual(len(restored.memory_page.items), 5)
            self.assertEqual(
                len(restored.memory_page.area.widget().findChildren(QLabel, "memoryText")), 5
            )
            restored.close()
            app.processEvents()
