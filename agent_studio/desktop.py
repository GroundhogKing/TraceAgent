import asyncio
import copy
import json
import re
import threading
import time
import uuid
from html import escape
from pathlib import Path

import httpx
from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from .artifact_view import file_card, preview
from .chat_view import ChatView
from .code_executor import NAME as PYTHON
from .code_executor import probe as sandbox_probe
from .context import session_history
from .credentials import TYPES, CredentialManager
from .event_bus import EventBus, EventType
from .execution_view import Approval, ApprovalDialog, sandbox_card
from .graph_view import GraphDialog
from .mcp_tools import alias, discover, validate_server
from .memory import MemoryStore
from .memory_jobs import binding, mark_turn, next_batch, process_batch
from .memory_view import MemoryPage
from .models import PRESETS, ChatModel, profiles, validate
from .runtime import PLAN, REACT, TOOLS, Runtime, execute
from .skill_runtime import command
from .skill_view import SkillPage, SkillPicker
from .skills import Library
from .state_machine import RunController, RunEvent, RunState
from .storage import SessionStore
from .strategies import STRATEGIES
from .theme import STYLE, ContextMeter, Select, Switch, art, decorate, symbol
from .trace_view import (
    aggregate,
    all_context,
    all_steps,
    context_view,
    current_context,
    duration,
    overview,
    summary,
    timeline,
    token_chart,
)
from .widgets import button, field, label, panel, row
from .workspace_files import LABELS as FILE_LABELS


def capacity():
    spin = QSpinBox()
    spin.setRange(32, 1024)
    spin.setSuffix(" K")
    spin.setButtonSymbols(QSpinBox.NoButtons)
    spin.setAlignment(Qt.AlignCenter)
    spin.setFixedWidth(112)
    spin.setSingleStep(32)
    return spin


def ident():
    return uuid.uuid4().hex


def new_agent(name, strategy):
    return {
        "id": ident(),
        "name": name,
        "strategy": strategy,
        "limit": 12,
        "context_k": 256,
        "memory_read": False,
        "memory_extract": False,
        "prompt": "你是可靠的中文助手。根据任务使用可用工具，基于实际结果回答。",
        "tools": list(TOOLS),
    }


def initial():
    return {
        "active": None,
        "profiles": {},
        "enabled": list(TOOLS),
        "sessions": [],
        "agents": [],
        "agent_defaults_removed": True,
    }


class Worker(QThread):
    event = Signal(str, str)

    def __init__(self, job, timeout):
        super().__init__()
        self.job = job
        self.bus = EventBus()
        self.timeout = timeout
        self.stop_flag = threading.Event()
        self.outcome = ("error", "运行中断")

    async def supervise(self):
        unsubscribe = self.bus.subscribe(None, lambda kind, text: self.event.emit(kind.value, text))
        try:
            return await self._run_job()
        finally:
            unsubscribe()

    async def _run_job(self):
        task = asyncio.create_task(self.job(self.bus))
        try:
            async with asyncio.timeout(self.timeout):
                while not task.done():
                    if self.stop_flag.is_set():
                        raise asyncio.CancelledError()
                    await asyncio.wait([task], timeout=0.05)
                return task.result()
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    def run(self):
        try:
            self.outcome = ("ok", asyncio.run(self.supervise()))
        except asyncio.CancelledError:
            self.outcome = ("error", "已停止")
        except (TimeoutError, httpx.TimeoutException):
            self.outcome = ("error", "请求超时，请稍后重试。")
        except httpx.HTTPError:
            self.outcome = ("error", "连接失败，请检查网络和接口地址。")
        except (json.JSONDecodeError, KeyError, IndexError, TypeError):
            self.outcome = ("error", "接口返回格式异常，请检查 Chat Completions 兼容性。")
        except ValueError as e:
            self.outcome = ("error", str(e))
        except Exception as e:  # noqa: BLE001 - contain unexpected errors at the thread boundary
            self.outcome = ("error", f"运行异常：{type(e).__name__}")


class CredentialDialog(QDialog):
    def __init__(self, parent, manager, key=None):
        super().__init__(parent)
        self.manager, self.credential_id = manager, key
        old = manager.items.get(key, {})
        self.setWindowTitle("编辑认证" if key else "新建认证")
        self.setObjectName("root")
        self.setMinimumWidth(500)
        box = QVBoxLayout(self)
        box.setContentsMargins(24, 20, 24, 20)
        box.setSpacing(8)
        self.name = field(box, "认证名称", QLineEdit(old.get("name", "")))
        self.name.setMaxLength(64)
        self.kind = field(box, "认证类型", Select())
        for code, title in TYPES.items():
            self.kind.addItem(title, code)
        self.kind.setCurrentIndex(self.kind.findData(old.get("type", "bearer")))
        self.header = QLineEdit(old["header"] if old.get("type") == "api_key" else "X-API-Key")
        self.header_label = label("请求头名称")
        box.addWidget(self.header_label)
        box.addWidget(self.header)
        self.header.setAccessibleName("请求头名称")
        linked = bool(key and manager.linked(key))
        self.kind.setEnabled(not linked)
        self.header.setEnabled(not linked)
        self.secret = field(box, "认证密钥", QLineEdit())
        self.secret.setEchoMode(QLineEdit.Password)
        self.secret.setPlaceholderText(
            "留空保留当前密钥" if key in manager.secrets else "只填密钥，无需 Bearer 前缀"
        )
        self.storage = field(box, "存储方式", Select())
        self.storage.addItems(["仅本次运行", "持久化到 .env"])
        self.storage.setCurrentIndex(int(bool(old.get("env_key"))))
        self.var = QLineEdit(old.get("env_key", ""))
        self.var.setAccessibleName("环境变量名")
        self.var_label = label("环境变量名")
        box.addWidget(self.var_label)
        box.addWidget(self.var)
        self.suffix = ident()[:8].upper()
        self.note = label("", wrap=True)
        box.addWidget(self.note)
        self.error = label("", "status", True)
        self.error.setProperty("tone", "error")
        self.error.hide()
        box.addWidget(self.error)
        row(box, None, button("取消", self.reject), button("保存认证", self.submit, "primary"))
        self.kind.currentIndexChanged.connect(self.refresh)
        self.storage.currentIndexChanged.connect(self.refresh)
        self.name.textChanged.connect(self.refresh)
        self.refresh()

    def refresh(self):
        custom = self.kind.currentData() == "api_key"
        self.header.setVisible(custom)
        self.header_label.setVisible(custom)
        persistent = self.storage.currentIndex() == 1
        self.var.setVisible(persistent)
        self.var_label.setVisible(persistent)
        slug = re.sub("[^A-Z0-9]+", "_", self.name.text().upper()).strip("_")[:48] or self.suffix
        self.var.setPlaceholderText("MCP_" + slug + ("_KEY" if custom else "_TOKEN"))
        self.note.setVisible(
            persistent
            or bool(self.credential_id and self.manager.items.get(self.credential_id, {}).get("env_key"))
        )
        self.note.setText(
            "密钥将明文写入项目 .env，请勿分享该文件。"
            if persistent
            else "改为临时保存将移除原 .env 条目。"
        )

    def submit(self):
        var = (
            (self.var.text().strip() or self.var.placeholderText())
            if self.storage.currentIndex()
            else ""
        )
        try:
            self.credential_id = self.manager.put(
                self.credential_id,
                self.name.text(),
                self.kind.currentData(),
                self.header.text().strip(),
                self.secret.text(),
                var,
            )
        except (ValueError, OSError) as exc:
            self.error.setText(
                str(exc)
                if isinstance(exc, ValueError) and not isinstance(exc, UnicodeError)
                else "无法读写配置，请检查文件权限和编码。"
            )
            self.error.show()
            return
        self.secret.clear()
        self.accept()


