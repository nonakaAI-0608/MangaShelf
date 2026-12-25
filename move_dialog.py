"""本を移す先の棚を選ぶ画面。"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout)

from library import fold, split_tag
from settings_dialog import ask_text


class MoveDialog(QDialog):
    """exec() が真なら、names に移す先の棚 [(頭文字, 名前), ...] が入る。created は新しく作る棚か。"""

    def __init__(self, parent, title, shelves, here, new_parent=True, nest=0):
        """shelves: 本棚の棚すべて (子棚だけの一覧) / here: 今ある棚の names / new_parent: 親棚も作れるか

        nest: 棚そのものをほかの棚の中へ入れるときの、棚の最大の深さ。here は動かす棚の names
        """
        super().__init__(parent)
        self.setWindowTitle('ほかの棚の中へ入れる' if nest else '別の棚へ移す')
        self.resize(520, 600)
        self.names, self.created, self.here, self.nest = None, False, here, nest
        layout = QVBoxLayout(self)
        note = QLabel(('「%s」の棚を、どの棚の中へ入れるか選んでください。\n' if nest else '「%s」を移す先を選んでください。\n') % title +
                      '表示する棚だけを変えます。ファイルは動きません。')
        note.setTextFormat(Qt.PlainText)
        note.setWordWrap(True)
        layout.addWidget(note)
        self.search = QLineEdit(clearButtonEnabled=True, placeholderText='棚の名前で絞り込む')
        self.search.textChanged.connect(self._filter)
        layout.addWidget(self.search)
        self.tree = QTreeWidget(headerHidden=True)
        layout.addWidget(self.tree, 1)
        parents = {}
        for s in shelves:
            if s.parent:
                if s.parent_key not in parents:
                    parents[s.parent_key] = self._item(self.tree, s.parent, s.names[:1])
                if len(s.names) > 1:        # 孫棚は子棚の後に来る
                    parents[s.key] = self._item(parents[s.above_key or s.parent_key], '%s  (%d冊)' % (s.name, len(s.books)), s.names)
            else:
                parents[s.key] = self._item(self.tree, '%s  (%d冊)' % (s.name, len(s.books)), s.names)
        self.tree.expandAll()
        self.tree.currentItemChanged.connect(self._update)
        self.tree.itemDoubleClicked.connect(lambda: self.ok.isEnabled() and self._choose())
        row = QHBoxLayout()
        layout.addLayout(row)
        self.new_child = QPushButton('この中に子棚を作る…', autoDefault=False)
        self.new_child.clicked.connect(lambda: self._create(self._selected()[:1], '子棚'))
        row.addWidget(self.new_child)
        self.new_sub = QPushButton('この中に孫棚を作る…', autoDefault=False, visible=new_parent)
        self.new_sub.clicked.connect(lambda: self._create(self._selected()[:2], '孫棚'))
        if new_parent:
            row.addWidget(self.new_sub)
            button = QPushButton('親棚を作る…', autoDefault=False)
            button.clicked.connect(lambda: self._create([], '親棚'))
            row.addWidget(button)
        if nest:
            for i in range(row.count()):
                row.itemAt(i).widget().hide()
        row.addStretch()
        self.ok = QPushButton('この中へ入れる' if nest else 'ここへ移す', default=True)
        self.ok.clicked.connect(self._choose)
        row.addWidget(self.ok)
        cancel = QPushButton('キャンセル', autoDefault=False)
        cancel.clicked.connect(self.reject)
        row.addWidget(cancel)
        self._update()

    def _item(self, parent, text, names):
        item = QTreeWidgetItem(parent, [text])
        item.setData(0, Qt.UserRole, [list(n) for n in names])
        if list(map(list, names)) == list(map(list, self.here)):
            item.setText(0, text + '  ← 今の棚')
            self.tree.setCurrentItem(item)
        return item

    def _selected(self):
        item = self.tree.currentItem()
        return [tuple(n) for n in item.data(0, Qt.UserRole)] if item and not item.isHidden() else None

    def _update(self):
        names = self._selected()
        here = list(map(tuple, self.here))
        if self.nest:       # 自分と自分の中、今の親、いちばん深い棚には入れられない
            self.ok.setEnabled(bool(names) and names[:len(here)] != here and names != here[:-1] and len(names) < self.nest)
            return
        self.ok.setEnabled(names is not None and names != here)
        self.new_child.setEnabled(bool(names))
        self.new_sub.setEnabled(bool(names) and len(names) > 1)

    def _filter(self, text):
        words = fold(text).split()

        def show(item, above):
            """自分か、上か下の棚が言葉に合えば出す。"""
            text = above + fold(item.text(0))
            below = [show(item.child(n), text) for n in range(item.childCount())]
            found = all(w in text for w in words) or any(below)
            item.setHidden(not found)
            return found
        for i in range(self.tree.topLevelItemCount()):
            show(self.tree.topLevelItem(i), '')
        self._update()

    def _choose(self):
        self.names = self._selected()
        self.accept()

    def _create(self, parent, kind):
        names = ask_shelf_name(self, kind, parent)
        if names:
            self.names, self.created = names, True
            self.accept()


def ask_shelf_name(parent, kind, above, now=''):
    """新しい棚の names。above: 子棚なら親棚、孫棚なら子棚の names。やめたら None。"""
    note = '「%s」の中の%sの名前' % (above[-1][1], kind) if above else \
        '親棚の名前 (「[あ]作品名」のように書くと、五十音順の位置を決められます)'
    if now:
        note += '\nこのアプリでの表示だけを変えます。フォルダの名前は変わりません。'
    name = ask_text(parent, kind + 'の名前', note, now)
    return [*above, split_tag(name)] if name else None
