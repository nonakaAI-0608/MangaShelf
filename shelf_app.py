"""漫画本棚: シリーズごとに表紙を棚へ並べ、クリックした本をビューワーで開く。"""
import copy
import ctypes
import faulthandler
import os
import subprocess
import sys
import threading
import time
import traceback

from PySide6.QtCore import QObject, QRect, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QKeySequence, QPalette, QShortcut
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout,
                               QLabel, QLineEdit, QListWidget, QMainWindow, QMenu, QMessageBox, QProgressBar,
                               QPushButton, QSizePolicy, QSlider, QStackedWidget, QTabBar, QToolButton,
                               QVBoxLayout, QWidget)

from cover_jobs import CoverJobs
from library import (FAILED, GROUPS, PENDING, READY, Store, auto_details, book_name, build_shelves, build_single_shelves, clean_author,
                     clean_publisher, fold, new_page, scan, set_credits, top_key, with_headings)
from settings_dialog import Settings, SettingsDialog, ask_fields, ask_text, confirm
from shelf_view import ALL_LINES, ShelfView
from viewer import launch

APP_NAME = '漫画本棚'
VERSION = '0.7.0'
MAX_LINES = 10      # 段数スライダーの上限。その1つ右が「すべて」
BASE = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, 'frozen', False) else __file__))

CROPS = (('自動', None), ('左端', 0.0), ('少し左', 0.35), ('中央', 0.5), ('少し右', 0.65), ('右端', 1.0),
         ('切り出さない', -1.0))

STYLE = '''
QMainWindow, QDialog, #bar, #status, #empty { background: #1f1814; }
QWidget { color: #f0e4d4; font-family: "Yu Gothic UI"; font-size: 13px; }
QLineEdit, QListWidget, QTreeWidget { background: #33281f; border: 1px solid #55422f; border-radius: 5px; padding: 5px 8px;
    selection-background-color: #a8713a; }
QLineEdit:focus, QListWidget:focus { border-color: #ffb454; }
QPushButton, QToolButton { background: #3b2e24; border: 1px solid #55422f; border-radius: 5px; padding: 5px 12px; }
QPushButton:hover, QToolButton:hover { background: #4d3c2e; }
QPushButton:focus, QToolButton:focus { border-color: #ffb454; }
QToolButton#index { padding: 4px 0; min-width: 28px; border: none; background: transparent; }
QToolButton#index:hover { background: #4d3c2e; }
QToolButton#index:disabled, QPushButton:disabled { color: #6f5d4d; }
QPushButton#primary { background: #c57f35; border-color: #c57f35; color: #1f1814; font-weight: bold;
    padding: 9px 22px; font-size: 14px; }
QPushButton#primary:hover { background: #dd9445; }
QProgressBar { background: #33281f; border: none; border-radius: 4px; height: 8px; }
QProgressBar::chunk { background: #ffb454; border-radius: 4px; }
QScrollBar:vertical { background: #1f1814; width: 14px; }
QScrollBar::handle:vertical { background: #6b533d; border-radius: 5px; min-height: 40px; margin: 2px; }
QScrollBar::handle:vertical:hover { background: #8d6f52; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
QMenu, QToolTip { background: #2d231b; color: #f0e4d4; border: 1px solid #55422f; padding: 4px; }
QMenu::item { padding: 6px 24px; } QMenu::item:selected { background: #5a432f; }
QMenu::item:disabled { color: #8a7766; }
QSlider::groove:horizontal { height: 4px; background: #55422f; border-radius: 2px; }
QSlider::handle:horizontal { width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; background: #ffb454; }
#note { color: #b9a28a; }
QPushButton:checked { background: #c57f35; border-color: #c57f35; color: #1f1814; }
QComboBox { background: #33281f; border: 1px solid #55422f; border-radius: 5px; padding: 5px 8px; }
QComboBox:focus { border-color: #ffb454; }
QComboBox QAbstractItemView { background: #2d231b; selection-background-color: #5a432f; }
QTabBar { background: transparent; }
QTabBar::tab { background: #2b211b; color: #b9a28a; padding: 6px 18px; margin-right: 3px;
    border-top-left-radius: 6px; border-top-right-radius: 6px; }
QTabBar::tab:selected { background: #8d6440; color: #fff6e9; }
QTabBar::tab:hover:!selected { background: #3b2e24; }
QTreeWidget::item { padding: 3px 4px; }
QTreeWidget::item:selected { background: #5a432f; color: #fff4e2; }
QHeaderView::section { background: #3b2e24; border: none; border-right: 1px solid #55422f; padding: 6px; }
QTabWidget::pane { border: 1px solid #55422f; }
'''


