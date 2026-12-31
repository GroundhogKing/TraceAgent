"""Local vector view of the compiled online strategy. No model or tool sessions."""

from langgraph.graph import END, START
from langsmith import tracing_context
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QDialog, QVBoxLayout, QWidget

from .strategies import PLAN, REACT, REFLECTION, RunGraph
from .widgets import button, label, panel, row

# Only the geometry is strategy-specific. All transitions come from get_graph().
LAYOUTS = {
    REACT: (
        780,
        340,
        {
            START: (80, 72),
            "answer": (390, 72),
            END: (700, 72),
            "answer_tools": (390, 266),
        },
    ),
    REFLECTION: (
        980,
        340,
        {
            START: (63, 72),
            "draft": (244, 72),
            "review": (504, 72),
            "revise": (730, 72),
            END: (916, 72),
            "draft_tools": (244, 266),
        },
    ),
    PLAN: (
        940,
        462,
        {
            START: (64, 80),
            "plan": (234, 80),
            "advance": (452, 80),
            "execute": (794, 80),
            "execute_tools": (794, 280),
            "answer": (452, 280),
            "answer_tools": (145, 280),
            END: (452, 418),
        },
    ),
}
LABELS = {
    "plan": "制定计划",
    "advance": "推进计划",
    "execute": "执行步骤",
    "draft": "生成初稿",
    "review": "复核初稿",
    "revise": "修订回答",
    "answer": "生成回答",
}


def transition(edge):
    if edge.source == "advance":
        return "还有步骤" if edge.target == "execute" else "计划完成"
    if edge.data == "tools":
        return "调用工具"
    if edge.data == "done":
        return {END: "完成", "advance": "步骤完成", "review": "初稿完成"}[edge.target]
    return "回填结果" if edge.source.endswith("_tools") else ""


def text(p, box, value, size, color, bold=False):
    font = QFont("Microsoft YaHei UI")
    font.setPixelSize(size)
    font.setWeight(QFont.DemiBold if bold else QFont.Normal)
    p.setFont(font)
    p.setPen(QColor(color))
    p.drawText(box, Qt.AlignCenter, value)


class GraphCanvas(QWidget):
    def __init__(self, strategy):
        super().__init__()
        self.strategy = strategy
        with tracing_context(enabled=False):
            self.graph = RunGraph(None, None).compile(strategy).get_graph()
        self.w, self.h, self.positions = LAYOUTS[strategy]
        self.boxes = {}
        for name in self.graph.nodes:
            x, y = self.positions[name]
            w, h = (90, 42) if name in (START, END) else (166, 76)
            self.boxes[name] = QRectF(x - w / 2, y - h / 2, w, h)
        self.setAccessibleName(strategy + " 执行状态图")
        self.setAccessibleDescription(
            "，".join(f"{e.source} {transition(e)} → {e.target}" for e in self.graph.edges)
        )

    def draw_edge(self, p, edge, paired):
        a, b = self.boxes[edge.source], self.boxes[edge.target]
        vertical = a.center().x() == b.center().x()
        delta = b.center() - a.center()
        unit = delta / delta.manhattanLength()
        side = QPointF(-unit.y(), unit.x())
        offset = side * ((47 if vertical else 21) if paired else 0)
        start = a.center() + offset + unit * ((a.height() if vertical else a.width()) / 2)
        end = b.center() + offset - unit * ((b.height() if vertical else b.width()) / 2 + 2)
        color = QColor("#5265da" if edge.conditional else "#8192ad")
        p.setPen(QPen(color, 1.8))
        p.drawLine(start, end - unit * 6)
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        base = end - unit * 10
        p.drawPolygon(QPolygonF([end, base + side * 4.5, base - side * 4.5]))
        caption = transition(edge)
        if caption:
            mid = (start + end) / 2
            box = QRectF(mid.x() - 36, mid.y() - 13, 72, 26)
            p.setBrush(QColor("#f0f3ff" if edge.conditional else "#f2f6fb"))
            p.drawRoundedRect(box, 10, 10)
            text(p, box, caption, 14, "#4153bd" if edge.conditional else "#506580")

    def draw_node(self, p, name, box):
        terminal = name in (START, END)
        if terminal:
            bg, border, ink = "#f3f6fb", "#d6deed", "#425573"
        elif name.endswith("_tools"):
            bg, border, ink = "#e9f8f6", "#addfd7", "#0c7368"
        else:
            bg, border, ink = "#eef2ff", "#c7d1fc", "#3247af"
        p.setPen(QPen(QColor(border), 1.3))
        p.setBrush(QColor(bg))
        radius = 21 if terminal else 15
        p.drawRoundedRect(box, radius, radius)
        if terminal:
            text(p, box, "START" if name == START else "END", 15, ink, True)
            return
        title = LABELS.get(name, "执行工具")
        if name == "answer" and self.strategy == PLAN:
            title = "汇总回答"
        text(p, box.adjusted(0, 7, 0, -31), title, 18, ink, True)
        text(p, box.adjusted(0, 34, 0, -6), name, 15, ink)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            scale = min(self.width() / self.w, self.height() / self.h)
            p.translate((self.width() - scale * self.w) / 2, (self.height() - scale * self.h) / 2)
            p.scale(scale, scale)
            links = {(e.source, e.target) for e in self.graph.edges}
            for edge in self.graph.edges:
                self.draw_edge(p, edge, (edge.target, edge.source) in links)
            for name, box in self.boxes.items():
                self.draw_node(p, name, box)


class GraphDialog(QDialog):
    def __init__(self, strategy, parent):
        super().__init__(parent)
        self.setWindowTitle("工作流范式状态图")
        self.setObjectName("root")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 16)
        layout.setSpacing(14)
        self.card, box = panel()
        box.addWidget(label(strategy, "title"))
        self.canvas = GraphCanvas(strategy)
        box.addWidget(self.canvas, 1)
        layout.addWidget(self.card, 1)
        row(layout, None, button("关闭", self.accept, "primary"))
        self.setMinimumSize(820, 560 if strategy == PLAN else 450)
        self.resize(self.canvas.w + 76, self.canvas.h + 220)
