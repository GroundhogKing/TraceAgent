"""Skill library, Markdown editor and keyboard-accessible command picker."""

import re
from html import escape

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QIcon, QTextCursor
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QVBoxLayout,
)

from .chat_view import insert_answer
from .resource_view import Preview, ResourceDialog
from .theme import art, decorate
from .widgets import button, field, label, panel, row

TEMPLATE = """---
name: my-skill
description: 适用场景
metadata:
  display_name: 新技能
---

## 目标

## 执行步骤

## 输出要求
"""


class Editor(QDialog):
    def __init__(self, window, old):
        super().__init__(window)
        self.library = window.library
        self.old = old
        self.setObjectName("root")
        self.setWindowTitle("编辑技能" if old else "新建技能")
        self.resize(660, 560)
        box = QVBoxLayout(self)
        box.setContentsMargins(20, 20, 20, 20)
        self.source = field(box, "SKILL.md", QPlainTextEdit())
        self.source.setPlainText(old.source if old else TEMPLATE)
        self.error = label("", wrap=True)
        box.addWidget(self.error)
        save = button("保存技能", self.submit, "primary")
        save.setToolTip("保存后所有在线智能体均可使用，请勿写入敏感信息。")
        row(box, None, button("取消", self.reject), save)

    def submit(self):
        try:
            self.item = self.library.write(self.source.toPlainText(), self.old)
        except (ValueError, OSError, RuntimeError) as exc:
            self.error.setText(str(exc))
            return
        self.accept()


class SkillPage:
    def __init__(self, window):
        self.window = window
        self.library = window.library
        page = window.page("技能管理")
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索技能名称、标识或描述")
        self.search.setAccessibleName("搜索技能")
        row(
            page,
            self.search,
            button("刷新", self.reload),
            decorate(button(" 新建技能", lambda: self.edit(None), "primary"), "add", "white"),
        ).setStretch(0, 1)
        self.error = label("", wrap=True)
        page.addWidget(self.error)
        panes = QHBoxLayout()
        panes.setSpacing(16)
        page.addLayout(panes, 1)
        left, box = panel()
        left.setFixedWidth(238)
        panes.addWidget(left)
        self.count = label("", "heading")
        box.addWidget(self.count)
        self.listing = QListWidget()
        self.listing.setAccessibleName("技能列表")
        self.listing.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        box.addWidget(self.listing)
        right, detail = panel()
        panes.addWidget(right, 1)
        self.title = label("", "heading", True)
        detail.addWidget(self.title)
        self.key = label("", wrap=True)
        self.key.setTextInteractionFlags(Qt.TextSelectableByMouse)
        detail.addWidget(self.key)
        self.preview = Preview()
        self.preview.setOpenLinks(False)
        self.preview.setAccessibleName("技能正文")
        detail.addWidget(self.preview, 1)
        self.delete = button("删除", self.remove, "danger")
        self.modify = button("编辑技能", lambda: self.edit(self.selected))
        self.resources = decorate(button(" 技能资源", self.show_resources), "folder")
        row(detail, self.delete, None, self.resources, self.modify)
        self.search.textChanged.connect(lambda: self.show_items())
        self.listing.currentItemChanged.connect(self.select)
        self.show_items()

    def reload(self):
        self.library.reload()
        self.show_items(self.selected.name if self.selected else None)

    def show_items(self, key=None):
        self.listing.clear()
        self.error.setVisible(bool(self.library.errors))
        self.error.setText("\n".join(self.library.errors[:3]))
        query = self.search.text().strip().casefold()
        index = 0
        for skill in self.library.items.values():
            if query not in f"{skill.name} {skill.title} {skill.description}".casefold():
                continue
            if key == skill.name:
                index = self.listing.count()
            item = QListWidgetItem(QIcon(art("skills")), skill.title)
            item.setData(Qt.UserRole, skill.name)
            item.setToolTip(escape(skill.title + " · " + skill.description))
            self.listing.addItem(item)
        self.count.setText(
            f"全部技能  ·  {self.listing.count()}"
            if not query
            else f"搜索结果  ·  {self.listing.count()}"
        )
        self.listing.setCurrentRow(index)
        self.select(self.listing.currentItem())

    def select(self, current):
        skill = self.selected = self.library.items.get(current.data(Qt.UserRole)) if current else None
        self.preview.clear()
        for w in (self.modify, self.delete, self.key, self.resources):
            w.setVisible(bool(skill))
        if not skill:
            self.title.setText("没有匹配的技能" if self.search.text() else "暂无技能")
            return
        self.title.setText(skill.title)
        self.key.setText("/" + skill.name)
        cursor = self.preview.textCursor()
        cursor.insertText(skill.description + "\n")
        cursor.insertBlock()
        insert_answer(cursor, skill.body)
        self.preview.moveCursor(QTextCursor.Start)

    def show_resources(self):
        dialog = ResourceDialog(self.window, self.library.root, self.selected)
        dialog.exec()
        dialog.deleteLater()

    def edit(self, old):
        dialog = Editor(self.window, old)
        if dialog.exec():
            self.search.clear()
            self.show_items(dialog.item.name)
        dialog.deleteLater()

    def remove(self):
        skill = self.selected
        if (
            QMessageBox.question(
                self.window,
                "删除技能",
                f"确认删除「{skill.title}」的 SKILL.md？参考资料与素材将保留在本地。",
            )
            != QMessageBox.Yes
        ):
            return
        try:
            self.library.remove(skill)
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.warning(self.window, "删除失败", str(exc))
        self.reload()