class ServerDialog(QDialog):
    def __init__(self, parent, old):
        super().__init__(parent)
        self.setWindowTitle("MCP 服务")
        self.setObjectName("root")
        self.setMinimumWidth(520)
        self.old = old or {}
        self.worker = None
        box = QVBoxLayout(self)
        box.setContentsMargins(24, 24, 24, 24)
        box.setSpacing(12)
        box.addWidget(label("配置 MCP 服务", "heading"))
        self.name = field(box, "服务名称", QLineEdit(self.old.get("name", "")))
        self.kind = field(box, "传输方式", Select())
        self.kind.addItem("STDIO", "stdio")
        self.kind.addItem("Streamable HTTP", "http")
        self.target = field(box, "可执行文件或服务地址", QLineEdit(self.old.get("target", "")))
        self.manager = parent.credentials
        self.arg_label = label("启动参数 · JSON 字符串数组")
        box.addWidget(self.arg_label)
        self.args = QLineEdit(json.dumps(self.old.get("args", []), ensure_ascii=False))
        self.args.setAccessibleName("启动参数")
        box.addWidget(self.args)
        self.auth_label = label("身份认证")
        box.addWidget(self.auth_label)
        self.auth = Select()
        self.auth.setAccessibleName("身份认证")
        self.auth.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.create = button("新建认证", self.create_auth)
        row(box, self.auth, self.create).setStretch(0, 1)
        self.reload_auth(self.old.get("credential_id"))
        self.target.textChanged.connect(self.clear_auth)
        self.kind.currentIndexChanged.connect(self.clear_auth)
        self.note = label("", wrap=True)
        box.addWidget(self.note)
        self.status = label("", wrap=True)
        box.addWidget(self.status)
        self.apply = button("连接并保存", self.submit, "primary")
        row(box, None, button("取消", self.reject), self.apply)
        self.kind.currentIndexChanged.connect(self.update_kind)
        self.kind.setCurrentIndex(self.kind.findData(self.old.get("transport", "stdio")))
        self.update_kind()
        self.reload_auth(self.old.get("credential_id"))

    def reload_auth(self, key):
        self.auth.clear()
        self.auth.addItem("无认证", None)
        for ident_, item in self.manager.items.items():
            status = " · 需补充密钥" if ident_ not in self.manager.secrets else ""
            self.auth.addItem(item["name"] + " · " + TYPES[item["type"]] + status, ident_)
        if key and key not in self.manager.items:
            self.auth.addItem("认证已删除，请重新选择", key)
        self.auth.setCurrentIndex(self.auth.findData(key) if key else 0)

    def clear_auth(self):
        self.auth.setCurrentIndex(
            -1 if self.auth.currentIndex() != 0 or self.old.get("credential_id") else 0
        )
        self.auth.setPlaceholderText("请重新选择认证方式")

    def create_auth(self):
        key = self.parent().edit_credential(None, self)
        if key:
            self.reload_auth(key)

    def update_kind(self):
        local = self.kind.currentData() == "stdio"
        for w in (self.args, self.arg_label):
            w.setVisible(local)
        for w in (self.auth, self.auth_label, self.create):
            w.setVisible(not local)
        self.target.setPlaceholderText(
            "python 或可执行文件的绝对路径" if local else "http://127.0.0.1:8000/mcp"
        )
        self.note.setText(
            "仅运行可信命令。参数明文保存，请勿填写密钥。" if local else "所选凭据将发送至此地址。"
        )

    def submit(self):
        if self.worker:
            return
        kind = self.kind.currentData()
        try:
            cfg = {
                "name": self.name.text().strip(),
                "transport": kind,
                "target": self.target.text().strip(),
                "args": json.loads(self.args.text().strip() or "[]") if kind == "stdio" else [],
            }
            validate_server(cfg)
            if kind == "http":
                if self.auth.currentIndex() < 0:
                    raise ValueError("请重新选择身份认证。")
                if key := self.auth.currentData():
                    cfg.update(credential_id=key, credential_target=cfg["target"])
                    self.manager.headers(cfg)
        except json.JSONDecodeError:
            self.status.setText('参数格式应为 ["server.py", "--option"]，路径可用正斜杠。')
            return
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        same = all(
            self.old.get(k) == cfg.get(k) for k in ("transport", "target", "args", "credential_id")
        )
        self.server = {
            **cfg,
            "id": self.old["id"] if same else ident(),
            "enabled": self.old.get("enabled", True),
        }
        self.status.setText("正在连接并发现工具…")
        for widget in (self.name, self.kind, self.target, self.args, self.auth, self.create, self.apply):
            widget.setEnabled(False)
        self.worker = Worker(lambda _: discover(self.server, self.manager), 30)
        self.worker.finished.connect(self.resolved)
        self.worker.start()

    def resolved(self):
        status, result = self.worker.outcome
        stopped = self.worker.stop_flag.is_set()
        self.worker.deleteLater()
        self.worker = None
        if stopped:
            self.reject()
        elif status == "ok":
            self.server["tools"] = result
            self.accept()
        else:
            for widget in (
                self.name,
                self.kind,
                self.target,
                self.args,
                self.auth,
                self.create,
                self.apply,
            ):
                widget.setEnabled(True)
            self.update_kind()
            self.status.setText(result)

    def reject(self):
        if self.worker:
            self.worker.stop_flag.set()
            self.status.setText("正在关闭连接…")
        else:
            super().reject()


class Composer(QPlainTextEdit):
    def update_border(self, active):
        frame = self.parentWidget()
        frame.setProperty("active", active)
        frame.style().unpolish(frame)
        frame.style().polish(frame)
        frame.update()

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.update_border(True)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.update_border(False)

    send = Signal()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter) and e.modifiers() == Qt.NoModifier:
            self.send.emit()
        else:
            super().keyPressEvent(e)


class ServiceGrant(QWidget):
    """Represent exact saved grants with one switch, including legacy subsets."""

    def __init__(self, server, selected):
        super().__init__()
        self.keys = [alias(server, tool) for tool in server["tools"]]
        self.title = "MCP · " + server["name"]
        self.toggle = Switch("")
        self.toggle.setFixedWidth(40)
        self.toggle.setAccessibleName(self.title)
        self.toggle.setEnabled(server["enabled"])
        self.caption = label("", "heading", True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 3, 0, 3)
        layout.addWidget(self.toggle)
        layout.addWidget(self.caption, 1)
        self.toggle.toggled.connect(self.change)
        self.load(selected)

    def load(self, selected):
        keys = [key for key in self.keys if key in selected]
        self.toggle.setChecked(bool(keys))
        self.show_grants(keys)

    def show_grants(self, keys):
        # Loading a partial grant must never enable new tools.
        self.granted = keys
        partial = 0 < len(keys) < len(self.keys)
        self.caption.setText(
            self.title + (f"（部分授权 {len(keys)}/{len(self.keys)}）" if partial else "")
        )
        hint = (
            "已保留原授权，关闭后重新开启可授权当前全部工具。"
            if partial
            else "开启后授权该服务当前全部工具。"
        )
        self.setToolTip(hint)
        self.toggle.setAccessibleDescription(hint)

    def change(self, checked):
        self.show_grants(self.keys if checked else [])


