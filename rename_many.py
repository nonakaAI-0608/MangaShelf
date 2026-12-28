"""何作品もの本の名前を、まとめて書式にそろえる。場所は変えず、名前だけを変える。

書式で使う項目 (作者・出版社・巻数) が分からない本は、項目を省いた名前にせず、今の名前のまま残す。
"""
import collections
import os
import re

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel, QMenu,
                               QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout)

import lift
import naming
from library import name_credits, natural_key

# shelf: 棚 / credits: {'作者': …, '出版社': …} / guessed: ファイル名から読んだ作者。棚に作者が入っていないときだけ / only: 対象の本の path。None なら棚の全部
Work = collections.namedtuple('Work', 'shelf credits guessed only', defaults=(None,))
# reason: 名前を変えない理由。変えられるなら ''
Row = collections.namedtuple('Row', 'work book name reason')


def named_author(books):
    """ファイル名の先頭の「[作者名]」。半分より多くの本で同じときだけ。なければ ''"""
    found = collections.Counter()
    for b in books:
        author, circle = name_credits(b.title)
        if author or circle:
            found[author or circle] += 1
    if not found:
        return ''
    (name, count), = found.most_common(1)
    return '、'.join(p.strip() for p in re.split('[×✕]', name) if p.strip()) if count * 2 > len(books) else ''


def rows_of(work, form, digits, parent=None):
    """[Row, ...] 巻の順。parent: 親棚の作品名を付けるか。None なら棚の設定のとおり"""
    shelf = work.shelf
    title = lift.work_title(shelf, parent)
    movable = [b for b in shelf.books if b.kind != 'part' and b.folder]
    lacking = [k for k in ('作者', '出版社') if '{%s}' % k in form and not work.credits.get(k)]
    # 巻数で区別できない子棚は、「作品名 子棚名 第1巻」にすると元の題名が分からなくなる
    titled = shelf.child and not shelf.numbered
    names = {} if lacking or titled else lift.by_title(movable, title, form, digits, work.credits)
    result = []
    for b in sorted(shelf.books, key=lambda b: (b.order, natural_key(b.title))):
        if work.only is not None and b.path not in work.only:
            continue
        own = lift.split_name(b)[0]
        name = names.get(b.path, own)
        reason = ''
        if name == own:
            reason = '解凍していない書庫の中の巻です' if b.kind == 'part' else '作品のフォルダに入っていません' if not b.folder else \
                '%sが分かりません' % '・'.join(lacking) if lacking else '題名を出している子棚です' if titled else \
                '何巻も入った書庫です' if b.volumes else ''
            if not reason:
                width = naming.width_for(digits, max((x.order[-2] for x in movable if x.order[0] < 1), default=0))
                want = lift._titled(b, title, width, form, work.credits)
                reason = 'すでにこの名前です' if want == own else '同じ巻がほかにもあります' if want else '巻数がはっきりしません'
        result.append(Row(work, b, name, reason))
    return result


class Folders:
    """名前の重なりを、フォルダごとに1度だけ読んで調べる。何百冊もあると、1つずつ調べるのは遅い。"""

    def __init__(self):
        self.names = {}

    def exists(self, path):
        folder, name = os.path.split(path)
        if folder not in self.names:
            try:
                self.names[folder] = {n.lower() for n in os.listdir(folder)}
            except OSError:
                self.names[folder] = set()
        return name.lower() in self.names[folder]


