import base64
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtWidgets import QApplication

from agent_studio import code_executor as py
from agent_studio import sandbox_files
from agent_studio import workspace_files as wf
from agent_studio.artifact_view import preview
from agent_studio.desktop import Window, initial, new_agent
from agent_studio.event_bus import EventBus, EventType
from agent_studio.runtime import REACT, Runtime
from agent_studio.storage import SessionStore
from tests.test_strategies import CONFIG


def raw(**args):
    return json.dumps(args)


def call(name, **args):
    return {
        "role": "assistant",
        "tool_calls": [{"id": "x", "function": {"name": name, "arguments": raw(**args)}}],
    }


class FileTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.files = wf.Files(self.root, set(wf.LABELS))

    def test_boundaries(self):
        for name in (
            "../x.py",
            "..\\x.py",
            "/out.txt",
            "C:/x.py",
            "file.txt:stream.txt",
            ".env",
            ".traceagent/a.json",
            "secrets.json",
            "aux.txt",
            "test.cmd",
            "a/../b.txt",
            "dir./ok.md",
            "a//b.txt",
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.files.save(name, b"abc")
        (self.root / ".traceagent").mkdir()
        hidden = self.root / ".traceagent/private.txt"
        hidden.write_text("hidden")
        os.link(hidden, self.root / "copy.txt")
        with self.assertRaises(ValueError):
            self.files.bytes("copy.txt")
        self.assertEqual(self.files.call("list_files", raw(path=""))[0]["entries"], [])
        with self.assertRaises(ValueError):
            wf.Files(hidden.parent, set()).bytes("private.txt")

    def test_create_read_edit_conflict(self):
        f = self.files
        path = "代码/测试.py"
        args = raw(path=path, content="print(1)")
        _, record = f.call("write_file", args)
        self.assertEqual(record["size"], 8)
        edit = raw(path=path, old_text="1", new_text="2")
        with self.assertRaises(ValueError):
            f.call("write_file", args)
        with self.assertRaises(ValueError):
            f.call("edit_file", edit)
        f.call("read_file", raw(path=path))
        f.call("edit_file", edit)
        self.assertEqual(f.bytes(path), b"print(2)")
        f.call("read_file", raw(path=path))
        (self.root / path).write_bytes(b"print(1)")
        with self.assertRaises(ValueError):
            f.call("edit_file", edit)
        self.assertEqual(f.bytes(path), b"print(1)")

    def test_permissions_and_limits(self):
        self.assertFalse(set(wf.LABELS).intersection(initial()["enabled"]))
        self.assertFalse(set(wf.LABELS).intersection(new_agent("x", REACT)["tools"]))
        f = wf.Files(self.root, {wf.READ})
        with self.assertRaises(ValueError):
            f.call("write_file", raw(path="a.py", content="pass"))
        with self.assertRaises(ValueError):
            f.prepare(py.NAME, raw(code="pass", outputs=["x.txt"]))
        with self.assertRaises(ValueError):
            wf.Files(self.root, {wf.EXPORT}).prepare(py.NAME, raw(code="pass", inputs=["x.txt"]))
        with self.assertRaises(ValueError):
            self.files.call("write_file", raw(path="x.txt", content="1" * (wf.MAX_TEXT + 1)))
        self.files.staged["x.csv"] = b"123"
        self.files.save("x.csv", b"user")
        with self.assertRaises(ValueError):
            self.files.call("export_artifacts", raw(path="x.csv"))
        self.files.call("export_artifacts", raw(path="x.csv", target="nested/result.csv"))
        self.assertEqual(self.files.bytes("nested/result.csv"), b"123")
        self.assertEqual(self.files.bytes("x.csv"), b"user")
        self.assertFalse(self.files.staged)

    def test_untrusted_packet(self):
        def report(files):
            return {"success": True, "stdout": raw(exit_code=0, stdout="", stderr="", files=files)}

        for files in ({"../a.txt": "YQ=="}, {"a.txt": "////"}, {"a.txt": "invalid!"}, {}):
            with self.assertRaises(ValueError):
                sandbox_files.decode(report(files), ["a.txt"])
        with self.assertRaises(OverflowError):
            sandbox_files.decode(
                {
                    "success": True,
                    "stdout": raw(
                        exit_code=1, stdout=base64.b64encode(b"x" * 32769).decode(), stderr=""
                    ),
                },
                [],
            )


class FileRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_runtime_grants(self):
        with TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp), "a" * 32, "b" * 32)
            for enabled, agent_tools in (
                ([wf.READ], [wf.WRITE]),
                ([wf.WRITE], [wf.READ]),
                ([py.NAME], [py.NAME, wf.READ]),
            ):
                rt = Runtime(dict(new_agent("x", REACT), tools=agent_tools), CONFIG, enabled, EventBus())
                with (
                    patch(
                        "agent_studio.runtime.ChatModel.ask",
                        side_effect=[
                            call("write_file", path="x.py", content="bad"),
                            call(wf.RUN, path="x.py"),
                            {"role": "assistant", "content": "done"},
                        ],
                    ) as ask,
                    patch.object(py, "run_container") as run,
                ):
                    await rt.run([], "test", store=store, skill_root=Path(tmp))
                    run.assert_not_awaited()
                    self.assertFalse((Path(tmp) / "x.py").exists())
                    self.assertNotIn("write_file", str(ask.await_args.args[1]))
            offline = Runtime(
                dict(new_agent("x", REACT), tools=list(wf.LABELS)),
                dict(CONFIG, code="offline"),
                list(wf.LABELS),
                EventBus(),
            )
            self.assertFalse(offline.file_grants)

    @unittest.skipUnless(os.getenv("TRACEAGENT_TEST_DOCKER") == "1", "需真实 Docker")
    async def test_real_docker_delivery(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = SessionStore(root, "a" * 32, "b" * 32)
            (root / "输入.csv").write_bytes(b"17\n25\n")
            (root / "private.txt").write_bytes(b"hidden")
            bus = EventBus()
            files = []
            logs = []
            bus.subscribe(EventType.ARTIFACT, lambda _, v: files.append(json.loads(v)))
            bus.subscribe(None, lambda k, v: logs.append(v) if k != EventType.ARTIFACT else None)
            grants = [*wf.LABELS, py.NAME]
            rt = Runtime(
                dict(new_agent("x", REACT), tools=grants),
                CONFIG,
                grants,
                bus,
                execution={"automatic": True},
            )
            code = """from pathlib import Path
assert not Path('private.txt').exists()
total=sum(map(int,Path('输入.csv').read_text().split()))
Path('结果.txt').write_text(str(total))
Path('nested/test.png').write_bytes(bytes(range(256))*300)
"""
            replies = [
                call("write_file", path="src/脚本.py", content=code),
                call(
                    wf.RUN,
                    path="src/脚本.py",
                    inputs=["输入.csv"],
                    outputs=["结果.txt", "nested/test.png"],
                ),
                call("export_artifacts", path="结果.txt"),
                call("export_artifacts", path="nested/test.png"),
                call(py.NAME, code="open('extra.csv','w').write('7')", outputs=["extra.csv"]),
                call("export_artifacts", path="extra.csv"),
                {"role": "assistant", "content": "done"},
            ]
            with patch("agent_studio.runtime.ChatModel.ask", side_effect=replies):
                await rt.run([], "test", store=store, skill_root=root)
            self.assertEqual((root / "结果.txt").read_bytes(), b"42")
            self.assertEqual((root / "nested/test.png").read_bytes(), bytes(range(256)) * 300)
            self.assertEqual((root / "extra.csv").read_bytes(), b"7")
            self.assertEqual(len(files), 4)
            self.assertNotIn("输入.csv", str(logs))
            self.assertNotIn("private.txt", str(logs))
            self.assertFalse(rt.files.staged)


class DeliveryViewTests(unittest.TestCase):
    def test_preview_stream_and_reload(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            w = Window(root)
            w.default_workspace.mkdir()
            f = wf.Files(w.default_workspace, set(wf.LABELS))
            item = f.save("a.py", b"print(1)")
            agent = new_agent("test", REACT)
            w.state["agents"] = [agent]
            w.refresh_agents()
            turn = {"query": "test", "name": "test", "status": "已完成", "answer": "done", "log": []}
            w.session = {"agent": agent["id"], "turns": [turn], "title": "Test", "workspace": ""}
            w.state["sessions"].append(w.session)
            w.receive(EventType.ARTIFACT, json.dumps(item))
            w.receive(EventType.ARTIFACT, json.dumps(item))
            for text in ("hello", "**hello**"):
                w.chat.stream(text)
                w.chat.flush()
                self.assertEqual(w.chat.toPlainText().count("a.py"), 1)
            self.assertTrue(w.save())
            w.close()
            w = Window(root)
            w.chat.display(w.state["sessions"][0]["turns"])
            self.assertEqual(len(w.chat.links), 1)
            selected = []
            w.chat.artifact.connect(selected.append)
            w.chat.follow(QUrl("artifact:fake"))
            self.assertFalse(selected)
            QTimer.singleShot(50, lambda: app.activeModalWidget().accept())
            w.chat.follow(QUrl(next(iter(w.chat.links))))
            self.assertEqual(selected[0]["path"], "a.py")
            (w.default_workspace / "a.py").write_bytes(b"changed")
            with self.assertRaises(ValueError):
                preview(w, w.default_workspace, item)
            w.close()
