"""Desktop controls for the optional local Python sandbox."""

import asyncio
from concurrent.futures import Future, InvalidStateError
from dataclasses import asdict

from PySide6.QtWidgets import QDialog, QPlainTextEdit, QVBoxLayout

from .code_executor import NAME, Policy
from .event_bus import EventType
from .theme import Select, Switch, symbol
from .widgets import button, label, panel, row


class Approval:
    """A task-local reply channel. Only the notification crosses the event bus."""

    pending = None

    async def request(self, bus, code):
        reply = Future()
        self.pending = (code, reply)
        try:
            bus.publish(EventType.CODE_APPROVAL)
            return await asyncio.wrap_future(reply)
        finally:
            self.pending = None


class ApprovalDialog(QDialog):
    def __init__(self, parent, code, reply):
        super().__init__(parent)
        self.setObjectName("root")
        self.setWindowTitle("确认运行 Python")
        self.resize(660, 460)
        box = QVBoxLayout(self)
        box.setContentsMargins(22, 20, 22, 20)
        box.setSpacing(14)
        row(
            box,
            symbol("python"),
            label("Python 沙箱", "heading"),
            None,
            label("断网 · 临时容器", "pill"),
        )
        editor = QPlainTextEdit()
        editor.setReadOnly(True)
        editor.setPlainText(code)
        editor.setAccessibleName("待运行的代码")
        box.addWidget(editor)
        box.addWidget(label("运行结果和报错将发送给当前在线模型。", wrap=True))
        deny = button("拒绝本轮", self.reject)
        allow = button("仅运行这一次", self.accept, "primary")
        allow.setAutoDefault(False)
        deny.setDefault(True)
        row(box, None, deny, allow)
        deny.setFocus()

        def answer(status):
            try:
                reply.set_result(status == QDialog.Accepted)
            except InvalidStateError:
                pass  # The task was cancelled or timed out while the dialog was open.

        self.finished.connect(answer)
        self.finished.connect(self.deleteLater)


def choices(title, values, value):
    control = Select()
    control.setAccessibleName(title)
    for text, key in values:
        control.addItem(text, key)
    control.setCurrentIndex(control.findData(value))
    return control


def sandbox_card(window, page):
    card, box = panel()
    page.addWidget(card)
    check = Switch("全局启用")
    check.setChecked(NAME in window.state["enabled"])
    window.tool_checks[NAME] = check
    check.toggled.connect(window.save_tools)
    row(box, symbol("python", 22), label("Python 沙箱", "heading"), label("Docker", "pill"), None, check)
    policy = Policy.load(window.state.get("execution"))
    mode = choices("执行方式", [("每次确认", False), ("自动执行", True)], policy.automatic)
    seconds = choices("超时", [(f"{n} 秒", n) for n in (10, 30, 60)], policy.seconds)
    memory = choices("内存", [(f"{n} MB", n) for n in (128, 256, 512, 1024)], policy.memory)
    row(box, label("执行方式"), mode, label("超时"), seconds, label("内存"), memory, None)
    warning = label("自动执行无需逐次确认，输出和报错将发送给当前在线模型。", wrap=True)
    warning.setVisible(policy.automatic)
    box.addWidget(warning)

    def change():
        current = Policy(mode.currentData(), seconds.currentData(), memory.currentData())
        warning.setVisible(current.automatic)
        window.state["execution"] = asdict(current)
        window.save()

    for control in (mode, seconds, memory):
        control.currentIndexChanged.connect(change)
    window.sandbox_status = label("未检测", wrap=True)
    window.sandbox_test = button("测试环境", window.test_sandbox)
    window.sandbox_test.setToolTip("运行固定的 Python 版本检测脚本，无需授权智能体。")
    row(box, window.sandbox_status, window.sandbox_test).setStretch(0, 1)
