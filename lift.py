"""ほかの巻より深いフォルダに入っている本を、ほかの巻と同じ場所へ取り出す。

NeeView の「次のブック」は、同じフォルダに並んでいる本だけを順にたどるので、深いところの本は飛ばされる。
同じドライブの中で名前を変えるだけなので、中身は動かさない。
"""
import collections
import os
import re
import time
import unicodedata

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QRadioButton,
                               QTableWidget, QTableWidgetItem, QVBoxLayout)

import naming
import trash
from add_books import TEMP
from extract import JUNK, safe_part
from library import (ARCHIVE_EXTS, COLOR, _CHAPTER, _STRICT_VOLUME, _section, is_bundle, natural_key, parse_volume, split_issue, split_tag,
                     without_section)


class LiftError(Exception):
    pass


def _norm(path):
    return os.path.normcase(os.path.normpath(path))


def split_name(book):
    """(名前, 拡張子)。フォルダの拡張子は ''"""
    name = os.path.basename(book.path)
    return (name, '') if book.kind == 'folder' else os.path.splitext(name)


def groups(books, every=False):
    """[(取り出す先のフォルダ, 深いところにある本, 取り出す先に並んでいる本)]。books: 1つの棚の本

    every: 深いところに本がなくても返す
    取り出す先は、棚の本がすべて入っている、いちばん内側のフォルダ。
    """
    works = {}
    for b in books:
        if b.kind != 'part' and b.folder:       # 書庫の中の巻は、書庫のまま動かせない
            works.setdefault(_norm(b.folder), []).append(b)
    result = []
    for items in works.values():
        home = os.path.commonpath([os.path.dirname(b.path) for b in items])
        deep = [b for b in items if _norm(os.path.dirname(b.path)) != _norm(home)]
        if deep or every:
            deep.sort(key=lambda b: (b.order, natural_key(b.path)))
            result.append((home, deep, [b for b in items if b not in deep]))
    return result


def _pattern(book):
    """巻数の前後の (前, 後, 桁数)。整数の巻数が名前になければ None。"""
    if book.volumes or book.order[0] != 0 or book.order[2] or book.order[1] != int(book.order[1]):
        return None
    found = list(re.finditer(r'(?<!\d)0*%d(?!\d)' % book.order[1], split_name(book)[0]))
    if not found:
        return None
    name, m = split_name(book)[0], found[-1]
    return name[:m.start()], name[m.end():], len(m.group())


def suggest(deep, beside, work):
    """{本の path: ほかの巻に合わせた名前 (拡張子なし)}。合わせられない本は、今の名前。work: 作品名"""
    ways = collections.Counter()
    width = {}
    for b in beside:
        p = _pattern(b)
        if p:
            ways[p[:2]] += 1
            width[p[:2]] = min(width.get(p[:2], 9), p[2])
    if ways:
        (way, count), = ways.most_common(1)
        way = way + (width[way],) if count * 2 >= sum(ways.values()) else None
    else:       # 1冊も並んでいなければ、作品名にそろえる
        way = (safe_part(work) + ' 第', '巻', 2) if not beside else None
    used = {split_name(b)[0].lower() for b in beside}
    result = {}
    for b in deep:
        name = own = split_name(b)[0]
        if way and _pattern(b):
            name = way[0] + '%0*d' % (way[2], b.order[1]) + way[1]
            if parse_volume(split_tag(name)[1], b.series_name)[0] != b.order or name.lower() in used:
                name = own
        used.add(name.lower())
        result[b.path] = name
    return result


EDITION = re.compile(r'(?:特装|限定|完全|愛蔵|新装|文庫|(?:フル|オール)?カラー|豪華|同梱|ワイド)版')


def work_title(shelf, parent=None):
    """巻の前に付ける名前。子棚なら「作品名 第6部 ストーンオーシャン」。parent: 親棚の名前を付けるか。None なら棚の設定のとおり"""
    parent = shelf.parent_first() if parent is None else parent
    name = '%s %s' % (shelf.parent, shelf.name) if shelf.child and parent else shelf.name
    return safe_part(name.translate(naming.WIDE))


