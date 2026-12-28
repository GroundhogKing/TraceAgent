import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtWidgets import QApplication

from agent_studio.credentials import CredentialManager
from agent_studio.desktop import CredentialDialog, ServerDialog, Window


class CredentialTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.env = self.root / ".env"
        self.state = {"mcp_servers": []}
        self.manager = CredentialManager(self.root, self.state, lambda: True)

    def test_roundtrip(self):
        original = b"# untouched\r\nOTHER_MODEL=abc\r\n"
        self.env.write_bytes(original)
        value = "fixture'\\#=test"
        key = self.manager.put(None, "RAG", "bearer", "", value, "MCP_TRACE_TEST")
        self.assertNotIn("fixture", json.dumps(self.state))
        mgr = CredentialManager(self.root, self.state, lambda: True)
        self.assertEqual(mgr.secrets[key], value)
        mgr.put(key, "RAG", "bearer", "", "updated", "MCP_TRACE_TEST")
        self.assertNotIn(b"fixture", self.env.read_bytes())
        mgr.put(key, "RAG", "bearer", "", "")
        self.assertEqual(self.env.read_bytes(), original)
        self.assertEqual(mgr.secrets[key], "updated")
        self.assertFalse(CredentialManager(self.root, self.state, lambda: True).secrets)
        mgr.put(key, "RAG", "bearer", "", "", "MCP_TRACE_TEST")
        mgr.remove(key)
        self.assertEqual(self.env.read_bytes(), original)

    def test_conflicts(self):
        self.env.write_text("MCP_OTHER=unchanged\n")
        with self.assertRaises(ValueError):
            self.manager.put(None, "RAG", "bearer", "", "fixture", "MCP_OTHER")
        self.manager.save = lambda: False
        with self.assertRaises(ValueError):
            self.manager.put(None, "RAG", "bearer", "", "fixture", "MCP_NEW_TEST")
        self.assertEqual(self.env.read_text(), "MCP_OTHER=unchanged\n")
        self.assertFalse(self.manager.items)
        self.assertFalse(self.manager.secrets)

    def test_binding(self):
        for header in ["Host", "Content-Length", "MCP-Session-Id", "bad\nheader"]:
            with self.assertRaises(ValueError):
                self.manager.put(None, "test", "api_key", header, "value")
        key = self.manager.put(None, "test", "api_key", "X-Service-Key", "value")
        server = {"transport": "http", "target": "https://example.org/mcp", "credential_id": key}
        with self.assertRaises(ValueError):
            self.manager.headers(server)
        server["credential_target"] = server["target"]
        self.assertEqual(self.manager.headers(server), {"X-Service-Key": "value"})
        self.manager.remove(key)
        with self.assertRaises(ValueError):
            self.manager.headers(server)

    def test_ui(self):
        app = QApplication.instance() or QApplication([])
        w = Window(self.root)
        self.addCleanup(w.close)
        dlg = CredentialDialog(w, w.credentials)
        dlg.name.setText("TraceRAG")
        dlg.secret.setText("fixture-only")
        self.assertFalse(dlg.storage.currentIndex())
        dlg.storage.setCurrentIndex(1)
        dlg.submit()
        self.assertNotIn("fixture-only", w.path.read_text())
        restored = Window(self.root)
        self.addCleanup(restored.close)
        server = ServerDialog(restored, None)
        server.kind.setCurrentIndex(1)
        server.target.setText("https://example.org/mcp")
        server.auth.setCurrentIndex(1)
        self.assertEqual(server.auth.currentData(), dlg.credential_id)
        server.target.setText("https://example.com/mcp")
        self.assertEqual(server.auth.currentIndex(), -1)
        app.processEvents()