def dark_palette():
    palette = QPalette()
    for role, color in ((QPalette.Window, '#1f1814'), (QPalette.Base, '#33281f'), (QPalette.Button, '#3b2e24'),
                        (QPalette.Text, '#ffb454'), (QPalette.WindowText, '#f0e4d4'),
                        (QPalette.ButtonText, '#f0e4d4'), (QPalette.Highlight, '#a8713a'),
                        (QPalette.PlaceholderText, '#a08c77')):
        palette.setColor(role, QColor(color))
    return palette


def data_dir():
    """設定と表紙画像の置き場。アプリの隣に書けないとき(Program Files 等)は個人用フォルダにする。"""
    path = os.environ.get('MANGA_SHELF_DATA') or os.path.join(BASE, 'data')
    for p in (path, os.path.join(os.environ.get('LOCALAPPDATA', BASE), 'MangaShelf')):
        try:
            os.makedirs(p, exist_ok=True)
            probe = os.path.join(p, '.write_test')
            with open(probe, 'w'):
                pass
            os.remove(probe)
            return p
        except OSError:
            continue
    raise SystemExit('設定を保存できる場所がありません')


class Scanner(QObject):
    progress = Signal(int, str)
    done = Signal(object, object)   # 本の一覧 (失敗時は None), 展開済みなので隠した書庫の一覧

    def __init__(self, store):
        super().__init__()
        self.store = store
        self.stop = False
        self.thread = None

    def running(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, pages, hide, known):
        self.stop = False
        self.thread = threading.Thread(target=self._run, args=(copy.deepcopy(pages), hide, known), daemon=True)
        self.thread.start()

    def _run(self, pages, hide, known):
        last = [0.0]

        def report(count, folder):
            now = time.monotonic()
            if now - last[0] > 0.1:
                last[0] = now
                self.progress.emit(count, folder)
        try:
            result = scan(pages, report, lambda: self.stop, hide, known)
            if self.stop:       # 途中でやめた結果は記録に反映しない
                return
            self.done.emit(self.store.apply_scan(result, pages), result.pairs)
        except Exception:
            traceback.print_exc()
            self.done.emit(None, [])


