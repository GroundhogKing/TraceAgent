import json
import os
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from agent_studio.desktop import Window, new_agent
from agent_studio.event_bus import EventBus, EventType
from agent_studio.resource_view import ResourceDialog, ResourceEditor
from agent_studio.runtime import PLAN, REACT, REFLECTION, Runtime
from agent_studio.skill_access import LIST, READ
from agent_studio.skill_resources import TEXT_LIMIT, Resources, digest
from agent_studio.skills import Library
from agent_studio.storage import SessionStore
from agent_studio.trace_view import overview, timeline
from tests.test_skills import SOURCE
from tests.test_strategies import CONFIG

REF = "references/topic/guide.md"
ASSET = "assets/example.json"


def setup(case):
    tmp = TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    case.root = Path(tmp.name)
    case.lib = Library(case.root)
    case.item = case.lib.write(SOURCE)
    case.files = Resources(case.lib.root, case.item.name)


class ResourceFiles(unittest.TestCase):
    def setUp(self):
        setup(self)

    def test_bounds_and_edits(self):
        for key in (
            "scripts/run.py",
            "assets/foo.py",
            "references/../../outside.md",
            "assets/x:foo.txt",
            r"assets/\test.md",
            "assets/con.txt",
            "/etc/test.txt",
            "references/.env",
            "references/example.pdf",
        ):
            with self.assertRaises(ValueError):
                self.files.save(key, b"ignored")
        for invalid in (b"\0", b"\xff", b"X" * (TEXT_LIMIT + 1)):
            with self.assertRaises(ValueError):
                self.files.save(REF, invalid)
        self.files.save(REF, b"old")
        with self.assertRaises(ValueError):
            self.files.save(REF, b"new")
        self.files.save(REF, b"new", digest(b"old"))
        with self.assertRaises(ValueError):
            self.files.remove(REF, digest(b"old"))
        self.files.remove(REF, digest(b"new"))
        self.assertEqual(self.files.index(), ({}, []))
        private = self.root / "private.txt"
        private.write_bytes(b"unrelated")
        os.link(private, self.files.resolve(REF))
        self.assertNotIn(REF, self.files.index()[0])
        with self.assertRaises(ValueError):
            self.files.read(REF)

    def test_bundles(self):
        lib = Library(Path(__file__).resolve().parents[1])
        for name in ("code-review", "memory-consolidation", "project-planning", "prompt-optimizer"):
            item = lib.items[name]
            files = Resources(lib.root, name)
            paths, errors = files.index()
            self.assertFalse(errors)
            links = re.findall(r"\x60((?:references|assets)/[^\x60]+)\x60", item.body)
            self.assertEqual(set(links), set(paths))
            self.assertTrue(any(p.startswith("references/") for p in paths))
            self.assertTrue(any(p.startswith("assets/") for p in paths))
            for p in paths:
                self.assertTrue(files.read(p))
                if p.endswith(".json"):
                    json.loads(files.read(p))

    def test_editor(self):
        app = QApplication.instance() or QApplication([])
        window = Window(self.root)
        self.addCleanup(window.close)
        dialog = ResourceDialog(window, self.lib.root, self.item)
        dialog.setAttribute(Qt.WA_DontShowOnScreen)
        dialog.show()
        self.addCleanup(dialog.close)
        app.processEvents()
        self.assertFalse(dialog.modify.isEnabled())
        editor = ResourceEditor(dialog)
        editor.name.setText("topic/guide.md")
        editor.editor.setPlainText("# 内容")
        editor.submit()
        self.assertTrue(editor.result())
        dialog.reload(REF)
        self.assertIn("内容", dialog.preview.toPlainText())
        edit = ResourceEditor(dialog, REF)
        edit.editor.setPlainText("修改")
        edit.submit()
        self.assertEqual(self.files.read(REF).decode(), "修改")
        binary = self.root / "image.png"
        binary.write_bytes(b"\x89PNG")
        imp = ResourceEditor(dialog, source=binary)
        imp.submit()
        dialog.reload(imp.path)
        self.assertEqual(dialog.path, "assets/image.png")
        self.assertFalse(dialog.modify.isEnabled())


def calls(*pairs):
    return {
        "role": "assistant",
        "tool_calls": [
            {"id": str(i), "type": "function", "function": {"name": fn, "arguments": json.dumps(args)}}
            for i, (fn, args) in enumerate(pairs)
        ],
    }


