"""重複した巻を見比べる画面。選んだ本をごみ箱へ移せる (trash)。"""
import os
import re
import subprocess
import threading
from types import SimpleNamespace

from PySide6.QtCore import QEvent, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QHeaderView, QLabel, QProgressBar, QPushButton, QTabWidget,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout)

from cover_jobs import MeasureJobs
from library import fold, real_file, split_issue, whole_works

_SPAN = re.compile(r'\d+\s*[-~〜～]\s*\d+')     # 「01-06」のような、何巻分かをまとめた本
GOOD, BAD, PLAIN = QColor('#a8d08d'), QColor('#ff9d7a'), QColor('#f0e4d4')


# ---- 判定 (画面に依存しない) ------------------------------------------

def group_key(books):
    return '|'.join(sorted(os.path.normcase(b.path) for b in books))


def find_groups(shelves, ignored=()):
    """同じ棚にある同じ巻を [(棚, [本, ...]), ...] で返す。"""
    groups, ignored = [], set(ignored)
    for s in shelves:
        volumes = {}
        for b in s.books:
            if s.single:        # 同人誌には巻がないので、題名が同じものを重複とみなす
                volumes.setdefault(fold(s.label(b)), []).append(b)
            elif b.order[0] < 1 and not _SPAN.search(b.title):
                issue = split_issue(b.title)        # 同じ棚に別の雑誌があっても、同じ月というだけで重複にしない
                volumes.setdefault((b.order, issue and (fold(issue[0]), issue[2])), []).append(b)
        groups += [(s, v) for v in volumes.values() if len(v) > 1 and group_key(v) not in ignored]
    return groups


def covered_folders(shelf, groups):
    """中の本がすべて別の場所にもあるフォルダ。{フォルダ: (冊数, [(別の場所の名前, そこにある巻), ...])}

    1～3巻のあとに 1～6巻を入手したときの、1～3巻のほうがこれに当たる。
    """
    twins = {b.path: {os.path.dirname(x.path) for x in books} for s, books in groups if s is shelf for b in books}
    inside = {}
    for b in shelf.books:
        inside.setdefault(os.path.dirname(b.path), []).append(b)
    result = {}
    for folder, books in inside.items():
        others = [twins.get(b.path, set()) - {folder} for b in books]
        if len(books) > 1 and all(others) and os.path.normcase(folder) != os.path.normcase(shelf.books[0].folder):
            places = {}
            for b, folders in zip(books, others):
                for x in folders:
                    places.setdefault(x, []).append(b)
            top = os.path.normcase(shelf.books[0].folder)
            result[folder] = len(books), [
                ('作品フォルダの直下' if os.path.normcase(x) == top else '「%s」' % os.path.basename(x),
                 '%d冊' % len(found) if shelf.single else volume_text(found))
                for x, found in sorted(places.items(), key=lambda p: (p[1][0].order, p[0]))]
    return result


def volume_text(books):
    """[1巻, 2巻, 3巻, 5巻] → 「1～3、5巻」"""
    runs, others = [], []
    for b in sorted(books, key=lambda b: b.order):
        if not b.label.isdecimal():
            others.append(b.label)
        elif runs and int(b.label) - runs[-1][1] in (0, 1):
            runs[-1][1] = int(b.label)
        else:
            runs.append([int(b.label)] * 2)
    text = '、'.join('%d' % a if a == b else '%d～%d' % (a, b) for a, b in runs)
    return '、'.join(filter(None, [text + '巻' if text else '', *dict.fromkeys(others)]))


def find_missing(paths, seen):
    """削除されたものを返す。ドライブごと外れているときは、削除とはみなさない。

    seen: これまでに存在を確かめたもの。長すぎて調べられない path を、削除と間違えないために使う。
    """
    missing, drives = set(), {}
    for path in paths:
        if os.path.lexists(path) or os.path.lexists(real_file(path)):      # 書庫の中の巻は、書庫があるかを見る
            seen.add(path)
        elif path in seen or len(path) < 240:
            drive = os.path.splitdrive(path)[0] + os.sep
            if drive not in drives:
                drives[drive] = os.path.isdir(drive)
            if drives[drive]:
                missing.add(path)
    return missing


def page_count(m):
    """1枚が見開き2ページの本は2倍に数え、1ページずつの本と比べられるようにする。"""
    return m['pages'] * 2 if m['width'] > m['height'] else m['pages']


