import json
import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from agent_studio.desktop import Window, new_agent
from agent_studio.event_bus import EventBus
from agent_studio.runtime import PLAN, REACT, REFLECTION, Runtime
from agent_studio.skill_view import Editor
from agent_studio.skills import Library, parse
from agent_studio.storage import SessionStore
from agent_studio.trace_view import overview, timeline
from tests.test_strategies import CONFIG

SOURCE = """---
name: example
description: 使用示例技能
metadata:
  display_name: 示例
---
正文标记
"""


class LibraryTests(unittest.TestCase):
    def test_legacy_metadata(self):
        import hashlib

        legacy = SOURCE.replace("\n---\n", '\n  version: "1.0.0"\n---\n')
        item = parse(legacy)
        self.assertFalse(hasattr(item, "version"))
        self.assertNotIn("version:", item.source)
        self.assertTrue(parse(SOURCE).matches_digest(hashlib.sha256(legacy.encode()).hexdigest()))
        self.assertIn("version: 2", parse(legacy + "version: 2").body)

    def test_files(self):
        with TemporaryDirectory() as root:
            lib = Library(root)
            item = lib.write(SOURCE)
            self.assertEqual(Library(root).items["example"], item)
            for bad in (
                "---",
                SOURCE.replace("example", "../evil"),
                SOURCE.replace("example", "con"),
                SOURCE + "字" * 12000,
            ):
                with self.assertRaises(ValueError):
                    parse(bad)
            with self.assertRaises(ValueError):
                lib.write(SOURCE)
            updated = lib.write(SOURCE + "更新", item)
            with self.assertRaises(ValueError):
                lib.remove(item)
            lib.remove(updated)
            self.assertEqual(lib.items, {})

    def test_ui(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as root:
            w = Window(root)
            try:
                w.setAttribute(Qt.WA_DontShowOnScreen)
                w.resize(990, 640)
                w.show()
                w.navigate(5)
                self.assertFalse(w.skill_page.selected)
                editor = Editor(w, None)
                self.assertNotIn("version:", editor.source.toPlainText())
                editor.source.setPlainText(SOURCE)
                editor.submit()
                w.skill_page.reload()
                self.assertIn("正文标记", w.skill_page.preview.toPlainText())
                w.skill_page.search.setText("无匹配")
                self.assertFalse(w.skill_page.selected)
                w.state["agents"].append(new_agent("空权限", REACT))
                w.refresh_agents()
                w.active_model = CONFIG
                w.navigate(0)
                w.render()
                app.processEvents()
                w.input.setFocus()
                w.input.setPlainText("/")
                self.assertTrue(w.skill_picker.list.isVisible())
                QTest.keyClick(w.input, Qt.Key_Escape)
                self.assertFalse(w.skill_picker.list.isVisible())
                w.input.setPlainText("/ex")
                QTest.keyClick(w.input, Qt.Key_Return)
                self.assertEqual(w.input.toPlainText(), "/示例 ")
                self.assertNotIn("skills", w.state["agents"][0])
            finally:
                w.close()


class SkillRuntimeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.library = Library(self.root)
        self.skill = self.library.write(SOURCE)
        self.store = SessionStore(self.root, "a" * 32, "b" * 32)

    async def run_case(self, strategy, answers, query="问题", enabled=("clock",), **opts):
        self.seen = []
        self.rt = Runtime(new_agent("a", strategy), CONFIG, enabled, EventBus())
        replies = iter(answers)

        async def ask(model, messages, tools=None, token=None):
            self.seen.append((messages, tools))
            response = next(replies)
            if isinstance(response, list):
                return {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": str(i),
                            "function": {"name": "load_skill", "arguments": json.dumps({"name": k})},
                        }
                        for i, k in enumerate(response)
                    ],
                }
            return {"role": "assistant", "content": response}

        with patch("agent_studio.runtime.ChatModel.ask", ask):
            self.assertEqual(
                await self.rt.run([], query, skill_root=self.root, store=self.store, **opts), "完成"
            )

    async def test_auto_and_trace(self):
        for strategy, replies in (
            (REACT, [["example", "example"], "完成"]),
            (REFLECTION, [["example"], "草稿", "复核", "完成"]),
            (PLAN, ['{"skills":["example"],"steps":["执行"]}', "执行", "完成"]),
        ):
            await self.run_case(strategy, replies)
            first = self.seen[0][0][0]["content"]
            self.assertIn("使用示例技能", first)
            self.assertNotIn("正文标记", first)
            for msgs, _ in self.seen[1:]:
                self.assertEqual(msgs[0]["content"].count("正文标记"), 1)
            steps = self.rt.trace.steps
            self.assertEqual(sum(s["kind"] == "skill" for s in steps), 1)
            stats = self.rt.trace.context
            self.assertIn("skill_catalog", stats["samples"][0]["parts"])
            self.assertIn("skills", stats["samples"][-1]["parts"])
            trace = {"steps": steps, "context": stats}
            self.assertNotIn("正文标记", json.dumps(trace, ensure_ascii=False))
            turn = {"trace": trace, "status": "已完成"}
            self.assertIn("示例", overview(turn))
            step = next(s for s in steps if s["kind"] == "skill")
            self.assertNotIn("version", step)
            step["version"] = "1.2"
            self.assertNotIn("v1.2", timeline(turn))
            self.assertIn("示例", timeline(turn))

    async def test_manual_and_resume(self):
        await self.run_case(REACT, ["完成"], "/示例 你好", enabled=[])
        msgs, tools = self.seen[0]
        self.assertFalse(tools)
        self.assertEqual(msgs[-1]["content"], "你好")
        self.assertIn("正文标记", msgs[0]["content"])
        events = []
        self.rt.bus.subscribe(None, lambda k, v: events.append((k, v)))
        await self.rt.ctx.checkpoint()
        ref = json.loads(events[-1][1])
        saved = self.store.get("checkpoint", ref)
        self.assertNotIn("正文标记", str(saved))
        await self.run_case(REACT, ["完成"], resume=ref)
        self.assertIn("正文标记", self.seen[0][0][0]["content"])
        self.library.write(SOURCE + "改动", self.skill)
        with self.assertRaisesRegex(ValueError, "已变更"):
            await self.run_case(REACT, [], resume=ref)

    async def test_plain_and_no_match(self):
        await self.run_case(REACT, ["@skills example", "完成"], enabled=[])
        self.assertTrue(all(not t for _, t in self.seen))
        self.assertIn("正文标记", self.seen[-1][0][0]["content"])
        await self.run_case(REACT, ["完成"])
        self.assertFalse(self.rt.skills.loaded)
        await self.run_case(REACT, [["../evil"], "完成"])
        self.assertIn("工具错误", self.seen[-1][0][-1]["content"])
        self.assertFalse(self.rt.skills.loaded)

    async def test_bundled_and_offline(self):
        source = Path(__file__).resolve().parents[1] / "skills"
        names = ["code-review", "project-planning", "prompt-optimizer", "memory-consolidation"]
        for name in names:
            shutil.copytree(source / name, self.root / "skills" / name)
            await self.run_case(REACT, ["完成"], f"/{name} 任务", enabled=[])
            self.assertEqual(list(self.rt.skills.loaded), [name])
            self.assertFalse(self.rt.memory)
        rt = Runtime(
            new_agent("offline", REACT),
            {"code": "offline", "model": "test", "stream": False},
            ["calculator"],
            EventBus(),
        )
        with patch("agent_studio.runtime.Library", side_effect=AssertionError):
            await rt.run([], "计算 1+2", skill_root=self.root)
        self.assertFalse(rt.skills.loaded)