def _titled(book, base, width, form, credits):
    """書式 form (naming.build) に当てはめた名前。巻数がはっきりしない本は None"""
    own = split_name(book)[0]
    title = split_tag(own)[1]
    if book.volumes or book.order[0] >= 1 or split_issue(title) or is_bundle(book) or \
            _CHAPTER.search(title) and not _STRICT_VOLUME.search(title):
        return None
    label = re.fullmatch(r'(\d+)?(\.\d+)?([上中下前後]?)', without_section(book.label))
    if not label or not label.group():
        return None
    number, point, part = label.groups()
    parts, order = [base], book.order
    section = _section(unicodedata.normalize('NFKC', base))
    if order[0] == 0.5 and not section:         # 子棚に分けていない「第6部 ○○ 1」
        _, name, rest = _section(unicodedata.normalize('NFKC', title))
        found = list(re.finditer(r'(?:第\s*|\bv(?:ol)?[\s.]*)?(?<!\d)0*%s(?!\d)' % re.escape(number or '-'), rest, re.I))
        parts += [name, rest[:found[-1].start()].strip(' -_([') if found else '']
    elif order[0] == 0 and section:             # 「第7部 ○○」の子棚の「1」
        order = (0.5, section[0]) + order[1:]
    edition = EDITION.search(title)
    edition = edition.group() if edition else 'カラー版' if COLOR.search(title) else ''
    whole = unicodedata.normalize('NFKC', base)     # 「カラー版」の子棚や「○○ 完全版」の棚では、作品名にもう入っている
    if edition in whole or edition.endswith('カラー版') and COLOR.search(whole):
        edition = ''
    name = naming.build(form, {**credits, '作品名': ' '.join(p for p in parts if p)}, number or '', point or '', part,
                        edition, width)
    # 棚での巻数が変わってしまう名前は使わない
    return name if parse_volume(split_tag(name)[1], book.series_name)[0] == order and safe_part(name) == name else None


def by_title(books, base, form=naming.DEFAULT, digits=2, credits={}):
    """{本の path: 書式にそろえた名前 (拡張子なし)}。そろえられない本は、今の名前。credits: {'作者': …, '出版社': …}"""
    top = max((b.order[-2] for b in books if b.order[0] < 1), default=0)
    width = naming.width_for(digits, top)
    names = {b.path: _titled(b, base, width, form, credits) for b in books}
    used = {split_name(b)[0].lower() for b in books if not names[b.path]}
    result = {}
    # すでにその名前の本を先に決めて、同じ巻がほかにもあれば、そちらを今の名前のままにする
    for b in sorted(books, key=lambda b: split_name(b)[0] != names[b.path]):
        name = names[b.path] or split_name(b)[0]
        if names[b.path] and name.lower() in used:
            name = split_name(b)[0]
        used.add(name.lower())
        result[b.path] = name
    return result