class Window(QWidget):
    def __init__(self, root):
        super().__init__()
        self.path = Path(root) / "data" / "workspace.json"
        self.state = json.loads(self.path.read_text("utf8")) if self.path.exists() else initial()
        self.state.setdefault("mcp_servers", [])
        for profile in self.state["profiles"].values():
            profile.pop("context_k", None)
        migrate = "demo" in self.state["profiles"] or self.state["active"] == "demo"
        self.state["profiles"].pop("demo", None)
        if self.state["active"] not in PRESETS:
            self.state["active"] = None
        # Older workspaces seeded two agents without a built-in flag.
        if not self.state.get("agent_defaults_removed"):
            defaults = [new_agent("通用助手", REACT), new_agent("任务规划师", PLAN)]
            self.state["agents"] = [
                agent
                for agent in self.state["agents"]
                if not any(
                    {"context_k": 256, "memory_read": False, "memory_extract": False, **agent}
                    == {**preset, "id": agent["id"]}
                    for preset in defaults
                )
            ]
            self.state["agent_defaults_removed"] = True
            migrate = True
        if migrate:
            self.save()
        self.credentials = CredentialManager(root, self.state, self.save)
        self.configs = profiles(Path(root) / ".env", self.state["profiles"])
        self.worker = self.session = self.memory_worker = None
        self.sandbox_worker = self.approval_dialog = None
        self.memory_timer = QTimer(self)
        self.memory_timer.setSingleShot(True)
        self.memory_timer.timeout.connect(self.schedule_memory)
        self.closing = False
        self.setObjectName("root")
        self.setStyleSheet(STYLE)
        self.setWindowTitle("TraceAgent Studio")
        self.resize(1260, 810)
        self.setMinimumSize(990, 640)
        self.setWindowIcon(QIcon(art("logo", 64)))
        body = QHBoxLayout(self)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        rail, side = panel("rail")
        rail.setFixedWidth(184)
        side.setContentsMargins(14, 24, 14, 20)
        body.addWidget(rail)
        row(side, symbol("logo", 34), label("TraceAgent", "brand"), None)
        side.addSpacing(24)
        self.stack = QStackedWidget()
        body.addWidget(self.stack, 1)
        self.nav = []
        for i, name in enumerate(
            ["对话工作台", "智能体", "工具中心", "模型管理", "记忆管理", "技能管理"]
        ):
            nav = decorate(
                button("   " + name, lambda _, n=i: self.navigate(n), "nav"),
                ["chat", "bot", "tools", "models", "memory", "skills"][i],
                "#edf1ff",
                19,
            )
            nav.setCheckable(True)
            side.addWidget(nav)
            self.nav.append(nav)
        side.addStretch()
        row(side, symbol("models", 16, "#a8b9ec"), label("当前模型", "caption"), None)
        self.badge = label("", "caption", True)
        side.addWidget(self.badge)
        side.addSpacing(6)
        self.library = Library(root)
        self.chat_page()
        self.agent_page()
        self.tool_page()
        self.model_page()
        self.memory_page = MemoryPage(self)
        self.skill_page = SkillPage(self)
        self.skill_picker = SkillPicker(self)
        self.update_model()
        self.refresh_agents()
        self.refresh_sessions()
        self.navigate(0)
        self.memory_timer.start(0)

    def save(self):
        try:
            self.path.parent.mkdir(exist_ok=True)
            temp = self.path.with_suffix(".tmp")
            temp.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf8")
            temp.replace(self.path)
        except OSError:
            QMessageBox.warning(self, "保存失败", "无法写入 data 目录，请检查权限和磁盘空间。")
            return False
        return True

    def navigate(self, index):
        if index == 4:
            self.memory_page.load()
        self.stack.setCurrentIndex(index)
        for i, b in enumerate(self.nav):
            b.setChecked(i == index)

    def page(self, title):
        w = QWidget()
        w.setObjectName("root")
        box = QVBoxLayout(w)
        box.setSpacing(16)
        box.setContentsMargins(24, 22, 24, 22)
        box.addWidget(label(title, "title"))
        if self.stack.count():
            area = QScrollArea()
            area.setWidgetResizable(True)
            area.setWidget(w)
            self.stack.addWidget(area)
        else:
            self.stack.addWidget(w)
        return box

    def model_page(self):
        page = self.page("模型管理")
        card, box = panel()
        page.addWidget(card)
        page.addStretch()
        row(box, symbol("models"), label("模型连接", "heading"), None)
        self.connection_note = label("", wrap=True)
        box.addWidget(self.connection_note)
        self.provider = field(box, "服务商", Select())
        for k, preset in PRESETS.items():
            self.provider.addItem(preset[0], k)
        self.connection_fields = QWidget()
        fields = QVBoxLayout(self.connection_fields)
        fields.setContentsMargins(0, 0, 0, 0)
        fields.setSpacing(12)
        box.addWidget(self.connection_fields)
        self.model = field(fields, "模型 ID", QLineEdit())
        self.url = field(fields, "API Base URL", QLineEdit())
        self.key = field(fields, "API Key", QLineEdit())
        self.url.setToolTip("填写接口根地址，不含 /chat/completions。")
        self.key.setToolTip("手动输入的密钥仅本次运行有效，更换地址后需重新填写。")
        self.key.setEchoMode(QLineEdit.Password)
        self.stream = Switch("流式输出")
        box.addWidget(self.stream)
        self.model_status = label("", wrap=True)
        box.addWidget(self.model_status)
        self.test = button("测试连接", self.probe)
        self.cost_note = label("测试可能产生少量费用。")
        row(
            box,
            self.cost_note,
            None,
            self.test,
            button("保存并启用", self.apply_model, "primary"),
        )
        self.url.textChanged.connect(self.reset_key)
        self.provider.currentIndexChanged.connect(self.load_model)
        self.provider.setCurrentIndex(max(0, self.provider.findData(self.state["active"])))
        self.load_model()

    def load_model(self):
        cfg = self.configs[self.provider.currentData()]
        offline = cfg["code"] == "offline"
        for widget in (self.connection_fields, self.test, self.cost_note):
            widget.setVisible(not offline)
        self.connection_note.setText(
            "仅模拟本地任务，不支持自由问答。"
            if offline
            else "对话、相关记忆和工具结果会发送至所选接口，请确认地址可信。"
        )
        self.model.setText(cfg["model"])
        self.url.setText(cfg["url"])
        self.stream.setChecked(cfg["stream"])
        self.reset_key()

    def reset_key(self):
        cfg = self.configs[self.provider.currentData()]
        self.key.clear()
        self.previous_key = cfg["key"] if cfg["url"] == self.url.text().strip().rstrip("/") else ""
        self.key.setPlaceholderText(
            "留空沿用此地址的密钥" if self.previous_key else "本机免鉴权接口可留空"
        )
        self.show_model_status("")

    def show_model_status(self, message):
        self.model_status.setText(message)
        self.model_status.setVisible(bool(message))

    def form_config(self):
        cfg = {
            "code": self.provider.currentData(),
            "model": self.model.text().strip(),
            "url": self.url.text().strip().rstrip("/"),
            "stream": self.stream.isChecked(),
            "key": self.key.text().strip() or self.previous_key,
        }
        try:
            validate(cfg)
            return cfg
        except ValueError as exc:
            self.show_model_status(str(exc))

    def apply_model(self):
        if cfg := self.form_config():
            k = cfg["code"]
            self.configs[k] = cfg
            self.state["active"] = k
            self.state["profiles"][k] = {key: cfg[key] for key in ("url", "model", "stream")}
            self.update_model()
            self.reset_key()
            if self.save():
                self.show_model_status("已启用 · " + PRESETS[k][0])
                self.restart_memory()

    def update_model(self):
        k = self.state["active"]
        self.active_model = self.configs.get(k)
        message = ""
        if self.active_model:
            try:
                validate(self.active_model)
            except ValueError as exc:
                self.active_model = None
                message = str(exc)
        name = PRESETS[k][0] if self.active_model else "未配置模型"
        self.badge.setText(name + ("\n" + self.active_model["model"] if self.active_model else ""))
        self.mode.setText(name)
        self.input.setPlaceholderText("输入任务或提出问题…")
        self.welcome_note.setText(message)
        self.render()

    def probe(self):
        if self.provider.currentData() == "offline":
            return
        if cfg := self.form_config():

            async def job(bus):
                async with httpx.AsyncClient(timeout=18) as client:
                    msg = await ChatModel(cfg, client).ask([{"role": "user", "content": "请只回复 OK"}])
                    if not msg.get("content"):
                        raise ValueError("未收到文本。")
                    return "连接成功，模型已返回文本。"

            self.show_model_status("正在测试连接…")
            self.start(job, True)

    def agent_page(self):
        page = self.page("智能体")
        panes = QHBoxLayout()
        page.addLayout(panes)
        left, side = panel()
        left.setFixedWidth(220)
        panes.addWidget(left)
        self.listing = QListWidget()
        self.listing.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        side.addWidget(
            decorate(button(" 新建智能体", lambda: self.edit_agent(-1), "primary"), "add", "white")
        )
        side.addWidget(self.listing)
        right, box = panel()
        panes.addWidget(right)
        box.setSpacing(8)
        self.name = field(box, "名称", QLineEdit())
        box.addWidget(label("工作流范式"))
        self.strategy = Select()
        self.strategy.setAccessibleName("工作流范式")
        self.strategy.addItems(list(STRATEGIES))
        self.view_graph = decorate(button(" 查看状态图", self.show_graph), "graph")
        row(box, self.strategy, self.view_graph).setStretch(0, 1)
        for index, strategy in enumerate(STRATEGIES.values()):
            self.strategy.setItemData(index, strategy.description, Qt.ToolTipRole)
        self.prompt = field(box, "系统提示词", QPlainTextEdit())
        self.prompt.setMinimumHeight(96)
        self.limit = QSpinBox()
        self.limit.setRange(4, 40)
        self.limit.setButtonSymbols(QSpinBox.NoButtons)
        self.limit.setAlignment(Qt.AlignCenter)
        self.limit.setFixedWidth(112)
        self.limit.setToolTip("包含规划、汇总和记忆提取等模型调用。")
        row(
            box,
            label("模型调用上限"),
            None,
            button("−", self.limit.stepDown),
            self.limit,
            button("+", self.limit.stepUp),
        )
        self.context_window = capacity()
        self.context_window.setToolTip("32–1024 K，默认 256 K。请按所用模型支持的容量设置。")
        row(
            box,
            label("上下文容量"),
            None,
            button("−", self.context_window.stepDown),
            self.context_window,
            button("+", self.context_window.stepUp),
        )
        self.memory_read = Switch("读取全局记忆")
        self.memory_extract = Switch("自动写入记忆")
        row(box, self.memory_read, self.memory_extract, None)
        self.memory_read.setToolTip("会话开始时提供全局记忆摘要，在线模型可按需搜索更多记忆。")
        self.memory_extract.setToolTip(
            "明确记忆要求、纠正或累计 10 轮后后台提取。启用读取时也会整合相关旧记忆。"
        )
        box.addWidget(label("授权工具"))
        self.permissions = {k: Switch(v[0]) for k, v in TOOLS.items()}
        row(box, *self.permissions.values(), None)
        self.permissions[PYTHON] = Switch("Python 沙箱")
        self.permissions[PYTHON].setToolTip("需要在工具中心启用 Python 沙箱。仅在线任务可用。")
        row(box, self.permissions[PYTHON], None)
        for key, title in FILE_LABELS.items():
            self.permissions[key] = Switch(title)
            self.permissions[key].setToolTip("作用于当前会话工作区，需要工具中心同时启用。")
        row(box, *(self.permissions[k] for k in FILE_LABELS), None)
        self.service_grants = {}
        self.external_options = QVBoxLayout()
        box.addLayout(self.external_options)
        self.remove_agent = button("删除", self.delete_agent, "danger")
        self.notice = label("")
        row(box, self.remove_agent, self.notice, None, button("保存智能体", self.save_agent, "primary"))
        self.listing.currentRowChanged.connect(self.edit_agent)

    def show_graph(self):
        GraphDialog(self.strategy.currentText(), self).exec()

    def refresh_agents(self, index=0):
        self.listing.blockSignals(True)
        self.listing.clear()
        self.selector.clear()
        for a in self.state["agents"]:
            self.listing.addItem(a["name"])
            self.selector.addItem(a["name"], a["id"])
        self.listing.blockSignals(False)
        if not self.state["agents"]:
            self.edit_agent(-1)
        self.listing.setCurrentRow(index)
        self.selector.setCurrentIndex(index)
        if self.session:
            self.selector.setCurrentIndex(self.selector.findData(self.session["agent"]))
        else:
            self.selector.setEnabled(bool(self.state["agents"]))
            self.render()

    def edit_agent(self, i):
        if i < 0:
            self.listing.setCurrentRow(-1)
        a = self.state["agents"][i] if i >= 0 else new_agent("", REACT)
        self.name.setText(a["name"])
        self.strategy.setCurrentText(a["strategy"])
        self.prompt.setPlainText(a["prompt"])
        self.limit.setValue(a["limit"])
        self.memory_read.setChecked(a.get("memory_read", False))
        self.memory_extract.setChecked(a.get("memory_extract", False))
        self.context_window.setValue(a.get("context_k", 256))
        for k, w in self.permissions.items():
            w.setChecked(k in a["tools"])
        for grant in self.service_grants.values():
            grant.load(a["tools"])
        self.remove_agent.setEnabled(i >= 0)
        self.notice.clear()

    def save_agent(self):
        agents = self.state["agents"]
        i = self.listing.currentRow()
        name = self.name.text().strip()
        if not name or any(a["name"] == name for j, a in enumerate(agents) if j != i):
            self.notice.setText("请填写不重复的名称。")
            return
        if i < 0:
            i = len(agents)
            agents.append(new_agent(name, REACT))
        agents[i].update(
            name=name,
            strategy=self.strategy.currentText(),
            limit=self.limit.value(),
            memory_read=self.memory_read.isChecked(),
            memory_extract=self.memory_extract.isChecked(),
            context_k=self.context_window.value(),
            prompt=self.prompt.toPlainText(),
            tools=[k for k, w in self.permissions.items() if w.isChecked()]
            + [key for grant in self.service_grants.values() for key in grant.granted],
        )
        if not agents[i]["memory_read"]:
            for session in self.state["sessions"]:
                if session["agent"] == agents[i]["id"]:
                    session.pop("memory_index", None)
        if not agents[i]["memory_extract"]:
            for session in self.state["sessions"]:
                if session["agent"] == agents[i]["id"]:
                    for turn in session["turns"]:
                        turn.pop("memory_pending", None)
        self.refresh_agents(i)
        self.restart_memory()
        if self.save():
            self.notice.setText("已保存")

    def delete_agent(self):
        i = self.listing.currentRow()
        if i < 0:
            return
        if (
            QMessageBox.question(self, "删除智能体", "历史对话会保留为只读记录。确认删除？")
            == QMessageBox.Yes
        ):
            self.state["agents"].pop(i)
            self.restart_memory()
            self.refresh_agents()
            self.refresh_sessions()
            self.save()

    def tool_page(self):
        page = self.page("工具中心")
        mcp, layout = panel()
        page.addWidget(mcp)
        row(
            layout,
            symbol("tools"),
            label("MCP 服务", "heading"),
            None,
            button("添加服务", lambda: self.edit_server(None), "primary"),
        )
        self.server_list = QVBoxLayout()
        layout.addLayout(self.server_list)
        self.rebuild_servers()
        auth, auth_box = panel()
        page.addWidget(auth)
        row(
            auth_box,
            symbol("models"),
            label("认证管理", "heading"),
            None,
            button("新建认证", lambda: self.edit_credential(None), "primary"),
        )
        self.auth_list = QVBoxLayout()
        auth_box.addLayout(self.auth_list)
        self.rebuild_credentials()
        self.tool_checks = {}
        sandbox_card(self, page)
        file_card(self, page)
        for k, (title, desc, param, _) in TOOLS.items():
            card, box = panel()
            page.addWidget(card)
            check = Switch("全局启用")
            check.setChecked(k in self.state["enabled"])
            self.tool_checks[k] = check
            check.toggled.connect(self.save_tools)
            header = row(box, symbol(k, 22), label(title, "heading"), label(k, "pill"), None, check)
            check.setToolTip(desc)
            entry = QLineEdit() if param else None
            output = label("", wrap=True)
            output.hide()
            test = button("本地测试", lambda _, key=k, e=entry, o=output: self.try_tool(key, e, o))
            if entry is not None:
                entry.setPlaceholderText({"expression": "(18+6)*7", "text": "输入要统计的文本"}[param])
                row(box, entry, test)
            else:
                header.addWidget(test)
            box.addWidget(output)
        page.addStretch()

    def test_sandbox(self):
        self.sandbox_test.setEnabled(False)
        self.sandbox_status.setText("正在检测…")
        self.sandbox_worker = Worker(sandbox_probe, 35)
        self.sandbox_worker.finished.connect(self.sandbox_finished)
        self.sandbox_worker.start()

    def sandbox_finished(self):
        self.sandbox_status.setText(self.sandbox_worker.outcome[1])
        self.sandbox_worker.deleteLater()
        self.sandbox_worker = None
        self.sandbox_test.setEnabled(True)
        if self.closing:
            self.close()

    def edit_credential(self, key, parent=None):
        dlg = CredentialDialog(parent or self, self.credentials, key)
        accepted = dlg.exec() == QDialog.Accepted
        dlg.deleteLater()
        if accepted:
            self.rebuild_credentials()
            self.rebuild_servers()
            return dlg.credential_id
        return None

    def remove_credential(self, key):
        count = len(self.credentials.linked(key))
        if (
            QMessageBox.question(
                self, "删除认证", f"确认删除认证及其密钥？{count} 个关联服务将无法调用，需重新绑定。"
            )
            != QMessageBox.Yes
        ):
            return
        try:
            self.credentials.remove(key)
        except (OSError, ValueError):
            QMessageBox.warning(self, "删除失败", "请检查 .env 条目及配置文件权限。")
            return
        self.rebuild_credentials()
        self.rebuild_servers()

    def rebuild_credentials(self):
        layout = self.auth_list
        while layout.count():
            w = layout.takeAt(0).widget()
            w.hide()
            w.deleteLater()
        for key, item in self.credentials.items.items():
            card = QWidget()
            box = QVBoxLayout(card)
            box.setContentsMargins(0, 6, 0, 6)
            storage = "持久化" if item["env_key"] else "临时"
            status = "已加载" if key in self.credentials.secrets else "需补充密钥"
            row(
                box,
                label(item["name"], "heading", True),
                label(TYPES[item["type"]], "pill"),
                None,
                button("编辑", lambda _, k=key: self.edit_credential(k)),
                button("删除", lambda _, k=key: self.remove_credential(k), "danger"),
            )
            links = "、".join(s["name"] for s in self.credentials.linked(key)) or "未关联服务"
            box.addWidget(label(f"{storage} · {status}  /  {links}", wrap=True))
            layout.addWidget(card)

    def rebuild_servers(self):
        selected = {key for grant in self.service_grants.values() for key in grant.granted}
        self.service_grants.clear()
        for layout in (self.external_options, self.server_list):
            while layout.count():
                stale = layout.takeAt(0).widget()
                stale.hide()
                stale.deleteLater()
        servers = self.state["mcp_servers"]
        for server in servers:
            item = QWidget()
            box = QVBoxLayout(item)
            box.setContentsMargins(0, 8, 0, 8)
            switch = Switch("全局启用")
            switch.setChecked(server["enabled"])
            switch.toggled.connect(lambda on, s=server: self.toggle_server(s, on))
            title = label(server["name"], "heading", True)
            title.setToolTip(server["target"])
            row(
                box,
                title,
                label(server["transport"].upper(), "pill"),
                None,
                switch,
                button("编辑 / 重新发现", lambda _, s=server: self.edit_server(s)),
                button("删除", lambda _, s=server: self.remove_server(s), "danger"),
            )
            if key := server.get("credential_id"):
                auth = self.credentials.items.get(key)
                title_ = auth["name"] if auth else "已删除，请重新绑定"
                if auth and key not in self.credentials.secrets:
                    title_ += " · 需补充密钥"
                box.addWidget(label("认证 · " + title_, wrap=True))
            count = label(f"{len(server['tools'])} 个工具")
            count.setToolTip("<p>" + escape("、".join(t["name"] for t in server["tools"])) + "</p>")
            box.addWidget(count)
            self.server_list.addWidget(item)
            if server["tools"]:
                grant = ServiceGrant(server, selected)
                self.service_grants[server["id"]] = grant
                self.external_options.addWidget(grant)

    def toggle_server(self, server, on):
        server["enabled"] = on
        if grant := self.service_grants.get(server["id"]):
            grant.toggle.setEnabled(on)
        self.save()

    def edit_server(self, old):
        dialog = ServerDialog(self, old)
        if dialog.exec() == QDialog.Accepted:
            self.replace_server(old, dialog.server)
        dialog.deleteLater()

    def remove_server(self, server):
        if (
            QMessageBox.question(self, "删除 MCP 服务", "确认删除服务及关联的智能体授权？")
            == QMessageBox.Yes
        ):
            self.replace_server(server, None)

    def replace_server(self, old, new):
        servers = self.state["mcp_servers"]
        if old:
            obsolete = {alias(old, t) for t in old["tools"]}
            if new:
                obsolete.difference_update(alias(new, t) for t in new["tools"])
                servers[servers.index(old)] = new
            else:
                servers.remove(old)
            for agent in self.state["agents"]:
                agent["tools"] = [k for k in agent["tools"] if k not in obsolete]
        else:
            servers.append(new)
        self.rebuild_servers()
        self.rebuild_credentials()
        self.save()

    def save_tools(self):
        self.state["enabled"] = [k for k, w in self.tool_checks.items() if w.isChecked()]
        self.save()

    def try_tool(self, key, entry, output):
        output.show()
        param = TOOLS[key][2]
        try:
            output.setText(execute(key, {param: entry.text()} if param else {}, self.state["enabled"]))
        except (ValueError, SyntaxError, ArithmeticError, TypeError) as exc:
            output.setText("无法执行：" + str(exc))

    def chat_page(self):
        page = self.page("对话工作台")
        split = QSplitter()
        split.setChildrenCollapsible(False)
        split.setHandleWidth(12)
        page.addWidget(split, 1)
        left, side = panel()
        left.setMinimumWidth(155)
        side.setContentsMargins(12, 16, 12, 16)
        side.addWidget(decorate(button(" 新建对话", self.new_chat, "primary"), "add", "white"))
        self.default_workspace = self.path.parent.parent / "workspace"
        self.workspace = ""
        self.pick = button("指定工作区", self.pick_workspace)
        self.reset_workspace = button("恢复默认目录", lambda: self.set_workspace(""))
        side.addWidget(self.pick)
        side.addWidget(self.reset_workspace)
        side.addWidget(label("历史会话"))
        self.history = QListWidget()
        self.history.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.history.currentRowChanged.connect(self.open_chat)
        self.history_empty = label("暂无历史会话")
        self.history_empty.setAlignment(Qt.AlignCenter)
        side.addWidget(self.history_empty)
        side.addWidget(self.history)
        self.remove_chat = decorate(
            button(" 删除对话", self.delete_chat, "danger"), "trash", "#c56b79", 16
        )
        side.addWidget(self.remove_chat)
        split.addWidget(left)
        center, box = panel()
        center.setMinimumWidth(350)
        self.selector = Select()
        self.selector.setMaximumWidth(165)
        self.selector.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.mode = label("", "pill")
        self.mode.setFixedHeight(29)
        self.context_meter = ContextMeter()
        header = row(box, symbol("bot", 22), self.selector, self.context_meter, self.mode)
        header.setStretch(1, 5)
        header.setStretch(2, 4)
        header.setAlignment(self.mode, Qt.AlignRight | Qt.AlignVCenter)
        self.detail = label("")
        self.detail.setContentsMargins(32, 0, 0, 0)
        box.addWidget(self.detail)
        self.messages = QStackedWidget()
        box.addWidget(self.messages, 1)
        self.welcome = QWidget()
        intro = QVBoxLayout(self.welcome)
        intro.setContentsMargins(0, 0, 0, 0)
        intro.setSpacing(12)
        intro.addStretch()
        intro.addWidget(symbol("logo", 52), 0, Qt.AlignHCenter)
        self.welcome_title = label("", "hero")
        intro.addWidget(self.welcome_title, 0, Qt.AlignHCenter)
        self.welcome_note = label("", wrap=True)
        self.welcome_note.setAlignment(Qt.AlignCenter)
        intro.addWidget(self.welcome_note)
        self.setup_model = button("前往模型管理", lambda: self.navigate(3), "primary")
        intro.addWidget(self.setup_model, 0, Qt.AlignHCenter)
        intro.addStretch()
        self.empty = QWidget()
        empty = QVBoxLayout(self.empty)
        empty.setSpacing(18)
        empty.addStretch()
        empty.addWidget(symbol("bot", 44), 0, Qt.AlignHCenter)
        empty.addWidget(label("创建你的第一个智能体", "hero"), 0, Qt.AlignHCenter)
        empty.addWidget(button("新建智能体", lambda: self.navigate(1), "primary"), 0, Qt.AlignHCenter)
        empty.addStretch()
        self.messages.addWidget(self.empty)
        self.messages.addWidget(self.welcome)
        self.chat = ChatView()
        self.chat.artifact.connect(self.show_artifact)
        self.messages.addWidget(self.chat)
        self.history_setup = button("配置模型后继续对话", lambda: self.navigate(3), "primary")
        box.addWidget(self.history_setup, 0, Qt.AlignHCenter)
        self.resume_button = button("继续任务", self.continue_task)
        box.addWidget(self.resume_button, 0, Qt.AlignRight)
        composer, write = panel("composer")
        write.setContentsMargins(12, 9, 10, 10)
        write.setSpacing(4)
        self.input = Composer()
        self.input.setObjectName("message")
        self.input.setFixedHeight(60)
        self.input.send.connect(self.send)
        write.addWidget(self.input)
        self.submit = decorate(button(" 发送", self.send, "primary"), "send", "white")
        self.pause = button("暂停", self.toggle_pause)
        self.pause.hide()
        self.stop = button("停止", self.cancel, "danger")
        self.stop.hide()
        self.input.setToolTip("输入 / 选择技能，Enter 发送，Shift + Enter 换行")
        row(write, None, self.pause, self.stop, self.submit)
        box.addWidget(composer)
        split.addWidget(center)
        right, column = panel()
        right.setMinimumWidth(202)
        column.setContentsMargins(14, 16, 14, 12)
        column.setSpacing(9)
        row(column, symbol("trace"), label("任务追踪", "heading"), None)
        self.status = label("等待任务", "status")
        self.trace_turn = Select()
        self.trace_turn.setAccessibleName("查看任务轮次")
        self.trace_turn.currentIndexChanged.connect(self.show_trace)
        column.addWidget(self.trace_turn)
        column.addWidget(self.status)
        self.elapsed = label("—", "metric")
        self.tokens = label("—", "metric")
        row(column, label("耗时"), None, self.elapsed)
        self.total_context = label("", "metric")
        self.total_context_label = label("峰值上下文")
        row(column, self.total_context_label, None, self.total_context)
        self.total_context_label.setToolTip("各轮主请求中最大的输入 Token 数，≈ 表示本地估算。")
        row(column, label("Token"), None, self.tokens)
        self.breakdown = label("", wrap=True)
        self.breakdown.setTextFormat(Qt.RichText)
        column.addWidget(self.breakdown)
        self.clock = QTimer(self)
        self.clock.setInterval(100)
        self.clock.timeout.connect(self.tick)
        self.anchor = None
        self.trace_refresh = QTimer(self)
        self.trace_refresh.setSingleShot(True)
        self.trace_refresh.setInterval(60)
        self.trace_refresh.timeout.connect(self.show_trace)
        self.trace_tabs = QWidget()
        tabs = QHBoxLayout(self.trace_tabs)
        tabs.setContentsMargins(0, 0, 0, 0)
        tabs.setSpacing(3)
        self.trace_group = QButtonGroup(self)
        for i, title in enumerate(("概览", "步骤", "上下文")):
            tab = button(title, self.show_trace, "traceTab")
            tab.setCheckable(True)
            self.trace_group.addButton(tab, i)
            tabs.addWidget(tab, 1)
        self.trace_group.button(0).setChecked(True)
        column.addWidget(self.trace_tabs)
        self.context_step = Select()
        self.context_step.setAccessibleName("上下文请求快照")
        self.context_step.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.context_step.currentIndexChanged.connect(self.show_trace)
        column.addWidget(self.context_step)
        self.trace = QTextBrowser()
        column.addWidget(self.trace)
        split.addWidget(right)
        split.setSizes([190, 525, 265])
        split.setStretchFactor(1, 1)
        self.selector.currentIndexChanged.connect(self.describe)

    def describe(self):
        i = self.selector.currentIndex()
        strategy = self.state["agents"][i]["strategy"] if i >= 0 else "智能体已删除 · 只读"
        path = getattr(self, "workspace", "")
        title = (Path(path).name or path) if path else "默认工作区"
        self.detail.setText(
            strategy + ("  ·  " + (title[:10] + "…" if len(title) > 10 else title) if path else "")
        )
        self.detail.setToolTip(str(path or self.default_workspace))

    def refresh_sessions(self):
        self.history.blockSignals(True)
        self.history.clear()
        for s in self.state["sessions"]:
            item = QListWidgetItem(s["title"])
            item.setToolTip(s["title"])
            self.history.addItem(item)
        self.history.blockSignals(False)
        self.new_chat()

    def show_artifact(self, item):
        try:
            root = Path(self.workspace or self.default_workspace)
            if root != Path(item["root"]):
                raise ValueError("请先切换回生成文件时的工作区。")
            preview(self, root, item)
        except (OSError, KeyError, TypeError, UnicodeError):
            QMessageBox.warning(self, "文件不可用", "文件不存在或无法读取。")
        except ValueError as exc:
            QMessageBox.warning(self, "文件不可用", str(exc))

    def pick_workspace(self):
        path = QFileDialog.getExistingDirectory(
            self, "选择会话工作区", self.workspace or str(self.default_workspace.parent)
        )
        if path:
            self.set_workspace(path)

    def set_workspace(self, path):
        if self.worker:
            return
        if self.session and path != self.workspace:
            previous = self.session.copy()
            self.session["workspace"] = path
            self.session.pop("summary", None)
            if not self.save():
                self.session.clear()
                self.session.update(previous)
                return
        self.workspace = path
        self.update_workspace()

    def update_workspace(self):
        self.pick.setText("更改工作区" if self.workspace else "指定工作区")
        self.pick.setToolTip(str(self.workspace or self.default_workspace))
        self.reset_workspace.setVisible(bool(self.workspace))
        self.describe()

    def continue_task(self):
        if self.worker or not self.session:
            return
        t = self.pending_task()
        if not t:
            return
        if t.get("workspace", "") != self.workspace:
            QMessageBox.information(
                self,
                "继续任务",
                "请先切换回检查点所在工作区：\n" + str(t.get("workspace") or self.default_workspace),
            )
            return
        self.send(resume=t["checkpoint"])

    def pending_task(self):
        if self.session:
            for t in reversed(self.session["turns"]):
                if t.get("checkpoint") and not t.get("continued"):
                    return t

    def new_chat(self):
        self.history.setCurrentRow(-1)
        self.open_chat(-1)
        self.input.setFocus()

    def open_chat(self, index):
        self.session = self.state["sessions"][index] if index >= 0 else None
        self.selector.setEnabled(index < 0 and bool(self.state["agents"]))
        if self.session:
            self.selector.setCurrentIndex(self.selector.findData(self.session["agent"]))
        elif self.selector.currentIndex() < 0:
            self.selector.setCurrentIndex(0)
        self.workspace = self.session.get("workspace", "") if self.session else ""
        self.update_workspace()
        self.remove_chat.setEnabled(index >= 0)
        self.input.clear()
        self.render()
        self.select_latest()

    def delete_chat(self):
        if (
            self.session
            and QMessageBox.question(
                self, "删除对话", "确认删除这段对话和执行记录？工作区中的本地文件将保留。"
            )
            == QMessageBox.Yes
        ):
            self.state["sessions"].pop(self.history.currentRow())
            self.restart_memory()
            self.refresh_sessions()
            self.save()

    def update_context_meter(self):
        turns = self.session["turns"] if self.session else []
        online = self.active_model and self.active_model["code"] != "offline"
        if online and self.selector.currentIndex() >= 0:
            for turn in reversed(turns):
                if turn.get("offline"):
                    continue
                ctx = (turn.get("trace") or {}).get("context")
                if ctx and ("retained" in ctx or ctx.get("samples")):
                    self.selector.setMinimumWidth(108)
                    used, source = current_context(turn["trace"])
                    self.context_meter.display(used, ctx["limit"], source)
                    return
                if turn["status"] == "已完成":
                    break
        self.context_meter.hide()
        self.selector.setMinimumWidth(165)

    def render(self, keep_position=False):
        self.update_context_meter()

        self.history_empty.setVisible(not self.state["sessions"])
        empty = not self.session and not self.state["agents"]
        self.selector.setPlaceholderText(
            "暂无智能体" if empty else "智能体已删除" if self.session else ""
        )
        self.detail.setVisible(not empty)
        ready = self.active_model is not None
        can_send = ready and self.selector.currentIndex() >= 0
        self.resume_button.setVisible(
            bool(
                can_send
                and not self.worker
                and self.active_model["code"] != "offline"
                and self.pending_task()
            )
        )
        self.input.setEnabled(can_send)
        self.submit.setEnabled(can_send)
        self.input.parentWidget().setVisible(can_send)
        self.history_setup.setVisible(
            bool(self.session) and not ready and self.selector.currentIndex() >= 0
        )
        if not self.session:
            self.welcome_title.setText("今天想完成什么任务？" if ready else "先配置对话模型")
            self.welcome_note.setVisible(not ready and bool(self.welcome_note.text()))
            self.setup_model.setVisible(not ready)
            self.messages.setCurrentWidget(self.empty if ready and empty else self.welcome)
            return
        self.messages.setCurrentWidget(self.chat)
        self.chat.display(self.session["turns"], keep_position)

    def select_latest(self):
        turns = self.session["turns"] if self.session else []
        self.trace_page = None
        self.trace_group.button(0).setChecked(True)
        self.trace_turn.blockSignals(True)
        self.trace_turn.clear()
        self.trace_turn.addItems([f"第 {i + 1} 轮" for i in range(len(turns))])
        if len(turns) > 1:
            self.trace_turn.addItem("全部轮次")
        self.trace_turn.setCurrentIndex(len(turns) - 1)
        self.trace_turn.setVisible(len(turns) > 1)
        self.trace_turn.blockSignals(False)
        self.show_trace()

    def tick(self):
        if self.anchor:
            ms, start = self.anchor
            if self.session and self.trace_turn.currentIndex() >= len(self.session["turns"]) - 1:
                self.elapsed.setText(duration(self.prior_ms + ms + (time.monotonic() - start) * 1000))

    def queue_trace_refresh(self):
        if (
            self.session
            and self.trace_turn.currentIndex() >= len(self.session["turns"]) - 1
            and not self.trace_refresh.isActive()
        ):
            self.trace_refresh.start()

    def show_trace(self):
        self.trace_refresh.stop()
        index = self.trace_turn.currentIndex()
        turns = self.session["turns"] if self.session else []
        combined = bool(turns) and index == len(turns)
        t = turns[-1] if combined else turns[index] if index >= 0 else None
        state = t["status"] if t else ""
        tone = (
            "idle"
            if combined
            else {
                "已完成": "done",
                "运行中": "running",
                "待接续": "paused",
                "正在暂停": "paused",
                "已暂停": "paused",
                "已停止": "idle",
                "": "idle",
            }.get(state, "error")
        )
        if self.status.property("tone") != tone:
            self.status.setProperty("tone", tone)
            self.status.style().unpolish(self.status)
            self.status.style().polish(self.status)
            self.status.update()
        self.status.setText(
            (state if state in {item.value for item in RunState} else "运行失败") if t else "等待任务"
        )
        trace = aggregate(turns) if combined else t.get("trace") if t else None
        self.prior_ms = 0
        missing = []
        for widget in (self.total_context_label, self.total_context):
            widget.setVisible(combined)
        self.elapsed.setText(duration(trace["elapsed"] if trace else None))
        total, detail = summary(
            trace, all(x.get("offline") for x in turns) if combined else t and t.get("offline")
        )
        if combined:
            self.prior_ms = (trace["elapsed"] or 0) - (t.get("trace") or {}).get("elapsed", 0)
            self.status.setText(
                f"共 {len(turns)} 轮 · 完成 {sum(x['status'] == '已完成' for x in turns)} 轮"
            )
            prefix = "≈ " if trace["estimated"] else ""
            self.total_context.setText(
                f"{prefix}{trace['peak']:,}" if trace["peak"] is not None else "—"
            )
            missing = [
                title
                for title, key in (
                    ("耗时", "missing_time"),
                    ("用量", "missing_usage"),
                    ("上下文", "missing_context"),
                )
                if trace[key]
            ]
            if missing:
                detail = (
                    "部分轮次缺少"
                    + "、".join(missing)
                    + (" · " + detail if "部分用量" in detail else "")
                )
        self.tokens.setText(total)
        self.breakdown.setText(detail if combined and missing else token_chart(trace, detail))
        self.breakdown.setAccessibleName(detail)
        self.breakdown.setVisible(bool(detail))
        self.trace_tabs.setVisible(bool(trace))
        mode = self.trace_group.checkedId()
        samples = ((trace or {}).get("context") or {}).get("samples", [])
        if index != getattr(self, "context_turn", None) or self.trace_page is None:
            self.context_turn = index
            self.context_step.blockSignals(True)
            self.context_step.clear()
            self.context_step.addItem("最新请求", -1)
            self.context_step.blockSignals(False)
        if mode == 2 and samples:
            for n in range(self.context_step.count() - 1, len(samples)):
                step = samples[n]["step"]
                self.context_step.addItem(
                    f"请求 {n + 1} · 步骤 {step}" if step else f"请求 {n + 1} · 未发送", n
                )
        self.context_step.setVisible(mode == 2 and len(samples) > 1 and not t.get("offline"))
        if t and not trace:
            self.trace.setHtml(overview(t))
            return
        selected = self.context_step.currentData() if mode == 2 else None
        page = (index, mode, selected)
        bar = self.trace.verticalScrollBar()
        previous = bar.value() if getattr(self, "trace_page", None) == page else 0
        follow = bar.value() >= bar.maximum() - 8
        self.trace_page = page
        if combined:
            html = (
                overview({"trace": trace})
                if mode == 0
                else all_steps(turns)
                if mode == 1
                else all_context(trace)
            )
        elif t:
            html = context_view(t, selected) if mode == 2 else (overview, timeline)[mode](t)
        else:
            html = ""
        self.trace.setHtml(html)
        bar.setValue(bar.maximum() if mode == 1 and follow and state == "运行中" else previous)

    def memory_secrets(self):
        return [
            *(cfg.get("key") for cfg in self.configs.values()),
            *self.credentials.secrets.values(),
        ]

    def send(self, *, resume=None):
        query = (
            "继续上次未完成的任务，根据交接记录核实进度，避免重复执行已完成的操作。"
            if resume
            else self.input.toPlainText().strip()
        )
        i = self.selector.currentIndex()
        if self.worker or not query or i < 0:
            return
        agent = copy.deepcopy(self.state["agents"][i])
        if not self.active_model:
            self.navigate(3)
            return
        cfg = self.active_model.copy()
        if not resume and cfg["code"] != "offline":
            try:
                item, task = command(query, self.library.items)
                if item and not task.strip():
                    raise ValueError("请在技能名后输入任务。")
            except ValueError as exc:
                QMessageBox.warning(self, "无法使用技能", str(exc))
                return
        if not self.session:
            self.session = {
                "workspace": self.workspace,
                "agent": agent["id"],
                "title": query.replace("\n", " ")[:42],
                "turns": [],
            }
            self.state["sessions"].insert(0, self.session)
            self.history.blockSignals(True)
            item = QListWidgetItem(self.session["title"])
            item.setToolTip(query[:160])
            self.history.insertItem(0, item)
            self.history.setCurrentRow(0)
            self.history.blockSignals(False)
            self.selector.setEnabled(False)
            self.remove_chat.setEnabled(True)
        turns = self.session["turns"]
        offline = cfg["code"] == "offline"
        session_id = self.session.setdefault("id", ident())
        task_id = ident()
        workspace = self.workspace
        secrets = self.memory_secrets()
        memory_index = self.session.get("memory_index")
        previous_summary = self.session.get("summary")
        context, interrupted = session_history(turns, offline)
        turns.append(
            {
                "id": task_id,
                "parent": resume["task"] if resume else None,
                "query": query,
                "offline": offline,
                "answer": "",
                "name": agent["name"],
                "status": "运行中",
                "log": [],
            }
        )
        if not resume:
            self.input.clear()
        self.render()
        self.resume_button.hide()
        self.select_latest()

        servers = copy.deepcopy(self.state["mcp_servers"])
        controller = self.controller = RunController()
        approval = self.approval = Approval()
        execution = self.state.get("execution")

        async def job(bus):
            engine = Runtime(
                agent,
                cfg,
                self.state["enabled"],
                bus,
                servers,
                controller,
                self.credentials,
                execution=execution,
                approve=lambda code: approval.request(bus, code),
            )
            if offline:
                return await engine.run(context, query)
            root = Path(workspace) if workspace else self.default_workspace
            if not workspace:
                try:
                    root.mkdir(exist_ok=True)
                except OSError as exc:
                    raise ValueError("无法创建默认工作区。") from exc
            if not root.is_dir():
                raise ValueError("会话工作区不可用，请重新指定目录。")
            store = SessionStore(
                root, session_id, task_id, [cfg.get("key"), *self.credentials.secrets.values()]
            )
            return await engine.run(
                context,
                query,
                store=store,
                skill_root=self.path.parent.parent,
                memory=MemoryStore(self.path.with_name("memory.db"), secrets=secrets)
                if agent.get("memory_read")
                else None,
                memory_index=memory_index,
                summary=previous_summary,
                resume=resume,
                interrupted=interrupted,
            )

        self.start(job, False)

    def start(self, job, probe):
        if self.memory_worker:
            self.background_controller.request(RunEvent.PAUSE)
        self.probing = probe
        self.worker = Worker(job, 20 if probe else None)
        self.worker.event.connect(self.receive)
        self.worker.finished.connect(self.finish)
        for w in [
            *self.nav,
            self.history.parentWidget(),
            self.input,
            self.submit,
            self.provider,
            self.model,
            self.url,
            self.key,
            self.stream,
            self.test,
        ]:
            w.setEnabled(False)
        self.stack.widget(3).setEnabled(False)
        self.submit.hide()
        self.pause.setText("暂停")
        self.pause.setEnabled(False)
        self.pause.setVisible(not probe)
        self.stop.setVisible(not probe)
        self.worker.start()

    def toggle_pause(self):
        if not self.worker or self.probing:
            return
        self.pause.setEnabled(False)
        self.controller.request(self.pause_event)

    def receive(self, kind, data):
        t = self.session["turns"][-1]
        if kind == EventType.ARTIFACT:
            item = json.loads(data)
            item["root"] = str(self.workspace or self.default_workspace)
            files = t.setdefault("artifacts", [])
            files[:] = [f for f in files if Path(f["path"]) != Path(item["path"])]
            files.append(item)
            self.chat.display(self.session["turns"],keep_position=True)
        elif kind == EventType.CODE_APPROVAL:
            pending = self.approval.pending
            if pending and not self.closing:
                dialog = self.approval_dialog = ApprovalDialog(self, *pending)
                dialog.finished.connect(lambda: setattr(self, "approval_dialog", None))
                dialog.open()
        elif kind == EventType.MEMORY_INDEX:
            self.session["memory_index"] = json.loads(data)
        elif kind == EventType.SUMMARY:
            self.session["summary"] = json.loads(data)
        elif kind == EventType.CHECKPOINT:
            t["checkpoint"] = json.loads(data)
            t["workspace"] = self.workspace
        elif kind == EventType.TRACE:
            trace = t["trace"] = json.loads(data)
            self.update_context_meter()
            self.anchor = (trace["elapsed"], time.monotonic())
            self.queue_trace_refresh()
        elif kind == EventType.STATE:
            state = RunState(data)
            suspended = state in (RunState.PAUSED, RunState.PAUSING)
            self.pause_event = RunEvent.RESUME if suspended else RunEvent.PAUSE
            self.pause.setText("恢复" if suspended else "暂停")
            self.pause.setEnabled(suspended or state is RunState.RUNNING)
            t["status"] = data
            if state in (RunState.RUNNING, RunState.PAUSING):
                self.clock.start()
            else:
                self.clock.stop()
            self.show_trace()
        elif kind in (EventType.LOG, EventType.TOOL_COMPLETED):
            t["log"].append(data)
            self.queue_trace_refresh()
        elif kind == EventType.RESET:
            t["answer"] = ""
            self.render()
        elif kind == EventType.TOKEN:
            t["answer"] += data
            self.chat.stream(t["answer"])

    def cancel(self):
        if self.worker:
            self.worker.stop_flag.set()

    def finish(self):
        if self.approval_dialog:
            self.approval_dialog.reject()
        status, result = self.worker.outcome
        self.worker.deleteLater()
        self.worker = None
        for w in [
            *self.nav,
            self.history.parentWidget(),
            self.provider,
            self.stream,
            self.stack.widget(3),
        ]:
            w.setEnabled(True)
        for w in [self.model, self.url, self.key, self.test]:
            w.setEnabled(True)
        self.submit.show()
        self.pause.hide()
        self.stop.hide()
        if self.probing:
            self.render()
            self.show_model_status(result)
        else:
            self.clock.stop()
            self.anchor = None
            t = self.session["turns"][-1]
            if status == "ok":
                t.update(answer=result, status="待接续" if t.get("checkpoint") else "已完成")
                agent = next((a for a in self.state["agents"] if a["id"] == self.session["agent"]), {})
                if agent.get("memory_extract"):
                    mark_turn(t, self.active_model, self.memory_secrets())
                if t.get("parent"):
                    for old in self.session["turns"]:
                        if old.get("id") == t["parent"]:
                            old["continued"] = t["id"]
            else:
                if t["status"] not in ("已停止", "已超时", "运行失败"):
                    t["status"] = result
                t["error"] = result
                t["log"].append(result)
            self.render(keep_position=True)
            self.show_trace()
            self.save()
            self.input.setFocus()
        if self.closing:
            self.close()
        elif self.memory_worker:
            self.background_controller.request(RunEvent.RESUME)
        else:
            self.schedule_memory()

    def restart_memory(self):
        if self.memory_worker:
            self.memory_worker.stop_flag.set()
        else:
            self.memory_timer.start(0)

    def schedule_memory(self):
        cfg = self.active_model
        if self.closing or self.worker or self.memory_worker or not cfg or cfg["code"] == "offline":
            return
        endpoint = binding(cfg)
        agents = {a["id"]: a for a in self.state["agents"] if a.get("memory_extract")}
        for session in self.state["sessions"]:
            agent = agents.get(session["agent"])
            if not agent:
                continue
            batch = next_batch(session["turns"], endpoint)
            if not batch or batch[-1].get("memory_failures", 0) >= 3:
                continue
            retry = batch[-1].get("memory_retry", 0) - time.time()
            if retry > 0:
                self.memory_timer.start(min(30000, int(retry * 1000) + 1))
                continue
            self.launch_memory(session, batch, agent.copy(), cfg.copy())
            break

    def launch_memory(self, session, batch, agent, cfg):
        self.memory_batch = batch
        self.memory_snapshot = None
        self.background_controller = controller = RunController(timeout=90)
        last = batch[-1]
        last["memory_status"] = "处理中"
        turns = [{k: t[k] for k in ("id", "query", "answer")} for t in batch]
        store = MemoryStore(self.path.with_name("memory.db"), secrets=self.memory_secrets())

        async def job(bus):
            return await process_batch(
                bus, controller, store, session["id"], agent, cfg, turns, worker.stop_flag.is_set
            )

        self.memory_worker = worker = Worker(job, None)
        worker.event.connect(self.memory_event)
        worker.finished.connect(self.memory_finished)
        worker.start()

    def memory_event(self, kind, data):
        if kind == EventType.TRACE:
            self.memory_snapshot = json.loads(data)

    def memory_finished(self):
        worker = self.memory_worker
        self.memory_worker = None
        worker.job = None
        worker.deleteLater()
        last = self.memory_batch[-1]
        if self.memory_snapshot:
            last.setdefault("memory_traces", []).append(self.memory_snapshot)
        if worker.outcome[0] == "ok":
            for t in self.memory_batch:
                t.pop("memory_pending", None)
            last["memory_status"] = "已完成"
            if self.stack.currentIndex() == 4:
                self.memory_page.load()
        elif worker.stop_flag.is_set():
            last["memory_status"] = "已暂停"
        else:
            failures = last.get("memory_failures", 0) + 1
            last["memory_failures"] = failures
            last["memory_retry"] = time.time() + 5 * failures
            last["memory_status"] = "待重试" if failures < 3 else "失败"
            if failures >= 3:
                for t in self.memory_batch:
                    t.pop("memory_pending", None)
        self.memory_batch = []
        self.save()
        if self.session:
            self.show_trace()
        if self.closing:
            self.close()
        else:
            self.memory_timer.start(0)

    def closeEvent(self, e):
        self.memory_timer.stop()
        if self.worker or self.memory_worker or self.sandbox_worker:
            self.closing = True
            self.cancel()
            if self.sandbox_worker:
                self.sandbox_worker.stop_flag.set()
            if self.memory_worker:
                self.memory_worker.stop_flag.set()
            e.ignore()
        else:
            e.accept()
