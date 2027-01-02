"""Native Qt Markdown rendering. Keep raw messages separate from display formatting."""

import re
import uuid

from PySide6.QtCore import QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextDocumentFragment,
    QTextLength,
    QTextTable,
    QTextTableFormat,
)
from PySide6.QtWidgets import QTextBrowser


def normalize_bold(text):
    """Tolerate padding inside paired strong markers in model prose."""
    if "**" not in text:
        return text
    # Preserve fenced code, inline code and escaped delimiters.
    parts = re.split(r"(```[\s\S]*?(?:```|\Z)|~~~[\s\S]*?(?:~~~|\Z)|`[^`\n]*`|\\\*)", text)
    for i in range(0, len(parts), 2):
        parts[i] = re.sub(r"(?<!\*)\*\*[ \t]*([^*\n]*?\S)[ \t]*\*\*(?!\*)", r"**\1**", parts[i])
    return "".join(parts)


def markdown(text):
    doc = QTextDocument()
    flags = QTextDocument.MarkdownFeature
    doc.setMarkdown(normalize_bold(text), flags.MarkdownDialectGitHub | flags.MarkdownNoHTML)
    for frame in doc.rootFrame().childFrames():
        if not isinstance(frame, QTextTable):
            continue
        fmt = frame.format().toTableFormat()
        fmt.setWidth(QTextLength(QTextLength.PercentageLength, 99))
        fmt.setCellPadding(6)
        fmt.setCellSpacing(0)
        fmt.setBorderCollapse(True)
        fmt.setBorder(1)
        fmt.setBorderBrush(QColor("#dce3ef"))
        fmt.setBorderStyle(fmt.BorderStyle.BorderStyle_Solid)
        fmt.setTopMargin(8)
        fmt.setBottomMargin(8)
        frame.setFormat(fmt)
        for row in range(frame.rows()):
            for col in range(frame.columns()):
                cell = frame.cellAt(row, col)
                style = cell.format()
                style.setBackground(
                    QColor("#edf1ff" if row == 0 else "#f7f9fd" if row % 2 == 0 else "#ffffff")
                )
                cell.setFormat(style)
    block = doc.begin()
    while block.isValid():
        cursor = QTextCursor(block)
        fmt = block.blockFormat()
        if fmt.headingLevel():
            style = QTextCharFormat()
            style.setFontPointSize(14 if fmt.headingLevel() == 1 else 12)
            style.setForeground(QColor("#1c305a"))
            style.setFontWeight(700)
            cursor.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
            cursor.mergeCharFormat(style)
        if fmt.nonBreakableLines():
            fmt.setNonBreakableLines(False)
            fmt.setBackground(QColor("#f1f4fa"))
            fmt.setLeftMargin(8)
        if not cursor.currentTable():
            fmt.setLineHeight(138, QTextBlockFormat.ProportionalHeight.value)
            cursor.setBlockFormat(fmt)
        block = block.next()
    return QTextDocumentFragment(doc), doc.begin().blockFormat()


def insert_answer(cursor, text):
    fragment, first = markdown(text)
    start = QTextCursor(cursor)
    start.setKeepPositionOnInsert(True)
    cursor.insertFragment(fragment)
    if (
        first.headingLevel()
        or first.nonBreakableLines()
        or first.hasProperty(first.Property.BackgroundBrush)
    ):
        start.setBlockFormat(first)


