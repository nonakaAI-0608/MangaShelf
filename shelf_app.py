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
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout,
                               QLabel, QLineEdit, QListWidget, QMainWindow, QMenu, QMessageBox, QProgressBar,
                               QPushButton, QSizePolicy, QSlider, QStackedWidget, QTabBar, QToolButton,
                               QVBoxLayout, QWidget)

from cover_jobs import CoverJobs, InsideJobs, NovelJobs
from library import (FAILED, GROUPS, PENDING, READY, UNSORTED, Store, auto_details, build_shelves, build_single_shelves,
                     clean_author, clean_publisher, fold, folder_names, is_under, new_page, order_ids, page_bases, level_keys, rename_shelf,
                     by_added, child_key, folder_place, renamed, scan, set_credits, shelf_key, split_tag, subs_key, top_key,
                     with_headings)
from settings_dialog import Settings, SettingsDialog, ask_text, confirm
from shelf_view import ALL_LINES, ShelfView
from viewer import find_neeview, launch

APP_NAME = '漫画本棚'
VERSION = '0.15.0'
MAX_LINES = 10      # 段数スライダーの上限。その1つ右が「すべて」
BASE = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, 'frozen', False) else __file__))

RATINGS = (('評価: すべて', None), ('★5', 5), ('★4 以上', 4), ('★3 以上', 3), ('★2 以上', 2), ('★1 以上', 1),
           ('評価なし', 0))