def read(path):
    return READ, {"skill_name": "example", "path": path}


class TaskResources(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        setup(self)
        self.files.save(REF, b"PRIVATE-REFERENCE")
        self.files.save(ASSET, b'{"title":"PRIVATE-TEMPLATE"}')
        self.files.save("assets/not-selected.md", b"NO-AUTO-READ")
        self.files.save("assets/image.png", b"LOCAL-ONLY")
        self.store = SessionStore(self.root, "a" * 32, "b" * 32)

    async def execute(self, strategy, responses, query="/示例 任务", plain=False, resume=None):
        self.requests = []
        self.events = []
        bus = EventBus()
        bus.subscribe(None, lambda k, v: self.events.append((k, v)))
        self.rt = Runtime(
            dict(new_agent("test", strategy), context_k=32), CONFIG, [] if plain else ["clock"], bus
        )
        replies = iter(responses)

        async def ask(model, messages, tools=None, token=None):
            self.requests.append((messages, tools))
            response = next(replies)
            if isinstance(response, dict):
                return response
            return {"role": "assistant", "content": response}

        with patch("agent_studio.runtime.ChatModel.ask", ask):
            result = await self.rt.run([], query, store=self.store, skill_root=self.root, resume=resume)
        self.assertEqual(result, "完成")

    async def test_workflows(self):
        lookup = calls((LIST, {"skill_name": "example"}))
        load = calls(("load_skill", {"name": "example"}))
        use = calls(read(REF), read(ASSET), read(REF))
        for strategy, responses in (
            (REACT, [load, lookup, use, "完成"]),
            (REFLECTION, [load, use, "草稿", "检查", "完成"]),
            (PLAN, ['{"skills":["example"],"steps":["查阅"]}', use, "分析", "完成"]),
        ):
            await self.execute(strategy, responses, "任务")
            self.assertNotIn(READ, str(self.requests[0]))
            self.assertIn(READ, str(self.requests[1]))
            self.assertNotIn("PRIVATE-", str(self.requests[1]))
            self.assertNotIn("NO-AUTO-READ", str(self.requests))
            self.assertNotIn("image.png", str(self.requests))
            for text in ("PRIVATE-REFERENCE", "PRIVATE-TEMPLATE"):
                self.assertEqual(str(self.requests[-1]).count(text), 1)
                self.assertNotIn(text, str(self.events))
                self.assertNotIn(text, str(self.rt.ctx.records))
            trace = {"steps": self.rt.trace.steps, "context": self.rt.trace.context}
            self.assertEqual(
                sum(step["kind"] == "resource" for step in trace["steps"]), 2 + (strategy == REACT)
            )
            self.assertIn("技能资源", overview({"trace": trace, "status": "已完成"}))
            self.assertIn("读取模板", timeline({"trace": trace, "status": "已完成"}))
            self.assertTrue({"references", "assets"} <= trace["context"]["samples"][-1]["parts"].keys())

    async def test_plain_resume(self):
        await self.execute(REACT, ['@resources ["example/' + REF + '"]', "完成"], plain=True)
        self.assertFalse(any(t for _, t in self.requests))
        self.assertIn("PRIVATE-REFERENCE", str(self.requests[-1]))
        await self.rt.ctx.checkpoint()
        ref = json.loads(next(v for k, v in self.events if k == EventType.CHECKPOINT))
        self.assertNotIn("PRIVATE-", str(self.store.get("checkpoint", ref)))
        await self.execute(REACT, ["完成"], resume=ref)
        self.assertIn("PRIVATE-REFERENCE", str(self.requests[0]))
        self.files.save(REF, b"changed", digest(b"PRIVATE-REFERENCE"))
        with self.assertRaisesRegex(ValueError, "变更"):
            await self.execute(REACT, [], resume=ref)

    async def test_limits(self):
        self.files.save("references/big.md", ("大" * 9000).encode())
        await self.execute(
            REACT,
            [
                calls(
                    read("references/big.md"),
                    read("assets/image.png"),
                    read("../outside.txt"),
                    (LIST, {"skill_name": "other"}),
                ),
                "完成",
            ],
        )
        self.assertFalse(self.rt.skills.resources.contents)
        self.assertEqual(str(self.requests[-1]).count("工具错误"), 4)
