"""重複した巻を見比べる画面。選んだ本をごみ箱へ移せる (trash)。"""
import os
import subprocess
import threading
import unicodedata
import zipfile
from types import SimpleNamespace

from PySide6.QtCore import QEvent, QItemSelectionModel, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QDialog, QHBoxLayout, QHeaderView, QLabel, QMenu, QProgressBar, QPushButton, QTabWidget,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout)

from cover_jobs import MeasureJobs
from library import COLOR, fold, is_bundle, real_file, split_issue, whole_works

IMAGES = ('.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp', '.avif', '.jxl', '.tif', '.tiff')
GOOD, BAD, PLAIN = QColor('#a8d08d'), QColor('#ff9d7a'), QColor('#f0e4d4')


# ---- 判定 (画面に依存しない) ------------------------------------------

def group_key(books):
    return '|'.join(sorted(os.path.normcase(b.path) for b in books))


def is_color(book):
    """カラー版か。名前か、作品フォルダの中のフォルダの名前で見分ける。"""
    base = (book.folder or '').rstrip(os.sep) + os.sep
    inside = os.path.normcase(book.path).startswith(os.path.normcase(base)) and len(base) > 1
    return bool(COLOR.search(unicodedata.normalize('NFKC', book.path[len(base):] if inside else book.title)))


def find_groups(shelves, ignored=()):
    """同じ棚にある同じ巻を [(棚, [本, ...]), ...] で返す。ignored: 重複ではない組か本 (group_key)。1冊だけのものは、どの組にも入れない"""
    groups, ignored = [], set(ignored)
    for s in shelves:
        volumes = {}
        for b in s.books:
            if group_key([b]) in ignored or b.volumes:      # 何巻も入った書庫は find_packed で調べる
                continue
            if s.single:        # 同人誌には巻がないので、題名が同じものを重複とみなす
                volumes.setdefault(fold(s.label(b)), []).append(b)
            elif b.order[0] < 1 and not is_bundle(b):
                issue = split_issue(b.title)        # 同じ棚に別の雑誌があっても、同じ月というだけで重複にしない
                volumes.setdefault((b.order, issue and (fold(issue[0]), issue[2]), is_color(b)), []).append(b)      # カラー版とモノクロ版は別の本
        groups += [(s, v) for v in volumes.values() if len(v) > 1 and group_key(v) not in ignored]
    return groups


def find_packed(shelves, orders, ignored=()):
    """何巻も入った書庫のうち、中の巻をすべて1冊ずつ持っているもの。[(棚, 書庫, [中の巻と同じ本, ...]), ...]

    orders(書庫): 中の巻の順番 (Store.inner_orders)
    """
    result, ignored = [], set(ignored)
    for s in shelves:
        packed = [b for b in s.books if b.volumes and not s.single and group_key([b]) not in ignored]
        if not packed:
            continue
        single = {}
        for b in s.books:
            if b.kind != 'part' and not b.volumes and b.order[0] < 1 and not is_bundle(b) and not split_issue(b.title) and group_key([b]) not in ignored:
                single.setdefault((b.order, is_color(b)), b)
        for b in packed:
            found = [single.get((o, is_color(b))) for o in orders(b)]
            if found and all(found):
                result.append((s, b, sorted(set(found), key=lambda x: x.order)))
    return result


def packed_warning(whole, parts):
    """何巻も入った書庫を消す前の注意。whole, parts: 書庫と、棚にある1冊ずつの本を調べた結果 (Store.measure_of)"""
    if not whole or not all(parts) or whole['error'] or any(m['error'] for m in parts):
        return '棚にある本に、書庫の画像がすべてそろっているか確かめられていません。'
    if sum(m['pages'] for m in parts) < whole['pages']:
        return '棚にある本のほうが、ページが少ないようです。'
    if sum(m['bytes'] for m in parts) < whole['bytes'] * 0.95:
        return '棚にある本のほうが、容量が小さいようです。画質が低いかもしれません。'
    return ''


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