class SkillPicker(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.input = window.input
        self.list = QListWidget(window)
        self.list.setObjectName("skillPicker")
        self.list.setAccessibleName("选择技能")
        self.list.setFocusPolicy(Qt.NoFocus)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.hide()
        self.list.itemClicked.connect(self.choose)
        self.input.installEventFilter(self)
        self.input.textChanged.connect(self.update)

    def update(self):
        self.list.hide()
        text = self.input.toPlainText()
        i = self.window.selector.currentIndex()
        if (
            not re.fullmatch(r"/[\w-]*", text)
            or i < 0
            or (self.window.active_model or {}).get("code") == "offline"
        ):
            return
        self.list.clear()
        for skill in self.window.library.items.values():
            if text[1:].casefold() in (skill.title + " " + skill.name).casefold():
                item = QListWidgetItem(QIcon(art("skills")), skill.title)
                item.setData(Qt.UserRole, skill.title)
                item.setToolTip(escape("/" + skill.name + " · " + skill.description))
                self.list.addItem(item)
        if not self.list.count():
            return
        self.list.setCurrentRow(0)
        rect = self.input.geometry()
        point = self.input.mapTo(self.window, self.input.rect().topLeft())
        height = min(self.list.count(), 4) * self.list.sizeHintForRow(0) + 16
        self.list.setGeometry(point.x(), point.y() - height - 12, rect.width(), height)
        self.list.show()
        self.list.raise_()

    def choose(self, item):
        self.input.setPlainText("/" + item.data(Qt.UserRole) + " ")
        self.input.moveCursor(QTextCursor.End)
        self.input.setFocus()

    def eventFilter(self, obj, event):
        if self.list.isVisible():
            if event.type() in (QEvent.FocusOut, QEvent.Hide, QEvent.Resize, QEvent.Move):
                self.list.hide()
            elif event.type() == QEvent.KeyPress:
                key = event.key()
                if key in (Qt.Key_Up, Qt.Key_Down):
                    self.list.setCurrentRow(
                        (self.list.currentRow() + (1 if key == Qt.Key_Down else -1)) % self.list.count()
                    )
                    return True
                if key in (Qt.Key_Enter, Qt.Key_Return, Qt.Key_Tab):
                    self.choose(self.list.currentItem())
                    return True
                if key == Qt.Key_Escape:
                    self.list.hide()
                    return True
        return False