def judge(measures):
    """組の中で比べた特徴を、本ごとに [(文, 良し悪し), ...] で返す。全部調べ終わるまで None。"""
    if any(m is None for m in measures):
        return None
    valid = [m for m in measures if not m['error']]
    top = max((m['height'] for m in valid), default=0)
    most = max((page_count(m) for m in valid), default=0)
    sizes_differ = any(0 < m['height'] < top * 0.9 for m in valid)
    result = []
    for m in measures:
        notes = []
        if m['error']:
            result.append([(m['error'], -1)])
            continue
        if not m['height']:
            notes.append(('大きさは調べられない形式', 0))
        elif m['height'] < top * 0.9:
            notes.append(('画像が小さい', -1))
        elif sizes_differ:
            notes.append(('画像が大きい', 1))
        if page_count(m) < most * 0.95:
            notes.append(('ページが少ない', -1))
        result.append(notes or [('ほぼ同じ', 0)])
    return result


def size_text(size):
    return '%.2f GB' % (size / 2 ** 30) if size >= 2 ** 30 else '%.1f MB' % (size / 2 ** 20)


# ---- 画面 -------------------------------------------------------------

class DuplicatesWindow(QDialog):
    """main: 本棚の画面。表示中の本棚の重複を出す。"""
    checked = Signal(object, object)    # 削除された本, 元に戻された本 (走査が必要なとき。不要なら None)

    def __init__(self, main):
        super().__init__(main, Qt.Window)
        self.main = main
        self.store = main.store
        self.resize(1120, 720)
        self.rows = {}          # path -> [(行, 組の番号), ...]
        self.groups = []
        self.pair_rows = []
        self.total = self.done = 0
        self.icons = {}         # 表紙の小さな画像。作り直しのたびに読まないように取っておく
        self.seen = set()
        self.checking = False
        self.checked.connect(self._checked)
        self.jobs = MeasureJobs(self.store)
        self.jobs.finished_one.connect(self._measured)

        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        self.tree = self._tree(['本', '形式', '画像の大きさ', 'ページ', '容量', '比べた結果'])
        self.tree.setIconSize(QSize(58, 84))
        self.pairs = self._tree(['書庫', '展開したフォルダ', '書庫の画像', 'フォルダの画像', '書庫の容量', '比べた結果'])
        self.pairs.setRootIsDecorated(False)
        self.pairs.setSortingEnabled(False)
        self.tabs.addTab(self.tree, '同じ巻')
        self.tabs.addTab(self.pairs, '展開済みの書庫')
        self.tabs.currentChanged.connect(self._update_buttons)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        layout.addWidget(self.tabs, 1)
        note = QLabel('いらないほうを選んで「ごみ箱へ移す…」で整理できます(確認してから移し、ごみ箱から元に戻せます)。'
                      'エクスプローラーで消した本も、数秒以内に自動で一覧から消えます(F5 でも再読み込みできます)。'
                      '画像が大きくても、引き伸ばしただけの場合があります。「並べて比べる」で確かめると確実です。',
                      objectName='note')
        note.setWordWrap(True)
        layout.addWidget(note)
        bottom = QHBoxLayout()
        self.compare_button = self._button('並べて比べる', self._compare)
        self.compare_button.setObjectName('primary')
        self.compare_button.setToolTip('選んだ組の本を左右に並べ、同じページを同時にめくります')
        self.open_button = self._button('開く', self._open)
        self.show_button = self._button('エクスプローラーで表示', self._show_file)
        self.trash_button = self._button('ごみ箱へ移す…', self._trash)
        self.hide_button = self._button('この本を表示しない', self._exclude)
        self.ignore_button = self._button('この組は重複ではない', self._ignore)
        self.restore_button = self._button('「重複ではない」を取り消す', self._restore)
        for b in (self.compare_button, self.open_button, self.show_button, self.trash_button, self.hide_button, self.ignore_button, self.restore_button):
            bottom.addWidget(b)
        bottom.addStretch()
        self.progress = QProgressBar(textVisible=False)
        self.progress.setFixedWidth(200)
        bottom.addWidget(self.progress)
        layout.addLayout(bottom)
        self.summary_timer = QTimer(self, singleShot=True, interval=200)
        self.summary_timer.timeout.connect(self._update_summary)
        QShortcut(QKeySequence('F5'), self, main.rescan)
        self.refresh()
        self.check_timer = QTimer(self, interval=2000)
        self.check_timer.timeout.connect(self._check)
        self.check_timer.start()

    # ---- 削除された本を見つける ----
    def event(self, event):
        if event.type() == QEvent.WindowActivate:       # エクスプローラーから戻ったとき
            QTimer.singleShot(0, self._check)
        return super().event(event)

    def _check(self):
        if self.checking or not self.isVisible() or self.isMinimized() or self.main.scanner.running():
            return
        self.checking = True
        pairs = [(row[1].path, row[2].path.rstrip(os.sep)) for row in self.pair_rows]
        threading.Thread(target=self._look, daemon=True, args=(
            list(self.rows), pairs, [b.path for b in self.main.books] + [p[0] for p in self.main.pairs],
            set(self.main.removed))).start()

    def _look(self, shown, pairs, everything, removed):
        """画面に出ている本だけを調べ、削除があったときだけ全部の本を調べる。"""
        gone = find_missing(shown + [x for p in pairs for x in p], self.seen)
        # 展開したフォルダだけが消えたら、隠していた書庫を棚に出すために走査する
        rescan = any(folder in gone and archive not in gone for archive, folder in pairs)
        back = {p for p in removed if os.path.lexists(real_file(p))}
        if gone:
            gone |= find_missing(everything, self.seen)
        try:
            self.checked.emit(gone, back if back or rescan else None)
        except RuntimeError:
            pass                # 調べている間に画面が閉じられた

    def _checked(self, gone, back):
        self.checking = False
        if self.main.scanner.running():
            return              # 走査の結果が出てから調べ直す
        if back is not None:
            self.main.removed -= back
            self.main.rescan()
        elif gone:
            self.main.forget_books(gone)

    def _tree(self, headers):
        tree = QTreeWidget()
        tree.setHeaderLabels(headers)
        tree.setUniformRowHeights(False)
        tree.setAlternatingRowColors(False)
        header = tree.header()
        tree.setTextElideMode(Qt.ElideMiddle)       # 末尾の巻数が読めるよう、長い名前は中ほどを省く
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        for i, width in enumerate((470, 90, 100, 110, 80, 190) if not hasattr(self, 'tree') else (380, 270, 80, 100, 90, 180)):
            tree.setColumnWidth(i, width)
        tree.itemSelectionChanged.connect(self._update_buttons)
        tree.itemDoubleClicked.connect(lambda item: self._open() if item.data(0, Qt.UserRole) else None)
        return tree

    @staticmethod
    def _button(text, action):
        button = QPushButton(text, autoDefault=False)
        button.clicked.connect(lambda: action())
        return button

    # ---- 一覧を作る ----
    def refresh(self):
        """本棚の今の内容から作り直す。開いていた位置と選択は保つ。"""
        bars = [t.verticalScrollBar().value() for t in (self.tree, self.pairs)]
        selected = self._selected()
        self.setWindowTitle('重複を見比べる - ' + self.main._page()['name'])
        self.rows, self.pair_rows, wanted = {}, [], {}
        self.tree.clear()
        self.pairs.clear()
        self.groups = find_groups(whole_works(self.main.shelves), self.main.settings['not_duplicates'])
        covered, heads, bold = {}, [], self.tree.font()
        bold.setBold(True)
        for number, (shelf, books) in enumerate(self.groups):
            if shelf.key not in covered:
                covered[shelf.key] = covered_folders(shelf, self.groups)
            # 画面に載せてから書き込むと1行ずつ並べ直しになって遅いので、作り終えてからまとめて載せる
            head = QTreeWidgetItem(['%s  %s  (%d冊)' % (shelf.name, shelf.label(books[0]), len(books))])
            head.setFont(0, bold)
            heads.append(head)
            for b in books:
                self._add_book(head, number, b, covered[shelf.key], wanted)
        page = self.main._page()['id']
        for archive, folder, size, owner in self.main.pairs:
            if owner == page:
                self._add_pair(archive, folder, size, wanted)
        self.tabs.setTabText(0, '同じ巻 (%d組)' % len(self.groups))
        self.tabs.setTabText(1, '展開済みの書庫 (%d冊)' % len(self.pair_rows))
        self.total, self.done = len(wanted), 0
        self.jobs.set_books(wanted.values())
        for number in range(len(self.groups)):
            self._fill_group(number)
        for row in self.pair_rows:
            self._fill_pair(row)
        self.tree.addTopLevelItems(heads)
        for head in heads:
            head.setFirstColumnSpanned(True)
        self.tree.expandAll()
        self.pairs.addTopLevelItems([row[0] for row in self.pair_rows])
        for item, book in [(r[0], r[1]) for r in self.pair_rows] + [(self.rows[p][0], None) for p in self.rows]:
            if selected and selected.path == (book or item.data(0, Qt.UserRole)).path:
                item.treeWidget().setCurrentItem(item)
        for t, value in zip((self.tree, self.pairs), bars):
            t.doItemsLayout()           # 並べ終えてからでないと、元の位置まで動かせない
            t.verticalScrollBar().setValue(value)
        self._update_summary()
        self._update_buttons()

    def _want(self, book, wanted):
        if self.store.measure_of(book) is None:
            wanted[book.path] = book

    def _add_book(self, head, number, book, covered, wanted):
        base = book.folder or os.path.dirname(book.path)
        place = os.path.relpath(book.path, base) if os.path.splitdrive(base)[0] == os.path.splitdrive(book.path)[0] \
            else book.path
        place = place.replace(os.sep, os.sep + '\n')      # フォルダごとに改行
        parent = os.path.dirname(book.path)
        if parent in covered:
            count, places = covered[parent]
            place += '\n  このフォルダの%d冊は、すべて別の場所にもあります' % count
            for name, volumes in places[:4]:
                place += '\n    %s → %s' % (volumes, name)
            if len(places) > 4:
                place += '\n    ほか%dか所' % (len(places) - 4)
        kind = '画像フォルダ' if book.kind == 'folder' else os.path.splitext(book.file)[1][1:].lower()
        item = QTreeWidgetItem(head, [place, kind])
        item.setData(0, Qt.UserRole, book)
        item.setToolTip(0, book.path)
        thumb = self.store.thumb_path(book)
        if thumb not in self.icons:
            pixmap = QPixmap(thumb)
            if not pixmap.isNull():
                self.icons[thumb] = QIcon(pixmap.scaled(58, 84, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        if thumb in self.icons:
            item.setIcon(0, self.icons[thumb])
        self.rows[book.path] = item, number
        self._want(book, wanted)

    def _add_pair(self, archive, folder, size, wanted):
        book = SimpleNamespace(path=archive, kind='archive', title=os.path.basename(archive), mtime=0, size=size)
        # 末尾に区切りを付け、同じフォルダを「本」として調べた記録と分ける
        tree = SimpleNamespace(path=folder + os.sep, kind='tree', title=os.path.basename(folder), mtime=0, size=0)
        for b in (book, tree):
            try:
                b.mtime = int(os.stat(b.path).st_mtime)
            except OSError:
                pass
            self._want(b, wanted)
        item = QTreeWidgetItem([os.path.basename(archive), os.path.basename(folder), '', '',
                                size_text(size)])
        item.setData(0, Qt.UserRole, book)
        item.setToolTip(0, archive)
        item.setToolTip(1, folder)
        self.pair_rows.append((item, book, tree))

    # ---- 調べた結果を入れる ----
    def _measured(self, book):
        self.done = min(self.done + 1, self.total)
        if book.path in self.rows:
            self._fill_group(self.rows[book.path][1])
        for row in self.pair_rows:
            if book.path in (row[1].path, row[2].path):
                self._fill_pair(row)
        self.summary_timer.start()

    def _fill_group(self, number):
        books = self.groups[number][1]
        measures = [self.store.measure_of(b) for b in books]
        verdicts = judge(measures)
        for i, (book, m) in enumerate(zip(books, measures)):
            item = self.rows[book.path][0]
            if m and not m['error']:
                item.setText(2, '%d×%d' % (m['width'], m['height']) if m['height'] else '不明')
                item.setText(3, '%d枚%s' % (m['pages'], ' (見開き)' if m['width'] > m['height'] else ''))
            if m:
                item.setText(4, size_text(m['bytes']))
            if verdicts:
                self._set_notes(item, verdicts[i])
            else:
                item.setText(5, '調べています…')

    def _fill_pair(self, row):
        item, book, tree = row
        a, b = self.store.measure_of(book), self.store.measure_of(tree)
        if a and not a['error']:
            item.setText(2, '%d枚' % a['pages'])
        if b and not b['error']:
            item.setText(3, '%d枚' % b['pages'])
        if not a or not b:
            item.setText(5, '調べています…')
        elif a['error'] or b['error']:
            self._set_notes(item, [(a['error'] or b['error'], -1)])
        elif a['pages'] == b['pages']:
            self._set_notes(item, [('枚数が同じ', 1)])
        elif b['pages'] > a['pages']:
            self._set_notes(item, [('フォルダのほうが多い', 0)])
        else:
            self._set_notes(item, [('フォルダに足りない画像がある', -1)])

    @staticmethod
    def _set_notes(item, notes):
        item.setText(5, ' / '.join(n for n, _ in notes))
        worst = min(v for _, v in notes)
        item.setForeground(5, BAD if worst < 0 else GOOD if worst > 0 else PLAIN)

    def _update_summary(self):
        extra = 0
        for _, books in self.groups:
            sizes = [m['bytes'] for m in map(self.store.measure_of, books) if m]
            extra += sum(sizes) - max(sizes, default=0)
        archives = sum(row[1].size for row in self.pair_rows)
        text = '同じ巻が2冊以上あるもの: %d組 (余分は%d冊、約%s)　　展開済みなのに残っている書庫: %d冊 (%s)' % (
            len(self.groups), sum(len(b) - 1 for _, b in self.groups), size_text(extra), len(self.pair_rows),
            size_text(archives))
        if self.done < self.total:
            text += '　　調査中 %d / %d' % (self.done, self.total)
        self.summary.setText(text)
        self.progress.setVisible(self.done < self.total)
        self.progress.setRange(0, max(1, self.total))
        self.progress.setValue(self.done)

    # ---- 操作 ----
    def _selected(self):
        items = self.tabs.currentWidget().selectedItems()
        return items[0].data(0, Qt.UserRole) if items else None

    def _update_buttons(self):
        if not hasattr(self, 'restore_button'):
            return
        book, same = self._selected(), self.tabs.currentIndex() == 0
        self.compare_button.setEnabled(bool(self.tabs.currentWidget().selectedItems()))
        self.open_button.setEnabled(book is not None)
        self.show_button.setEnabled(book is not None)
        self.trash_button.setEnabled(book is not None and book.kind != 'part')
        self.trash_button.setToolTip('1つの書庫に何巻も入っている本なので、この巻だけは消せません'
                                     if book is not None and book.kind == 'part' else '')
        self.hide_button.setVisible(same)
        self.hide_button.setEnabled(book is not None)
        self.ignore_button.setVisible(same)
        self.ignore_button.setEnabled(bool(same and self.tree.selectedItems()))
        self.restore_button.setVisible(same and bool(self.main.settings['not_duplicates']))

    def _compare(self):
        items = self.tabs.currentWidget().selectedItems()
        if not items:
            return
        from compare_view import CompareWindow
        if self.tabs.currentIndex() == 0:
            head = items[0].parent() or items[0]
            shelf, books = self.groups[self.tree.indexOfTopLevelItem(head)]
            chosen = items[0].data(0, Qt.UserRole)
            books = sorted(books, key=lambda b: b is not chosen)        # 選んだ本を左端にする
            title = '%s  %s' % (shelf.name, shelf.label(books[0]))
        else:
            row = next(r for r in self.pair_rows if r[0] is items[0])
            books, title = row[1:], row[1].title
        CompareWindow(self.main, title, books, self).show()

    def _open(self):
        if self._selected():
            self.main.open_book(self._selected())

    def _show_file(self):
        if self._selected():
            subprocess.Popen('explorer /select,"%s"' % real_file(self._selected().path))

    def _trash(self):
        import trash
        book = self._selected()
        if not book:
            return
        if self.tabs.currentIndex() == 0:
            books, warning = self.groups[self.rows[book.path][1]][1], ''
            verdicts = judge([self.store.measure_of(b) for b in books])
            if verdicts:
                mine, rest = verdicts[books.index(book)], [v for b, v in zip(books, verdicts) if b is not book]
                if all(any(n < 0 for _, n in v) for v in rest) and not any(n < 0 for _, n in mine):
                    warning = '残る本のほうが、画像が小さいか、ページが少ないようです。'
        else:
            row = next(r for r in self.pair_rows if r[1] is book)
            books, warning = row[1:], ''
            a, b = self.store.measure_of(book), self.store.measure_of(row[2])
            if not a or not b or a['error'] or b['error'] or b['pages'] < a['pages']:
                warning = 'フォルダに、書庫の画像がすべてそろっているか確かめられていません。'
        trash.ask_and_move(self, self.main, book, [b for b in books if b is not book], warning)

    def _exclude(self):
        if self._selected():
            self.main._exclude([self._selected().path], self._selected().title, self)

    def _ignore(self):
        items = self.tree.selectedItems()
        if items:
            head = items[0].parent() or items[0]
            books = self.groups[self.tree.indexOfTopLevelItem(head)][1]
            self.main.settings.update(not_duplicates=self.main.settings['not_duplicates'] + [group_key(books)])
            self.refresh()

    def _restore(self):
        self.main.settings.update(not_duplicates=[])
        self.refresh()

    def closeEvent(self, event):
        self.jobs.close()
        self.main.duplicates = None
        event.accept()
        self.deleteLater()

    def reject(self):       # Esc でも closeEvent を通して裏方を片付ける
        self.close()
