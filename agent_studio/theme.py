"""Shared desktop controls and vector artwork."""

from PySide6.QtCore import QEasingCurve, QRectF, QSize, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QCheckBox, QComboBox, QLabel, QListView, QProgressBar

PATHS = {
    "python": "M7 6L1 12L7 18M17 6L23 12L17 18M14 3L10 21",
    "folder": "M3 6Q3 4 5 4H10L13 7H19Q21 7 21 9V18Q21 20 19 20H5Q3 20 3 18ZM3 10H21",
    "document": "M5 3H14L19 8V21H5ZM14 3V8H19M9 12H15M9 16H14",
    "skills": "M12 2L15 9L22 12L15 15L12 22L9 15L2 12L9 9ZM19 2V6M17 4H21",
    "graph": "M9 3H15V9H9ZM12 9V12M5 15V12H19V15M2 15H8V21H2ZM16 15H22V21H16Z",
    "search": "M17 10.5A6.5 6.5 0 1 1 4 10.5A6.5 6.5 0 1 1 17 10.5M15 15L21 21",
    "memory": "M5 20V5Q5 3 7 3H19V21H7Q3 21 5 17H19M9 7H15M9 11H13",
    "chat": "M5 4H19Q21 4 21 6V15Q21 17 19 17H10L4 21V17Q3 17 3 15V6Q3 4 5 4M7 9H17M7 13H13",
    "bot": "M12 3V7M10 3H14M6 7H18Q21 7 21 10V17Q21 20 18 20H6Q3 20 3 17V10Q3 7 6 7M8 12V15M16 12V15",
    "tools": "M3 4H10V11H3ZM14 14H21V21H14ZM3 15H10V21H3ZM17.5 3V10M14 6.5H21",
    "models": "M2 7L12 2L22 7L12 12ZM2 12L12 17L22 12M2 17L12 22L22 17",
    "trace": "M2 12H7L10 4L14 20L17 12H22",
    "add": "M5 12H19M12 5V19",
    "send": "M12 20V4M5 11L12 4L19 11",
    "trash": "M3 6H21M9 6V3H15V6M5 6L6 21H18L19 6M10 10V17M14 10V17",
    "calculator": "M5 2H19V22H5ZM8 6H16M9 11H10M14 11H15M9 15H10M14 15H15M9 18H10M14 18H15",
    "clock": "M22 12A10 10 0 1 1 2 12A10 10 0 1 1 22 12M12 6V12L16 14",
    "text_stats": "M4 5H20M4 10H16M4 15H20M4 20H13",
    "spark": "M10 3Q10 12 1 13Q10 14 10 23Q11 14 20 13Q11 12 10 3ZM19 1V7M16 4H22",
}


def art(name, size=20, color="#5365de"):
    if name == "logo":
        shape = """<defs><linearGradient id="a" x2="1" y2="1"><stop stop-color="#8575ff"/><stop offset="1" stop-color="#345ae8"/></linearGradient></defs>
        <rect x="1" y="1" width="22" height="22" rx="7" fill="url(#a)"/>
        <path d="M6 8L12 5L18 8L12 11Z" fill="white"/>
        <path d="M6 12L12 15L18 12M6 16L12 19L18 16" stroke="white" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.65" fill="none"/>"""
    else:
        shape = f'<path d="{PATHS[name]}" stroke="{color}" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
    svg = QSvgRenderer(
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">{shape}</svg>'.encode()
    )
    pix = QPixmap(size * 3, size * 3)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    svg.render(p)
    p.end()
    pix.setDevicePixelRatio(3)
    return pix


def symbol(name, size=20, color="#5365de"):
    w = QLabel()
    w.setPixmap(art(name, size, color))
    w.setFixedSize(size, size)
    return w


def decorate(w, name, color="#5365de", size=18):
    w.setIcon(QIcon(art(name, size, color)))
    w.setIconSize(QSize(size, size))
    return w


class Select(QComboBox):
    def __init__(self):
        super().__init__()
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(40)
        view = QListView()
        view.setCursor(Qt.PointingHandCursor)
        view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        view.setSpacing(2)
        self.setView(view)
        self.setMaxVisibleItems(9)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.translate(self.width() - 19, self.height() / 2)
        if self.view().isVisible():
            painter.rotate(180)
        painter.setPen(
            QPen(QColor("#5365de" if self.hasFocus() else "#74829a"), 1.8, Qt.SolidLine, Qt.RoundCap)
        )
        painter.drawLine(-4, -2, 0, 2)
        painter.drawLine(0, 2, 4, -2)