def doubled(measures):
    """ページ数がほかの本の約2倍の本が、組の何番目か。2種類の本の画像が、1冊に混ざっていることがある。

    2冊だけの組では、片方が半分欠けているのかもしれないので、決めない。
    """
    counts = sorted(page_count(m) for m in measures if m and not m['error'])
    if len(counts) < 3:
        return set()
    usual = counts[(len(counts) - 1) // 2]
    return {i for i, m in enumerate(measures) if m and not m['error'] and usual * 1.7 < page_count(m)}


def judge(measures):
    """組の中で比べた特徴を、本ごとに [(文, 良し悪し), ...] で返す。全部調べ終わるまで None。"""
    if any(m is None for m in measures):
        return None
    valid = [m for m in measures if not m['error']]
    top = max((m['height'] for m in valid), default=0)
    twice = doubled(measures)
    most = max((page_count(m) for i, m in enumerate(measures) if not m['error'] and i not in twice), default=0)
    sizes_differ = any(0 < m['height'] < top * 0.9 for m in valid)
    result = []
    for i, m in enumerate(measures):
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
        if i in twice:
            notes.append(('ページが約2倍 (2冊分が混ざっているかも)', -1))
        elif page_count(m) < most * 0.95:
            notes.append(('ページが少ない', -1))
        result.append(notes or [('ほぼ同じ', 0)])
    return result


def unclear(measures):
    """2冊のページ数が約2倍違う。半分欠けているのか、2冊分が混ざっているのか分からないので、人が見て決める。"""
    counts = [page_count(m) for m in measures if not m['error']]
    return len(counts) == 2 and max(counts) > min(counts) * 1.7


def contents(book, cache={}):
    """zip の中の画像を表す値。同じなら、画像はすべて同じ。zip でないか、読めなければ None。圧縮を解かずに、目録だけを読む。"""
    key = book.path, book.mtime, book.size
    if key not in cache:
        cache[key] = None
        if book.kind == 'archive':
            try:
                with zipfile.ZipFile(book.path) as z:
                    cache[key] = tuple(sorted((i.CRC, i.file_size) for i in z.infolist() if i.filename.lower().endswith(IMAGES))) or None
            except (OSError, ValueError, NotImplementedError, zipfile.BadZipFile):
                pass
    return cache[key]


def pick(groups, how, measure):
    """まとめて選ぶ本。({path, ...}, 選ばなかった組の数)。どの組でも、必ず1冊は残す。

    how: 'worse' 画像が小さいか、ページが少ないほう / 'old' 前からあったほう / 'new' 後から追加したほう
         'same' 画像がまったく同じ本の、2冊目から / 'best' 画像の大きさ・ページ数・容量がいちばんの1冊を残して、ほかの全部
    """
    chosen, skipped = set(), 0
    for _, books in groups:
        found = []
        if how == 'worse':
            measures = [measure(b) for b in books]
            verdicts = judge(measures)
            if verdicts and not unclear(measures):        # どの本にも悪いところがあるときは、人が見て決める
                bad = [any(n < 0 for _, n in v) for v in verdicts]
                found = [b for b, x in zip(books, bad) if x] if not all(bad) else []
        elif how == 'same':
            seen = set()
            for b in sorted(books, key=lambda b: b.kind != 'part'):
                c = contents(b)
                if c is not None and c in seen:
                    found.append(b)
                seen.add(c)
        elif how == 'best':
            measures = [measure(b) for b in books]
            verdicts = judge(measures)
            good = [(m, b) for m, b, v in zip(measures, books, verdicts or []) if not any(n < 0 for _, n in v)]
            if good and all(m['height'] for m, _ in good) and not unclear(measures):
                keep = max(good, key=lambda x: x[0]['bytes'])[1]
                found = [b for b in books if b is not keep]
        else:
            times = [b.added for b in books]
            keep = max(times) if how == 'old' else min(times)
            found = [b for b in books if b.added != keep]
        found = [b.path for b in books if b in found and b.kind != 'part']
        chosen.update(found)
        skipped += not found
    return chosen, skipped


def size_text(size):
    return '%.2f GB' % (size / 2 ** 30) if size >= 2 ** 30 else '%.1f MB' % (size / 2 ** 20)


# ---- 画面 -------------------------------------------------------------

class RestoreDialog(QDialog):
    """「重複ではない」にした本と組を並べ、選んだものだけを取り消す。"""

    def __init__(self, parent, ignored, books):
        """ignored: 設定の not_duplicates / books: 登録してある本の全部"""
        super().__init__(parent)
        self.setWindowTitle('「重複ではない」の一覧')
        self.setWindowFlag(Qt.WindowMaximizeButtonHint)
        self.resize(820, 520)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel('取り消すものにチェックを付けてください。取り消すと、また重複の一覧に出るようになります。本のファイルは変わりません。', wordWrap=True))
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(['本', '場所'])
        self.tree.setTextElideMode(Qt.ElideMiddle)
        header = self.tree.header()
        header.setStretchLastSection(True)
        self.tree.setColumnWidth(0, 480)
        known = {os.path.normcase(b.path): b.path for b in books}
        for key in reversed(ignored):       # 新しく入れたものから
            paths = key.split('|')
            head = QTreeWidgetItem(self.tree) if len(paths) > 1 else None
            if head:
                head.setText(0, '%d冊の組' % len(paths))
            for p in paths:
                path = known.get(p, p)
                item = QTreeWidgetItem(head or self.tree)
                item.setText(0, ('' if head else '1冊: ') + os.path.basename(path.rstrip(os.sep)) + ('' if p in known else '  (今は本棚にありません)'))
                item.setText(1, os.path.dirname(path.rstrip(os.sep)))
                for column in (0, 1):
                    item.setToolTip(column, path)
            top = head or item
            top.setData(0, Qt.UserRole, key)
            top.setCheckState(0, Qt.Unchecked)
        self.tree.expandAll()
        layout.addWidget(self.tree, 1)
        line = QHBoxLayout()
        for text, state in (('すべてにチェックを付ける', Qt.Checked), ('すべて外す', Qt.Unchecked)):
            button = QPushButton(text, autoDefault=False)
            button.clicked.connect(lambda _, s=state: [i.setCheckState(0, s) for i in self._tops()])
            line.addWidget(button)
        line.addStretch()
        self.ok = QPushButton('', autoDefault=False, objectName='primary')
        self.ok.clicked.connect(self.accept)
        close = QPushButton('閉じる')
        close.setDefault(True)
        close.clicked.connect(self.reject)
        line.addWidget(self.ok)
        line.addWidget(close)
        layout.addLayout(line)
        self.tree.itemChanged.connect(self._update)
        self._update()

    def _tops(self):
        return [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]

    def chosen(self):
        """取り消す組か本 (group_key)。"""
        return {i.data(0, Qt.UserRole) for i in self._tops() if i.checkState(0) == Qt.Checked}

    def _update(self, *_):
        count = len(self.chosen())
        self.ok.setText('選んだ%d件を取り消す' % count if count else '選んだものを取り消す')
        self.ok.setEnabled(count > 0)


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
        self.packed_rows = []   # [(行, 何巻も入った書庫, [中の巻と同じ本])]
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
        self.packed = self._tree(['何巻も入った書庫', '棚に1冊ずつある巻', '書庫の画像', '棚の本の画像', '書庫の容量', '比べた結果'])
        self.packed.setRootIsDecorated(False)
        self.tabs.addTab(self.packed, 'まとめた書庫')
        self.tabs.currentChanged.connect(self._update_buttons)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        layout.addWidget(self.tabs, 1)
        note = QLabel('いらないほうを選んで「ごみ箱へ移す…」で整理できます(確認してから移し、ごみ箱から元に戻せます)。'
                      'Ctrl や Shift を押しながらか「まとめて選ぶ」で、何冊も一度に移せます。エクスプローラーで消した本も、数秒以内に自動で一覧から消えます(F5 でも再読み込みできます)。'
                      '画像が大きくても、引き伸ばしただけの場合があります。「並べて比べる」で確かめると確実です。'
                      '名前に「カラー版」「color」とある本は、モノクロ版とは別の本として分けています。',
                      objectName='note')
        note.setWordWrap(True)
        layout.addWidget(note)
        self.picked = QLabel()
        layout.addWidget(self.picked)
        bottom = QHBoxLayout()
        self.pick_button = QPushButton('まとめて選ぶ ▾', autoDefault=False)
        self.pick_button.clicked.connect(self._pick_menu)
        self.compare_button = self._button('並べて比べる', self._compare)
        self.compare_button.setObjectName('primary')
        self.compare_button.setToolTip('選んだ組の本を左右に並べ、同じページを同時にめくります')
        self.open_button = self._button('開く', self._open)
        self.show_button = self._button('エクスプローラーで表示', self._show_file)
        self.trash_button = self._button('ごみ箱へ移す…', self._trash)
        self.hide_button = self._button('この本を表示しない', self._exclude)
        self.ignore_button = self._button('重複ではない ▾', self._ignore_menu)
        self.ignore_button.setToolTip('選んだ本か組を、重複の一覧に出ないようにします。取り消すものも、ここから選べます')
        for b in (self.pick_button, self.compare_button, self.open_button, self.show_button, self.trash_button, self.hide_button, self.ignore_button):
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
        if self.checking or not self.isVisible() or self.isMinimized() or self.main.scanner.running() or self.main.tasks.running():
            return
        self.checking = True
        pairs = [(row[1].path, row[2].path.rstrip(os.sep)) for row in self.pair_rows]
        packed = [b.path for _, book, books in self.packed_rows for b in [book] + books]
        threading.Thread(target=self._look, daemon=True, args=(
            list(self.rows) + packed, pairs, [b.path for b in self.main.books] + [p[0] for p in self.main.pairs],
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
        tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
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
        trees = self.tree, self.pairs, self.packed
        bars = [t.verticalScrollBar().value() for t in trees]
        selected = {b.path for b in self._chosen()}
        self.setWindowTitle('重複を見比べる - ' + self.main._page()['name'])
        self.rows, self.pair_rows, self.packed_rows, wanted = {}, [], [], {}
        self.tree.clear()
        self.pairs.clear()
        self.packed.clear()
        shelves, ignored = whole_works(self.main.shelves), self.main.settings['not_duplicates']
        self.groups = find_groups(shelves, ignored)
        covered, heads, bold = {}, [], self.tree.font()
        bold.setBold(True)
        for number, (shelf, books) in enumerate(self.groups):
            if shelf.key not in covered:
                covered[shelf.key] = covered_folders(shelf, self.groups)
            # 画面に載せてから書き込むと1行ずつ並べ直しになって遅いので、作り終えてからまとめて載せる
            head = QTreeWidgetItem(['%s  %s%s  (%d冊)' % (
                shelf.name, shelf.label(books[0]), ' カラー版' if not shelf.single and is_color(books[0]) else '', len(books))])
            head.setFont(0, bold)
            heads.append(head)
            for b in books:
                self._add_book(head, number, b, covered[shelf.key], wanted)
        page = self.main._page()['id']
        for archive, folder, size, owner in self.main.pairs:
            if owner == page:
                self._add_pair(archive, folder, size, wanted)
        for shelf, book, books in find_packed(shelves, self.store.inner_orders, ignored):
            self._add_packed(shelf, book, books, wanted)
        self.tabs.setTabText(0, '同じ巻 (%d組)' % len(self.groups))
        self.tabs.setTabText(1, '展開済みの書庫 (%d冊)' % len(self.pair_rows))
        self.tabs.setTabText(2, 'まとめた書庫 (%d冊)' % len(self.packed_rows))
        self.total, self.done = len(wanted), 0
        self.jobs.set_books(wanted.values())
        for number in range(len(self.groups)):
            self._fill_group(number)
        for row in self.pair_rows:
            self._fill_pair(row)
        for row in self.packed_rows:
            self._fill_packed(row)
        self.tree.addTopLevelItems(heads)
        for head in heads:
            head.setFirstColumnSpanned(True)
        self.tree.expandAll()
        self.pairs.addTopLevelItems([row[0] for row in self.pair_rows])
        self.packed.addTopLevelItems([row[0] for row in self.packed_rows])
        self._select(selected)
        for t, value in zip(trees, bars):
            t.doItemsLayout()           # 並べ終えてからでないと、元の位置まで動かせない
            t.verticalScrollBar().setValue(value)
        self._update_summary()
        self._update_buttons()

    def _items(self):
        """{path: 行}"""
        return {**{r[1].path: r[0] for r in self.pair_rows + self.packed_rows}, **{p: r[0] for p, r in self.rows.items()}}

    def _select(self, paths):
        """この本だけを選んだ状態にする。最初の行を返す。"""
        first = None
        for t in (self.tree, self.pairs, self.packed):
            t.blockSignals(True)
            t.clearSelection()
        for path, item in self._items().items():
            if path in paths:
                if first is None:
                    first = item
                    item.treeWidget().setCurrentItem(item, 0, QItemSelectionModel.NoUpdate)
                item.setSelected(True)
        for t in (self.tree, self.pairs, self.packed):
            t.blockSignals(False)
            t.viewport().update()
        return first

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

    def _add_packed(self, shelf, book, books, wanted):
        for b in [book] + books:
            self._want(b, wanted)
        item = QTreeWidgetItem([os.path.basename(book.path), '%s  %s' % (shelf.name, volume_text(books)), '', '', size_text(book.size)])
        item.setData(0, Qt.UserRole, book)
        item.setToolTip(0, book.path)
        item.setToolTip(1, '\n'.join(b.path for b in books))
        self.packed_rows.append((item, book, books))

    # ---- 調べた結果を入れる ----
    def _measured(self, book):
        self.done = min(self.done + 1, self.total)
        if book.path in self.rows:
            self._fill_group(self.rows[book.path][1])
        for row in self.pair_rows:
            if book.path in (row[1].path, row[2].path):
                self._fill_pair(row)
        for row in self.packed_rows:
            if any(b.path == book.path for b in [row[1]] + row[2]):
                self._fill_packed(row)
        self.summary_timer.start()

    def _fill_packed(self, row):
        item, book, books = row
        whole, parts = self.store.measure_of(book), [self.store.measure_of(b) for b in books]
        if whole and not whole['error']:
            item.setText(2, '%d枚' % whole['pages'])
        if all(parts) and not any(m['error'] for m in parts):
            item.setText(3, '%d枚' % sum(m['pages'] for m in parts))
        if not whole or not all(parts):
            item.setText(5, '調べています…')
            return
        bad = packed_warning(whole, parts)
        more = '' if bad or sum(m['pages'] for m in parts) == whole['pages'] else '棚の本のほうがページが多い'
        self._set_notes(item, [(bad, -1)] if bad else [(more or '枚数の合計が同じ', 0 if more else 1)])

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
        if self.packed_rows:
            text += '　　中の巻をすべて1冊ずつ持っている書庫: %d冊 (%s)' % (len(self.packed_rows), size_text(sum(r[1].size for r in self.packed_rows)))
        if self.done < self.total:
            text += '　　調査中 %d / %d' % (self.done, self.total)
        self.summary.setText(text)
        self.progress.setVisible(self.done < self.total)
        self.progress.setRange(0, max(1, self.total))
        self.progress.setValue(self.done)

    # ---- 操作 ----
    def _chosen(self):
        """選んでいる本。組の見出しは含まない。"""
        books = [i.data(0, Qt.UserRole) for i in self.tabs.currentWidget().selectedItems()]
        return [b for b in books if b is not None]

    def _selected(self):
        return next(iter(self._chosen()), None)

    def _chosen_groups(self):
        """選んでいる本か見出しの、組の番号。"""
        return sorted({self.tree.indexOfTopLevelItem(i.parent() or i) for i in self.tree.selectedItems()})

    def _pick_menu(self):
        menu = QMenu(self)
        if self.tabs.currentIndex() == 1:
            full = {book.path for _, book, tree in self.pair_rows if not self._pair_warning(book, tree)}
            menu.addAction('フォルダに画像がそろっている書庫 (%d冊)' % len(full), lambda: self._pick(full, len(self.pair_rows) - len(full), '冊')) \
                .setEnabled(bool(full))
        elif self.tabs.currentIndex() == 2:
            full = {row[1].path for row in self.packed_rows if not self._packed_warning(row)}
            menu.addAction('棚に画像がそろっている書庫 (%d冊)' % len(full), lambda: self._pick(full, len(self.packed_rows) - len(full), '冊')) \
                .setEnabled(bool(full))
        else:
            shelf = next((self.groups[n][0] for n in self._chosen_groups()), None)
            mine = [g for g in self.groups if g[0] is shelf]
            scopes = [('「%s」から選ぶ (%d組)' % (shelf.name.replace('&', '&&'), len(mine)), mine)] if mine and len(mine) < len(self.groups) else []
            scopes.append(('一覧の全部から選ぶ (%d組)' % len(self.groups), self.groups))
            for title, groups in scopes:
                menu.addAction(title).setEnabled(False)
                for text, how in (('画像がまったく同じ本 (zip だけ。1冊ずつ残す)', 'same'),
                                  ('いちばん良さそうな1冊を残して、ほかの全部', 'best'), ('画像が小さいか、ページが少ないほう', 'worse'), ('前からあった本 (後から追加したほうを残す)', 'old'),
                                  ('後から追加した本 (前からあったほうを残す)', 'new')):
                    menu.addAction('    ' + text, lambda g=groups, h=how: self._pick_by(g, h))
                menu.addSeparator()
            if len(scopes) == 1 and len({g[0].key for g in self.groups}) > 1:
                menu.addAction('一覧で本を1冊選んでから開くと、その作品だけから選べます').setEnabled(False)
        menu.addAction('選択をやめる', lambda: self._pick(set(), 0))
        menu.exec(self.pick_button.mapToGlobal(self.pick_button.rect().topLeft()) - QPoint(0, menu.sizeHint().height()))
        menu.deleteLater()

    def _pick_by(self, groups, how):
        QApplication.setOverrideCursor(Qt.WaitCursor)       # 'same' は、すべての zip の目録を読む
        try:
            found = pick(groups, how, self.store.measure_of)
        finally:
            QApplication.restoreOverrideCursor()
        self._pick(*found)

    def _pick(self, paths, skipped, unit='組'):
        first = self._select(paths)
        if first:
            first.treeWidget().scrollToItem(first)
        self._update_buttons()
        if skipped:
            busy = self.done < self.total
            self.picked.setText('%s　残りの%d%sは%s選んでいません。' % (
                self.picked.text() or '選べる本がありません。', skipped, unit, 'まだ調べている途中か、差がはっきりしないので、' if busy else '差がはっきりしないので、'))

    def _update_buttons(self):
        if not hasattr(self, 'ignore_button'):
            return
        books, same = self._chosen(), self.tabs.currentIndex() == 0
        book = books[0] if books else None
        packed = self.tabs.currentIndex() == 2      # 何巻分もの書庫と1冊ずつの本は、並べてもページが合わない
        self.compare_button.setEnabled(not packed and (len(self._chosen_groups()) if same else len(books)) == 1)
        self.open_button.setEnabled(len(books) == 1)
        self.show_button.setEnabled(len(books) == 1)
        measures = [self.store.measure_of(b) for b in books]
        self.picked.setText('%d冊を選んでいます (%s)' % (len(books), size_text(sum(m['bytes'] for m in measures if m))) if books else '')
        self.pick_button.setEnabled(bool(self.groups if same else self.packed_rows if packed else self.pair_rows))
        part = bool(books) and all(b.kind == 'part' for b in books)
        self.trash_button.setEnabled(bool(books) and not part)
        self.trash_button.setToolTip('1つの書庫に何巻も入っている本なので、この巻だけは消せません'
                                     if part else '')
        self.hide_button.setVisible(same or packed)
        self.hide_button.setEnabled(book is not None)
        self.ignore_button.setVisible(same or packed)
        self.ignore_button.setEnabled(bool((same or packed) and (books or self.tree.selectedItems() or self.main.settings['not_duplicates'])))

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

    def _packed_warning(self, row):
        return packed_warning(self.store.measure_of(row[1]), [self.store.measure_of(b) for b in row[2]])

    def _pair_warning(self, book, tree):
        a, b = self.store.measure_of(book), self.store.measure_of(tree)
        bad = not a or not b or a['error'] or b['error'] or b['pages'] < a['pages']
        return 'フォルダに、書庫の画像がすべてそろっているか確かめられていません。' if bad else ''

    def _trash(self):
        import trash
        if self.main.hold_back(self):
            return
        chosen = self._chosen()
        items = [(book, *self._rivals(book, {b.path for b in chosen})) for book in chosen]
        if len(items) > 1:
            trash.ask_and_move_many(self, self.main, items)
        elif items:
            trash.ask_and_move(self, self.main, *items[0])

    def _rivals(self, book, chosen=()):
        """(同じ組のほかの本, 消す前に出す注意)"""
        if self.tabs.currentIndex() == 0:
            books, warning = self.groups[self.rows[book.path][1]][1], ''
            verdicts = judge([self.store.measure_of(b) for b in books])
            if verdicts:
                mine, rest = verdicts[books.index(book)], [v for b, v in zip(books, verdicts) if b is not book and b.path not in chosen]
                if rest and all(any(n < 0 for _, n in v) for v in rest) and not any(n < 0 for _, n in mine):
                    warning = '残る本のほうが、画像が小さいか、ページが少ないようです。'
        elif self.tabs.currentIndex() == 2:
            row = next(r for r in self.packed_rows if r[1] is book)
            return row[2], self._packed_warning(row)
        else:
            row = next(r for r in self.pair_rows if r[1] is book)
            books, warning = row[1:], self._pair_warning(book, row[2])
        return [b for b in books if b is not book], warning

    def _exclude(self):
        if self._selected():
            books = self._chosen()
            self.main._exclude([b.path for b in books], books[0].title + (' ほか%d冊' % (len(books) - 1) if len(books) > 1 else ''), self)

    def _ignore_menu(self):
        books, groups = self._chosen(), [self.groups[n][1] for n in self._chosen_groups()] if self.tabs.currentIndex() == 0 else []
        ignored = self.main.settings['not_duplicates']
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        action = menu.addAction('選んだ%d冊は、どの本とも重複ではない' % len(books) if len(books) > 1 else 'この本は、どの本とも重複ではない',
                                lambda: self._ignore([[b] for b in books]))
        action.setToolTip('同じ巻数の本が後から増えても、この本は一覧に出ません')
        action.setEnabled(bool(books))
        action = menu.addAction('選んだ%d組は重複ではない' % len(groups) if len(groups) > 1 else 'この組は重複ではない', lambda: self._ignore(groups))
        action.setToolTip('今の組み合わせだけを外します。同じ巻の本が増えると、また出ます')
        action.setEnabled(bool(groups))
        menu.addSeparator()
        menu.addAction('取り消すものを選ぶ… (%d件)' % len(ignored), self._restore).setEnabled(bool(ignored))
        menu.exec(self.ignore_button.mapToGlobal(self.ignore_button.rect().topLeft()) - QPoint(0, menu.sizeHint().height()))
        menu.deleteLater()

    def _ignore(self, groups):
        """groups: [[本, ...], ...]。1冊だけなら、その本をどの組にも入れない"""
        old = self.main.settings['not_duplicates']
        self.main.settings.update(not_duplicates=old + [k for k in map(group_key, groups) if k not in old])
        self.refresh()

    def _restore(self):
        dialog = RestoreDialog(self, self.main.settings['not_duplicates'], self.main.books)
        if dialog.exec():
            chosen = dialog.chosen()
            self.main.settings.update(not_duplicates=[k for k in self.main.settings['not_duplicates'] if k not in chosen])
            self.refresh()
        dialog.deleteLater()

    def closeEvent(self, event):
        self.jobs.close()
        self.main.duplicates = None
        event.accept()
        self.deleteLater()

    def reject(self):       # Esc でも closeEvent を通して裏方を片付ける
        self.close()
