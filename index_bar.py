"""「あ か さ …」や年代のボタン。長押しか下へ引っぱると「あ い う え お」や1年ごとの一覧が出て、そこで離すと選べる。"""
from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QApplication, QToolButton, QWidget

HOLD = 300      # 長押しとみなす時間 (ミリ秒)


class IndexList(QWidget):
    """ボタンの下に出る縦の一覧。押したまま引っぱっても、離してからクリックしても選べる。

    別の窓にすると、押したままの操作が途切れることがあるので、画面の中に重ねて出す。
    """
    chosen = Signal(int)

    def __init__(self, parent):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.items, self.now, self.row_h, self.button = [], -1, 30, None
        self.hide()

    def open(self, button, items):
        """items: [(文字, 選べるか), ...]"""
        area = self.parentWidget().rect()
        at = button.mapTo(self.parentWidget(), QPoint(0, button.height() + 2))
        self.items, self.button = items, button
        self.row_h = max(16, min(30, (area.height() - at.y() - 8) // max(1, len(items))))
        width = max(button.width() + 12, max(self.fontMetrics().horizontalAdvance(t) for t, _ in items) + 30)
        left = max(4, min(at.x() + (button.width() - width) // 2, area.width() - width - 4))
        self.setGeometry(left, at.y(), width, self.row_h * len(items) + 8)
        self.now = -1
        self.show()
        self.raise_()
        QApplication.instance().installEventFilter(self)

    def close_list(self):
        if not self.isHidden():
            QApplication.instance().removeEventFilter(self)
            self.hide()

    def row_at(self, pos):
        """pos (全体の座標) にある、選べる項目の番号。なければ -1"""
        at = self.mapFromGlobal(pos)
        # 引っぱるときに少し横へずれても選べるように、左右は広めに見る
        if self.isHidden() or not QRect(-24, 4, self.width() + 48, self.height() - 8).contains(at):
            return -1
        row = (at.y() - 4) // self.row_h
        return row if 0 <= row < len(self.items) and self.items[row][1] else -1

    def track(self, pos):
        row = self.row_at(pos)
        if row != self.now:
            self.now = row
            self.update()

    def pick(self, pos):
        row = self.row_at(pos)
        if row >= 0:
            self.close_list()
            self.chosen.emit(row)
        return row >= 0

    def mouseMoveEvent(self, event):
        self.track(event.globalPosition().toPoint())

    def mousePressEvent(self, event):
        event.accept()

    def mouseReleaseEvent(self, event):
        self.pick(event.globalPosition().toPoint())

    def eventFilter(self, target, event):
        """ほかの所を押すか、Esc を押したら閉じる。"""
        kind = event.type()
        if kind == QEvent.MouseButtonPress and isinstance(target, QWidget) and target is not self:
            again = target is self.button
            self.close_list()
            return again        # 同じボタンをもう一度押したら、閉じるだけ
        if kind in (QEvent.KeyPress, QEvent.ShortcutOverride) and event.key() == Qt.Key_Escape:
            self.close_list()
            event.accept()
            return True
        if kind in (QEvent.Wheel, QEvent.ApplicationDeactivate) or kind == QEvent.Resize and target is self.parentWidget():
            self.close_list()
        return False

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(QColor('#2d231b'))
        p.setPen(QColor('#8d6440'))
        p.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 6, 6)
        for i, (text, on) in enumerate(self.items):
            rect = QRect(4, 4 + i * self.row_h, self.width() - 8, self.row_h)
            if i == self.now:
                p.setBrush(QColor('#c57f35'))
                p.setPen(Qt.NoPen)
                p.drawRoundedRect(rect, 4, 4)
            p.setPen(QColor('#1f1814' if i == self.now else '#f0e4d4' if on else '#6f5d4d'))
            p.drawText(rect, Qt.AlignCenter, text)


class IndexButton(QToolButton):
    picked = Signal(int)        # 一覧から選んだ項目の番号

    def __init__(self, popup):
        super().__init__(objectName='index')
        self.popup, self.subs = popup, []       # subs: 一覧に出す [(文字, 選べるか), ...]
        self.timer = QTimer(self, singleShot=True, interval=HOLD)
        self.timer.timeout.connect(self._open)
        popup.chosen.connect(lambda i: self.picked.emit(i) if popup.button is self else None)

    def _open(self):
        if self.subs and self.isDown():
            self.popup.open(self, self.subs)

    def _opened(self):
        return not self.popup.isHidden() and self.popup.button is self

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        if event.button() == Qt.LeftButton and self.isEnabled():
            self.timer.start()

    def mouseMoveEvent(self, event):
        if self._opened():
            self.popup.track(event.globalPosition().toPoint())
        elif event.buttons() & Qt.LeftButton and self.timer.isActive() and event.position().y() > self.height():
            self.timer.stop()       # 下へ引っぱったら、待たずに出す
            self.setDown(True)
            self._open()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self.timer.stop()
        if not self._opened():
            super().mouseReleaseEvent(event)
            return
        self.setDown(False)         # 一覧の外で離したときは出したままにして、クリックでも選べるようにする
        self.popup.pick(event.globalPosition().toPoint())