class ContextMeter(QProgressBar):
    """A compact, accessible readout independent of the trace selection."""

    def __init__(self):
        super().__init__()
        self.setAccessibleName("当前会话上下文占用")
        self.setFixedHeight(36)
        self.setMinimumWidth(62)
        self.hide()

    def display(self, used, limit, source):
        self.setRange(0, limit)
        self.setValue(min(used, limit))
        ratio = used / limit
        self.percent = "<0.1%" if 0 < ratio < 0.001 else f"{ratio:.1%}"
        self.tint = QColor("#b64846" if ratio > 1 else "#ad640c" if ratio > 0.8 else "#5365de")
        info = (
            f"上下文  {used:,} / {limit:,} Token（{self.percent}）\n"
            f"剩余  {max(0, limit - used):,} Token\n{source}"
        )
        self.setToolTip(info)
        self.setAccessibleDescription(info)
        self.show()
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        font = self.font()
        font.setPixelSize(12)
        painter.setFont(font)
        width = min(144, self.width() - 6)
        left = (self.width() - width) // 2
        bounds = QRectF(left, 1, width, 20)
        align = Qt.AlignHCenter
        if width >= painter.fontMetrics().horizontalAdvance("上下文  " + self.percent):
            painter.setPen(QColor("#65718b"))
            painter.drawText(bounds, Qt.AlignLeft | Qt.AlignVCenter, "上下文")
            align = Qt.AlignRight
        painter.setPen(self.tint)
        painter.drawText(bounds, align | Qt.AlignVCenter, self.percent)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#e9edfa"))
        painter.drawRoundedRect(QRectF(left, 25, width, 5), 2.5, 2.5)
        if self.value() > 0:
            painter.setBrush(self.tint)
            painter.drawRoundedRect(
                QRectF(left, 25, max(3, width * self.value() / self.maximum()), 5), 2.5, 2.5
            )


class Switch(QCheckBox):
    def __init__(self, title):
        super().__init__(title)
        self.setCursor(Qt.PointingHandCursor)
        self.anim = QVariantAnimation(self)
        self.anim.setDuration(145)
        self.anim.setEasingCurve(QEasingCurve.OutCubic)
        self.pos_value = 0.0
        self.anim.valueChanged.connect(self.progress)
        self.toggled.connect(self.slide)

    def slide(self, state):
        self.anim.stop()
        if not self.isVisible():
            self.progress(float(state))
            return
        self.anim.setStartValue(self.pos_value)
        self.anim.setEndValue(float(state))
        self.anim.start()

    def progress(self, v):
        self.pos_value = v
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.translate(2, self.height() / 2 - 10)
        p.setPen(Qt.NoPen)
        if self.hasFocus():
            p.setBrush(QColor("#c8d1ff"))
            p.drawRoundedRect(QRectF(-2, -2, 40, 24), 12, 12)
        p.setBrush(
            QColor("#5061e7" if self.isChecked() else "#a7b3c7")
            if self.isEnabled()
            else QColor("#d8dfea")
        )
        p.drawRoundedRect(QRectF(0, 0, 36, 20), 10, 10)
        p.setBrush(Qt.white)
        p.drawEllipse(QRectF(3 + 16 * self.pos_value, 3, 14, 14))


