"""表紙に使う画像を、本の中から手動で選ぶ画面。本は読み取るだけ。"""
import posixpath

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QImage, QPixmap
from PySide6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QLabel, QListView, QListWidget, QListWidgetItem,
                               QPushButton, QVBoxLayout)

from compare_view import PageLoader

ICON = QSize(120, 160)


class SmallPages(PageLoader):
    """縮小した画像を読む。仕上がりの見本は、一覧より先に作る。"""
    extra_first = True

    def _page_job(self, index):
        return {**super()._page_job(index), 'box': [ICON.width() * 2, ICON.height() * 2]}


class CoverDialog(QDialog):
    """exec() が真なら、name (None は自動) と position に選んだ結果が入る。"""

    def __init__(self, parent, book, name, position, crops):
        super().__init__(parent)
        self.setWindowTitle('表紙の画像を選ぶ - ' + book.title)
        self.resize(1080, 720)
        self.name, self.position, self.names = name, position, []
        self.done_pages = set()

        row = QHBoxLayout(self)
        self.list = QListWidget()
        self.list.setViewMode(QListView.IconMode)
        self.list.setResizeMode(QListView.Adjust)
        self.list.setMovement(QListView.Static)
        self.list.setUniformItemSizes(True)
        self.list.setIconSize(ICON)
        self.list.setGridSize(QSize(ICON.width() + 24, ICON.height() + 34))
        self.list.setTextElideMode(Qt.ElideMiddle)
        row.addWidget(self.list, 1)

        side = QVBoxLayout()
        row.addLayout(side)
        side.addWidget(QLabel('仕上がり'))
        self.preview = QLabel('左の一覧から選んでください', alignment=Qt.AlignCenter)
        self.preview.setFixedSize(280, 420)
        self.preview.setWordWrap(True)
        self.preview.setStyleSheet('background: #15100d;')
        side.addWidget(self.preview)
        side.addWidget(QLabel('横長の画像の使う範囲'))
        self.crop = QComboBox()
        for text, value in crops:
            self.crop.addItem(text, value)
        self.crop.setCurrentIndex(next((i for i, c in enumerate(crops) if c[1] == position), 0))
        side.addWidget(self.crop)
        side.addStretch()
        self.ok = QPushButton('この画像を表紙にする', objectName='primary', enabled=False)
        self.ok.clicked.connect(self._choose)
        auto = QPushButton('自動に戻す', autoDefault=False, enabled=name is not None)
        auto.clicked.connect(self._reset)
        cancel = QPushButton('キャンセル', autoDefault=False)
        cancel.clicked.connect(self.reject)
        for b in (self.ok, auto, cancel):
            side.addWidget(b)

        self.scroll_timer = QTimer(self, singleShot=True, interval=60)
        self.scroll_timer.timeout.connect(self._want_visible)
        self.list.verticalScrollBar().valueChanged.connect(lambda: self.scroll_timer.start())
        self.list.currentRowChanged.connect(lambda _: self._update_preview())
        self.list.itemDoubleClicked.connect(lambda _: self._choose())
        self.crop.currentIndexChanged.connect(lambda _: self._update_preview())
        self.loader = SmallPages(book)
        self.loader.listed.connect(self._listed)
        self.loader.loaded.connect(self._loaded)
        self.loader.matched.connect(self._previewed)
        self.finished.connect(lambda _: self.loader.close())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.scroll_timer.start()

    def _listed(self, reply):
        self.names = reply.get('names', [])
        if not self.names:
            self.preview.setText(reply.get('error', '') or '画像が入っていません')
            return
        blank = QPixmap(ICON)
        blank.fill(QColor('#2d231b'))
        blank = QIcon(blank)
        for n in self.names:
            item = QListWidgetItem(blank, posixpath.basename(n))
            item.setToolTip(n)
            self.list.addItem(item)
        if self.name in self.names:
            self.list.setCurrentRow(self.names.index(self.name))
            self.list.scrollToItem(self.list.currentItem(), QListWidget.PositionAtCenter)
        self.scroll_timer.start()

    def _want_visible(self):
        """見えている画像を先に、残りはその後に読む。"""
        if not self.names:
            return
        area = self.list.viewport().rect()
        seen = [i for i in range(len(self.names)) if self.list.visualItemRect(self.list.item(i)).intersects(area)]
        middle = seen[0] if seen else 0
        rest = sorted(range(len(self.names)), key=lambda i: abs(i - middle))
        self.loader.want([i for i in dict.fromkeys(seen + rest) if i not in self.done_pages])

    def _loaded(self, index, image, _):
        self.done_pages.add(index)
        if image is not None:
            pixmap = QPixmap.fromImage(image.scaled(ICON, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            self.list.item(index).setIcon(QIcon(pixmap))

    def _current(self):
        row = self.list.currentRow()
        return self.names[row] if 0 <= row < len(self.names) else None

    def _update_preview(self):
        name = self._current()
        if name:
            self.ok.setEnabled(False)
            self.wanted = {'do': 'preview', **self.loader.book, 'name': name, 'position': self.crop.currentData()}
            self.loader.ask(self.wanted)

    def _previewed(self, reply):
        if reply['job'] is not self.wanted:
            return              # 選び直す前の見本
        image = QImage.fromData(self.loader.decode(reply))
        if image.isNull():
            self.preview.setText(reply.get('error', '') or 'この画像は使えません')
            return
        self.preview.setPixmap(QPixmap.fromImage(image.scaled(self.preview.size(), Qt.KeepAspectRatio,
                                                              Qt.SmoothTransformation)))
        self.ok.setEnabled(True)

    def _choose(self):
        if self.ok.isEnabled():
            self.name, self.position = self._current(), self.crop.currentData()
            self.accept()

    def _reset(self):
        self.name = self.position = None
        self.accept()
