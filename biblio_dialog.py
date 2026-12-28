"""作者・発売日をWikipedia か国立国会図書館サーチで調べ、持っている版を選んで、棚の本に付ける画面。"""
import threading
import time
import traceback

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QMenu, QMessageBox, QPushButton, QRadioButton, QSplitter, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

import biblio
import missing
import wikipedia
from library import COLOR, parse_volume, show_date, without_color

PAPER, DIGITAL, WIKI = 'paper', 'digital', 'wikipedia'
SOURCES = (     # (調べる先, ボタンの名前, 説明, 送り先, 出典)
    (WIKI, 'Wikipedia (早い・日まで)', '作品の記事の「書誌情報」を読みます。書誌情報のある作品だけですが、日まで分かり、早く終わります。',
     '作品名だけを Wikipedia ', wikipedia.CREDIT),
    (PAPER, '紙の本 (国立国会図書館)', '国立国会図書館サーチで、紙の本を調べます。発売日はほとんどが年月までで、混んでいると1分ほどかかります。',
     '作品名と作者名だけを国立国会図書館', biblio.CREDIT),
    (DIGITAL, '電子書籍 (国立国会図書館)', '国立国会図書館サーチで、電子書籍を調べます。配信日なので、紙の本より遅いことがあります。混んでいると1分ほどかかります。',
     '作品名と作者名だけを国立国会図書館', biblio.CREDIT))
GREEN, RED = QColor('#9fd68a'), QColor('#ff8f7a')
STYLE = ('QTableWidget { background: #33281f; border: 1px solid #55422f; gridline-color: #4a3828;'
         ' selection-background-color: #8a5f33; selection-color: #fff6e9; }'
         'QHeaderView::section { background: #3b2e24; border: none; border-right: 1px solid #55422f; padding: 5px 8px; }'
         'QTableCornerButton::section { background: #3b2e24; }')


class _Search(QObject):
    """裏で調べる。画面が閉じられても、問い合わせ中の1回が終わるまでは残る。"""
    progress = Signal(int, int)
    more = Signal()                     # 見つからない巻を、作者名でも探し始めた
    done = Signal(str)                  # 調べられなかった理由。結果は records と total にある

    def __init__(self, title, author, source, labels, names):
        super().__init__()
        self.stop = False
        self.records, self.total, self.articles = [], 0, []
        self.borrowed = ''              # カラー版の登録がなく、代わりに調べた元の作品名
        self.thread = threading.Thread(target=self._run, args=(title, author, source, labels, names), daemon=True)

    def start(self):
        """合図をつないでから呼ぶ。覚えてある結果は、すぐに返ってくるため。"""
        self.thread.start()

    def _run(self, title, author, source, labels, names):
        error, digital = '', source == DIGITAL
        def look(title):
            if source == WIKI:
                self.records, self.articles = wikipedia.search(title)
                self.total = len(self.records)
            else:
                biblio.search(title, author, digital, self._report, lambda: self.stop)
        try:
            look(title)
            plain = without_color(title)
            # 題名の似た記事や、元の版の記録だけが見つかることもある
            if plain != title and not self.stop and not any(COLOR.search(' '.join((r['title'], r['sub'], r['label']))) for r in self.records):
                self.borrowed = plain
                look(plain)
            if source != WIKI and not self.stop and not self.borrowed:
                self._send(self.more)
                try:
                    self.records = self.records + biblio.search_more(
                        self.records, title, labels, digital, lambda: self.stop, names)
                except biblio.BiblioError:
                    pass        # 最初の結果だけでも選べる
        except biblio.BiblioError as e:
            error = str(e)
        except Exception as e:
            traceback.print_exc()
            error = '調べられませんでした。(%s)' % e
        self._send(self.done, error)

    def _report(self, done, total, records):
        self.records, self.total = records, total
        self._send(self.progress, done, total)

    @staticmethod
    def _send(signal, *values):
        try:
            signal.emit(*values)
        except RuntimeError:
            pass            # アプリが閉じられた


