import sys
from pathlib import Path

from PySide6.QtCore import QLockFile
from PySide6.QtWidgets import QApplication, QMessageBox

from .desktop import Window


def main():
    app = QApplication(sys.argv)
    root = Path(__file__).resolve().parents[1]
    lock = QLockFile(str(root / ".traceagent.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        QMessageBox.information(None, "TraceAgent", "工作空间已打开或目录不可写，请检查现有窗口。")
        return 1
    try:
        window = Window(root)
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        QMessageBox.critical(None, "无法启动", f"请检查 data/workspace.json 文件。\n{exc}")
        return 1
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
