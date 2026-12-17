"""棚や本の並び順を手動で決める画面。表示の順番を覚えるだけで、ファイルは変えない。"""
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
                               QPushButton, QVBoxLayout)

ICON = QSize(52, 74)


class OrderDialog(QDialog):
    """exec() が真なら、order に並べた順の key の一覧が入る。None は自動の並びに戻す。"""

    def __init__(self, parent, title, items, manual):
        """items: [(key, 名前, 表紙画像の path か None), ...] / manual: 今、手動の並びになっているか"""
        super().__init__(parent)
        self.setWindowTitle('並び替え - ' + title)
        self.resize(620, 640)
        self.order = None
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel('引っぱって動かすか、選んで右のボタンで動かします。Ctrl や Shift で複数選べます。'))
        row = QHBoxLayout()
        layout.addLayout(row, 1)
        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.list.setDragDropMode(QAbstractItemView.InternalMove)
        self.list.setDefaultDropAction(Qt.MoveAction)
        self.list.setTextElideMode(Qt.ElideMiddle)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        if any(image for _, _, image in items):
            self.list.setIconSize(ICON)
        for key, name, image in items:
            item = QListWidgetItem(name, self.list)
            item.setData(Qt.UserRole, key)
            item.setToolTip(name)
            item.setFlags(item.flags() & ~Qt.ItemIsDropEnabled)     # 項目の上ではなく、間に落とす
            if image:
                item.setIcon(QIcon(image))
        row.addWidget(self.list, 1)
        side = QVBoxLayout()
        row.addLayout(side)
        for text, step in (('先頭へ', 'top'), ('上へ', -1), ('下へ', 1), ('末尾へ', 'bottom')):
            button = QPushButton(text, autoDefault=False)
            button.clicked.connect(lambda _=False, s=step: self.move_selected(s))
            side.addWidget(button)
        side.addStretch()
        bottom = QHBoxLayout()
        layout.addLayout(bottom)
        reset = QPushButton('名前の順に戻す', autoDefault=False, enabled=manual)
        reset.clicked.connect(self.accept)
        bottom.addWidget(reset)
        bottom.addStretch()
        ok = QPushButton('この順に並べる', default=True)
        ok.clicked.connect(self._save)
        bottom.addWidget(ok)
        cancel = QPushButton('キャンセル', autoDefault=False)
        cancel.clicked.connect(self.reject)
        bottom.addWidget(cancel)

    def move_selected(self, step):
        rows = sorted(self.list.row(i) for i in self.list.selectedItems())
        if not rows:
            return
        count = self.list.count()
        if step == 'top':
            first = 0
        elif step == 'bottom':
            first = count - len(rows)
        else:       # 離れて選んだものは、ひとまとまりにして動かす
            first = max(0, min(rows[0] + step, count - len(rows)))
        items = [self.list.takeItem(r) for r in reversed(rows)][::-1]
        for n, item in enumerate(items):
            self.list.insertItem(first + n, item)
        self.list.setCurrentItem(items[-1] if step in (1, 'bottom') else items[0])
        for item in items:
            item.setSelected(True)

    def _save(self):
        self.order = [self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())]
        self.accept()