STYLE = """
* {font-family:'Microsoft YaHei UI'; font-size:14px; color:#202941;selection-background-color:#5263df;selection-color:white;}
QWidget#root,QScrollArea {background:#f4f6fb;}
QFrame#panel {background:white;border:1px solid #e2e7f1;border-radius:16px;}
QFrame#rail {background:#172039;}
#brand {color:white;font-family:'Segoe UI';font-size:20px;font-weight:700;}
#caption {color:#a6b3d1;font-size:12px;}
#title {font-size:23px;font-weight:700;}
#metric {font-family:"Segoe UI";font-size:18px;font-weight:600;color:#3446bc;}
#memoryText {font-size:15px; padding:2px 0;}
#memoryText:focus {background:#f3f5ff;border-radius:4px;}
#heading {font-size:16px;font-weight:700;}
#hero {font-size:21px;font-weight:700;}
#note {color:#64728c;font-size:13px;}
#pill {background:#edf0ff;color:#4757bd;padding:5px 10px;border-radius:10px;font-size:12px;font-weight:600;}
#status {background:#e3f7f2;color:#127961;padding:6px 10px;border-radius:9px;font-size:13px;}
#status[tone="idle"] {background:#f2f5fa;color:#5d6c86;}
#status[tone="paused"] {background:#fff3d9;color:#885607;}
#status[tone="running"] {background:#ebefff;color:#394dc9;}
#status[tone="error"] {background:#fff0f2;color:#b33754;}
QPushButton {border:1px solid #dfe4ef;border-radius:10px;background:white;padding:9px 13px;font-weight:500;}
QPushButton:hover,QPushButton:focus {background:#f3f5ff;border-color:#a6b2fa;color:#3c4bc8;}
QPushButton:pressed {background:#e4e8fd;}
QPushButton#primary {background:#4c5fe1;color:white;border:1px solid transparent;font-weight:600;}
QPushButton#primary:hover {background:#394ccd;}
QPushButton#primary:focus {border-color:#a2b3ff;}
QPushButton#primary:pressed {background:#3042b6;}
QPushButton#danger {color:#bd425d;border:none;background:#fff2f5;}
QPushButton#danger:hover {background:#ffdee6;}
QPushButton:disabled,QPushButton#primary:disabled,QPushButton#danger:disabled {background:#f4f6fa;color:#94a0b6;border:none;}
QPushButton#traceTab {padding:6px 1px;font-size:13px;color:#63738c;border:1px solid transparent;border-radius:8px;}
QPushButton#traceTab:hover {background:#f5f7ff;}
QPushButton#traceTab:checked {background:#e9eeff;color:#394dcc;font-weight:600;}
QPushButton#traceTab:focus {border-color:#8293f4;}
QPushButton#nav {background:transparent;color:#c7d2ee;border:1px solid transparent;text-align:left;padding:12px 11px;}
QPushButton#nav:hover {background:#263453;}
QPushButton#nav:checked {background:#495cda;color:white;font-weight:600;}
QPushButton#nav:focus {border-color:#8699da;}
QLineEdit,QComboBox,QSpinBox,QPlainTextEdit,QFrame#composer {border:1px solid #dbe1ee;border-radius:10px;padding:9px 12px;background:#fcfdff;}
QComboBox {padding:0px 37px 0px 13px;}
QComboBox::drop-down {border:0px;width:32px;background:transparent;}
QComboBox::down-arrow {image:none;width:0px;height:0px;border:none;}
QComboBox QAbstractItemView {border:1px solid #dce2ef;background:white;padding:5px;outline:0;selection-background-color:#e9edff;selection-color:#394dc9;}
QComboBox QAbstractItemView::item {height:35px;padding:0px 9px;border-radius:7px;}
QComboBox QAbstractItemView::item:selected,QComboBox QAbstractItemView::item:hover {background:#ebefff;color:#394dc9;}
QLineEdit:hover,QComboBox:hover,QPlainTextEdit:hover {border-color:#acb9df;}
QLineEdit:focus,QPlainTextEdit:focus,QComboBox:focus,QComboBox:on,QSpinBox:focus {border-color:#687bf2;background:white;}
QLineEdit:disabled,QComboBox:disabled,QPlainTextEdit:disabled {background:#f4f6fb;color:#64728c;}
QFrame#composer {padding:0;background:#fafbff;border-color:#d6def1;border-radius:15px;}
QFrame#composer[active="true"] {border-color:#7183f1;background:white;}
QPlainTextEdit#message {background:transparent;border:0;padding:1px;}
QTreeWidget {border:0;background:transparent;outline:0;}
QTreeWidget::branch,QTreeWidget::branch:selected {border:0;image:none;background:white;}
QTreeWidget::item {height:36px;border-radius:8px;padding:2px 5px;}
QTreeWidget::item:hover {background:#f3f5fa;}
QTreeWidget::item:selected {background:#ebefff;color:#394dc9;}
QTreeWidget::item:selected:focus {background:#e4eaff;color:#3446bc;}
QListWidget,QTextBrowser {background:transparent;border:none;outline:none;}
QListWidget#skillPicker {background:white;border:1px solid #b6bff2;border-radius:12px;padding:6px;}
QListWidget::item:selected:focus {background:#e4eaff;color:#3446bc;}
QListWidget::item {padding:11px 7px;border-radius:8px;margin:2px 0;}
QListWidget::item:selected {background:#ebefff;color:#394dc9;}
QListWidget::item:hover:!selected {background:#f3f5fa;}
QCheckBox {spacing:7px;padding:4px 0;}
QCheckBox::indicator {width:40px;height:24px;border:none;background:transparent;image:none;}
QSplitter::handle {background:transparent;}
QScrollArea {border:none;}
QScrollBar:vertical {background:transparent;width:9px;}
QScrollBar::handle:vertical {background:#cbd3e4;min-height:35px;border-radius:4px;}
QScrollBar::handle:vertical:hover {background:#9daac8;}
QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {height:0;}
QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical {background:transparent;}
"""
