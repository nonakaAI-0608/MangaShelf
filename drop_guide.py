"""エクスプローラーから本を引っぱってきたときに、左右どちらへ落とすと何が起きるかを重ねて見せる。"""
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontInfo, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QWidget

COLORS = QColor('#5fa8d8'), QColor('#ffb454')      # 左 (フォルダへ) / 右 (棚へ)


class DropGuide(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)      # 落とす先は、下の画面のまま
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.side, self.texts = 0, (('', ''), ('', ''))
        self.hide()

    def show_at(self, rect, side, left, right):
        """side: 0 なら左、1 なら右を目立たせる / left, right: (見出し, 説明)"""
        if self.geometry() != rect:
            self.setGeometry(rect)
        if (side, (left, right)) != (self.side, self.texts):
            self.side, self.texts = side, (left, right)
            self.update()
        if self.isHidden():
            self.show()
            self.raise_()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        half = self.width() / 2
        for i, (title, about) in enumerate(self.texts):
            on, area = i == self.side, QRectF(i * half, 0, half, self.height()).adjusted(6, 6, -6, -6)
            tint, edge = QColor(COLORS[i]), QColor(COLORS[i])
            tint.setAlpha(60 if on else 18)
            edge.setAlpha(255 if on else 110)
            p.setBrush(tint)
            p.setPen(QPen(edge, 3 if on else 1.5, Qt.SolidLine if on else Qt.DashLine))
            p.drawRoundedRect(area, 10, 10)
            big, small = QFont(self.font()), QFont(self.font())
            big.setPixelSize(round(QFontInfo(self.font()).pixelSize() * 1.6))
            big.setBold(True)
            room = area.width() - 72
            title = QFontMetrics(big).elidedText(title, Qt.ElideMiddle, int(room))
            lines = QFontMetrics(small).boundingRect(0, 0, int(room), 1000, Qt.TextWordWrap | Qt.AlignHCenter, about)
            high = QFontMetrics(big).height()
            width = min(area.width() - 24, max(QFontMetrics(big).horizontalAdvance(title), lines.width()) + 48)
            box = QRectF(0, 0, width, high + lines.height() + 34)
            box.moveCenter(area.center())
            p.setBrush(QColor(28, 20, 15, 235 if on else 215))
            p.setPen(QPen(edge, 1))
            p.drawRoundedRect(box, 8, 8)
            p.setPen(QColor(255, 246, 233, 255 if on else 190))
            p.setFont(big)
            p.drawText(QRectF(box.left(), box.top() + 12, box.width(), high), Qt.AlignCenter, title)
            p.setFont(small)
            p.drawText(QRectF(box.left() + 16, box.top() + 18 + high, box.width() - 32, lines.height() + 4),
                       Qt.TextWordWrap | Qt.AlignHCenter, about)
