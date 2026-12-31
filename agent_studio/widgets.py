from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout


def label(text, style="note", wrap=False):
    w = QLabel(text)
    w.setTextFormat(Qt.PlainText)
    w.setObjectName(style)
    w.setWordWrap(wrap)
    return w


def button(text, callback, style=""):
    w = QPushButton(text)
    w.setObjectName(style)
    w.clicked.connect(callback)
    w.setCursor(Qt.PointingHandCursor)
    return w


def row(parent, *widgets):
    box = QHBoxLayout()
    box.setSpacing(10)
    for w in widgets:
        if w is None:
            box.addStretch()
        else:
            box.addWidget(w)
    parent.addLayout(box)
    return box


def panel(style="panel"):
    w = QFrame()
    w.setObjectName(style)
    box = QVBoxLayout(w)
    box.setContentsMargins(18, 18, 18, 18)
    box.setSpacing(12)
    return w, box


def field(box, name, widget):
    box.addWidget(label(name))
    widget.setAccessibleName(name)
    box.addWidget(widget)
    return widget