def _source_of(record):
    """前に調べた先。"""
    source = record.get('source')
    return source if source in (PAPER, DIGITAL, WIKI) else DIGITAL if record.get('digital') else PAPER


def _period(dates):
    dates = sorted(filter(None, dates))
    if not dates:
        return '不明'
    first, last = show_date(dates[0]), show_date(dates[-1])
    return first if first == last else '%s ～ %s' % (first, last)


class _Table(QTableWidget):
    """列の幅を、見出しの境目のドラッグで変えられる表。変えるまでは、窓の幅に合わせて自動で決める。"""

    def __init__(self, count, stretch):
        super().__init__(0, count)
        self.stretch, self.manual, self.fitting = stretch, False, False
        header = self.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setMinimumSectionSize(36)
        header.sectionResized.connect(self._resized)
        header.setToolTip('境目をドラッグすると列の幅を変えられます。境目のダブルクリックで、中の文字がすべて見える幅になります')
        header.setContextMenuPolicy(Qt.CustomContextMenu)
        header.customContextMenuRequested.connect(self._menu)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)

    def _resized(self, *_):
        self.manual = self.manual or not self.fitting

    def fit(self):
        """余った幅を stretch の列で分ける。手で変えた後は触らない。"""
        if self.manual:
            return
        self.fitting = True
        for i in range(self.columnCount()):
            if i not in self.stretch:
                self.resizeColumnToContents(i)
        room = self.viewport().width() - sum(self.columnWidth(i) for i in range(self.columnCount()) if i not in self.stretch)
        for n, i in enumerate(self.stretch):
            self.setColumnWidth(i, max(120, room // len(self.stretch) + (n < room % len(self.stretch))))
        self.fitting = False

    def widths(self):
        """手で変えた列の幅。変えていなければ None"""
        return [self.columnWidth(i) for i in range(self.columnCount())] if self.manual else None

    def set_widths(self, widths):
        if isinstance(widths, list) and len(widths) == self.columnCount() and all(isinstance(w, int) and 0 < w < 5000 for w in widths):
            for i, w in enumerate(widths):
                self.setColumnWidth(i, w)
            self.manual = True

    def _menu(self, pos):
        menu = QMenu(self)
        menu.addAction('列の幅を自動に戻す', self.reset).setEnabled(self.manual)
        menu.exec(self.horizontalHeader().mapToGlobal(pos))
        menu.deleteLater()

    def reset(self):
        self.manual = False
        self.fit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()


def _table(columns, stretch):
    table = _Table(len(columns), stretch)
    table.setHorizontalHeaderLabels(columns)
    table.setStyleSheet(STYLE)
    table.verticalHeader().hide()
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setSelectionMode(QAbstractItemView.SingleSelection)
    return table


def _cell(text, editable=False):
    item = QTableWidgetItem(text)
    if not editable:
        item.setFlags(item.flags() & ~Qt.ItemIsEditable)
    item.setToolTip(text)
    return item


class Volumes(QDialog):
    """版の各巻の発売日。開いたまま、元の画面に手で入れられる。"""
    picked = Signal(str)                # ダブルクリックした巻の発売日 'YYYY-MM-DD' など

    def __init__(self, parent, edition):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle('各巻の発売日 - ' + edition['title'] + edition['sub'])
        self.resize(400, 560)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(' / '.join(filter(None, (edition['title'] + (' : ' + edition['sub'] if edition['sub'] else ''),
                                                         edition['publisher'], edition['label']))), wordWrap=True, textFormat=Qt.PlainText))
        order = sorted(edition['volumes'].items(), key=lambda x: parse_volume(x[0])[0] if x[0] else (-1,))
        self.table = _table(['巻', '発売日'], (1,))
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setRowCount(len(order))
        for i, (volume, date) in enumerate(order):
            self.table.setItem(i, 0, _cell(volume or '(巻数なし)'))
            self.table.setItem(i, 1, _cell(show_date(date) or '登録なし'))
        self.table.fit()
        self.table.cellDoubleClicked.connect(lambda row, _: self.picked.emit(order[row][1]) if order[row][1] else None)
        layout.addWidget(self.table, 1)
        layout.addWidget(QLabel('ダブルクリックすると、元の画面の下の表で選んでいる行に入り、次の行へ進みます。', objectName='note', wordWrap=True))


class BiblioDialog(QDialog):
    """「保存」か「適用」のたびに on_save(self) を呼ぶ。exec() は「保存」なら真。どちらかを1度でも押していれば saved が真。

    そのとき dates に {本の path: 発売日か ''}、author と publisher に作者と出版社、
    edition に選んだ版の記録 (Store.editions) が入る。版を選ばなかったか、棚の一部の本だけの版なら edition は None
    """

    def __init__(self, parent, title, books, dates, author, publisher, record=None, lack=None, on_save=None, read=None, name=None, view=None):
        """books: [(path, 巻名)] / dates: {path: 今の発売日} / record: 前に選んだ版の記録 / lack: 版の全巻を渡すと missing.Lack を返す関数 / read: path の本を開く関数 / name: 棚の作品名。None なら変えられない / view: 前の窓の大きさと列の幅 (self.view())"""
        super().__init__(parent)
        self.setWindowTitle('作者・発売日を調べる')
        title = biblio.search_title(title)
        self.setWindowFlag(Qt.WindowMaximizeButtonHint)
        self.resize(900, 760)
        self.books, self.before = books, {p: dates.get(p, '') for p, _ in books}
        self.credit = {'author': author, 'publisher': publisher}
        self.name, self.borrowed = name, ''
        self.job, self.found, self.dates = None, [], {}
        self.record, self.lack, self.edition, self.words = record, lack, None, None
        self.on_save, self.saved, self.volumes = on_save, False, None
        self.labels = [label for _, label in books]
        self.names = [biblio.file_title(p) for p, _ in books]
        layout = QVBoxLayout(self)

        form = QFormLayout()
        layout.addLayout(form)
        self.title = QLineEdit(record.get('words', (title,))[0] if record else title, clearButtonEnabled=True)
        self.title.setCursorPosition(0)
        self.author_word = QLineEdit(record.get('words', ('', ''))[1] if record else '', clearButtonEnabled=True, placeholderText='入れなくても調べられます。候補が多すぎるときに')
        form.addRow('作品名', self.title)
        form.addRow('作者名で絞る', self.author_word)
        row = QHBoxLayout()
        self.sources = {}
        for key, name, tip, _, _ in SOURCES:
            self.sources[key] = QRadioButton(name, toolTip=tip)
            row.addWidget(self.sources[key])
        self.sources[WIKI].setChecked(True)     # 早く終わるので、いつもここから始める
        self.go = QPushButton('調べる', autoDefault=False)
        self.go.clicked.connect(self._start)
        for edit in (self.title, self.author_word):
            edit.returnPressed.connect(lambda: self._start() if self.job is None else None)
        row.addStretch()
        row.addWidget(self.go)
        layout.addLayout(row)
        self.message = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        layout.addWidget(self.message)

        split = QSplitter(Qt.Vertical, childrenCollapsible=False)
        layout.addWidget(split, 1)
        self.list = _table(['作品名', '出版社・レーベル', '作者', '巻数', '合う本', '発売'], (0, 1))
        self.list.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.list.itemSelectionChanged.connect(self._pick)
        split.addWidget(self.list)

        lower = QWidget()
        box = QVBoxLayout(lower)
        box.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        box.addLayout(form)
        self.edits, self.offers = {}, {}
        self.name_edit = QLineEdit(self.name or '', clearButtonEnabled=True)
        self.name_edit.setToolTip('棚に出す作品名です。フォルダやファイルの名前は変わりません。空欄にすると、フォルダの名前に戻ります')
        self.name_offers = [QPushButton(autoDefault=False, visible=False) for _ in range(2)]        # 題名だけ / 副題つき
        if self.name is not None:
            form.addRow('棚の作品名', self.name_edit)       # 長い題名でも読めるよう、ボタンは下の行に置く
            line = QHBoxLayout()
            for button in self.name_offers:
                button.clicked.connect(lambda _=False, b=button: self._take_name(b))
                line.addWidget(button)
            line.addStretch()
            form.addRow('', line)
        for key, name in (('author', '作者'), ('publisher', '出版社')):
            self.edits[key] = QLineEdit(self.credit[key], clearButtonEnabled=True)
            self.offers[key] = QPushButton(autoDefault=False, visible=False)
            self.offers[key].clicked.connect(lambda _=False, k=key: self._take(k))
            line = QHBoxLayout()
            line.addWidget(self.edits[key], 1)
            line.addWidget(self.offers[key])
            form.addRow(name, line)
        self.table = _table(['巻', '今の発売日', '保存する発売日 (ダブルクリックで直せます。例: 2013/8/9、2013/8)'], (2,))
        self.table.setRowCount(len(books))
        for i, (path, label) in enumerate(books):
            self.table.setItem(i, 0, _cell(label))
            self.table.setItem(i, 1, _cell(show_date(self.before[path])))
            self.table.setItem(i, 2, _cell(show_date(self.before[path]), True))
        self.table.fit()
        self.table.itemChanged.connect(self._mark)
        if read:
            self.table.setContextMenuPolicy(Qt.CustomContextMenu)
            self.table.customContextMenuRequested.connect(lambda pos: self._book_menu(pos, read))
        box.addWidget(self.table, 1)
        split.addWidget(lower)
        split.setSizes([300, 300])

        self.note = QLabel(objectName='note', wordWrap=True, textFormat=Qt.PlainText)
        layout.addWidget(self.note)
        for button in self.sources.values():
            button.toggled.connect(self._switch)
        self._switch()
        row = QHBoxLayout()
        row.addStretch()
        self.apply, save = QPushButton('適用', autoDefault=False), QPushButton('保存', autoDefault=False)
        self.cancel = QPushButton('キャンセル', autoDefault=False)
        self.apply.setToolTip('保存して、この画面を開いたままにします。別の候補と組み合わせるときに')
        save.setToolTip('保存して、この画面を閉じます')
        self.apply.clicked.connect(self._apply)
        save.clicked.connect(self._save)
        self.cancel.clicked.connect(self.reject)
        for button in (self.apply, save, self.cancel):
            row.addWidget(button)
        layout.addLayout(row)
        self._say('「調べる」を押すと、版ごとの候補が並びます。持っている版を選んでください。')
        self.finished.connect(self._closed)
        view = view if isinstance(view, dict) else {}
        size = view.get('size')
        if isinstance(size, list) and len(size) == 2 and all(isinstance(x, int) and 300 < x < 10000 for x in size):
            area = self.screen().availableSize()
            self.resize(min(size[0], area.width()), min(size[1], area.height() - 40))
        if view.get('maximized') is True:
            self.setWindowState(Qt.WindowMaximized)
        self.list.set_widths(view.get('columns'))

    def view(self):
        """次に開くときのために覚えておく、窓の大きさと列の幅。"""
        size = self.normalGeometry().size() if self.isMaximized() else self.size()
        return {'size': [size.width(), size.height()], 'maximized': self.isMaximized(), 'columns': self.list.widths()}

    def start(self):
        self._start()

    def _say(self, text, bad=False):
        self.message.setText(text)
        self.message.setStyleSheet('color: %s;' % (RED.name() if bad else '#ffcf8f'))

    def _source(self):
        return next(key for key, button in self.sources.items() if button.isChecked())

    def _switch(self, on=True):
        if on:
            source = self._source()
            _, _, _, to, credit = next(s for s in SOURCES if s[0] == source)
            self.author_word.setEnabled(source != WIKI)     # 記事は作者名では絞れない
            self.note.setText('「調べる」を押すと、上の%sへ送ります。本のファイルは変わりません。\n%s' % (to, credit))

    # ---- 調べる ----
    def _start(self):
        if self.job is not None:        # 「ここまでの結果で選ぶ」
            self._stop()
            self._done('')
            return
        title = self.title.text().strip()
        if not biblio.plain(title):
            self._say('作品名を入れてください。', True)
            return
        self.list.setRowCount(0)
        self.found = []
        source = self._source()
        self._say('Wikipedia の記事を読んでいます…' if source == WIKI else '調べています… (数秒から、混んでいると1分ほど)')
        self.go.setText('ここまでの結果で選ぶ')
        self.go.setEnabled(False)       # 1回目の返事が来るまでは、選べるものがない
        self.words = [title, self.author_word.text().strip()], source
        self.job = _Search(title, self.author_word.text().strip(), source, self.labels, self.names)
        self.job.progress.connect(self._progress)
        self.job.more.connect(self._more)
        self.job.done.connect(self._done)
        self.job.start()

    def _progress(self, done, total):
        if total > done:
            self._say('調べています…  %d / %d件' % (done, min(total, biblio.LIMIT)))
            self.go.setEnabled(True)

    def _more(self):
        self.borrowed = ''
        self._show(self.job.records, self.job.total, False)     # 待たずに選べるよう、ここまでの候補を先に出す
        self.summary += '\n見つからない巻がないか、確かめています…'
        self._say(self.summary)
        self.go.setEnabled(True)

    def _done(self, error):
        records, total, got_all = self.job.records, self.job.total, not self.job.stop and self.job.total <= biblio.LIMIT
        articles, self.borrowed = self.job.articles, self.job.borrowed
        self.job = None
        self.go.setText('調べる')
        self.go.setEnabled(True)
        if error:
            self._say(error, True)
            return
        self._show(records, total, got_all, articles)

    def _show(self, records, total, got_all, articles=()):
        """候補を並べる。確かめている間に選ばれていた版は、選んだままにする。"""
        before = self._edition()
        self.found = biblio.editions(records, self.borrowed or self.title.text(), self.labels, self.names)
        same = biblio.chosen(self.found, before, {}) if before else None
        self.list.blockSignals(True)
        self.list.clearSelection()
        self.list.setRowCount(len(self.found))
        labels = {label for _, label in self.books}
        for i, e in enumerate(self.found):
            name = e['title'] + (' : ' + e['sub'] if e['sub'] else '')
            cells = [_cell(t) for t in (name, ' / '.join(filter(None, (e['publisher'], e['label']))), e['author'],
                                        '%d' % len(e['volumes']), '%d / %d' % (len(e['found']), len(labels)),
                                        _period(e['volumes'].values()))]
            if e['exact'] and len(e['found']) == len(labels) and all(e['found'].values()):
                cells[4].setForeground(GREEN)
            for column, cell in enumerate(cells):
                self.list.setItem(i, column, cell)
            # 押しても版は選ばれない。選ぶと、下の表に手で入れたものが変わってしまうため
            link = QPushButton('%d' % len(e['volumes']), autoDefault=False, flat=True, cursor=Qt.PointingHandCursor,
                               toolTip='押すと、各巻の発売日を別の画面で見られます', focusPolicy=Qt.NoFocus)
            link.setStyleSheet('QPushButton { background: transparent; border: none; padding: 0 4px; text-align: left;'
                               ' color: #ffcf8f; text-decoration: underline; } QPushButton:hover { color: #fff6e9; }')
            link.clicked.connect(lambda _=False, e=e: self._open_volumes(e))
            cells[3].setText('')
            self.list.setCellWidget(i, 3, link)
        self.list.fit()
        self.list.scrollToTop()
        self.list.blockSignals(False)
        if not self.found and self.words[1] == WIKI:
            self._say('書誌情報を読める記事が見つかりませんでした。作品名を正式な題名にするか、上で「紙の本」か「電子書籍」を選んで調べてください。')
        elif not self.found:
            self._say('見つかりませんでした。作品名を短くするか、作者名を消すか、紙の本と電子書籍を切り替えてお試しください。\n同人誌や古い本は、載っていないことがあります。')
        else:
            self.summary = (('記事「%s」の' % '」「'.join(articles) if articles else '') +
                      '%d件から、%d とおりの候補が見つかりました。持っている版を選んでください。' % (len(records), len(self.found)) +
                      ('\n全部で%d件あり、途中までの結果です。目当ての版がなければ、作者名を入れて調べ直してください。' % total
                       if not got_all and total > biblio.PAGE else '') +
                      ('\nカラー版の登録が見つからないので、「%s」で調べました。発売日は元の版のもので、カラー版の配信日とは違います。%s' % (
                          self.borrowed, '「電子書籍」で見つかることもあります。' if self.words[1] != DIGITAL else '') if self.borrowed else ''))
            self._say(self.summary)
            if same is not None:
                kept = self.found[same]['volumes'] == before['volumes']     # 何も増えていなければ、表の入力を残す
                self.list.blockSignals(kept)
                self.list.selectRow(same)
                self.list.blockSignals(False)
                if kept:
                    self._tell(self.found[same])
                return
            if self.borrowed:
                return
            again = biblio.chosen(self.found, self.record, {}) if self.record else None
            if again is None and not (self.record and _source_of(self.record) == self.words[1]):    # 別の先では、版の書き方が違う
                again = biblio.chosen(self.found, None, {label: self.before[path] for path, label in self.books})
            if again is not None:       # 前に選んだ版なら、選び直さなくてよい
                self.list.selectRow(again)
                self.list.scrollToItem(self.list.item(again, 0))

    def _closed(self):
        if self.job is not None:
            self._stop()

    def _stop(self):
        """問い合わせ中の1回は止められないので、返事を待たずに切り離す。"""
        self.job.stop = True
        for signal in (self.job.progress, self.job.more, self.job.done):
            signal.disconnect()

    # ---- 選ぶ ----
    def _edition(self):
        rows = self.list.selectionModel().selectedRows()
        return self.found[rows[0].row()] if rows and rows[0].row() < len(self.found) else None

    def _pick(self):
        e = self._edition()
        if e is None:
            return
        for i, (path, _) in enumerate(self.books):      # 合わない巻は、今のままにする
            self.table.item(i, 2).setText(show_date(e['dates'][i] or self.before[path]))
        self._tell(e)
        for key, edit in self.edits.items():
            offer = self.offers[key]
            if not self.credit[key]:
                edit.setText(e[key])
            offer.setText('「%s」にする' % (e[key] if len(e[key]) <= 24 else e[key][:24] + '…').replace('&', '&&'))
            offer.setVisible(bool(e[key]) and e[key] != edit.text())
        self._offer_names(e)

    def _offer_names(self, e):
        """選んだ版の作品名を、棚の作品名にするボタンを出す。"""
        color = COLOR.search(self.title.text()) if self.borrowed else None
        names = [t + (' ' + color.group() if color else '') for t in biblio.shelf_names(e)]
        for button, name in zip(self.name_offers, names + [''] * 2):
            button.setProperty('name', name)
            button.setText('「%s」にする' % (name if len(name) <= 24 else name[:24] + '…').replace('&', '&&'))
            button.setToolTip(name)
            button.setVisible(self.name is not None and bool(name) and name != self.name_edit.text())

    def _take_name(self, button):
        self.name_edit.setText(button.property('name'))
        self.name_edit.setCursorPosition(0)
        self._offer_names(self._edition())

    def _tell(self, e):
        """選んだ版の、足りない巻と発売日の分からない巻を知らせる。"""
        if self.borrowed:
            self._say(self.summary)
            return
        if e['part']:
            self._say(self.summary + '\nこの題名の本 %d冊だけに合わせました。ほかの本は今のままです。' % len(e['found']))
            return
        blank = ['%s巻%s' % (v, ' (%sから%sの間)' % (show_date(a), show_date(b)) if a and b and a <= b else '') if v.isdigit() else v
                   for v, a, b in biblio.undated(e['found'] and e['volumes'], [label for _, label in self.books])]
        lack = self.lack(e['volumes']) if self.lack and e['found'] else None
        text = missing.describe(lack.volumes, lack.coming) if lack else ''
        self._say(self.summary + ('\n' + text if text else '') + ('\n発売日の登録がない巻 (増刷の日付しかない本など) は、今のままにします: %s%s' % (
            '、'.join(blank[:6]), ' ほか%d冊' % (len(blank) - 6) if len(blank) > 6 else '') if blank else ''))

    def _take(self, key):
        self.edits[key].setText(self._edition()[key])
        self.offers[key].hide()

    def _mark(self, item):
        """変わる所を緑、日付として読めない所を赤にする。"""
        if item.column() != 2:
            return
        text, now = item.text().strip(), self.table.item(item.row(), 1).text()
        date = biblio.date_of([text])
        self.table.blockSignals(True)
        if date:
            item.setText(show_date(date))
        item.setData(Qt.ForegroundRole, RED if text and not date else GREEN if item.text() != now else None)
        self.table.blockSignals(False)

    def _book_menu(self, pos, read):
        item = self.table.itemAt(pos)
        if item:
            menu = QMenu(self)
            menu.addAction('この本を開く', lambda: read(self.books[item.row()][0]))
            menu.exec(self.table.viewport().mapToGlobal(pos))
            menu.deleteLater()

    def _open_volumes(self, e):
        if self.volumes is not None:
            self.volumes.close()
        self.volumes = window = Volumes(self, e)
        window.picked.connect(self._put)
        window.destroyed.connect(lambda: self._forget(window))
        window.show()
        place = self.frameGeometry()        # 下の表が隠れないよう、横に置く
        area = self.screen().availableGeometry()
        size = window.frameGeometry()
        x = place.right() + 1 if place.right() + size.width() < area.right() else place.left() - size.width()
        window.move(min(max(x, area.left()), area.right() - size.width()), max(place.top(), area.top()))

    def _forget(self, window):
        if self.volumes is window:
            self.volumes = None

    def _put(self, date):
        """各巻の画面で選んだ発売日を、下の表で選んでいる行に入れる。"""
        row = self.table.currentRow()
        if row < 0:
            self._say('先に、下の表で入れたい巻の行を選んでください。', True)
            return
        self.table.item(row, 2).setText(show_date(date))
        if row + 1 < self.table.rowCount():
            self.table.setCurrentCell(row + 1, 2)

    def _apply(self):
        if not self._collect():
            return
        changed = sum(d != self.before[p] for p, d in self.dates.items())
        self.before = dict(self.dates)
        self.credit = {'author': self.author, 'publisher': self.publisher}
        self.record = self.edition or self.record
        for i, (path, _) in enumerate(self.books):
            self.table.item(i, 1).setText(show_date(self.before[path]))
            self._mark(self.table.item(i, 2))
        self.cancel.setText('閉じる')
        self._say('適用しました (発売日の変更 %d冊)。続けて別の候補を選ぶか、調べ直せます。' % changed)

    def _save(self):
        if self._collect():
            self.accept()

    def _collect(self):
        """入力を確かめて on_save に渡す。日付として読めないものがあれば偽。"""
        self.setFocus()     # 入力の途中のセルを確定させる
        dates = {}
        for i, (path, _) in enumerate(self.books):
            text = self.table.item(i, 2).text().strip()
            dates[path] = biblio.date_of([text])
            if text and not dates[path]:
                self.table.setCurrentCell(i, 2)
                QMessageBox.information(self, '発売日', '「%s」を日付として読めません。\n2013/8/9 か 2013/8、2013 のように入れてください。' % text)
                return False
        self.dates = dates
        e, self.edition = self._edition(), None
        if e and e['found'] and not e['part'] and not self.borrowed:
            # 元の版で調べたカラー版には、版の記録を付けない。元の版にしかない巻を、足りないと数えてしまうため
            self.edition = {**{k: e[k] for k in biblio.EDITION}, 'volumes': e['volumes'], 'words': self.words[0],
                            'digital': self.words[1] == DIGITAL, 'source': self.words[1], 'when': int(time.time())}
        self.author, self.publisher = (self.edits[k].text().strip() for k in ('author', 'publisher'))
        self.name = None if self.name is None else self.name_edit.text().strip()
        self.saved = True
        if self.on_save:
            self.on_save(self)
        return True
