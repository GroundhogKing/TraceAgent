"""Local-only file previews. Never launch generated scripts or follow Markdown links."""

from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QImageReader, QPixmap
from PySide6.QtWidgets import QDialog, QLabel, QPlainTextEdit, QVBoxLayout

from .theme import Switch, symbol
from .widgets import button, label, panel, row
from .workspace_files import FORMATS, LABELS, MAX_TEXT, Files, digest


def file_card(window, page):
    card, box = panel()
    page.addWidget(card)
    row(box, symbol("folder"), label("工作区文件", "heading"), None)
    checks = []
    for key, title in LABELS.items():
        switch = window.tool_checks[key] = Switch(title)
        switch.setChecked(key in window.state["enabled"])
        switch.toggled.connect(window.save_tools)
        checks.append(switch)
    row(box, *checks, None)
    notice = label(
        "文件内容可能发送给在线模型。写入和导出会直接保存到会话工作区，请使用专用目录。", wrap=True
    )
    box.addWidget(notice)

    def update():
        notice.setVisible(any(c.isChecked() for c in checks))

    for check in checks:
        check.toggled.connect(update)
    update()


def preview(parent, root, item):
    files = Files(root, set())
    key = item["path"]
    path = files.resolve(key)
    data = files.bytes(key)
    if digest(data) != item["digest"]:
        raise ValueError("文件内容已变更，请在工作区检查最新版本。")
    dialog = QDialog(parent)
    dialog.setObjectName("root")
    dialog.setWindowTitle("工作区文件")
    dialog.resize(680, 480)
    box = QVBoxLayout(dialog)
    box.setContentsMargins(22, 20, 22, 20)
    box.setSpacing(14)
    title = label("", "heading")
    title.setText(title.fontMetrics().elidedText(key, Qt.ElideMiddle, 555))
    title.setToolTip(str(path))
    row(box, symbol("document"), title, None)
    suffix = Path(key).suffix.lower()
    if suffix in FORMATS and len(data) <= MAX_TEXT:
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setPlainText(data.decode("utf-8-sig"))
        view.setAccessibleName("文件内容")
        box.addWidget(view, 1)
    elif suffix in (".jpg", ".jpeg", ".png"):
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice

        buffer = QBuffer()
        buffer.setData(QByteArray(data))
        buffer.open(QIODevice.ReadOnly)
        reader = QImageReader(buffer, b"png" if suffix == ".png" else b"jpeg")
        reader.setAutoDetectImageFormat(False)
        size = reader.size()
        if not size.isValid() or size.width() * size.height() > 16000000:
            raise ValueError("图片无效或分辨率过高。")
        reader.setScaledSize(size.boundedTo(size.scaled(620, 330, Qt.KeepAspectRatio)))
        image = reader.read()
        if image.isNull():
            raise ValueError("无法预览图片。")
        view = QLabel()
        view.setAlignment(Qt.AlignCenter)
        view.setPixmap(QPixmap.fromImage(image))
        box.addWidget(view, 1)
    else:
        box.addWidget(label("此格式请在文件夹中查看。"), 1)
    row(
        box,
        label(f"{len(data):,} 字节"),
        None,
        button("打开所在文件夹", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))),
        button("关闭", dialog.accept, "primary"),
    )
    dialog.exec()
    dialog.deleteLater()
