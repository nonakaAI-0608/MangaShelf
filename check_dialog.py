"""足りない巻と、発売日を取得していない本の一覧。"""
from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QHBoxLayout, QLabel, QMenu, QPushButton,
                               QVBoxLayout)

import missing
from biblio_dialog import _cell, _table
from library import show_date, volume_name


class CheckDialog(QDialog):
    """exec() が真なら、goto に移動先の棚が入る。

    load: 一覧を作る関数。調べた後に、もう一度呼ぶ。([行], [ふだんは隠す行]) を返し、行は (棚, 文字, 本, 無視しているか)
    look: 棚の「作者・発売日を調べる」を開く関数 / key: 最初に選ぶ棚
    more: 隠す行を並べるチェックの文 (%d に作品の数) / read: 本を開く関数 / skip: (棚か本の一覧, 無視するか) を受け取る関数。なければメニューに出さない
    plan: これから出る巻を調べる upcoming.Checker / targets: 調べる作品を返す関数。棚の一覧を渡すとその棚、渡さなければまとめて調べる分
    recorder: 版の記録をまとめて付ける upcoming.Recorder / unrecorded: その対象を返す関数
    """

    def __init__(self, parent, title, about, columns, load, look, key='', more='%d作品を隠しています', read=None, skip=None, plan=None, targets=None, recorder=None, unrecorded=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowFlag(Qt.WindowMaximizeButtonHint)
        self.resize(820, 520)
        self.load, self.look, self.goto, self.rows = load, look, None, []
        self.more_text, self.read, self.skip, self.plan, self.targets = more, read, skip, plan, targets
        self.recorder, self.unrecorded, self.tally = recorder, unrecorded, [0, 0]
        layout = QVBoxLayout(self)
        self.about = QLabel(about, wordWrap=True)
        layout.addWidget(self.about)
        self.table = _table(columns, (0, 1))
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.itemDoubleClicked.connect(lambda _: self._look())
        self.table.itemSelectionChanged.connect(self._picked)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._menu)
        if skip or plan:        # 何作品か選んで、まとめて操作できる
            self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        layout.addWidget(self.table, 1)
        self.more = QCheckBox()         # 隠している作品も並べる
        self.more.toggled.connect(lambda _: self.fill())
        layout.addWidget(self.more)
        self.planned = QLabel(objectName='note', wordWrap=True, visible=bool(plan))
        layout.addWidget(self.planned)
        row = QHBoxLayout()
        self.search = QPushButton('調べる…', autoDefault=False)
        self.search.setToolTip('作者・発売日を調べます')
        self.search.clicked.connect(self._look)
        self.go = QPushButton('棚へ移動', autoDefault=False)
        self.go.clicked.connect(self._go)
        close = QPushButton('閉じる', autoDefault=False)
        close.clicked.connect(self.reject)
        row.addWidget(self.search)
        row.addWidget(self.go)
        if plan:
            self.plan_button = QPushButton(autoDefault=False)
            self.plan_button.setToolTip('国立国会図書館サーチで、今月より後に出る巻を調べます。裏で進むので、この画面を閉じても続きます')
            self.plan_button.clicked.connect(lambda: self._plan_stop() if plan.active else self._plan(None))
            row.addWidget(self.plan_button)
            plan.progress.connect(self._planned)
            plan.done.connect(self._plan_done)
        if recorder:
            self.record_button = QPushButton(autoDefault=False)
            self.record_button.setToolTip('発売日はあるのに版の記録がない作品を Wikipedia で調べ、今の発売日とほぼ同じ版が1つに決まれば、記録を付けます。\n'
                                          '今の発売日は変わりません')
            self.record_button.clicked.connect(self._record)
            row.addWidget(self.record_button)
            recorder.found.connect(self._recorded)
            recorder.progress.connect(self._planned)
            recorder.done.connect(self._record_done)
        row.addStretch()
        row.addWidget(close)
        layout.addLayout(row)
        self.fill(key)
        if plan:
            self._plan_state()

    # ---- これから出る巻 ----
    def _plan(self, shelves):
        self.plan.start(self.targets(shelves))
        self._plan_state()

    def _plan_stop(self):
        self.plan.stop()
        self._plan_state()

    def _planned(self, *_):
        self.fill(refresh=True)
        self._plan_state()

    def _plan_done(self, error):
        self.fill(refresh=True)
        self._plan_state(error or ('途中でやめました。' if self.plan.stopping.is_set() else '調べ終わりました。'))

    # ---- 版の記録 ----
    def _record(self):
        if self.recorder.active:
            self.recorder.stop()
        else:
            self.tally = [0, 0]
            self.recorder.start(self.unrecorded())
        self._plan_state()

    def _recorded(self, found):
        for edition in found.values():
            self.tally[edition is None] += 1

    def _record_done(self, error):
        done, unknown = self.tally
        if unknown:
            self.more.setChecked(True)      # 決まらなかった作品を見せる
        self.fill(refresh=True)
        self._plan_state((error + '\n' if error else '') + '%d作品に版の記録を付けました。' % done + (
            '%d作品は版が決まりませんでした。一覧で「記録なし」か「番号の抜け」の作品を選び、「調べる…」で版を選んでください。' % unknown if unknown else ''))

    def _record_state(self):
        busy, count = self.recorder.active, len(self.unrecorded())
        self.record_button.setText('やめる' if busy else '版の記録をまとめて付ける (%d作品)' % count)
        self.record_button.setVisible(busy or count > 0)
        self.record_button.setEnabled(not (busy and self.recorder.stopping.is_set()))

    def _plan_state(self, text=''):
        if self.recorder:
            self._record_state()
            if self.recorder.active and not text:
                text = '版の記録を付けています…  %d / %d作品  (閉じても裏で続きます)' % self.recorder.state
        left, again = len(self.targets(None)), self.targets(None, True) if self.targets else ()
        self.plan_button.setText('新刊の予定を調べるのをやめる' if self.plan.active else '新刊の予定をもう一度調べる (%d作品)' % left if again else
                                 '新刊の予定を調べる (%d作品)' % left)
        stopping = self.plan.active and self.plan.stopping.is_set()
        self.plan_button.setEnabled(not stopping if self.plan.active else left > 0)
        if self.plan.active:
            text = '新刊の予定を調べています…  %d / %d作品  (閉じても裏で続きます)' % self.plan.state if not stopping else '返事を待ってから、やめます…'
        self.planned.setText(text or '「新刊の予定を調べる」は、最近3年に新刊のあった作品をまとめて調べます。ほかの作品は、選んで右クリックするか、棚の見出しの右クリックから。')

    def fill(self, key='', refresh=False):
        """refresh: 裏で調べた結果を入れるとき。選んでいる作品と見ている場所を変えない"""
        rows, hidden = self.load()
        self.more.setText(self.more_text % len({s.key for s, *_ in hidden}))
        self.more.setVisible(bool(hidden))
        if self.more.isChecked() and hidden:
            rows = rows + hidden
        at = max(0, self.table.currentRow())
        chosen = {r[0].key for r in self._chosen()} if refresh else set()
        self.rows = rows
        self.table.setRowCount(len(rows))
        for i, (_, cells, _, _) in enumerate(rows):
            for column, text in enumerate(cells):
                self.table.setItem(i, column, _cell(text))
        at = next((i for i, (s, *_) in enumerate(rows) if s.key == key), min(at, len(rows) - 1))
        if refresh:
            self.table.clearSelection()
            for i, (s, *_) in enumerate(rows):
                if s.key in chosen:
                    self.table.selectionModel().select(self.table.model().index(i, 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)
        elif rows:
            self.table.selectRow(at)
            self.table.scrollToItem(self.table.item(at, 0))
        self._picked()

    def _chosen(self):
        return [self.rows[i] for i in sorted(x.row() for x in self.table.selectionModel().selectedRows()) if i < len(self.rows)]

    def _shelf(self):
        """選んでいる棚。何作品も選んでいるときは None"""
        rows = self._chosen()
        return rows[0][0] if len(rows) == 1 else None

    def _menu(self, pos):
        rows = self._chosen()
        if not rows or self.table.itemAt(pos) is None:
            return
        menu = self.menu_for(rows)
        menu.exec(self.table.viewport().mapToGlobal(pos))
        menu.deleteLater()

    def menu_for(self, rows):
        menu = QMenu(self)

        def add(menu, books, text, act):
            """1冊ならそのまま、何冊もあれば巻を選ぶ。"""
            if len(books) == 1:
                menu.addAction(text, lambda: act(books[0]))
                return
            sub = menu.addMenu(text)
            for b in books:
                sub.addAction((volume_name(b.label) or b.title).replace('&', '&&'), lambda b=b: act(b)).setToolTip(b.title)
        if len(rows) == 1:
            shelf, _, books, skipped = rows[0]
            if self.read and books:
                add(menu, books, '本を開く', self.read)
                menu.addSeparator()
            menu.addAction('作者・発売日を調べる…', self._look)
            menu.addAction('棚へ移動', self._go)
        else:
            menu.addAction('%d作品を選んでいます' % len(rows)).setEnabled(False)
        if self.plan and not self.plan.active and self.targets([s for s, *_ in rows]):
            menu.addAction('新刊の予定を調べる', lambda: self._plan([s for s, *_ in rows]))
        if self.skip:
            menu.addSeparator()
            ignore, back = [r for r in rows if not r[3]], [r for r in rows if r[3]]
            if ignore:
                menu.addAction('この棚を無視する (これから加わる巻も)' if len(rows) == 1 else '選んだ棚を無視する (これから加わる巻も)',
                               lambda: self._skip([s for s, *_ in ignore], [], True))
                if len(rows) == 1:
                    if len(books) > 1:
                        menu.addAction('今ある%d冊だけを無視する' % len(books), lambda: self._skip([], books, True))
                    add(menu, books, 'この本だけを無視する' if len(books) == 1 else '1冊だけを無視する', lambda b: self._skip([], [b], True))
            if back:
                menu.addAction('無視をやめる', lambda: self._skip([s for s, *_ in back], [b for r in back for b in r[2]], False))
        return menu

    def _skip(self, shelves, books, on):
        self.skip(shelves, books, on)
        self.fill()

    def _picked(self):
        for button in (self.search, self.go):
            button.setEnabled(self._shelf() is not None)

    def _look(self):
        shelf = self._shelf()
        if shelf and self.look(shelf, self):
            self.fill()

    def _go(self):
        self.goto = self._shelf()
        self.accept()


def shelf_name(shelf):
    return '%s › %s' % (shelf.parent, shelf.name) if shelf.child else shelf.name


def lack_rows(found):
    """(足りない巻のある作品, 版の記録がなく抜けも見つからない作品)"""
    rows, hidden = [], []
    for x in found:
        numbered = missing.owned(missing.volume_labels(x.shelf.books))
        if x.volumes or x.coming:
            rows.append((x.shelf, (shelf_name(x.shelf), missing.ranges(x.volumes) or 'なし',
                                   '、'.join('%s (%s)' % (v, show_date(d)) for v, d in x.coming),
                                   '調べた版と比較' if x.known else '番号の抜け'), (), False))
        elif not x.known and numbered:
            hidden.append((x.shelf, (shelf_name(x.shelf), '調べると分かります', '', '記録なし'), (), False))
    return rows, hidden


def undated_rows(found, skipped):
    """(発売日のない本, 無視している本)"""
    return [[(x.shelf, (shelf_name(x.shelf), missing.ranges(x.labels), '%d冊' % len(x.books), x.state), x.books, on) for x in items]
            for items, on in ((found, False), (skipped, True))]