class MainWindow(QMainWindow):
    def __init__(self, data):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.settings = Settings(os.path.join(data, 'settings.json'))
        self.store = Store(data)
        self.books = []
        self.shelves = []
        self.pairs = []
        self.scanned = False        # 起動後に一度でも走査を終えたか
        self.removed = set()        # 走査を待たずに一覧から外した本
        self.duplicates = None
        self.rescan_wanted = False
        self.batch_total = self.batch_done = 0
        self.jobs = CoverJobs(self.store)
        self.jobs.finished_one.connect(self._cover_done)
        self.scanner = Scanner(self.store)
        self.scanner.progress.connect(self._scan_progress)
        self.scanner.done.connect(self._scan_done)
        self._build_ui()
        self.setAcceptDrops(True)
        self._restore_window()
        self._set_books(self.store.load())

    # ---- 画面 ----
    def _build_ui(self):
        self.view = ShelfView(self.store)
        self.view.cover_w = max(80, min(self.settings['cover_width'], 240))
        self.view.lines = max(0, min(self.settings['lines'], MAX_LINES))
        self.view.spines = self.settings['spines']
        self.view.collapsed = set(self.settings['collapsed'])
        self.view.shelf_lines = {k: v for k, v in self.settings['shelf_lines'].items()
                                 if isinstance(v, int) and v >= 0}
        self._apply_operation()
        self.view.collapse_toggled.connect(self._toggle_collapse)
        self.view.shelf_menu.connect(self._shelf_menu)
        self.view.open_book.connect(self.open_book)
        self.view.book_menu.connect(self._book_menu)
        self.view.visible_changed.connect(self.jobs.set_urgent)
        self.view.thumb_missing.connect(self._thumb_missing)

        bar = QWidget(objectName='bar')
        top = QHBoxLayout(bar)
        top.setContentsMargins(12, 8, 12, 8)
        self.search = QLineEdit(clearButtonEnabled=True)
        self.search.setMaximumWidth(280)
        self.search_timer = QTimer(self, singleShot=True, interval=150)
        self.search_timer.timeout.connect(self._apply_filter)
        self.search.textChanged.connect(lambda: self.search_timer.start())
        top.addWidget(self.search, 2)
        self.publisher = QComboBox()
        self.publisher.setMinimumWidth(170)
        self.publisher.setToolTip('epub に書かれた出版社か、棚の見出しの右クリックで入力した出版社で絞り込みます')
        self.publisher.currentIndexChanged.connect(lambda: self._apply_filter())
        top.addWidget(self.publisher)
        second = QHBoxLayout()
        second.setContentsMargins(12, 0, 12, 0)
        self.tabs = QTabBar(drawBase=False, expanding=False)
        self.tabs.currentChanged.connect(self._page_changed)
        self.tabs.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        second.addWidget(self.tabs)
        add_page = QToolButton(text='+', objectName='index')
        add_page.setToolTip('本棚を追加')
        add_page.clicked.connect(lambda: self._add_page())
        second.addWidget(add_page)
        second.addStretch()
        self.index_buttons = []
        for i, name in enumerate(GROUPS):
            button = QToolButton(text=name, objectName='index')
            button.setToolTip('「%s」の棚へ移動' % name)
            button.clicked.connect(lambda _=False, g=i: self.view.jump_to_group(g))
            second.addWidget(button)
            self.index_buttons.append(button)
        top.addStretch(1)
        top.addWidget(QLabel('表紙サイズ'))
        self.size_slider = QSlider(Qt.Horizontal, minimum=80, maximum=240, value=self.view.cover_w)
        self.size_slider.setFixedWidth(100)
        self.size_slider.valueChanged.connect(self.view.set_cover_width)
        top.addWidget(self.size_slider)
        self.lines_label = QLabel()
        self.lines_label.setFixedWidth(78)
        self.lines_slider = QSlider(Qt.Horizontal, minimum=1, maximum=MAX_LINES + 1,
                                    value=self.view.lines or MAX_LINES + 1)
        self.lines_slider.setFixedWidth(90)
        self.lines_slider.setToolTip('1作品を何段まで並べるか。1段で収まる作品は1段のままです')
        self.lines_slider.valueChanged.connect(self._lines_changed)
        self._lines_changed(self.lines_slider.value())
        top.addWidget(self.lines_label)
        top.addWidget(self.lines_slider)
        self.spine_button = QPushButton('背表紙', checkable=True, checked=self.view.spines)
        self.spine_button.setToolTip('背表紙で並べる')
        self.spine_button.toggled.connect(self.view.set_spines)
        top.addWidget(self.spine_button)
        duplicate_button = QPushButton('重複')
        duplicate_button.setToolTip('同じ巻が2冊以上ある本を見比べます')
        duplicate_button.clicked.connect(self.show_duplicates)
        top.addWidget(duplicate_button)
        reload_button = QPushButton('再読み込み')
        reload_button.setToolTip('漫画フォルダの増減を反映します (F5)')
        reload_button.clicked.connect(self.rescan)
        top.addWidget(reload_button)
        settings_button = QPushButton('設定')
        settings_button.clicked.connect(self.show_settings)
        top.addWidget(settings_button)

        empty = QWidget(objectName='empty')
        box = QVBoxLayout(empty)
        box.addStretch()
        self.empty_text = QLabel(alignment=Qt.AlignCenter)
        box.addWidget(self.empty_text)
        self.empty_button = QPushButton('フォルダを選ぶ', objectName='primary')
        self.empty_button.clicked.connect(self.add_folder)
        box.addWidget(self.empty_button, alignment=Qt.AlignCenter)
        box.addStretch()
        self.stack = QStackedWidget()
        self.stack.addWidget(self.view)
        self.stack.addWidget(empty)

        status = QWidget(objectName='status')
        bottom = QHBoxLayout(status)
        bottom.setContentsMargins(12, 5, 12, 5)
        self.message = QLabel()
        self.message.setMinimumWidth(10)
        self.progress = QProgressBar(textVisible=False)
        self.progress.setFixedWidth(220)
        self.progress.hide()
        self.failed_button = QToolButton()
        self.failed_button.clicked.connect(self.show_failed)
        self.failed_button.hide()
        bottom.addWidget(self.message, 1)
        bottom.addWidget(self.progress)
        bottom.addWidget(self.failed_button)

        body = QWidget(objectName='bar')
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(bar)
        layout.addLayout(second)
        layout.addWidget(self.stack, 1)
        layout.addWidget(status)
        self.setCentralWidget(body)
        QShortcut(QKeySequence('F5'), self, self.rescan)
        QShortcut(QKeySequence('Ctrl+F'), self, lambda: (self.search.setFocus(), self.search.selectAll()))
        QShortcut(QKeySequence('Escape'), self, lambda: (self.search.clear(), self.publisher.setCurrentIndex(0), self.view.setFocus()))
        self.view.setFocus()
        self._fill_tabs()

    def _restore_window(self):
        rect = self.settings['window']
        self.resize(1180, 780)
        if isinstance(rect, list) and len(rect) == 4 and all(isinstance(v, int) for v in rect):
            rect = QRect(*rect)
            # 外したモニターの位置には復元しない
            if any(s.availableGeometry().intersects(rect) for s in QGuiApplication.screens()):
                self.setGeometry(rect)
        if self.settings['maximized']:
            self.setWindowState(Qt.WindowMaximized)

    def _apply_operation(self):
        self.view.double_click = self.settings['double_click']
        self.view.speed = max(0.5, min(self.settings['scroll_speed'], 5.0))

    def _lines_changed(self, value):
        lines = ALL_LINES if value > MAX_LINES else value
        self.lines_label.setText('段数 ' + (str(lines) if lines else 'すべて'))
        self.view.set_lines(lines)

    # ---- 本棚 ----
    def _page(self):
        pages = self.settings['pages']
        return next((p for p in pages if p['id'] == self.settings['page']), pages[0])

    def _edit_page(self, change):
        """開いている本棚の設定を変えて、読み直す。"""
        pages = copy.deepcopy(self.settings['pages'])
        change(next(p for p in pages if p['id'] == self._page()['id']))
        self.settings.update(pages=pages)
        self.rescan()

    def _fill_tabs(self):
        with QSignalBlocker(self.tabs):
            while self.tabs.count():
                self.tabs.removeTab(0)
            for p in self.settings['pages']:
                i = self.tabs.addTab(p['name'])
                self.tabs.setTabData(i, p['id'])
                if p is self._page():
                    self.tabs.setCurrentIndex(i)

    def _page_changed(self, index):
        self.settings.update(page=self.tabs.tabData(index))
        with QSignalBlocker(self.search), QSignalBlocker(self.publisher):
            self.search.clear()
            self.publisher.setCurrentIndex(0)
        self._show_page()
        self.view.verticalScrollBar().setValue(0)

    def _add_page(self, show=True):
        name = ask_text(self, '新しい本棚', '本棚の名前 (例: 小説)')
        if not name:
            return None
        page = new_page(max(p['id'] for p in self.settings['pages']) + 1, name)
        self.settings.update(pages=self.settings['pages'] + [page])
        if show:
            self.settings.update(page=page['id'])
        self._fill_tabs()
        self._show_page()
        return page

    # ---- 一覧 ----
    def _set_books(self, books):
        self.books = books
        pending = [b for b in books if b.state == PENDING]
        self.batch_total, self.batch_done = len(pending), 0
        self.jobs.set_books(pending)
        self._show_page()

    def _show_page(self):
        page = self._page()
        books = [b for b in self.books if b.page == page['id']]
        credits = self.settings['publishers'], self.settings['authors']
        self.shelves = (build_single_shelves(books, page, *credits, self.settings['orders'], self.store.details) if page['single']
                        else build_shelves(books, *credits))
        self.search.setPlaceholderText('作品名・作者・サークルで検索 (Ctrl+F)' if page['single'] else
                                       '作品名・巻名・作者で検索 (Ctrl+F)')
        self._fill_publishers()
        self._apply_filter()
        self._update_status()
        if self.duplicates:
            self.duplicates.refresh()

    def _fill_publishers(self):
        counts = {}
        for s in self.shelves:
            set_credits(s, self.settings['publishers'], self.settings['authors'])
            if s.publisher:
                counts[s.publisher] = counts.get(s.publisher, 0) + 1
        items = [('出版社: すべて', '')] + [('%s (%d作品)' % (k, n), k)
                                      for k, n in sorted(counts.items(), key=lambda x: (-x[1], x[0]))]
        if items == [(self.publisher.itemText(i), self.publisher.itemData(i)) for i in range(self.publisher.count())]:
            return
        now = self.publisher.currentData()
        with QSignalBlocker(self.publisher):
            self.publisher.clear()
            for text, data in items:
                self.publisher.addItem(text, data)
            self.publisher.setCurrentIndex(max(0, self.publisher.findData(now)))

    def _apply_filter(self):
        words = fold(self.search.text()).split()
        publisher = self.publisher.currentData()
        shelves = [s for s in self.shelves if not publisher or s.publisher == publisher]
        if words:
            found, shelves = shelves, []
            for s in found:
                if all(w in s.search for w in words):
                    shelves.append(s)
                    continue
                hits = [b for b in s.books if all(w in text for text in (s.search_text(b),) for w in words)]
                if hits:
                    shelves.append(s.with_books(hits))
        self.view.set_shelves(with_headings(shelves))
        present = {s.group for s in shelves}
        for i, button in enumerate(self.index_buttons):
            button.setEnabled(i in present)
        if shelves:
            self.stack.setCurrentIndex(0)
            return
        page = self._page()
        if self.shelves:
            text, button = '条件に当てはまる本はありません。', False
        elif self.scanner.running():
            text, button = '本を探しています…', False
        elif page['roots'] or page['works']:
            text, button = '登録したフォルダに本が見つかりませんでした。\n別のフォルダを追加するか、設定を確認してください。', True
        else:
            text, button = '「%s」の本棚に並べるフォルダを選んでください。作品ごとに棚へ並べます。\n' \
                           'フォルダをこの画面に落としても追加できます。' % page['name'], True
            if len(self.settings['pages']) > 1:
                text += '\n作品を1つずつ移すときは、元の本棚で棚の見出しを右クリックします。'
        self.empty_text.setText(text)
        self.empty_button.setVisible(button)
        self.stack.setCurrentIndex(1)

    def _update_status(self):
        failed = sum(b.state == FAILED for b in self.books)
        self.failed_button.setText('表紙を読めない本 %d冊' % failed)
        self.failed_button.setVisible(failed > 0)
        if self.scanner.running():
            return
        if self.batch_done < self.batch_total:
            self.progress.setRange(0, self.batch_total)
            self.progress.setValue(self.batch_done)
            self.progress.show()
            self.message.setText('表紙を作成中  %d / %d冊' % (self.batch_done, self.batch_total))
        else:
            self.progress.hide()
            count = sum(len(s.books) for s in self.shelves)
            unit = '棚' if self._page()['single'] else '作品'
            self.message.setText('%d%s  %d冊' % (len(self.shelves), unit, count) if count else '')

    # ---- 走査 ----
    def rescan(self):
        if not self.books and not any(p['roots'] or p['works'] for p in self.settings['pages']):
            return
        if self.scanner.running():
            self.rescan_wanted = True
            return
        # 起動後の最初の1回だけは、すべてのフォルダの中まで確認する
        known = {b.path: b.mtime for b in self.books if b.kind == 'folder'} if self.scanned else {}
        self.scanner.start(self.settings['pages'], self.settings['hide_extracted'], known)
        self.message.setText('フォルダを確認中…')
        self.progress.setRange(0, 0)
        self.progress.show()
        if not self.books:
            self._apply_filter()

    def forget_books(self, paths):
        """削除された本を、走査せずに一覧から外す。記録は次の走査で片付くので、元に戻したときは表紙も使い回せる。"""
        self.removed |= paths
        self.pairs = [p for p in self.pairs if p[0] not in paths]
        self._set_books([b for b in self.books if b.path not in paths])

    def _scan_progress(self, count, folder):
        if self.scanner.running():
            self.message.setText('フォルダを確認中  %d冊  %s' % (count, os.path.basename(folder)))

    def _scan_done(self, books, pairs):
        self.scanner.thread.join()
        if books is None:
            self._update_status()
            self.message.setText('フォルダの確認中に問題が起きました。詳細は data フォルダの error.log にあります。')
        else:
            old = {b.path: b for b in self.books}
            for b in books:
                prev = old.get(b.path)
                if prev is None or prev.cover_id != b.cover_id:
                    self.view.forget_thumb(b.path)
                elif prev.state != PENDING and b.state == PENDING:
                    # 走査中にちょうど表紙ができた本
                    b.copy_cover(prev)
                    self.store.save_cover(b)
            self.pairs = pairs
            self.scanned = True
            self._set_books(books)
            hidden = sum(p[3] == self._page()['id'] for p in pairs)
            if hidden and self.batch_done >= self.batch_total:
                self.message.setText(self.message.text() + '  (展開済みの書庫 %d冊は非表示)' % hidden)
        if self.rescan_wanted:
            self.rescan_wanted = False
            self.rescan()

    def _cover_done(self, book):
        current = self.view.books.get(book.path)
        if current is not None and current is not book:     # 途中で一覧が作り直された
            current.copy_cover(book)
        self.batch_done = min(self.batch_done + 1, self.batch_total)
        self.view.forget_thumb(book.path)
        self._update_status()
        if self.batch_done == self.batch_total:
            self._fill_publishers()
            self.view.viewport().update()

    def _thumb_missing(self, book):
        self._retry([book])

    def _retry(self, books):
        for b in books:
            b.state, b.error = PENDING, ''
            self.store.save_cover(b)
            self.view.forget_thumb(b.path)
            self.jobs.add(b)
        if self.batch_done >= self.batch_total:
            self.batch_total = self.batch_done = 0
        self.batch_total += len(books)
        self._update_status()

    # ---- 操作 ----
    def open_book(self, book):
        if not os.path.exists(book.path):
            QMessageBox.warning(self, APP_NAME, '本が見つかりません。移動または削除された可能性があります。\n'
                                '「再読み込み」で一覧を更新できます。\n\n' + book.path)
            return
        exe = self.settings['viewer']
        try:
            if exe and not os.path.exists(exe):
                raise FileNotFoundError('設定したビューワーがありません: ' + exe)
            launch(exe, self.settings['viewer_args'], book.path, self.settings['reuse_neeview'])
            self.message.setText('開きました: ' + book.title)
        except OSError as e:
            QMessageBox.warning(self, APP_NAME, '本を開けませんでした。「設定」でビューワーを確認してください。\n\n%s' % e)

    def _book_menu(self, book, pos):
        menu = QMenu(self)
        menu.addAction('開く', lambda: self.open_book(book))
        menu.addAction('エクスプローラーで表示',
                       lambda: subprocess.Popen('explorer /select,"%s"' % book.path))
        menu.addAction('場所をコピー', lambda: QGuiApplication.clipboard().setText(book.path))
        menu.addSeparator()
        menu.addAction('表紙の画像を選ぶ…', lambda: self._choose_cover(book)).setEnabled(book.kind != 'pdf')
        home = next((s for s in self.shelves if book in s.books), None)
        shelf = home.books if home else [book]
        for title, books in (('横長の表紙の使う範囲 (この本)', [book]),
                             ('横長の表紙の使う範囲 (この棚すべて)', shelf)):
            sub = menu.addMenu(title)
            now = self.store.crops.get(book.path)
            for name, position in CROPS:
                action = sub.addAction(name, lambda b=books, p=position: self._set_crop(b, p))
                action.setCheckable(True)
                action.setChecked(now == position)
        if book.spine:
            plain = menu.addAction('背表紙の画像を使わない')
            plain.setCheckable(True)
            plain.setChecked(book.path in self.store.plain_spines)
            plain.toggled.connect(lambda on: (self.store.set_plain_spine(book, on), self.view.viewport().update()))
        menu.addAction('表紙を作り直す', lambda: self._retry([book]))
        menu.addSeparator()
        if home and home.single:
            menu.addAction('作品名・作者名・サークル名を編集…', lambda: self._edit_details(home, book))
            menu.addAction('この棚の本を並び替え…', lambda: self._order_books(home))
        menu.addAction('この本を表示しない', lambda: self._exclude([book.path], book.title))
        menu.exec(pos)

    # ---- 棚ごとの操作 ----
    def _shelf_menu(self, shelf, pos):
        menu = QMenu(self)
        menu.addAction('開く' if shelf.key in self.view.collapsed else '最小化する',
                       lambda: self._toggle_collapse(shelf))
        menu.addAction('すべて最小化する', lambda: self._collapse_all(True))
        menu.addAction('すべて開く', lambda: self._collapse_all(False))
        if shelf.single or shelf.heading:
            menu.addSeparator()
            if not shelf.heading:
                menu.addAction('この棚の本を並び替え…', lambda: self._order_books(shelf))
            if shelf.heading or shelf.parent:
                menu.addAction('「%s」の中の棚を並び替え…' % (shelf.parent or shelf.name).replace('&', '&&'),
                               lambda: self._order_children(shelf))
            if shelf.heading or not shelf.parent:
                menu.addAction('この本棚の親棚を並び替え…', self._order_parents)
        if not shelf.heading:
            self._shelf_details(menu, shelf)
        menu.addSeparator()
        move = menu.addMenu('別の本棚へ移す')
        for p in self.settings['pages']:
            if p is not self._page():
                move.addAction(p['name'], lambda p=p: self._move_shelf(shelf, p['id']))
        move.addAction('新しい本棚…', lambda: self._move_shelf(shelf, None))
        menu.addAction('この作品を表示しない' if not shelf.single else 'この棚を表示しない',
                       lambda: self._exclude(self._places(shelf), shelf.name))
        menu.exec(pos)

    def _shelf_details(self, menu, shelf):
        lines = menu.addMenu('この棚の段数')
        now = self.view.shelf_lines.get(shelf.key)
        choices = [('全体の設定に従う', None)] + [('%d段' % n, n) for n in (1, 2, 3, 4, 5)] + [('すべて', ALL_LINES)]
        for name, value in choices:
            action = lines.addAction(name, lambda v=value: self._set_shelf_lines(shelf, v))
            action.setCheckable(True)
            action.setChecked(now == value)
        menu.addSeparator()
        menu.addAction('出版社を入力…', lambda: self._edit_credit(shelf, 'publishers', '出版社', shelf.publisher))
        menu.addAction('作者を入力…', lambda: self._edit_credit(shelf, 'authors', '作者', shelf.author))

    # ---- 同人誌モードの操作 ----
    def _edit_details(self, shelf, book):
        now = shelf.info(book)
        labels = (('title', '作品名'), ('author', '作者名'), ('circle', 'サークル名'))
        typed = ask_fields(self, '作品の情報を編集', 'ファイル名: %s\nこの本棚での表示と検索だけに使います。ファイル名は変わりません。' % book.title,
                           [(k, label, now[k]) for k, label in labels], book.path in self.store.details)
        if typed is None:
            return
        auto = auto_details(book)
        # 作者名とサークル名は空にもできる。作品名を空にしたら自動のものに戻す
        self.store.set_details(book, {k: v for k, v in typed.items() if v != auto[k] and (v or k != 'title')})
        self._show_page()

    def _order(self, key, title, items):
        from order_dialog import OrderDialog
        dialog = OrderDialog(self, title, items, key in self.settings['orders'])
        if dialog.exec():
            orders = dict(self.settings['orders'])
            orders.pop(key, None)
            if dialog.order:
                orders[key] = dialog.order
            self.settings.update(orders=orders)
            self._show_page()
        dialog.deleteLater()

    def _order_books(self, shelf):
        full = next((s for s in self.shelves if s.key == shelf.key), shelf)     # 検索で絞られていても全部
        self._order(full.key, full.name, [
            (book_name(b), full.label(b), self.store.thumb_path(b) if b.state == READY else None) for b in full.books])

    def _order_children(self, shelf):
        self._order(shelf.parent_key, shelf.parent or shelf.name, [
            (s.key, '%s  (%d冊)' % (s.name, len(s.books)), None) for s in self.shelves
            if s.parent_key == shelf.parent_key])

    def _order_parents(self):
        names = {s.parent_key: s.parent or s.name for s in self.shelves}
        page = self._page()
        self._order(top_key(page['id']), page['name'], [(k, n, None) for k, n in names.items()])

    def _toggle_collapse(self, shelf):
        self.view.relayout(lambda: self.view.collapsed.symmetric_difference_update({shelf.key}))

    def _collapse_all(self, on):
        # 親棚があれば、最小化は親棚だけにする。1つ開けば中の棚がすぐ見える
        keys = {s.key for s in self.view.shelves if not (on and s.parent)}
        change = self.view.collapsed.update if on else self.view.collapsed.difference_update
        self.view.relayout(lambda: change(keys))

    def _set_shelf_lines(self, shelf, value):
        def change():
            self.view.shelf_lines.pop(shelf.key, None)
            if value is not None:
                self.view.shelf_lines[shelf.key] = value
        self.view.relayout(change)

    def _edit_credit(self, shelf, key, label, now):
        """棚の出版社か作者を入力する。key: 設定の項目名"""
        name = ask_text(self, label, '「%s」の%s (空欄にすると epub の情報に戻します)' % (shelf.name, label), now)
        if name is not None:
            typed = dict(self.settings[key])
            typed.pop(shelf.work_key, None)
            name = clean_author([name]) if key == 'authors' else clean_publisher(name)
            if name:
                typed[shelf.work_key] = name
            self.settings.update(**{key: typed})
            self._show_page()

    def _places(self, shelf):
        """棚の実際の場所。作品フォルダがなければ本そのもの。"""
        full = next((s for s in self.shelves if s.key == shelf.key), shelf)     # 検索で絞られていても全巻
        if shelf.heading:       # 親棚のフォルダごと
            folders = {os.path.dirname(x) for s in self.shelves if s.parent_key == shelf.key for x in s.places}
            return sorted(folders)
        if full.places:
            return list(full.places)
        roots = {os.path.normcase(r) for p in self.settings['pages'] for r in p['roots']}
        places = [b.path if not b.folder or os.path.normcase(b.folder) in roots else b.folder for b in full.books]
        return list(dict.fromkeys(places))

    def _move_shelf(self, shelf, page_id):
        """表示する本棚だけを変える。ファイルは動かさない。"""
        places, source = self._places(shelf), self._page()['id']
        if page_id is None:
            page = self._add_page(show=False)
            if page is None:
                return
            page_id = page['id']
        pages = copy.deepcopy(self.settings['pages'])
        for p in pages:
            if p['id'] == source:
                p['works'] = [w for w in p['works'] if w not in places]
        target = next(p for p in pages if p['id'] == page_id)
        target['excludes'] = [x for x in target['excludes'] if x not in places]
        # 移す先のフォルダに元から入っている作品は、個別に登録しなくても並ぶ
        roots = tuple(os.path.normcase(r).rstrip('\\') + '\\' for r in target['roots'])
        target['works'] += [w for w in places if w not in target['works'] and not os.path.normcase(w).startswith(roots)]
        self.settings.update(pages=pages)
        self.rescan()

    def _exclude(self, places, name, parent=None):
        if confirm(parent or self, '「%s」を棚に出さないようにしますか?\nファイルは消えません。'
                         '「設定」の「表示しないサブフォルダ・本」から外すと戻ります。' % name, '表示しない'):
            def change(page):
                page['works'] = [w for w in page['works'] if w not in places]
                page['excludes'] += [x for x in places if x not in page['excludes']]
            self._edit_page(change)

    def show_duplicates(self):
        if self.duplicates is None:
            from duplicates import DuplicatesWindow     # 使うときだけ読み込み、起動を遅くしない
            self.duplicates = DuplicatesWindow(self)
        self.duplicates.show()
        self.duplicates.raise_()
        self.duplicates.activateWindow()

    def _choose_cover(self, book):
        from cover_dialog import CoverDialog
        dialog = CoverDialog(self, book, self.store.covers.get(book.path), self.store.crops.get(book.path), CROPS)
        if dialog.exec():
            self.store.set_cover_image(book, dialog.name)
            self._set_crop([book], dialog.position)
        dialog.deleteLater()

    def _set_crop(self, books, position):
        for b in books:
            self.store.set_crop(b, position)
        self._retry(books)

    def show_failed(self):
        failed = [b for b in self.books if b.state == FAILED]
        dialog = QDialog(self)
        dialog.setWindowTitle('表紙を読めない本')
        dialog.resize(760, 420)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel('次の本は表紙を表示できませんでした。本棚から開くことはできます。'))
        items = QListWidget()
        for b in failed:
            items.addItem('%s\n    %s' % (b.error, b.path))
        layout.addWidget(items)
        buttons = QDialogButtonBox()
        retry = buttons.addButton('もう一度読み込む', QDialogButtonBox.ActionRole)
        buttons.addButton('閉じる', QDialogButtonBox.RejectRole)
        retry.clicked.connect(lambda: (dialog.accept(), self._retry(failed)))
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def add_folder(self):
        path = QFileDialog.getExistingDirectory(self, '漫画フォルダを選ぶ')
        if path:
            self._add_roots([path])

    def _add_roots(self, paths):
        new = [p for p in map(os.path.normpath, paths) if p not in self._page()['roots']]
        if new:
            self._edit_page(lambda page: page['roots'].extend(new))

    def show_settings(self):
        dialog = SettingsDialog(self.settings, self._page()['id'], self)
        if not dialog.exec():
            return
        before = self.settings['pages'], self.settings['hide_extracted']
        self.settings.update(**dialog.values())
        self._apply_operation()
        if before != (self.settings['pages'], self.settings['hide_extracted']):
            self._fill_tabs()
            self._show_page()
            self.rescan()

    def dragEnterEvent(self, event):
        if any(os.path.isdir(u.toLocalFile()) for u in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        self._add_roots([u.toLocalFile() for u in event.mimeData().urls() if os.path.isdir(u.toLocalFile())])

    def closeEvent(self, event):
        g = self.normalGeometry()
        self.settings.update(cover_width=self.view.cover_w, lines=self.view.lines, spines=self.view.spines,
                             collapsed=sorted(self.view.collapsed), shelf_lines=self.view.shelf_lines,
                             maximized=self.isMaximized(),
                             window=[g.x(), g.y(), g.width(), g.height()])
        self.hide()
        if self.duplicates:
            self.duplicates.close()
        self.scanner.stop = True
        self.view.close_loader()
        self.jobs.close()
        if self.scanner.running():
            self.scanner.thread.join(3)
        self.store.close()
        event.accept()


def already_running(data):
    """同じデータを使う本棚が開いていれば、それを前に出す。"""
    kernel, user = ctypes.WinDLL('kernel32', use_last_error=True), ctypes.windll.user32
    name = 'MangaShelf_' + ''.join(c if c.isalnum() else '_' for c in data.lower())[-200:]
    already_running.handle = kernel.CreateMutexW(None, False, name)
    if ctypes.get_last_error() != 183:
        return False
    user.FindWindowW.restype = ctypes.c_void_p
    hwnd = user.FindWindowW(None, APP_NAME)
    if hwnd:
        hwnd = ctypes.c_void_p(hwnd)
        if user.IsIconic(hwnd):
            user.ShowWindow(hwnd, 9)
        user.SetForegroundWindow(hwnd)
    return True


def main():
    data = data_dir()
    if already_running(data):
        return 0
    log = open(os.path.join(data, 'error.log'), 'w', encoding='utf-8', buffering=1)
    sys.stdout = sys.stderr = log
    faulthandler.enable(log)
    # 想定外のエラーは記録だけして、画面は動かし続ける
    sys.excepthook = lambda *e: traceback.print_exception(*e, file=log)
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('MangaShelf')
    # Qt 標準の DirectWrite は最初に全フォントを調べるため、フォントが数千あるPCでは起動に約8秒かかる。
    # GDI 方式なら1秒以下で済む。
    os.environ.setdefault('QT_QPA_PLATFORM', 'windows:fontengine=gdi')
    app = QApplication(sys.argv[:1])
    app.setWindowIcon(QIcon(os.path.join(getattr(sys, '_MEIPASS', BASE), 'icon.ico')))
    app.setStyle('Fusion')
    app.setPalette(dark_palette())
    app.setStyleSheet(STYLE)
    window = MainWindow(data)
    window.show()
    QTimer.singleShot(50, window.rescan)    # 前回の棚を先に見せてから、増減を確認する
    if os.environ.get('MANGA_SHELF_TIMING'):
        QTimer.singleShot(0, lambda: print('shown', time.time(), flush=True))
    return app.exec()
