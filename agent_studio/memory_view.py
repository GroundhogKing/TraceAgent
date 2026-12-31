"""Read-only global memories."""

import re

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QFrame,
    QLineEdit,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .memory import ERRORS, MemoryStore
from .theme import art, symbol
from .widgets import label, panel


class MemoryPage:
    def __init__(self, window):
        self.window = window
        page = window.page("记忆管理")
        card, box = panel()
        page.addWidget(card, 1)
        box.setContentsMargins(24, 22, 24, 22)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索记忆")
        self.search.setAccessibleName("搜索记忆")
        self.search.addAction(QIcon(art("search", 18, "#74829a")), QLineEdit.LeadingPosition)
        box.addWidget(self.search)
        self.area = QScrollArea()
        self.area.setWidgetResizable(True)
        self.area.setStyleSheet("QScrollArea {background:white; border:none;}")
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.area.setAccessibleName("全局记忆")
        box.addWidget(self.area, 1)
        self.items = []
        self.failed = False
        self.search.textChanged.connect(self.render)

    def load(self):
        self.store = MemoryStore(
            self.window.path.with_name("memory.db"), secrets=self.window.memory_secrets()
        )
        self.failed = False
        try:
            self.items = [r["content"] for r in self.store.entries(active=True)]
        except ERRORS:
            self.items = []
            self.failed = True
        self.render()

    def render(self):
        query = self.search.text().strip().casefold()
        body = QWidget()
        body.setObjectName("memoryList")
        body.setStyleSheet("#memoryList {background:white;}")
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 12, 0)
        layout.setSpacing(0)
        matches = [text for text in self.items if query in text.casefold()]
        self.search.setVisible(bool(self.items))
        if not matches:
            title = "无法读取记忆" if self.failed else "没有匹配的记忆" if query else "还没有记忆"
            layout.addStretch()
            layout.addWidget(symbol("memory", 36), 0, Qt.AlignHCenter)
            layout.addSpacing(16)
            layout.addWidget(label(title, "heading"), 0, Qt.AlignHCenter)
            if self.failed:
                layout.addSpacing(8)
                layout.addWidget(label("请检查 data 目录的访问权限。"), 0, Qt.AlignHCenter)
        for index, text in enumerate(matches):
            if index:
                divider = QFrame()
                divider.setFixedHeight(1)
                divider.setStyleSheet("background:#e8edf5;")
                layout.addWidget(divider)
            layout.addSpacing(16)
            # Qt labels cannot break long identifiers. Keep stored/searchable text intact.
            display = re.sub(r"([!-~]{32})(?=[!-~])", r"\1" + "\u200b", text)
            content = label(display, "memoryText", True)
            content.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
            content.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            layout.addWidget(content)
            layout.addSpacing(16)
        layout.addStretch()
        old = self.area.takeWidget()
        if old is not None:
            old.deleteLater()
        self.area.setWidget(body)
