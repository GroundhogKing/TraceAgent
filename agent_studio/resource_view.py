"""Local skill resource browser and text editor."""

from html import escape
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QSizePolicy,
    QTextBrowser,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from .chat_view import insert_answer
from .skill_resources import BINARY, GROUPS, TEXT, Resources, decode, digest, is_text, limit, read_file
from .theme import Select, art, decorate
from .widgets import button, field, label, panel, row


class ResourceLabel(QLabel):
    def __init__(self, style):
        super().__init__()
        self.setObjectName(style)
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.full = ""

    def display(self, value):
        self.full = value
        self.setToolTip(escape(value))
        self.setText(self.fontMetrics().elidedText(value, Qt.ElideMiddle, self.width()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.display(self.full)


class Preview(QTextBrowser):
    def loadResource(self, kind, url):
        return None


class ResourceEditor(QDialog):
    def __init__(self, parent, path=None, source=None):
        super().__init__(parent)
        self.setObjectName("root")
        self.setWindowTitle("编辑资源" if path else "导入资源" if source else "新建资源")
        self.resize(620, 480)
        self.files = parent.files
        self.previous = parent.previous if path else None
        box = QVBoxLayout(self)
        box.setContentsMargins(20, 20, 20, 20)
        box.setSpacing(10)
        self.group = Select()
        for key, title in GROUPS.items():
            self.group.addItem(title, key)
        group = parent.group
        self.binary = None
        name = ""
        content = ""
        if path:
            group, name = path.split("/", 1)
            content = parent.content
        elif source:
            name = source.name
            if not is_text(name):
                group = "assets"
            data = read_file(source, limit(group + "/" + name))
            if is_text(name):
                content = decode(data)
            else:
                self.binary = data
        self.group.setCurrentIndex(self.group.findData(group))
        self.group.setEnabled(not path and self.binary is None)
        self.group.setAccessibleName("资源类型")
        self.name = QLineEdit(name)
        self.name.setAccessibleName("文件名")
        self.name.setReadOnly(bool(path) or self.binary is not None)
        self.name.setPlaceholderText("文件名，如 checklist.md")
        row(box, self.group, self.name).setStretch(1, 1)
        if self.binary is None:
            self.editor = field(box, "资源内容", QPlainTextEdit())
            self.editor.setPlainText(content)
            box.addWidget(label("在线智能体可按需读取这些内容，请勿写入密钥或隐私资料。", wrap=True))
        else:
            box.addWidget(label("二进制素材仅保存在本地。"))
            self.resize(530, 190)
        self.error = label("", wrap=True)
        box.addWidget(self.error)
        row(box, None, button("取消", self.reject), button("保存资源", self.submit, "primary"))

    def submit(self):
        self.path = self.group.currentData() + "/" + self.name.text().strip()
        try:
            data = self.binary
            if data is None:
                if not is_text(self.path):
                    raise ValueError("文本请使用 .md、.txt、.json 或 .csv 扩展名。")
                data = self.editor.toPlainText().encode()
                if not data.strip():
                    raise ValueError("请填写资源内容。")
            self.files.save(self.path, data, self.previous)
        except (OSError, ValueError, RuntimeError) as exc:
            self.error.setText(str(exc))
            return
        self.accept()


class ResourceDialog(QDialog):
    def __init__(self, parent, root, skill):
        super().__init__(parent)
        self.setObjectName("root")
        self.setWindowTitle("技能资源")
        self.resize(860, 556)
        self.setMinimumSize(720, 440)
        self.files = Resources(root, skill.name)
        self.group = "references"
        self.path = None
        box = QVBoxLayout(self)
        box.setContentsMargins(20, 20, 20, 20)
        box.setSpacing(14)
        title = label("", "heading")
        title.setText(title.fontMetrics().elidedText(skill.title, Qt.ElideRight, 300))
        title.setToolTip(skill.title)
        row(
            box,
            title,
            None,
            button("刷新", lambda: self.reload(self.path)),
            button("导入文件", self.import_file),
            decorate(button(" 新建资源", lambda: self.edit(), "primary"), "add", "white"),
        )
        self.warning = label("", wrap=True)
        box.addWidget(self.warning)
        panes = QHBoxLayout()
        panes.setSpacing(14)
        box.addLayout(panes, 1)
        left, side = panel()
        left.setFixedWidth(248)
        side.setContentsMargins(10, 12, 10, 12)
        panes.addWidget(left)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setTextElideMode(Qt.ElideMiddle)
        self.tree.setRootIsDecorated(False)
        self.tree.setIndentation(16)
        self.tree.setAccessibleName("资源目录")
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.currentItemChanged.connect(self.select)
        self.tree.itemClicked.connect(self.toggle)
        self.tree.itemDoubleClicked.connect(self.open_item)
        side.addWidget(self.tree)
        right, detail = panel()
        panes.addWidget(right, 1)
        self.title = ResourceLabel("heading")
        self.info = ResourceLabel("note")
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        detail.addWidget(self.title)
        detail.addWidget(self.info)
        self.preview = Preview()
        self.preview.setOpenLinks(False)
        self.preview.setAccessibleName("资源预览")
        detail.addWidget(self.preview, 1)
        self.delete = button("删除", self.remove, "danger")
        self.modify = button("编辑资源", lambda: self.edit(self.path))
        self.copy = button("复制路径", self.copy_path)
        row(detail, self.delete, None, self.copy, self.modify)
        self.reload()

    def copy_path(self):
        QApplication.clipboard().setText(self.path)
        self.copy.setText("已复制")

    def toggle(self, item, column):
        if item.childCount():
            item.setExpanded(not item.isExpanded())

    def open_item(self, item, column):
        if self.modify.isEnabled() and self.path:
            self.edit(self.path)

    def reload(self, key=None):
        self.tree.clear()
        files, errors = self.files.index()
        self.warning.setVisible(bool(errors))
        self.warning.setText(f"已跳过 {len(errors)} 项不可用资源")
        self.warning.setToolTip(escape("\n".join(errors[:20])))
        nodes = {}
        first = None
        for group, title in GROUPS.items():
            entries = [p for p in files if p.startswith(group + "/")]
            nodes[group] = QTreeWidgetItem(self.tree, [f"{title}   {len(entries)}"])
            for path in entries:
                parent = group
                for part in path.split("/")[1:]:
                    child = parent + "/" + part
                    if child not in nodes:
                        nodes[child] = QTreeWidgetItem(nodes[parent], [part])
                    parent = child
                if first is None:
                    first = nodes[path]
        for path, node in nodes.items():
            node.setData(0, Qt.UserRole, path)
            node.setToolTip(0, escape(path))
            node.setIcon(0, QIcon(art("document" if path in files else "folder")))
        self.entries = files
        self.tree.expandAll()
        self.tree.setCurrentItem(nodes.get(key) or first or nodes["references"])

    def select(self, item):
        if item is None:
            return
        key = item.data(0, Qt.UserRole)
        self.group = key.split("/")[0]
        self.path = key if key in self.entries else None
        self.preview.clear()
        self.previous = None
        self.content = ""
        self.copy.setText("复制路径")
        self.copy.setEnabled(bool(self.path))
        self.modify.setEnabled(False)
        self.delete.setEnabled(False)
        self.title.display(GROUPS.get(key, key.rsplit("/", 1)[-1]))
        self.info.display(key)
        if not self.path:
            self.preview.setPlainText(
                "暂无资源" if not item.childCount() else f"共 {item.childCount()} 项"
            )
            return
        try:
            data = self.files.read(key)
            self.previous = digest(data)
            self.delete.setEnabled(True)
            self.info.display(f"{key}   ·   {len(data) / 1024:.1f} KB")
            if not is_text(key):
                self.preview.setPlainText("本地二进制素材，不发送给模型。")
                return
            self.content = decode(data)
            self.modify.setEnabled(True)
            if key.lower().endswith(".md"):
                insert_answer(self.preview.textCursor(), self.content)
                self.preview.moveCursor(QTextCursor.Start)
            else:
                self.preview.setPlainText(self.content)
        except (OSError, RuntimeError, ValueError) as exc:
            self.preview.setPlainText(str(exc))

    def import_file(self):
        types = " ".join("*" + suffix for suffix in sorted(TEXT | BINARY))
        path, _ = QFileDialog.getOpenFileName(self, "导入资源", "", f"技能资源 ({types})")
        if path:
            self.edit(source=Path(path))

    def edit(self, path=None, source=None):
        try:
            dialog = ResourceEditor(self, path, source)
        except (ValueError, OSError, RuntimeError) as exc:
            QMessageBox.warning(self, "无法打开资源", str(exc))
            return
        if dialog.exec():
            self.reload(dialog.path)
        dialog.deleteLater()

    def remove(self):
        if QMessageBox.question(self, "删除资源", f"确认删除「{self.path}」？") != QMessageBox.Yes:
            return
        try:
            self.files.remove(self.path, self.previous)
        except (OSError, RuntimeError, ValueError) as exc:
            QMessageBox.warning(self, "删除失败", str(exc))
        self.reload()