READS = (('既読: すべて', None), ('未読だけ', 'unread'), ('新着だけ', 'new'), ('既読だけ', 'read'))
SORTS = (('並び: 名前順', 'name'), ('並び: 追加日順', 'added'))
TEXT_SIZES = (80, 160)      # 見出しと棚板の文字の大きさ (%) の範囲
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
QTabBar::scroller { width: 56px; }
QTabBar QToolButton { padding: 0; margin: 2px 1px; border-color: #8d6440; }
QTabBar QToolButton:disabled { background: #2b211b; border-color: #3b2e24; color: #6f5d4d; }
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
            result = scan(pages, report, lambda: self.stop, hide, known, dict(self.store.insides))
            if self.stop:       # 途中でやめた結果は記録に反映しない
                return
            self.done.emit(self.store.apply_scan(result, pages), result.pairs)
        except Exception:
            traceback.print_exc()
            self.done.emit(None, [])


class TabBar(QTabBar):
    """タブが入りきらないときに出る、左右に送るボタンを見やすくする。"""

    def tabLayoutChange(self):      # Qt はタブを並べ直すたびに標準の小さな矢印へ戻す
        super().tabLayoutChange()
        for button in self.findChildren(QToolButton, options=Qt.FindDirectChildrenOnly):
            if button.arrowType() != Qt.NoArrow:
                left = button.arrowType() == Qt.LeftArrow
                button.setArrowType(Qt.NoArrow)
                button.setText('◀' if left else '▶')
                button.setToolTip('隠れている%sの本棚のタブを表示' % ('左' if left else '右'))


class MainWindow(QMainWindow):
    def __init__(self, data):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.settings = Settings(os.path.join(data, 'settings.json'))
        self.found_viewer = find_neeview() if self.settings.first else ''
        if self.found_viewer:
            self.settings.update(viewer=self.found_viewer)
        self.store = Store(data)
        self.books = []
        self.shelves = []           # 開いている本棚の棚
        self.all_shelves = None     # すべての本棚の棚。すべてから検索するときに作る
        self.pairs = []
        self.scanned = False        # 起動後に一度でも走査を終えたか
        self.removed = set()        # 走査を待たずに一覧から外した本
        self.duplicates = None
        self.rescan_wanted = False
        self.batch_total = self.batch_done = 0
        self.jobs = CoverJobs(self.store)
        self.jobs.finished_one.connect(self._cover_done)
        self.inside_jobs = InsideJobs(self.store)
        self.inside_jobs.finished_one.connect(self._inside_done)
        self.novels = NovelJobs(os.path.join(data, 'novels'))
        self.novels.done.connect(self._novel_done)
        self.novel_wanted = None    # 変換が終わったら開く小説の path
        self.novel_checks = {}      # {(path, 更新日時): 本文が文字の epub か}
        self.split_timer = QTimer(self, singleShot=True, interval=1500)     # 続けて見つかったら、まとめて並べ直す
        self.split_timer.timeout.connect(self.rescan)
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
        self.view.text_scale = self._text_size() / 100
        self.view.collapse_toggled.connect(self._toggle_collapse)
        self.view.shelf_menu.connect(self._shelf_menu)
        self.view.open_book.connect(self.open_book)
        self.view.book_menu.connect(self._book_menu)
        self.view.book_dropped.connect(self._drop_book)
        self.view.visible_changed.connect(self.jobs.set_urgent)
        self.view.thumb_missing.connect(self._thumb_missing)

        bar = QWidget(objectName='bar')
        top = QHBoxLayout(bar)
        top.setContentsMargins(12, 8, 12, 8)
        self.search = QLineEdit(clearButtonEnabled=True)
        self.search.setMaximumWidth(280)
        self.search.setMinimumWidth(170)
        self.search_timer = QTimer(self, singleShot=True, interval=150)
        self.search_timer.timeout.connect(self._apply_filter)
        self.search.textChanged.connect(lambda: self.search_timer.start())
        top.addWidget(self.search, 6)
        self.search_all = QCheckBox('すべての本棚', checked=self.settings['search_all'])
        self.search_all.setToolTip('開いている本棚だけでなく、すべての本棚から探します')
        self.search_all.toggled.connect(self._search_all_changed)
        top.addWidget(self.search_all)
        self.search_memo = QCheckBox('メモも検索', checked=self.settings['search_memo'])
        self.search_memo.setToolTip('巻ごとに書いたメモの言葉でも探します')
        self.search_memo.toggled.connect(lambda on: (self.settings.update(search_memo=on), self._apply_filter()))
        top.addWidget(self.search_memo)
        self.exact_tag = None       # 一覧から選んだタグ。「百合」で「百合姫」まで出ないように、全体が同じものだけを探す
        self.search.textEdited.connect(lambda: setattr(self, 'exact_tag', None))
        self.by_tag = QCheckBox('タグで検索')
        self.by_tag.setToolTip('本に付けたタグだけを探します。空白で区切ると、すべてのタグが付いた本に絞れます')
        self.by_tag.toggled.connect(self._tag_mode_changed)
        top.addWidget(self.by_tag)
        self.publisher = QComboBox()
        self.publisher.setMinimumWidth(130)
        self.publisher.setToolTip('epub に書かれた出版社か、棚の見出しの右クリックで入力した出版社で絞り込みます')
        self.publisher.currentIndexChanged.connect(lambda: self._apply_filter())
        top.addWidget(self.publisher)
        second = QHBoxLayout()
        second.setContentsMargins(12, 0, 12, 0)
        self.tabs = TabBar(drawBase=False, expanding=False)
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
        self.tag_button = QToolButton(text='タグ', objectName='index')
        self.tag_button.setToolTip('タグの一覧から選んで、その本だけを表示')
        self.tag_button.clicked.connect(self._pick_tag)
        second.addWidget(self.tag_button)
        second.addSpacing(10)
        self.favorite_button = QPushButton('♥ お気に入り', checkable=True)
        self.favorite_button.setToolTip('お気に入りにした本だけを表示します。本の右クリックで追加できます')
        self.favorite_button.toggled.connect(lambda: self._apply_filter())
        second.addWidget(self.favorite_button)
        self.rating = QComboBox()
        for text, value in RATINGS:
            self.rating.addItem(text, value)
        self.rating.setToolTip('付けた評価で絞り込みます')
        self.rating.currentIndexChanged.connect(lambda: self._apply_filter())
        second.addWidget(self.rating)
        self.read_filter = QComboBox()
        for text, value in READS:
            self.read_filter.addItem(text, value)
        self.read_filter.setToolTip('未読の本・新着の本・既読の本だけに絞り込みます。'
                                    'ビューワーで開いた本は既読になります (右クリックで切り替え)')
        self.read_filter.currentIndexChanged.connect(lambda: self._apply_filter())
        second.addWidget(self.read_filter)
        self.sort = QComboBox()
        for text, value in SORTS:
            self.sort.addItem(text, value)
        self.sort.setCurrentIndex(max(0, self.sort.findData(self.settings['sort'])))
        self.sort.setToolTip('追加日順: 新しく加わった本のある作品から並べます')
        self.sort.currentIndexChanged.connect(lambda: (self.settings.update(sort=self.sort.currentData()),
                                                       self._apply_filter()))
        second.addWidget(self.sort)
        second.addSpacing(10)
        second.addWidget(QLabel('文字'))
        self.text_slider = QSlider(Qt.Horizontal, minimum=TEXT_SIZES[0] // 10, maximum=TEXT_SIZES[1] // 10,
                                   value=round(self._text_size() / 10), pageStep=1)
        self.text_slider.setFixedWidth(80)
        self.text_slider.setToolTip('棚の見出しと、棚板の巻数・題名の文字の大きさ。本棚ごとに覚えます')
        self.text_slider.valueChanged.connect(self._text_size_changed)
        second.addWidget(self.text_slider)
        top.addStretch(1)
        top.addWidget(QLabel('表紙'))
        self.size_slider = QSlider(Qt.Horizontal, minimum=80, maximum=240, value=self.view.cover_w)
        self.size_slider.setFixedWidth(90)
        self.size_slider.setToolTip('表紙の大きさ')
        self.size_slider.valueChanged.connect(self.view.set_cover_width)
        top.addWidget(self.size_slider)
        self.lines_label = QLabel()
        self.lines_label.setFixedWidth(68)
        self.lines_slider = QSlider(Qt.Horizontal, minimum=1, maximum=MAX_LINES + 1,
                                    value=self.view.lines or MAX_LINES + 1)
        self.lines_slider.setFixedWidth(80)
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
        QShortcut(QKeySequence('Escape'), self, self._escape)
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
        self.view.new_days = max(0, self.settings['new_days'])
        self.view.speed = max(0.5, min(self.settings['scroll_speed'], 5.0))

    def _text_size(self, page_id=None):
        size = self.settings['text_sizes'].get(str(page_id or self.settings['page']), 100)
        return max(TEXT_SIZES[0], min(size if isinstance(size, int) else 100, TEXT_SIZES[1]))

    def _text_size_changed(self, value):
        sizes = dict(self.settings['text_sizes'])
        sizes[str(self._page()['id'])] = value * 10
        if value * 10 == 100:
            sizes.pop(str(self._page()['id']))
        self.settings.update(text_sizes=sizes)
        self.text_slider.setToolTip('棚の見出しと、棚板の巻数・題名の文字の大きさ (%d%%)。本棚ごとに覚えます' % (value * 10))
        self.view.set_text_scale(value / 10)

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
        with QSignalBlocker(self.search), QSignalBlocker(self.publisher), QSignalBlocker(self.by_tag):
            self.search.clear()
            self.by_tag.setChecked(False)
            self.publisher.setCurrentIndex(0)
        with QSignalBlocker(self.text_slider):
            self.text_slider.setValue(round(self._text_size() / 10))
        self.view.text_scale = self._text_size() / 100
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

    def _build_shelves(self, page):
        books = [b for b in self.books if b.page == page['id']]
        credits = self.settings['publishers'], self.settings['authors']
        if page['single']:
            return build_single_shelves(books, page, *credits, self.settings['orders'], self.store.details,
                                        self.store.moves, [names for i, names in self.settings['made'] if i == page['id']],
                                        self.settings['renames'])
        return build_shelves(books, *credits, self.settings['orders'],
                             {k: v for k, v in self.settings['children'].items() if k.startswith('%d/' % page['id'])},
                             self.store.places)

    def _show_page(self):
        self.shelves, self.all_shelves = self._build_shelves(self._page()), None
        self.search_all.setVisible(len(self.settings['pages']) > 1)
        self._show_scope()
        self._apply_filter()
        self._update_status()
        if self.duplicates:
            self.duplicates.refresh()

    # ---- 検索する範囲 ----
    def _wide(self):
        """すべての本棚から探すことになっているか。"""
        return self.search_all.isChecked() and len(self.settings['pages']) > 1

    def _scope(self):
        """探す棚。"""
        if not self._wide():
            return self.shelves
        if self.all_shelves is None:
            self.all_shelves = [s for p in self.settings['pages']
                                for s in (self.shelves if p is self._page() else self._build_shelves(p))]
        return self.all_shelves

    def _show_scope(self):
        """タグと出版社の選択肢を、探す範囲に合わせる。"""
        self._show_placeholder()
        self._fill_publishers()

    def _search_all_changed(self, on):
        self.settings.update(search_all=on)
        self._show_scope()
        self._apply_filter()

    def _is_foreign(self, shelf):
        return shelf.page_id != self._page()['id']

    def _show_in_page(self, shelf, book=None):
        """検索で見つけた棚を、その棚のある本棚で表示する。"""
        index = next(i for i, p in enumerate(self.settings['pages']) if p['id'] == shelf.page_id)
        self.tabs.setCurrentIndex(index)
        self.view.reveal_shelf(shelf.key)
        if book:
            self.view.select_book(book.path)
        self.view.setFocus()

    def _show_placeholder(self):
        single = self._page()['single']
        self.search.setPlaceholderText('タグで検索 (Ctrl+F)' if self.by_tag.isChecked() else
                                       'すべての本棚から検索 (Ctrl+F)' if self._wide() else
                                       '作品名・作者・サークルで検索 (Ctrl+F)' if single else
                                       '作品名・巻名・作者で検索 (Ctrl+F)')

    def _tag_mode_changed(self):
        self.exact_tag = None
        self._show_placeholder()
        self._apply_filter()

    def _pick_tag(self):
        from details_dialog import TagPanel
        panel = TagPanel(self, self.store.tag_counts([b for s in self._scope() for b in s.books]))
        corner = self.tag_button.mapToGlobal(self.tag_button.rect().bottomRight())
        panel.move(max(self.mapToGlobal(self.rect().topLeft()).x(), corner.x() - panel.width()), corner.y() + 2)
        if panel.exec():
            self.by_tag.setChecked(True)
            self.search.setText(panel.tag)
            self.exact_tag = panel.tag
            self._apply_filter()
        panel.deleteLater()

    def _escape(self):
        if self.view.cancel_drag() or self.view.clear_selection():
            return
        self.search.clear()
        self.by_tag.setChecked(False)
        self.publisher.setCurrentIndex(0)
        self.favorite_button.setChecked(False)
        self.rating.setCurrentIndex(0)
        self.read_filter.setCurrentIndex(0)
        self.view.setFocus()

    def _has_tags(self, book, words):
        tags = self.store.tags.get(book.path, ())
        if self.exact_tag:
            return self.exact_tag in tags
        return all(any(w in fold(t) for t in tags) for w in words)

    def _fill_publishers(self):
        counts, owner = {}, ''
        for s in self._scope():
            set_credits(s, self.settings['publishers'], self.settings['authors'])
            owner = owner if s.child else s.publisher       # 子棚の作品の出版社
            if s.publisher and not (s.child and s.publisher == owner):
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

    def _filtering_marks(self):
        return (self.favorite_button.isChecked() or self.rating.currentData() is not None
                or self.read_filter.currentData() is not None)

    def _marked(self, book):
        """お気に入り・評価・既読の絞り込みに当てはまるか。"""
        if self.favorite_button.isChecked() and book.path not in self.store.favorites:
            return False
        reading = self.read_filter.currentData()
        if reading == 'new' and not self.store.is_new(book, self.view.new_days) or \
                reading == 'unread' and self.store.is_read(book) or reading == 'read' and not self.store.is_read(book):
            return False
        rating = self.rating.currentData()
        have = self.store.ratings.get(book.path, 0)
        return rating is None or (have == 0 if rating == 0 else have >= rating)

    def _apply_filter(self):
        words = fold(self.search.text()).split()
        publisher = self.publisher.currentData()
        marks = self._filtering_marks()
        wide = self._wide() and bool(words or publisher or marks)     # 何も探していなければ、開いている本棚を出す
        scope = self._scope() if wide else self.shelves
        owners = {s.key for s in scope if s.publisher == publisher}      # 子棚は、元の作品の出版社でも探せる
        shelves = [s for s in scope if not publisher or s.publisher == publisher or s.child and s.parent_key in owners]
        if marks:
            shelves = [s.with_books(hits) for s in shelves for hits in ([b for b in s.books if self._marked(b)],) if hits]
        if words:
            found, shelves, by_tag = shelves, [], self.by_tag.isChecked()
            memos = self.store.memos if self.search_memo.isChecked() and not by_tag else {}
            for s in found:
                if not by_tag and all(w in s.search for w in words):
                    shelves.append(s)
                    continue
                hits = [b for b in s.books if (self._has_tags(b, words) if by_tag else
                                               all(w in text for text in (s.search_text(b) + ' ' + fold(memos.get(b.path, '')),)
                                                   for w in words))]
                if hits:
                    shelves.append(s.with_books(hits))
        if self.sort.currentData() == 'added':
            shelves = by_added(shelves)
        # 別の本棚の棚が混じるので、引っぱって動かせるのは1つの本棚を見ているときだけ
        self.view.movable = not wide
        self.view.page_names = {p['id']: p['name'] for p in self.settings['pages']} if wide else {}
        self.view.set_shelves(with_headings(shelves))
        present = {s.group for s in shelves}
        for i, button in enumerate(self.index_buttons):
            button.setEnabled(i in present)
        if shelves:
            self.stack.setCurrentIndex(0)
            return
        page = self._page()
        if scope:
            text, button = '条件に当てはまる本はありません。', False
            if marks:
                text += '\n「♥ お気に入り」・評価・既読の絞り込みを外すと、すべての本が出ます (Esc)。'
        elif self.scanner.running():
            text, button = '本を探しています…', False
        elif page['roots'] or page['works']:
            text, button = '登録したフォルダに本が見つかりませんでした。\n別のフォルダを追加するか、設定を確認してください。', True
        else:
            text, button = '「%s」の本棚に並べるフォルダを選んでください。作品ごとに棚へ並べます。\n' \
                           'フォルダをこの画面に落としても追加できます。' % page['name'], True
            if len(self.settings['pages']) > 1:
                text += '\n作品を1つずつ移すときは、元の本棚で棚の見出しを右クリックします。'
            if self.found_viewer and self.settings['viewer'] == self.found_viewer:
                text += '\n\nインストールされている NeeView が見つかったので、本は NeeView で開きます(「設定」→「ビューワー」で変更可)。'
        self.empty_text.setText(text)
        self.empty_button.setVisible(button)
        self.stack.setCurrentIndex(1)

    def _update_status(self):
        failed = sum(b.state == FAILED for b in self.books)
        self.failed_button.setText('表紙を読めない本 %d冊' % failed)
        self.failed_button.setVisible(failed > 0)
        if self.scanner.running():
            return
        if self.novel_wanted:
            self.progress.setRange(0, 0)
            self.progress.show()
            self.message.setText('小説を縦書きのページに変換しています… 終わると NeeView で開きます (初回だけ数秒)')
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
            self.message.setText('%d%s  %d冊' % (sum(not s.child for s in self.shelves), unit, count) if count else '')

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
            self.inside_jobs.set_books([b for b in books if self.store.needs_look(b)])
            hidden = sum(p[3] == self._page()['id'] for p in pairs)
            if hidden and self.batch_done >= self.batch_total:
                self.message.setText(self.message.text() + '  (展開済みの書庫 %d冊は非表示)' % hidden)
        if self.rescan_wanted:
            self.rescan_wanted = False
            self.rescan()

    def _inside_done(self, book):
        if self.store.insides.get(os.path.normcase(book.path), (0, 0, ()))[2]:      # 何巻も入っていた
            self.split_timer.start()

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
        if not os.path.exists(book.file):
            QMessageBox.warning(self, APP_NAME, '本が見つかりません。移動または削除された可能性があります。\n'
                                '「再読み込み」で一覧を更新できます。\n\n' + book.file)
            return
        exe = self.settings['viewer']
        try:
            if exe and not os.path.exists(exe):
                raise FileNotFoundError('設定したビューワーがありません: ' + exe)
            # 書庫の中の1巻だけを開けるのは NeeView だけ。ほかのビューワーには書庫ごと渡す
            neeview = os.path.basename(exe).lower() == 'neeview.exe'
            whole = book.kind == 'part' and not neeview
            path = book.file if whole else book.path
            self.novel_wanted = None
            if neeview and self.settings['novel_pages'] and self._is_novel(book):
                import novel
                path = novel.cached(self.novels.folder, book.path, self.settings['novel_size'])
                if path is None:
                    self.novel_wanted = book.path
                    self.novels.start(book, self.settings['novel_size'])
                    self._update_status()
                    return
            launch(exe, self.settings['viewer_args'], path, self.settings['reuse_neeview'])
            self._opened(book)
            self.message.setText('開きました: ' + book.title + (
                '  (1つの書庫に何巻も入っているため、書庫の最初から開きます)' if whole else ''))
        except OSError as e:
            QMessageBox.warning(self, APP_NAME, '本を開けませんでした。「設定」でビューワーを確認してください。\n\n%s' % e)

    def _opened(self, book):
        """ビューワーで開いた本を既読にする (設定で切れる)。新着の印もこれで消える。"""
        if not self.settings['auto_read']:
            return
        self.store.set_read(book, True)
        if self.read_filter.currentData() in ('unread', 'new'):
            self._apply_filter()
        self.view.viewport().update()

    def _is_novel(self, book):
        if book.kind != 'archive' or not book.path.lower().endswith('.epub'):
            return False
        key = book.path, os.path.getmtime(book.path)
        if key not in self.novel_checks:
            import novel
            self.novel_checks[key] = novel.is_novel(book.path)
        return self.novel_checks[key]

    def _novel_done(self, book, pdf, error):
        self.novels.waiting.discard(book.path)
        wanted, self.novel_wanted = self.novel_wanted == book.path, None if self.novel_wanted == book.path else self.novel_wanted
        self._update_status()
        if not wanted:      # 待つ間に別の本を開いた
            return
        if not error:
            try:
                launch(self.settings['viewer'], self.settings['viewer_args'], pdf, self.settings['reuse_neeview'])
                self._opened(book)
                self.message.setText('開きました: ' + book.title)
                return
            except OSError as e:
                error = str(e)
        QMessageBox.warning(self, APP_NAME, '「%s」を縦書きのページに変換できませんでした。\n%s\n\n'
                            '「設定」→「ビューワー」で変換をやめると、そのまま開きます。' % (book.title, error))

    def _book_menu(self, book, pos):
        picked = self.view.selected_books()
        if picked:
            self._many_menu(picked, pos)
            return
        menu = QMenu(self)
        home = next((s for s in self._scope() if book in s.books), None)
        foreign = home is not None and self._is_foreign(home)
        shelf = home.books if home else [book]
        if home:
            menu.addAction('作品の情報とタグを編集…' if home.single else 'メモ・タグ・評価を編集…',
                           lambda: self._edit_details(home, book))
        favorite = book.path in self.store.favorites
        menu.addAction('お気に入りから外す' if favorite else '♥ お気に入りに追加',
                       lambda: self._set_marks([book], favorite=not favorite))
        self._rating_menu(menu, [book])
        read = self.store.is_read(book)
        menu.addAction('未読に戻す' if read else '✓ 既読にする', lambda: self._set_read([book], not read))
        menu.addAction('開く', lambda: self.open_book(book))
        if foreign:
            self._add_jump(menu, home, book)
        menu.addAction('エクスプローラーで表示',
                       lambda: subprocess.Popen('explorer /select,"%s"' % book.file))
        menu.addAction('場所をコピー', lambda: QGuiApplication.clipboard().setText(book.file))
        menu.addSeparator()
        menu.addAction('表紙の画像を選ぶ…', lambda: self._choose_cover(book)).setEnabled(book.kind != 'pdf')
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
        if foreign:         # 棚の移動や並び替えは、その本棚を開いてから
            menu.exec(pos)
            return
        menu.addSeparator()
        if home:
            menu.addAction('別の棚へ移す…', lambda: self._choose_shelf(home, book))
            if book.path in (self.store.moves if home.single else self.store.places):
                menu.addAction('実際のフォルダの棚へ戻す', lambda: self._restore_book(book))
            folder = os.path.dirname(book.file)
            if not home.single and self._can_split(book, folder):
                menu.addAction('フォルダ「%s」を子棚にする' % os.path.basename(folder).replace('&', '&&'),
                               lambda: self._folder_to_child(book, folder))
            if home.titled:
                menu.addAction('この棚の本を並び替え…', lambda: self._order_books(home))
        menu.addAction('この本を表示しない', lambda: self._exclude([book.path], book.title))
        menu.exec(pos)

    def _rating_menu(self, menu, books):
        sub = menu.addMenu('評価')
        now = {self.store.ratings.get(b.path, 0) for b in books}
        for n in (5, 4, 3, 2, 1, 0):
            action = sub.addAction('★' * n + '☆' * (5 - n) if n else '評価なし',
                                   lambda n=n: self._set_marks(books, rating=n))
            action.setCheckable(True)
            action.setChecked(now == {n})

    def _set_marks(self, books, rating=None, favorite=None):
        """評価とお気に入りを変える。None の項目は変えない。"""
        for b in books:
            if rating is not None:
                self.store.set_rating(b, rating)
            if favorite is not None:
                self.store.set_favorite(b, favorite)
        if self._filtering_marks():
            self._apply_filter()        # 絞り込みから外れた本を消す
        self.view.viewport().update()
        what = ('お気に入りに追加しました' if favorite else 'お気に入りから外しました') if favorite is not None else \
            ('評価を ★%d にしました' % rating if rating else '評価を外しました')
        self.message.setText('%s: %s' % (what, books[0].title if len(books) == 1 else '%d冊' % len(books)))

    def _set_read(self, books, on):
        for b in books:
            self.store.set_read(b, on)
        if self.read_filter.currentData() is not None:
            self._apply_filter()
        self.view.viewport().update()
        self.message.setText('%s: %s' % ('既読にしました' if on else '未読に戻しました',
                                         books[0].title if len(books) == 1 else '%d冊' % len(books)))

    def _many_menu(self, books, pos):
        """何冊か選んで右クリックしたとき。"""
        menu = QMenu(self)
        title = menu.addAction('%d冊を選んでいます' % len(books))
        title.setEnabled(False)
        menu.addAction('まとめて情報とタグを編集…', lambda: self._edit_many(books))
        menu.addAction('♥ お気に入りに追加', lambda: self._set_marks(books, favorite=True))
        menu.addAction('お気に入りから外す', lambda: self._set_marks(books, favorite=False))
        self._rating_menu(menu, books)
        menu.addAction('✓ 既読にする', lambda: self._set_read(books, True))
        menu.addAction('未読に戻す', lambda: self._set_read(books, False))
        menu.addSeparator()
        menu.addAction('選ぶのをやめる (Esc)', self.view.clear_selection)
        menu.exec(pos)

    def _edit_many(self, books):
        from details_dialog import BulkDialog
        homes = {b.path: s for s in self._scope() for b in s.books}
        single = [b for b in books if b.path in homes and homes[b.path].single]
        names = {k: [homes[b.path].info(b)[k] for b in single] for k in ('author', 'circle')} if single else {}
        dialog = BulkDialog(self, len(books), names, self.store.tag_counts(books), self.store.tag_counts())
        if dialog.exec():
            for b in books:
                tags = self.store.tags.get(b.path, [])
                self.store.set_tags(b, [t for t in tags if t not in dialog.remove] +
                                    [t for t in dialog.add if t not in tags])
            for b in single:
                auto = auto_details(b)
                values = {**self.store.details.get(b.path, {}), **dialog.values}
                self.store.set_details(b, {k: v for k, v in values.items() if v != auto[k] and (v or k != 'title')})
            if dialog.rating is not None or dialog.favorite_on is not None:
                self._set_marks(books, dialog.rating, dialog.favorite_on)
            self._show_page()
            self.message.setText('%d冊をまとめて編集しました' % len(books))
        dialog.deleteLater()

    def _add_jump(self, menu, shelf, book=None):
        name = next(p['name'] for p in self.settings['pages'] if p['id'] == shelf.page_id)
        menu.addAction('「%s」の本棚で表示' % name.replace('&', '&&'), lambda: self._show_in_page(shelf, book))

    # ---- 棚ごとの操作 ----
    def _shelf_menu(self, shelf, pos):
        menu = QMenu(self)
        if self._is_foreign(shelf):
            self._add_jump(menu, shelf)
            menu.addAction('開く' if shelf.key in self.view.collapsed else '最小化する',
                           lambda: self._toggle_collapse(shelf))
            menu.exec(pos)
            return
        if shelf.heading and not self._page()['single']:
            shelf = self._full(shelf)       # 本がすべて子棚にある作品の見出し
        menu.addAction('開く' if shelf.key in self.view.collapsed else '最小化する',
                       lambda: self._toggle_collapse(shelf))
        menu.addAction('すべて最小化する', lambda: self._collapse_all(True))
        menu.addAction('すべて開く', lambda: self._collapse_all(False))
        shown = next((s for s in self.view.shelves if s.key == shelf.key), None)
        if shown is not None and shown.books:
            menu.addAction('この棚の本をすべて選ぶ', lambda: self.view.select_all(shown))
        if shelf.single or shelf.heading:
            menu.addSeparator()
            middle = shelf.names[:2] if len(shelf.names) > 1 else None       # この子棚か、この孫棚のある子棚
            if self._full(shelf).books:
                menu.addAction('この棚の本を並び替え…', lambda: self._order_books(shelf))
            if middle and any(s.above_key == (shelf.above_key or shelf.key) for s in self.shelves):
                menu.addAction('「%s」の中の孫棚を並び替え…' % middle[1][1].replace('&', '&&'),
                               lambda: self._order_subs(shelf))
            if shelf.heading or shelf.parent:
                menu.addAction('「%s」の中の棚を並び替え…' % (shelf.parent or shelf.name).replace('&', '&&'),
                               lambda: self._order_children(shelf))
            if shelf.heading or not shelf.parent:
                menu.addAction('この本棚の親棚を並び替え…', self._order_parents)
            menu.addSeparator()
            if shelf.names:
                menu.addAction('「%s」の中に子棚を作る…' % shelf.names[0][1].replace('&', '&&'),
                               lambda: self._make_shelf('子棚', shelf.names[:1]))
            if middle:
                menu.addAction('「%s」の中に孫棚を作る…' % middle[1][1].replace('&', '&&'),
                               lambda: self._make_shelf('孫棚', middle))
            menu.addAction('親棚を作る…', lambda: self._make_shelf('親棚', []))
            if shelf.names and (shelf.heading or not shelf.parent or len(shelf.names) > 1):     # 「分類なし」以外
                menu.addAction('%sの名前を変える…' % self._kind(shelf.names),
                               lambda: self._rename_shelf(shelf))
                if any(k in self.settings['renames'] for k in self._folder_names_of(shelf)):
                    menu.addAction('フォルダの名前に戻す', lambda: self._reset_name(shelf))
            if self._is_made(shelf) and not shelf.heading:
                menu.addAction('この棚をなくす…', lambda: self._remove_shelf(shelf))
        else:
            menu.addSeparator()
            if shelf.child:
                menu.addAction('この棚の本を並び替え…', lambda: self._order_books(shelf))
            if any(s.parent_key == (shelf.parent_key or shelf.key) for s in self.shelves):
                menu.addAction('「%s」の中の子棚を並び替え…' % (shelf.parent or shelf.name).replace('&', '&&'),
                               lambda: self._order_children(shelf))
            menu.addAction('「%s」の中に子棚を作る…' % (shelf.parent or shelf.name).replace('&', '&&'),
                           lambda: self._make_child(shelf))
            if shelf.child:
                menu.addAction('子棚の名前を変える…', lambda: self._rename_child(shelf))
                menu.addAction('この棚をなくす…', lambda: self._remove_child(shelf))
            menu.addSeparator()
        if not shelf.heading:
            self._shelf_details(menu, shelf)
        if not self._places(shelf):     # 作ったばかりの空の棚
            menu.exec(pos)
            return
        menu.addSeparator()
        if not shelf.child:         # 子棚は、作品ごと移す
            move = menu.addMenu('別の本棚へ移す')
            for p in self.settings['pages']:
                if p is not self._page():
                    move.addAction(p['name'], lambda p=p: self._move_shelf(shelf, p['id']))
            move.addAction('新しい本棚…', lambda: self._move_shelf(shelf, None))
        menu.addAction('この作品を表示しない' if not shelf.titled and not shelf.heading else 'この棚を表示しない',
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

    # ---- 通常の本棚の子棚 ----
    def _add_child(self, key, name, folder=None):
        """子棚を作り、その番号を返す。同じ名前の子棚があれば、それを使う。"""
        children = copy.deepcopy(self.settings['children'])
        main = next(s for s in self.shelves if s.key == key)
        shelves = children.setdefault(key, {'name': main.name, 'kana': main.kana, 'shelves': []})['shelves']
        child = next((c for c in shelves if fold(c['name']) == fold(name)), None)
        if child is None:
            # 番号は全体で重ならないようにし、作品を別の本棚へ移しても変えずに済ませる
            used = [int(c['id']) for w in children.values() for c in w['shelves']]
            child = {'id': str(max(used, default=0) + 1), 'name': name, 'folders': []}
            shelves.append(child)
        if folder:
            child['folders'].append(folder)
        self.settings.update(children=children)
        return child['id']

    def _make_child(self, shelf):
        from move_dialog import ask_shelf_name
        names = ask_shelf_name(self, '子棚', shelf.names[:1])
        if names:
            key = shelf.names[0][0]
            child_id = self._add_child(key, names[1][1])
            self._show_page()
            self.view.reveal_shelf(child_key(key, child_id))

    def _can_split(self, book, folder):
        """本のフォルダを子棚にできるか。作品フォルダの中の、まだ子棚にしていないフォルダだけ。"""
        done = [f for c in self.settings['children'].get(book.series_key, {}).get('shelves', ()) for f in c['folders']]
        return bool(book.folder) and is_under(folder, book.folder) and \
            os.path.normcase(folder) not in map(os.path.normcase, done)

    def _folder_to_child(self, book, folder):
        key, name = book.series_key, split_tag(os.path.basename(folder))[1]
        child_id = self._add_child(key, name, folder)
        for b in self.books:        # 1冊ずつ移してあった本も、フォルダに合わせる
            if b.series_key == key and is_under(b.path, folder) and self.store.places.get(b.path, [''])[0] == key:
                self.store.set_place(b.path, None)
        self._show_page()
        self.view.reveal_shelf(child_key(key, child_id))
        self.message.setText('子棚「%s」を作りました。このフォルダに後から増えた本も入ります' % name)

    def _edit_child(self, shelf, change):
        """change(子棚の一覧, その子棚) で子棚の設定を書き換える。"""
        children = copy.deepcopy(self.settings['children'])
        (key, _), (child_id, _) = shelf.names
        shelves = children[key]['shelves']
        change(shelves, next(c for c in shelves if c['id'] == child_id))
        self.settings.update(children={k: w for k, w in children.items() if w['shelves']})
        self._show_page()

    def _rename_child(self, shelf):
        from move_dialog import ask_shelf_name
        names = ask_shelf_name(self, '子棚', shelf.names[:1], shelf.name)
        if not names or names[1][1] == shelf.name:
            return
        name = names[1][1]
        if any(s.parent_key == shelf.parent_key and s.key != shelf.key and fold(s.name) == fold(name) for s in self.shelves):
            QMessageBox.information(self, APP_NAME, '「%s」という子棚はすでにあります。別の名前にしてください。' % name)
            return
        self._edit_child(shelf, lambda shelves, child: child.update(name=name))

    def _remove_child(self, shelf):
        count = len(self._full(shelf).books)
        if count and not confirm(self, '「%s」の棚をなくしますか?\n中の %d冊は、実際のフォルダの棚へ戻ります。'
                                 'ファイルは消えません。' % (shelf.name, count), '棚をなくす'):
            return
        place = [n[0] for n in shelf.names]
        for path in [p for p, to in self.store.places.items() if to == place]:
            self.store.set_place(path, None)
        self.settings.update(orders={k: v for k, v in self.settings['orders'].items() if k != shelf.key})
        self._edit_child(shelf, lambda shelves, child: shelves.remove(child))

    def _carry_children(self, old, new):
        """作品を別の本棚へ移すとき、子棚と、その作品へ移した本も連れて行く。"""
        children = copy.deepcopy(self.settings['children'])
        work = children.pop(old, None)
        if work:
            children.setdefault(new, {**work, 'shelves': []})['shelves'] += work['shelves']
        for path in [p for p, to in self.store.places.items() if to[0] == old]:
            self.store.set_place(path, [new, self.store.places[path][1]])

        def swap(key):
            return new + key[len(old):] if key == old or key.startswith(old + '//') else key
        self.settings.update(children=children, orders={swap(k): [swap(x) for x in v]
                                                        for k, v in self.settings['orders'].items()})
        self.view.shelf_lines = {swap(k): v for k, v in self.view.shelf_lines.items()}
        self.view.collapsed = {swap(k) for k in self.view.collapsed}

    # ---- 同人誌モードの操作 ----
    def _edit_details(self, shelf, book):
        from details_dialog import DetailsDialog
        auto = auto_details(book)
        dialog = DetailsDialog(self, book.title, shelf.info(book) if shelf.single else None, auto,
                               self.store.tags.get(book.path, []), self.store.tag_counts(),
                               self.store.ratings.get(book.path, 0), book.path in self.store.favorites,
                               self.store.memos.get(book.path, ''))
        if dialog.exec():
            if shelf.single:
                # 作者名とサークル名は空にもできる。作品名を空にしたら自動のものに戻す
                self.store.set_details(book, {k: v for k, v in dialog.values.items() if v != auto[k] and (v or k != 'title')})
            self.store.set_tags(book, dialog.tags)
            self.store.set_rating(book, dialog.rating)
            self.store.set_favorite(book, dialog.favorite_on)
            self.store.set_memo(book, dialog.memo_text)
            self._show_page()
        dialog.deleteLater()

    def _full(self, shelf):
        """検索で絞られていても、本がすべてそろった棚。"""
        return next((s for s in self.shelves if s.key == shelf.key), shelf)

    def _move_book(self, book, names):
        """本を出す棚だけを変える。ファイルは動かさない。names: None なら実際のフォルダどおり。"""
        page = self._page()
        if not page['single']:
            place = [names[0][0], names[1][0] if len(names) > 1 else ''] if names else None
            self.store.set_place(book.path, None if place == folder_place(book, self.settings['children']) else place)
            return
        if names is not None:
            real = renamed(page['id'], folder_names(book, page_bases(page))[0], self.settings['renames'])
            if shelf_key(page['id'], names) == shelf_key(page['id'], real):
                names = None
        self.store.set_move(book, names)

    def _drop_book(self, book, shelf, before, after):
        """長押しで動かした本を落とした。before, after: 落とした位置の次と前の本。見出しに落としたら両方 None"""
        home = next((s for s in self.shelves if book in s.books), None)
        if home is None:
            return
        key = shelf_key(self._page()['id'], shelf.names)[0] if home.single else shelf.key
        if key != home.key:
            self._move_book(book, shelf.names)
        books = self._full(shelf).books
        if before or after:
            order = [b for b in books if b is not book]
            if before is book or after is book:     # 元の位置
                return
            at = order.index(before) if before else order.index(after) + 1
            order.insert(at, book)
            self.settings.update(orders={**self.settings['orders'], key: order_ids(order)})
        elif key == home.key:
            return
        self._show_page()
        if key != home.key:
            self._tell_moved(book, shelf.names)

    def _tell_moved(self, book, names):
        where = ' › '.join(n[1] for n in names) or UNSORTED
        self.message.setText('「%s」へ移しました: %s  (ファイルは動いていません)' % (where, book.title))

    def _choose_shelf(self, home, book):
        from move_dialog import MoveDialog
        dialog = MoveDialog(self, home.label(book) if home.single else book.title, self.shelves, home.names, home.single)
        if dialog.exec():
            if dialog.created and home.single:
                self._add_made(dialog.names)
            elif dialog.created:
                dialog.names[1] = self._add_child(dialog.names[0][0], dialog.names[1][1]), dialog.names[1][1]
            self._move_book(book, dialog.names)
            self._show_page()
            self._tell_moved(book, dialog.names)
        dialog.deleteLater()

    def _restore_book(self, book):
        self._move_book(book, None)
        self._show_page()
        self.message.setText('実際のフォルダの棚へ戻しました: ' + book.title)

    def _add_made(self, names):
        entry = [self._page()['id'], [list(n) for n in names]]
        if entry not in self.settings['made']:
            self.settings.update(made=self.settings['made'] + [entry])

    @staticmethod
    def _kind(names):
        return ('親棚', '子棚', '孫棚')[len(names) - 1]

    def _family(self, shelf):
        """その棚と、中の棚。見出しなら中の子棚と孫棚、子棚なら孫棚も含める (同人誌モード)。"""
        return [s for s in self.shelves if s.key == shelf.key or s.above_key == shelf.key or
                shelf.heading and s.parent_key == shelf.key]

    def _is_made(self, shelf):
        return [self._page()['id'], [list(n) for n in shelf.names]] in self.settings['made']

    def _make_shelf(self, kind, above):
        from move_dialog import ask_shelf_name
        names = ask_shelf_name(self, kind, above)
        if names:
            self._add_made(names)
            self._show_page()
            key = shelf_key(self._page()['id'], names)[0]
            self.view.reveal_shelf(key)

    def _rename_shelf(self, shelf):
        from move_dialog import ask_shelf_name
        old = [list(n) for n in shelf.names]
        kana, name = old[-1]
        names = ask_shelf_name(self, self._kind(old), old[:-1], ('[%s]' % kana if kana else '') + name)
        if not names or [list(n) for n in names] == old:
            return
        page_id, pick = self._page()['id'], 0 if len(old) > 1 else 1
        key = shelf_key(page_id, names)[pick]
        if key != shelf_key(page_id, old)[pick] and any(key in (s.key, s.parent_key) for s in self.shelves) and \
                not confirm(self, '「%s」の棚はすでにあります。1つの棚にまとめますか?\nファイルは動きません。' % names[-1][1], 'まとめる'):
            return
        self._apply_name(old, names)
        self._show_page()

    def _apply_name(self, old, names):
        page, pick = self._page(), 0 if len(old) > 1 else 1
        renames, change, made = rename_shelf([b for b in self.books if b.page == page['id']], page, old, names,
                                             self.store.moves, self.settings['renames'], self.settings['made'])
        for book, to in change.items():
            self.store.set_move(book, to)
        # 並び順・段数・最小化・出版社と作者は棚の key で覚えているので、新しい key に付け替える
        before, after = shelf_key(page['id'], old)[pick], shelf_key(page['id'], names)[pick]

        def swap(key, before=before, after=after):
            return after + key[len(before):] if key == before or key.startswith(before + '//') else key

        def swap_work(key):
            return swap(key, before.split('/', 1)[1], after.split('/', 1)[1])
        self.settings.update(
            made=made, renames=renames,
            orders={swap(k): [swap(x) for x in v] for k, v in self.settings['orders'].items()},
            # 出版社と作者は別の本棚の同じ名前の棚とも共通なので、前の名前の分も残す
            **{kind: {**{swap_work(k): v for k, v in self.settings[kind].items()}, **self.settings[kind]}
               for kind in ('publishers', 'authors')})
        self.view.shelf_lines = {swap(k): v for k, v in self.view.shelf_lines.items()}
        self.view.collapsed = {swap(k) for k in self.view.collapsed}

    def _folder_names_of(self, shelf):
        """{フォルダの名前による棚の key: その名前}。shelf に並ぶ、実際のフォルダの分。"""
        page, depth = self._page(), len(shelf.names)
        bases, pick, found = page_bases(page), 0 if depth > 1 else 1, {}
        for b in self.books:
            if b.page == page['id']:
                real = folder_names(b, bases)[0]
                shown = renamed(page['id'], real, self.settings['renames'])[:depth]
                if len(shown) == depth and shelf_key(page['id'], shown) == shelf_key(page['id'], shelf.names):
                    found.setdefault(shelf_key(page['id'], real[:depth])[pick], list(real[depth - 1]))
        return found

    def _reset_name(self, shelf):
        """フォルダの名前どおりに戻す。まとめた棚は、また分かれる。"""
        found, old = self._folder_names_of(shelf), [list(n) for n in shelf.names]
        if all(k in self.settings['renames'] for k in found):
            self._apply_name(old, old[:-1] + [next(iter(found.values()))])
        self.settings.update(renames={k: v for k, v in self.settings['renames'].items() if k not in found})
        self._show_page()

    def _remove_shelf(self, shelf):
        books = [b for s in self._family(shelf) for b in s.books if b.path in self.store.moves]
        if books and not confirm(self, '「%s」の棚をなくしますか?\n移してあった %d冊は、実際のフォルダの棚へ戻ります。'
                                 'ファイルは消えません。' % (shelf.name, len(books)), '棚をなくす'):
            return
        for b in books:
            self.store.set_move(b, None)
        page_id, names = self._page()['id'], [list(n) for n in shelf.names]
        self.settings.update(made=[m for m in self.settings['made'] if m[0] != page_id or m[1][:len(names)] != names])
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
        full = self._full(shelf)
        self._order(full.key, full.name, [
            (key, full.label(b), self.store.thumb_path(b) if b.state == READY else None)
            for key, b in zip(order_ids(full.books), full.books)])

    def _order_children(self, shelf):
        parent_key = shelf.parent_key or shelf.key
        self._order(parent_key, shelf.parent or shelf.name, [
            (s.key, '%s  (%d冊)' % (s.name, sum(len(x.books) for x in self._family(s))), None) for s in self.shelves
            if s.parent_key == parent_key and not s.above_key])

    def _order_subs(self, shelf):
        key = shelf.above_key or shelf.key
        self._order(subs_key(key), shelf.above or shelf.name, [
            (s.key, '%s  (%d冊)' % (s.name, len(s.books)), None) for s in self.shelves if s.above_key == key])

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
        full = self._full(shelf)
        family = self._family(shelf)
        if shelf.heading or full.single and len(family) > 1:
            # 親棚か子棚のフォルダごと。ただし、中の本が別の棚へ移されていれば、中の棚ごと
            others = [b.path for s in self.shelves if s not in family for b in s.books]
            places, folders = [x for s in family for x in s.places], set()
            for s in family:
                paths = {b.path for b in s.books} | {b.file for b in s.books}
                for x in s.places:
                    if x not in paths:      # 棚のフォルダ。孫棚から親棚へは2つ上がる
                        for _ in range(len(s.names) - len(shelf.names)):
                            x = os.path.dirname(x)
                        folders.add(x)
                    elif shelf.heading and x not in self.store.moves:
                        folders.add(os.path.dirname(x))
            folders = {f for f in folders if not any(is_under(p, f) for p in others)}
            folders = {f for f in folders if not any(is_under(f, g) for g in folders)}
            return sorted(folders | {x for x in places if not any(is_under(x, f) for f in folders)})
        if full.single:
            return list(full.places)
        family = [s for s in self.shelves if s.key == full.key or s.parent_key == full.key]
        inside = {b.path for s in family for b in s.books}
        # フォルダごと扱うのは、その作品の本が、アプリの中でほかの棚へ移されていないときだけにする
        key = full.parent_key or full.key
        others = [b.path for s in self.shelves for b in s.books if b.series_key == key and b.path not in inside]
        if full.child:
            folders = next(c['folders'] for c in self.settings['children'][key]['shelves'] if child_key(key, c['id']) == full.key)
        else:
            roots = {os.path.normcase(r) for p in self.settings['pages'] for r in p['roots']}
            folders = {b.folder for s in family for b in s.books
                       if b.series_key == key and b.folder and os.path.normcase(b.folder) not in roots}
        folders = [f for f in folders if not any(is_under(p, f) for p in others)]
        outside = {b.file for s in self.shelves if s not in family for b in s.books if b.kind == 'part'}

        def place(b):       # 書庫の中の巻は、すべてこの棚にあれば書庫ごと扱う
            return b.path if b.file in outside else b.file
        return list(dict.fromkeys(next((f for f in folders if b.path == f or is_under(b.path, f)), place(b))
                                  for s in family for b in s.books))

    def _move_shelf(self, shelf, page_id):
        """表示する本棚だけを変える。ファイルは動かさない。"""
        places, source = self._places(shelf), self._page()['id']
        if page_id is None:
            page = self._add_page(show=False)
            if page is None:
                return
            page_id = page['id']
        prefix = [list(n) for n in shelf.names]
        self.settings.update(made=[[page_id if i == source and prefix and names[:len(prefix)] == prefix else i, names]
                                   for i, names in self.settings['made']])
        pages = copy.deepcopy(self.settings['pages'])
        for p in pages:
            if p['id'] == source:
                p['works'] = [w for w in p['works'] if w not in places]
        target = next(p for p in pages if p['id'] == page_id)
        target['excludes'] = [x for x in target['excludes'] if x not in places]
        # 移す先のフォルダに元から入っている作品は、個別に登録しなくても並ぶ
        roots = tuple(os.path.normcase(r).rstrip('\\') + '\\' for r in target['roots'])
        target['works'] += [w for w in places if w not in target['works'] and not os.path.normcase(w).startswith(roots)]
        if not self._page()['single']:
            self._carry_children(shelf.key, '%d/%s' % (page_id, shelf.work_key))
            self.settings.update(pages=pages)
            self.rescan()
            return
        moving = self._family(shelf)
        bases, renames = page_bases(target), dict(self.settings['renames'])
        # 変えた棚の名前も移す。ただし、移す先に元からある同じ名前のフォルダには付けない
        taken = {k for b in self.books if b.page == page_id for k in level_keys(page_id, folder_names(b, bases)[0])}
        for b in (b for s in moving for b in s.books if b.path not in self.store.moves):
            real, to = folder_names(b, page_bases(self._page()))[0], folder_names(b, bases)[0]
            shown = renamed(source, real, self.settings['renames'])
            for i in range(1, min(len(real), len(to)) + 1):     # 子棚は、移した先では親棚になることがある
                depth = len(to) - i + 1
                key = shelf_key(page_id, to[:depth])[0 if depth > 1 else 1]
                if list(shown[-i]) != list(real[-i]) and key not in taken:
                    renames[key] = list(shown[-i])
        self.settings.update(renames=renames)
        if shelf.heading or len(moving) > 1 and len(places) > 1 or any(b.path in places for s in moving for b in s.books):
            # フォルダの一部だけを移すと、移した先で棚が分かれてしまう。今の棚の名前を覚えて、同じ形に並べる
            for s in moving:
                for b in s.books if s.names else ():
                    if b.path not in self.store.moves and \
                            shelf_key(page_id, renamed(page_id, folder_names(b, bases)[0], renames)) != \
                            shelf_key(page_id, s.names):
                        self.store.set_move(b, s.names)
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
        ids = {p['id'] for p in self.settings['pages']}
        self.settings.update(made=[m for m in self.settings['made'] if m[0] in ids],
                             **{kind: {k: v for k, v in self.settings[kind].items() if int(k.split('/')[0]) in ids}
                                for kind in ('renames', 'children')})
        self._apply_operation()
        if self.read_filter.currentData() == 'new':
            self._apply_filter()
        self.view.viewport().update()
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
        self.inside_jobs.close()
        self.novels.close()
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