class ChatView(QTextBrowser):
    artifact = Signal(dict)

    def __init__(self):
        super().__init__()
        self.setOpenLinks(False)
        self.refresh = QTimer(self)
        self.refresh.setSingleShot(True)
        self.refresh.setInterval(100)
        self.refresh.timeout.connect(self.flush)
        self.pending = None
        self.start = 0
        self.links = {}
        self.latest = []
        self.anchorClicked.connect(self.follow)

    def follow(self, url):
        item = self.links.get(url.toString())
        if item:
            self.artifact.emit(item)

    def deliveries(self, cursor, items):
        if not items:
            return
        fmt = QTextTableFormat()
        fmt.setWidth(QTextLength(QTextLength.PercentageLength, 99))
        fmt.setColumnWidthConstraints(
            [QTextLength(QTextLength.VariableLength, 1), QTextLength(QTextLength.FixedLength, 68)]
        )
        fmt.setTopMargin(8)
        fmt.setCellPadding(9)
        fmt.setCellSpacing(0)
        fmt.setBorder(0)
        table = cursor.insertTable(len(items), 2, fmt)
        for index, (url, item) in enumerate(items):
            style = QTextCharFormat()
            style.setForeground(QColor("#21375b"))
            style.setAnchor(True)
            style.setAnchorHref(url)
            style.setToolTip(item["path"])
            style.setFontWeight(600)
            size = item["size"]
            display = f"{size} B" if size < 1024 else f"{size / 1024:.1f} KB"
            for col in (0, 1):
                cell = table.cellAt(index, col)
                background = cell.format()
                background.setBackground(QColor("#f5f7fc" if index % 2 else "#eef2fc"))
                cell.setFormat(background)
                at = cell.firstCursorPosition()
                if col:
                    style.setForeground(QColor("#3854c6"))
                    at.insertText("查看 ›", style)
                else:
                    at.insertText(item["path"], style)
                    style.setForeground(QColor("#586a88"))
                    style.setFontWeight(400)
                    at.insertText("   " + display, style)
        cursor.movePosition(QTextCursor.End)

    def loadResource(self, kind, url):
        # A model response must never load files or external images.
        return None

    def display(self, turns, keep_position=False):
        self.refresh.stop()
        self.pending = None
        bar = self.verticalScrollBar()
        pos = bar.value() if keep_position and bar.value() < bar.maximum() - 12 else None
        self.clear()
        self.links.clear()
        self.latest = []
        cursor = QTextCursor(self.document())
        cursor.beginEditBlock()
        for turn in turns:
            for assistant, who, text in (
                (False, "你", turn["query"]),
                (True, turn["name"], turn["answer"]),
            ):
                label = QTextCharFormat()
                label.setForeground(QColor("#14735c" if assistant else "#315ed3"))
                label.setFontWeight(600)
                margin = QTextBlockFormat()
                margin.setTopMargin(16)
                margin.setBottomMargin(6)
                if cursor.position():
                    cursor.insertBlock(margin, label)
                cursor.insertText(who, label)
                cursor.insertBlock(QTextBlockFormat(), QTextCharFormat())
                if not assistant:
                    cursor.insertText(text)
                else:
                    self.start = cursor.position()
                    if text:
                        insert_answer(cursor, text)
            self.latest = [("artifact:" + uuid.uuid4().hex, item) for item in turn.get("artifacts", [])]
            self.links.update(self.latest)
            self.deliveries(cursor, self.latest)
            if turn["status"] not in ("已完成", "待接续", "运行中", "正在暂停", "已暂停"):
                cursor.insertBlock(QTextBlockFormat(), QTextCharFormat())
                error = QTextCharFormat()
                error.setForeground(QColor("#ba4c38"))
                cursor.insertText(turn.get("error", turn["status"]), error)
        cursor.endEditBlock()
        bar.setValue(bar.maximum() if pos is None else pos)

    def stream(self, text):
        self.pending = text
        if not self.refresh.isActive():
            self.refresh.start()

    def flush(self):
        if self.pending is None:
            return
        bar = self.verticalScrollBar()
        follow = bar.value() >= bar.maximum() - 12
        pos = bar.value()
        cursor = QTextCursor(self.document())
        cursor.beginEditBlock()
        cursor.setPosition(self.start)
        cursor.movePosition(QTextCursor.End, QTextCursor.KeepAnchor)
        cursor.removeSelectedText()
        cursor.setBlockFormat(QTextBlockFormat())
        cursor.setCharFormat(QTextCharFormat())
        if self.pending:
            insert_answer(cursor, self.pending)
        self.deliveries(cursor, self.latest)
        cursor.endEditBlock()
        self.pending = None
        bar.setValue(bar.maximum() if follow else pos)