class RenameManyDialog(QDialog):
    def __init__(self, parent, title, works, form=naming.DEFAULT, digits=2):
        """works: [Work, ...]"""
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowFlag(Qt.WindowMaximizeButtonHint)
        self.resize(1080, 640)
        self.works, self.rows, self.folders = works, [], Folders()
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel('本のファイルとフォルダの名前を、書式にそろえます。場所と中身は変わりません。\n'
                                '書式で使う項目が分からない本は、名前を変えません。変えたくない本は、チェックを外してください。'))
        self.form = naming.FormatRow(form, digits, False)
        layout.addWidget(self.form)
        # {子棚の key: 親棚の作品名を付けるか}
        self.with_parent = {w.shelf.key: w.shelf.parent_first() for w in works if w.shelf.child}
        self.parent_name = QCheckBox('子棚の本の名前に、親棚の作品名を入れる')
        self.parent_name.setToolTip('すべての子棚をまとめて変えます。子棚ごとに変えるときは、一覧の右クリックで選べます')
        self.parent_name.setVisible(bool(self.with_parent))
        self.parent_name.clicked.connect(lambda: self._set_parent(self.with_parent, self.parent_name.checkState() != Qt.Unchecked))
        self._tell_parent()
        layout.addWidget(self.parent_name)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(['作品', '今の名前', '変えた後の名前 (直せます)', ''])
        self.table.verticalHeader().hide()
        self.table.setWordWrap(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setStyleSheet('QTableWidget { background: #33281f; border: 1px solid #55422f; gridline-color: #4a3828; selection-background-color: #5a432f; }'
                                 'QHeaderView::section { background: #3d2f24; border: none; padding: 4px; }')
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Stretch)
        for column, width in ((0, 190), (3, 210)):
            header.setSectionResizeMode(column, QHeaderView.Interactive)
            self.table.setColumnWidth(column, width)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._menu)
        layout.addWidget(self.table, 1)
        line = QHBoxLayout()
        for text, on in (('すべてにチェックを付ける', True), ('すべて外す', False)):
            button = QPushButton(text, autoDefault=False)
            button.clicked.connect(lambda _, on=on: self._check(range(len(self.shown)), on))
            line.addWidget(button)
        self.all = QCheckBox('名前を変えない本も並べる')
        line.addWidget(self.all)
        line.addStretch(1)
        layout.addLayout(line)
        self.count = QLabel(wordWrap=True)
        layout.addWidget(self.count)
        layout.addWidget(QLabel('・発売日・既読・タグなどの記録は引き継ぎます。NeeView の履歴やブックマークは引き継げません\n'
                                '・自動で元に戻す機能はありません。前の名前は、data フォルダの renamed.txt に残します', objectName='note'))
        buttons = QDialogButtonBox()
        self.ok = buttons.addButton('名前を変える', QDialogButtonBox.AcceptRole)
        self.ok.setObjectName('primary')
        cancel = buttons.addButton('キャンセル', QDialogButtonBox.RejectRole)
        cancel.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.timer = QTimer(self, singleShot=True, interval=250)       # 書式を打っている間は待つ
        self.timer.timeout.connect(self._fill)
        self._fill()
        if self.rows and all(r.reason for r in self.rows):      # 変える本がなければ、理由を見せる
            self.all.setChecked(True)
            self._show()
        self.form.changed.connect(lambda: (self.ok.setEnabled(False), self.timer.start()))
        self.all.toggled.connect(self._show)
        self.table.itemChanged.connect(self._update)

    def accept(self):
        if self.timer.isActive():       # 書式を変えた直後の Enter
            return
        super().accept()

    def _fill(self):
        if self.form.problem():
            self.ok.setEnabled(False)
            return
        self.rows = [r for w in self.works for r in rows_of(w, *self.form.value(), self.with_parent.get(w.shelf.key))]
        self._show()

    def _tell_parent(self):
        on = set(self.with_parent.values())
        self.parent_name.setCheckState(Qt.PartiallyChecked if len(on) > 1 else Qt.Checked if True in on else Qt.Unchecked)

    def _set_parent(self, keys, on):
        self.with_parent.update(dict.fromkeys(keys, on))
        self._tell_parent()
        off = {r.book.path for i, r in enumerate(self.shown) if self.table.item(i, 0).checkState() != Qt.Checked}
        typed = {r.book.path: self.table.item(i, 2).text() for i, r in enumerate(self.shown)
                 if r.work.shelf.key not in keys and self.table.item(i, 2).text() != r.name}
        self._fill()
        self.table.blockSignals(True)
        for i, r in enumerate(self.shown):      # 外したチェックと、ほかの棚の手で直した名前は残す
            if r.book.path in off:
                self.table.item(i, 0).setCheckState(Qt.Unchecked)
            if r.book.path in typed:
                self.table.item(i, 2).setText(typed[r.book.path])
        self.table.blockSignals(False)
        self._update()

    def _show(self):
        self.shown = [r for r in self.rows if not r.reason or self.all.isChecked()]
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.shown))
        for i, r in enumerate(self.shown):
            shelf = r.work.shelf
            work = QTableWidgetItem('%s › %s' % (shelf.parent, shelf.name) if shelf.child else shelf.name)
            old = QTableWidgetItem(os.path.basename(r.book.path))
            old.setToolTip(r.book.path)
            state = QTableWidgetItem(r.reason)
            for item in (work, old, state):
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            work.setFlags(work.flags() | Qt.ItemIsUserCheckable)
            work.setCheckState(Qt.Checked)
            name = QTableWidgetItem(r.name)
            if r.book.kind == 'part':
                name.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            for column, item in enumerate((work, old, name, state)):
                self.table.setItem(i, column, item)
        self.table.blockSignals(False)
        self._update()

    def _check(self, rows, on):
        self.table.blockSignals(True)
        for i in rows:
            self.table.item(i, 0).setCheckState(Qt.Checked if on else Qt.Unchecked)
        self.table.blockSignals(False)
        self._update()

    def _menu(self, pos):
        rows = sorted({x.row() for x in self.table.selectedIndexes()})
        if not rows or self.table.itemAt(pos) is None:
            return
        works = {id(self.shown[i].work) for i in rows}
        same = [i for i, r in enumerate(self.shown) if id(r.work) in works]
        menu = QMenu(self)
        for text, found in (('選んだ%d冊' % len(rows), rows), ('同じ作品の%d冊すべて' % len(same), same)):
            menu.addAction(text + 'のチェックを外す', lambda f=found: self._check(f, False))
            menu.addAction(text + 'にチェックを付ける', lambda f=found: self._check(f, True))
        children = {r.work.shelf.key: r.work.shelf for i, r in enumerate(self.shown) if i in rows and r.work.shelf.child}
        if children:
            menu.addSeparator()
            name = '「%s」' % next(iter(children.values())).name.replace('&', '&&') if len(children) == 1 else '選んだ%dつの子棚' % len(children)
            action = menu.addAction(name + 'の本の名前に、親棚の作品名を入れる')
            action.setCheckable(True)
            action.setChecked(all(self.with_parent[k] for k in children))
            action.triggered.connect(lambda on: self._set_parent(set(children), on))
        menu.exec(self.table.viewport().mapToGlobal(pos))
        menu.deleteLater()

    def _wanted(self):
        """チェックが付いていて、名前の変わる行。[(行, Row, 新しい名前)]"""
        result = []
        for i, r in enumerate(self.shown):
            name = self.table.item(i, 2).text().strip()
            if self.table.item(i, 0).checkState() == Qt.Checked and name != lift.split_name(r.book)[0]:
                result.append((i, r, name))
        return result

    def _update(self, *_):
        wanted, places, bad = self._wanted(), {}, {}
        for _, r, name in wanted:
            places.setdefault(os.path.dirname(r.book.path), []).append((r.book, name))
        for folder, items in places.items():
            bad.update(lift.name_problems(folder, items, self.folders.exists))
        # {フォルダ: [(作品, 本, 新しい名前)]}。変えられない名前の本は飛ばして、残りを変える
        self.found = {}
        for _, r, name in wanted:
            if r.book.path not in bad:
                self.found.setdefault(os.path.dirname(r.book.path), []).append((r.work, r.book, name))
        moving = {r.book.path for _, r, _ in wanted}
        self.table.blockSignals(True)
        for i, r in enumerate(self.shown):
            state = self.table.item(i, 3)
            state.setText(bad.get(r.book.path) or ('' if r.book.path in moving else r.reason))
            state.setToolTip(state.text())
            state.setForeground(QColor('#ff8a70') if r.book.path in bad else QColor('#b9a28a'))
        self.table.blockSignals(False)
        total = sum(map(len, self.found.values()))
        kept = collections.Counter(r.reason for r in self.rows if r.reason and r.book.path not in moving)
        lines = ['%d冊の名前を変えます。' % total + ('赤い字の%d冊は変えません。' % len(bad) if bad else '')]
        if kept:
            lines.append('変えない本: ' + '、'.join('%s %d冊' % x for x in kept.most_common()))
        missing = [w.shelf.name for w in self.works if any(r.work is w and '分かりません' in r.reason for r in self.rows)]
        if missing:
            lines.append('※ 作者や出版社は、棚の見出しの右クリックで入力できます: ' + '、'.join(missing[:5]) + (' など' if len(missing) > 5 else ''))
        guessed = [w for w in self.works if w.guessed and any(x[0] is w for f in self.found.values() for x in f)]
        if guessed:
            lines.append('※ ファイル名の先頭から作者を読みました。名前を変えても分かるように、棚の作者として覚えます: ' + '、'.join(
                '%s (%s)' % (w.shelf.name, w.guessed) for w in guessed[:4]) + (' など' if len(guessed) > 4 else ''))
        self.count.setText('\n'.join(lines))
        self.ok.setEnabled(total > 0)

    def plan(self):
        """[(フォルダ, [(本, 新しい名前)])]"""
        return [(folder, [(b, name) for _, b, name in items]) for folder, items in self.found.items()]

    def parents(self):
        """[(子棚, 親棚の作品名を付けるか)]"""
        return [(w.shelf, self.with_parent[w.shelf.key]) for w in self.works if w.shelf.child]

    def authors(self):
        """[(Work, 棚の作者として覚える名前, その作品の変える本の path)]"""
        return [(w, w.guessed, {b.path for items in self.found.values() for x, b, _ in items if x is w})
                for w in self.works if w.guessed]