def record(log, old, new):
    """変える前の名前が後から分かるように、書き足しておく。"""
    try:
        with open(log, 'a', encoding='utf-8') as f:
            f.write('%s\n  前: %s\n  後: %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), old, new))
    except OSError:
        pass


def name_problems(home, items, exists=os.path.lexists):
    """{本の path: その名前にできない理由}。items: [(本, 新しい名前)] / exists: その場所に何かあるか"""
    result, taken = {}, set()
    for b, name in items:
        new = os.path.join(home, name + split_name(b)[1])
        if safe_part(name) != name or name.startswith('.'):
            result[b.path] = '使えない名前です'
        elif new.lower() in taken:
            result[b.path] = '同じ名前が2つあります'
        elif exists(new) and _norm(b.path) != _norm(new) and not _norm(b.path).startswith(_norm(new) + os.sep):
            result[b.path] = '同じ名前がすでにあります'
        taken.add(new.lower())
    return result


def _rename(src, dst):
    for wait in (0.3, 0.6, 0):          # 表紙を読んでいる途中なら、少し待つと動かせる
        try:
            os.rename(src, dst)         # 同じ名前があれば失敗し、上書きはしない
            return
        except PermissionError:
            if not wait:
                raise LiftError('動かせませんでした。ビューワーなどで開いていれば閉じてください')
            time.sleep(wait)


def _tidy(folder, home, keep):
    """取り出して空になった外側のフォルダをなくす。何か残っていれば触らない。"""
    while _norm(folder) != _norm(home) and _norm(folder) not in keep:
        left = os.listdir(folder)
        if left and any(n.lower() not in JUNK or os.path.isdir(os.path.join(folder, n)) for n in left):
            return
        if left:
            if not trash.move(folder):
                return
        else:
            try:
                os.rmdir(folder)
            except OSError:
                return
        folder = os.path.dirname(folder)


def lift(book, home, name, keep=()):
    """本を home へ取り出し、新しい path を返す。keep: なくしてはいけないフォルダ (_norm したもの)"""
    ext = split_name(book)[1]
    new, folder = os.path.join(home, name + ext), os.path.dirname(book.path)
    twins = []
    if book.kind == 'folder':       # 展開する前の書庫が並んでいれば一緒に動かす。残すと、別の本として棚に出てしまう
        twins = [e for e in ARCHIVE_EXTS if os.path.isfile(book.path + e) and not os.path.lexists(new + e)]
    if _norm(book.path).startswith(_norm(new) + os.sep):        # 外側のフォルダと同じ名前
        temp = os.path.join(home, TEMP + name + ext)
        if os.path.lexists(temp):
            raise LiftError('前に途中で止まったものが残っています。確かめてください: ' + temp)
        moved = [(temp + e, book.path + e) for e in [''] + twins]
        done = []
        try:
            for to, src in moved:
                _rename(src, to)
                done.append((to, src))
            _tidy(folder, home, keep)
            if os.path.lexists(new):
                raise LiftError('同じ名前の外側のフォルダに、ほかのファイルが残っています')
        except BaseException:
            for to, src in reversed(done):
                os.makedirs(os.path.dirname(src), exist_ok=True)
                os.rename(to, src)
            raise
        for to, _ in moved:
            _rename(to, new + to[len(temp):])
        return new
    _rename(book.path, new)
    for e in twins:
        try:
            _rename(book.path + e, new + e)
        except (OSError, LiftError):
            pass
    _tidy(folder, home, keep)
    return new


def in_order(items, home):
    """外側のフォルダと同じ名前にする本は、そのフォルダが空になってから動かせるよう最後にする。"""
    return sorted(items, key=lambda x: _norm(x[0].path).startswith(_norm(os.path.join(home, x[1] + split_name(x[0])[1])) + os.sep))


class LiftDialog(QDialog):
    """どの本を、どんな名前にするか。"""

    def __init__(self, parent, title, shelf, mode, form=naming.DEFAULT, digits=2, credits={}):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(960, 600)
        self.credits = credits
        self.found = groups(shelf.books, True)
        self.deep = {b.path for _, deep, _ in self.found for b in deep}
        layout = QVBoxLayout(self)
        homes = [home for home, deep, _ in self.found if deep]
        label = QLabel('深いフォルダにある%d冊を、次の場所へ取り出します。\n%s' % (
            len(self.deep), '\n'.join('  ' + h for h in homes)) if homes else '「%s」の本の名前を変えます。場所は変わりません。' % shelf.name)
        label.setTextFormat(Qt.PlainText)
        label.setWordWrap(True)
        layout.addWidget(label)
        line = QHBoxLayout()
        self.ways = {'title': QRadioButton('書式にそろえる (並んでいる巻も)'), 'beside': QRadioButton('ほかの巻に合わせる'),
                     'keep': QRadioButton('名前を変えない')}
        self.base = QLineEdit(work_title(shelf))
        self.base.setToolTip('「作品名 第01巻」の作品名の部分です。直すと、すべての巻が変わります')
        line.addWidget(self.ways['title'])
        for key in ('beside', 'keep'):
            line.addWidget(self.ways[key])
            self.ways[key].setVisible(bool(self.deep) and (key == 'keep' or any(b and d for _, d, b in self.found)))
        self.ways[mode if self.deep and mode in self.ways and not self.ways[mode].isHidden() else 'title'].setChecked(True)
        line.addStretch(1)
        layout.addLayout(line)
        line = QHBoxLayout()
        line.addWidget(QLabel('作品名:'))
        line.addWidget(self.base, 1)
        self.parent_name = QCheckBox('親棚の作品名を入れる')
        self.parent_name.setToolTip('「%s」を、子棚の名前の前に付けます。選んだほうを、この子棚の設定として覚えます' % shelf.parent)
        self.parent_name.setChecked(shelf.parent_first())
        self.parent_name.setVisible(shelf.child)
        self.parent_name.toggled.connect(lambda on: self.base.setText(work_title(shelf, on)))
        line.addWidget(self.parent_name)
        layout.addLayout(line)
        self.form = naming.FormatRow(form, digits, False)
        layout.addWidget(self.form)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(['今の名前', '変えた後の名前 (直せます)', ''])
        self.table.verticalHeader().hide()
        self.table.setWordWrap(False)
        self.table.setStyleSheet('QTableWidget { background: #33281f; border: 1px solid #55422f; gridline-color: #4a3828; }'
                                 'QHeaderView::section { background: #3d2f24; border: none; padding: 4px; }')
        header = self.table.horizontalHeader()
        for column, how in ((0, QHeaderView.Stretch), (1, QHeaderView.Stretch), (2, QHeaderView.ResizeToContents)):
            header.setSectionResizeMode(column, how)
        layout.addWidget(self.table, 1)
        self.count = QLabel()
        layout.addWidget(self.count)
        note = QLabel('・中身はそのままで、フォルダやファイルの場所と名前だけが変わります。空になった外側のフォルダはなくします\n'
                      '・発売日・既読・タグなどの記録は引き継ぎます。NeeView の履歴やブックマークは引き継げません\n'
                      '・自動で元に戻す機能はありません。前の名前は、data フォルダの renamed.txt に残します')
        layout.addWidget(note)
        buttons = QDialogButtonBox()
        self.ok = buttons.addButton('取り出す' if self.deep else '名前を変える', QDialogButtonBox.AcceptRole)
        self.ok.setObjectName('primary')
        buttons.addButton('キャンセル', QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._fill()
        for button in self.ways.values():
            button.toggled.connect(lambda on: on and self._fill())
        self.base.textChanged.connect(self._fill)
        self.form.changed.connect(self._fill)
        self.table.itemChanged.connect(self._update)

    def mode(self):
        return next(k for k, b in self.ways.items() if b.isChecked())

    def _fill(self):
        mode = self.mode()
        self.base.setEnabled(mode == 'title')
        self.parent_name.setEnabled(mode == 'title')
        self.form.setEnabled(mode == 'title')
        form, digits = self.form.value()
        if mode == 'title' and self.form.problem():     # 書きかけ
            self.ok.setEnabled(False)
            return
        self.rows, same = [], 0         # (取り出す先, 本)
        names = {}
        for home, deep, beside in self.found:
            if mode == 'title':
                names.update(by_title(deep + beside, self.base.text().strip(), form, digits, self.credits))
            else:
                names.update(suggest(deep, beside, '') if mode == 'beside' and beside else {b.path: split_name(b)[0] for b in deep})
            shown = [b for b in deep + (beside if mode == 'title' else []) if b.path in self.deep or names[b.path] != split_name(b)[0]]
            same += len(deep + beside) - len(shown) if mode == 'title' else 0
            self.rows += [(home, b) for b in sorted(shown, key=lambda b: (b.order, natural_key(b.title)))]
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.rows))
        for i, (home, b) in enumerate(self.rows):
            place = QTableWidgetItem(os.path.relpath(b.path, home))
            place.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
            place.setCheckState(Qt.Checked)
            place.setToolTip(b.path)
            state = QTableWidgetItem()
            state.setFlags(Qt.ItemIsEnabled)
            state.setForeground(Qt.red)
            for column, item in enumerate((place, QTableWidgetItem(names[b.path]), state)):
                self.table.setItem(i, column, item)
        self.table.blockSignals(False)
        self.count.setText('%d冊を変えます。' % len(self.rows) + (
            'ほかの%d冊は、すでにこの名前か、巻数がはっきりしないので変えません。' % same if same else '') + ''.join(
                '\n※ %sが分からないので省きます。棚の見出しの右クリックの「%sを入力…」で入れられます。' % (k, k)
                for k in ('作者', '出版社') if mode == 'title' and '{%s}' % k in form and not self.credits.get(k)))
        self._update()

    def plan(self):
        """[(取り出す先, [(本, 新しい名前)])]"""
        result = {}
        for i, (home, b) in enumerate(self.rows):
            name = self.table.item(i, 1).text().strip()
            if self.table.item(i, 0).checkState() == Qt.Checked and (b.path in self.deep or name != split_name(b)[0]):
                result.setdefault(home, []).append((b, name))
        return list(result.items())

    def _update(self):
        bad = {}
        plan = self.plan()
        for home, items in plan:
            bad.update(name_problems(home, items))
        self.table.blockSignals(True)
        for i, (_, b) in enumerate(self.rows):
            self.table.item(i, 2).setText(bad.get(b.path, ''))
        self.table.blockSignals(False)
        self.ok.setEnabled(bool(plan) and not bad)
