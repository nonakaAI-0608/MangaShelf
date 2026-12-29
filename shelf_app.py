"""漫画本棚: シリーズごとに表紙を棚へ並べ、クリックした本をビューワーで開く。"""
import copy
import ctypes
import datetime
import faulthandler
import functools
import os
import re
import subprocess
import sys
import threading
import time
import traceback

from PySide6.QtCore import QObject, QPoint, QPointF, QRect, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QIcon, QKeySequence, QPalette, QShortcut
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout,
                               QLabel, QLineEdit, QListWidget, QMainWindow, QMenu, QMessageBox, QProgressBar,
                               QPushButton, QSizePolicy, QSlider, QStackedWidget, QTabBar, QToolButton,
                               QVBoxLayout, QWidget)

import extract
from cover_jobs import CoverJobs, InsideJobs, NovelJobs
from library import (FAILED, GROUPS, PENDING, READY, UNSORTED, Store, auto_details, build_shelves, build_single_shelves,
                     clean_author, clean_publisher, fold, folder_names, is_under, new_page, order_ids, page_bases, level_keys, rename_shelf,
                     MAX_DEPTH, by_added, by_date, set_released, child_key, folder_place, moved_key, nest_work, renamed, scan, traced, unnest_work,
                     index_dates, index_letters, index_row, show_date, volume_labels, volume_name, without_section,
                     set_credits, shelf_key, split_tag, subs_key, top_key,
                     with_headings)
from drop_guide import DropGuide
from index_bar import IndexButton, IndexList
from settings_dialog import Settings, SettingsDialog, ask_text, confirm
from shelf_view import ALL_LINES, ShelfView
from tasks import TaskBar
from viewer import Follower, find_neeview, find_shown, launch, shown_book

APP_NAME = '漫画本棚'
VERSION = '0.18.0'
MAX_LINES = 10      # 段数スライダーの上限。その1つ右が「すべて」
BASE = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, 'frozen', False) else __file__))

RATINGS = (('評価: すべて', None), ('★5', 5), ('★4 以上', 4), ('★3 以上', 3), ('★2 以上', 2), ('★1 以上', 1),
           ('評価なし', 0))
READS = (('既読: すべて', None), ('未読だけ', 'unread'), ('新着だけ', 'new'), ('既読だけ', 'read'))
SORTS = (('並び: 名前順', 'name'), ('並び: 追加日順', 'added'), ('並び: 最新巻の発売日順', 'released'),
         ('並び: 1巻の発売日順', 'first'))
FIRST_YEAR = 1970           # 年代のボタンの始まり。ここから5年ずつ。1つ目には、それより前も入る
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
QPushButton#primary:disabled { background: #4a3826; border-color: #55422f; color: #8a7766; }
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
#news { background: #5a3d1c; border-top: 1px solid #a8713a; border-bottom: 1px solid #a8713a; }
#news QLabel { color: #ffe2b5; }
QToolButton#newsmark { background: #5a3d1c; border: 1px solid #a8713a; border-top: none; border-top-left-radius: 0; border-top-right-radius: 0;
    color: #ffe2b5; padding: 2px 12px; }
QToolButton#newsmark:hover { background: #75502a; }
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
        self.untold = False     # 確認した結果が、まだ一覧に反映されていないか

    def running(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, pages, hide, known, split=False):
        self.stop, self.untold = False, True
        self.thread = threading.Thread(target=self._run, args=(copy.deepcopy(pages), hide, known, split), daemon=True)
        self.thread.start()

    def _run(self, pages, hide, known, split):
        last = [0.0]

        def report(count, folder):
            now = time.monotonic()
            if now - last[0] > 0.1:
                last[0] = now
                self.progress.emit(count, folder)
        try:
            result = scan(pages, report, lambda: self.stop, hide, known, dict(self.store.insides) if split else {})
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


def settled(method):
    """圧縮・解凍などの作業が残っている間は始めない操作。作業中の本や、入れる先の棚が変わってしまうため。"""
    @functools.wraps(method)
    def start(self, *args, **more):
        return None if self.hold_back() else method(self, *args, **more)
    return start


class MainWindow(QMainWindow):
    guessed = Signal(object)            # 裏で推測した読み {棚の名前: 読み}
    def __init__(self, data):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.settings = Settings(os.path.join(data, 'settings.json'))
        self.found_viewer = find_neeview() if self.settings.first else ''
        if self.found_viewer:
            self.settings.update(viewer=self.found_viewer)
        self.store = Store(data)
        extract.log = os.path.join(data, 'extract_failed.txt')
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
        self.recorder = None        # 版の記録をまとめて付ける upcoming.Recorder
        self.plan = None            # これから出る巻を調べる upcoming.Checker。初めて使うときに作る
        self.novel_wanted = None    # 変換が終わったら開く小説の path
        self.peek = False           # 最後に開いた本を、既読にしないか
        self.follower, self.reading = Follower(), ''        # NeeView に出ている本 / 最後に開いた本の path
        self.follow_timer = QTimer(self, interval=1500)
        self.follow_timer.timeout.connect(self._follow)
        self.follow_timer.start()
        self.novel_checks = {}      # {(path, 更新日時): 本文が文字の epub か}
        self.split_timer = QTimer(self, singleShot=True, interval=1500)     # 続けて見つかったら、まとめて並べ直す
        self.split_timer.timeout.connect(self.rescan)
        self.scanner = Scanner(self.store)
        self.scanner.progress.connect(self._scan_progress)
        self.scanner.done.connect(self._scan_done)
        self._build_ui()
        self.setAcceptDrops(True)
        self.unread = set()         # 読みをまだ推測していない棚の名前
        self.guessing = False
        self.guessed.connect(self._guessed)
        self.placing = {}           # 追加した本を出す棚 {path: [本棚の番号, names, 出し終えた本の path]}
        self.reading_for = {}       # 新しく作った作品の読み {追加した path: 読み}。走査で棚が決まったら付ける
        self.packing = False        # 名前を変えている間は走査しない
        self.leaving = False        # 作業を中止して、閉じるところか
        self.reveal_spot = None     # 追加を頼んだときに見ていたところ。動いていなければ、追加した本を見せる
        self.added = None           # 最後に追加した内容。元に戻すときに使う
        self.revealing = None       # 追加した本。次の走査が終わったら見えるところまで動かす
        self.to_root = False        # 落とすと、棚ではなく登録したフォルダへ入れる位置 (左半分) か
        self.edge_timer = QTimer(self, interval=30)     # 端まで引っぱってきたときの自動スクロール
        self.edge_timer.timeout.connect(self._edge_scroll)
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
        self.view.books_dropped.connect(self._drop_books)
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
        self.tabs.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tabs.customContextMenuRequested.connect(self._tab_menu)
        second.addWidget(self.tabs)
        add_page = QToolButton(text='+', objectName='index')
        add_page.setToolTip('本棚を追加')
        add_page.clicked.connect(lambda: self._add_page())
        second.addWidget(add_page)
        second.addStretch()
        self.index_buttons = []
        self.index_row = QHBoxLayout()      # 「あ か さ …」か年代のボタン (_fill_index)
        second.addLayout(self.index_row)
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
        self._fill_sorts()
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
        settings_button.clicked.connect(lambda: self.show_settings())
        top.addWidget(settings_button)

        empty = QWidget(objectName='empty')
        box = QVBoxLayout(empty)
        box.addStretch()
        self.empty_text = QLabel(alignment=Qt.AlignCenter)
        box.addWidget(self.empty_text)
        self.empty_button = QPushButton('フォルダを選ぶ', objectName='primary')
        self.empty_button.clicked.connect(lambda: self.add_folder())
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
        self.undo_button = QToolButton(text='追加を元に戻す')
        self.undo_button.clicked.connect(lambda: self.undo_add())
        self.undo_button.hide()
        bottom.addWidget(self.message, 1)
        bottom.addWidget(self.undo_button)
        bottom.addWidget(self.progress)
        self.packed_button = QToolButton()
        self.packed_button.setToolTip('1つの書庫に何巻も入っている本の一覧。NeeView では全巻で1冊になるので、巻ごとに読むには解凍が必要です')
        self.packed_button.clicked.connect(self._show_packed)
        self.packed_button.hide()
        bottom.addWidget(self.packed_button)
        self.deep_button = QToolButton()
        self.deep_button.setToolTip('ほかの巻より深いフォルダに本がある作品の一覧 (NeeView の「次のブック」で飛ばされます)')
        self.deep_button.clicked.connect(self._show_deep)
        self.deep_button.hide()
        bottom.addWidget(self.deep_button)
        self.missing_button = QToolButton()
        self.missing_button.setToolTip('発売日を調べたときに選んだ版と見比べて、棚に足りない巻のある作品の一覧')
        self.missing_button.clicked.connect(lambda: self._show_missing())
        self.missing_button.hide()
        bottom.addWidget(self.missing_button)
        self.undated_button = QToolButton()
        self.undated_button.setToolTip('発売日を取得していない本の一覧。そこから調べられます')
        self.undated_button.clicked.connect(self._show_undated)
        self.undated_button.hide()
        bottom.addWidget(self.undated_button)
        bottom.addWidget(self.failed_button)

        self.tasks = TaskBar(lambda: self.scanner.untold or self.rescan_wanted, lambda: self.view.drag is not None, self._work_changed)
        self.news_bar = QWidget(objectName='news')
        self.news_bar.setAttribute(Qt.WA_StyledBackground)
        line = QHBoxLayout(self.news_bar)
        line.setContentsMargins(12, 5, 12, 5)
        self.news_text = QLabel()
        self.news_text.setTextFormat(Qt.PlainText)
        self.news_text.setMinimumWidth(10)
        line.addWidget(self.news_text, 1)
        more = QToolButton(text='棚を見る ▾')
        more.setToolTip('選んだ作品の棚へ移動します')
        more.clicked.connect(lambda: self._news_menu(more))
        line.addWidget(more)
        close = QToolButton(text='閉じる')
        close.setToolTip('「新刊 ▶」に縮めます。押すと、もう一度開きます')
        close.clicked.connect(self._close_news)
        line.addWidget(close)
        self.news_bar.hide()
        self.news_mark = QWidget()          # 閉じたお知らせ。押すと、もう一度開く
        line = QHBoxLayout(self.news_mark)
        line.setContentsMargins(12, 0, 12, 4)
        self.news_button = QToolButton(objectName='newsmark')
        self.news_button.clicked.connect(self._open_news)
        line.addWidget(self.news_button)
        line.addStretch(1)
        self.news_mark.hide()
        self.news_items, self.news_day = [], None
        self.news_open = False      # 縮めたお知らせを、利用者が開いているか
        self.news_timer = QTimer(self, interval=5 * 60 * 1000)      # 開いたまま日付が変わったとき
        self.news_timer.timeout.connect(self._check_day)
        self.news_timer.start()

        body = QWidget(objectName='bar')
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(bar)
        layout.addLayout(second)
        layout.addWidget(self.news_bar)
        layout.addWidget(self.news_mark)
        layout.addWidget(self.stack, 1)
        layout.addWidget(self.tasks)
        layout.addWidget(status)
        self.setCentralWidget(body)
        self.guide = DropGuide(body)
        self.index_list = IndexList(body)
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
        self.view.tips = set(self.settings['tips'])
        self.view.heads = set(self.settings['heads'])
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

    def _edit_page(self, change, page_id=None):
        """本棚の設定を変えて、読み直す。page_id を省くと、開いている本棚。"""
        pages = copy.deepcopy(self.settings['pages'])
        change(next(p for p in pages if p['id'] == (page_id or self._page()['id'])))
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

    def _tab_menu(self, pos):
        """本棚のタブの右クリック。その本棚の全部の本を、まとめて扱う。"""
        index = self.tabs.tabAt(pos)
        if index < 0:
            return
        if index != self.tabs.currentIndex():       # どの本棚のことか分かるように、開いてから出す
            self.tabs.setCurrentIndex(index)
        menu = self._page_menu()
        menu.exec(self.tabs.mapToGlobal(pos))
        menu.deleteLater()

    def _page_menu(self):
        page, menu = self._page(), QMenu(self)
        menu.addAction('「%s」の本棚' % page['name'].replace('&', '&&')).setEnabled(False)
        books = [b for b in self.books if b.page == page['id']]
        folders = [b for b in books if b.kind == 'folder']
        menu.addAction('フォルダの本を zip にまとめる… (%d冊)' % len(folders) if folders else 'zip にまとめる本はありません (画像フォルダの本が対象)',
                       lambda: self._pack(folders, True)).setEnabled(bool(folders))
        if page['single']:
            menu.addAction('まとめて名前をそろえる (同人誌モードの本棚は対象外)').setEnabled(False)
        else:
            menu.addAction('まとめて名前をそろえる… (%d冊から選ぶ)' % len(books), lambda: self._rename_many()).setEnabled(bool(books))
        return menu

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
        self.store.mark_volumes(books)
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
                                        self.settings['renames'], self.settings['readings'], self._guess)
        children = {k: v for k, v in self.settings['children'].items() if k.startswith('%d/' % page['id'])}
        return set_released(build_shelves(books, *credits, self.settings['orders'], children, self.store.places,
                                          self.settings['readings'], self.settings['titles'], self._guess), self.store.dates)

    # ---- 読みの推測 ----
    def _guess(self, name):
        """推測した読み。まだなら '' を返し、後でまとめて調べる。1件に十数ミリ秒かかるので、画面を止めない。"""
        known = self.settings['yomi'].get(name)
        if known is None:
            self.unread.add(name)
        return known or ''

    def _guess_later(self):
        if self.guessing or not self.unread:
            return
        self.guessing, names = True, self.unread
        self.unread = set()

        def work():
            import yomi
            found = {n: yomi.guess(n) for n in names} if yomi.available() else {}
            try:
                self.guessed.emit(found)
            except RuntimeError:
                pass            # 調べている間に閉じられた
        threading.Thread(target=work, daemon=True).start()

    def _guessed(self, found):
        if not found:           # この Windows では使えない。guessing を戻さず、何度も試さない
            return
        self.guessing = False
        self.settings.update(yomi={**self.settings['yomi'], **found})
        if any(found.values()):
            self._show_page()

    def _fill_sorts(self):
        """並びの選択肢。発売日を付けられない同人誌モードの本棚には、発売日順を出さない。"""
        single = self._page()['single']
        choices = [(text, value) for text, value in SORTS if not (single and value in ('released', 'first'))]
        if [self.sort.itemData(i) for i in range(self.sort.count())] == [value for _, value in choices]:
            return
        with QSignalBlocker(self.sort):     # 選べない間は名前順で並べ、ほかの本棚に戻ったら元の並びにする
            self.sort.clear()
            for text, value in choices:
                self.sort.addItem(text, value)
            self.sort.setCurrentIndex(max(0, self.sort.findData(self.settings['sort'])))

    def _show_page(self):
        self._fill_sorts()
        self.shelves, self.all_shelves = self._build_shelves(self._page()), None
        self._guess_later()
        self.search_all.setVisible(len(self.settings['pages']) > 1)
        self._show_scope()
        self._find_deep()
        self._count_dates()
        self._apply_filter()
        self._update_status()
        if self.duplicates:
            self.duplicates.refresh()

    def _deep_counts(self):
        """{棚の key: ほかの巻より深いフォルダにある本の数}。開いている本棚の分"""
        import lift
        if self._page()['single']:
            return {}
        counts = {s.key: sum(len(deep) for _, deep, _ in lift.groups(s.books)) for s in self.shelves}
        return {k: n for k, n in counts.items() if n}

    def _find_deep(self):
        self.view.deep = self._deep_counts() if self.settings['show_deep'] else {}
        self.deep_button.setText('深いフォルダの本 %d作品' % len(self.view.deep))
        self.deep_button.setVisible(bool(self.view.deep))
        packed = sum(b.volumes > 0 for s in self.shelves for b in s.books)
        self.packed_button.setText('解凍が必要な書庫 %d冊' % packed)
        self.packed_button.setVisible(packed > 0)

    # ---- 発売日のない本と、足りない巻 ----
    def _count_dates(self):
        """下の欄のボタンと、上のお知らせ。"""
        import missing
        shelves = [] if self._page()['single'] else self.shelves
        undated = sum(len(x.books) for x in self._undated(shelves)) \
            if self.settings['show_undated'] else 0
        lacks = missing.lacks(shelves, self.store.editions, self.store.dates) if self.settings['show_missing'] else []
        self._mark_lacks()
        lack, coming = sum(bool(x.volumes) for x in lacks), sum(len(x.coming) for x in lacks)
        self.undated_button.setText('発売日のない本 %d冊' % undated)
        self.undated_button.setVisible(undated > 0)
        self.missing_button.setText('足りない巻 %d作品' % lack + ('・発売予定 %d冊' % coming if coming else ''))
        self.missing_button.setVisible(any(x.volumes or x.coming or x.known for x in lacks) or bool(lacks and self._unrecorded()))    # 予定を調べるときにも開く
        self._update_news()

    def _mark_lacks(self):
        """棚の見出しに出す、足りない巻。すべての本棚から探しているときは、ほかの本棚の分も。"""
        import missing
        shelves = [s for s in (self._scope() if self.view.page_names else self.shelves) if not s.single] \
            if 'lack' in self.settings['heads'] else []
        self.view.lacks = {x.shelf.key: (missing.ranges(x.volumes), len(x.volumes))
                           for x in missing.lacks(shelves, self.store.editions, self.store.dates) if x.volumes}
        self.view.viewport().update()

    # ---- 発売日が来た巻のお知らせ ----
    def _update_news(self):
        import news
        self.news_day = datetime.date.today()
        items = []
        if self.settings['show_news'] and self.store.editions:      # 開いていない本棚の分も知らせる
            shelves = [s for p in self.settings['pages'] if not p['single']
                       for s in (self.shelves if p is self._page() else self._build_shelves(p))]
            items = news.released(shelves, self.store.editions, self.store.dates, days=max(1, self.settings['news_days']))
        self.news_items = items
        self.news_text.setText(news.text(items) if items else '')
        about = '\n'.join('%s  %s  %s' % (x.shelf.name, volume_name(x.label), show_date(x.date)) for x in items)
        self.news_text.setToolTip(about)
        self.news_button.setText('新刊 %d冊 ▶' % len(items))
        self.news_button.setToolTip(about)
        opened = self.news_open or bool(news.unseen(items, self.settings['news_seen']))       # 新しく発売された巻があれば、また開く
        self.news_bar.setVisible(bool(items) and opened)
        self.news_mark.setVisible(bool(items) and not opened)

    def _check_day(self):
        if self.news_day != datetime.date.today():
            self._count_dates()

    def _news_menu(self, button):
        import news
        menu = QMenu(self)
        for x in self.news_items:
            menu.addAction(('%s  %s  (%s)' % (x.shelf.name, volume_name(x.label), news.when(x.date))).replace('&', '&&'), lambda s=x.shelf: self._show_news_shelf(s))
        menu.exec(button.mapToGlobal(button.rect().bottomLeft()))
        menu.deleteLater()

    def _show_news_shelf(self, shelf):
        self._show_in_page(shelf)
        if not any(s.key == shelf.key for s in self.view.shelves):      # 絞り込みで隠れている棚
            self._escape()
            self.view.reveal_shelf(shelf.key)

    def _open_news(self):
        self.news_open = True
        self._update_news()

    def _close_news(self):
        """「新刊 ▶」に縮める。次に起動したときも縮めたままにする。"""
        import news
        self.news_open = False
        now = [news.key_of(x) for x in self.news_items]
        old = [k for k in news.pruned(self.settings['news_seen'], days=self.settings['news_days']) if k not in now]
        self.settings.update(news_seen=old + now)
        self._update_news()

    # ---- これから出る巻 ----
    def _planner(self):
        if self.plan is None:
            import upcoming
            self.plan = upcoming.Checker(self)
            self.plan.found.connect(self._plans_found)
            self.plan.progress.connect(lambda n, total: self.message.setText('新刊の予定を調べています  %d / %d作品' % (n, total)))
            self.plan.done.connect(self._plans_done)
        return self.plan

    def _record_worker(self):
        if self.recorder is None:
            import upcoming
            self.recorder = upcoming.Recorder(self)
            self.recorder.found.connect(self._record_found)
            self.recorder.progress.connect(lambda n, total: self.message.setText('版の記録を付けています  %d / %d作品' % (n, total)))
            self.recorder.done.connect(lambda error: self.message.setText('版の記録: ' + (error or '調べ終わりました')))
        return self.recorder

    def _unrecorded(self):
        """発売日はあるのに版の記録がない作品 [(work_key, 題名, 巻名の一覧, 本の名前の一覧, 今の発売日の一覧), ...]"""
        import biblio
        result = {}
        for s in self.shelves:
            full = self._full(s)
            dates = [self.store.dates.get(b.path, '') for b in full.books]
            if any(dates) and s.work_key not in self.store.editions:
                result.setdefault(s.work_key, (s.work_key, biblio.search_title(self._biblio_title(full)), volume_labels(full.books),
                                               [biblio.file_title(b.path) for b in full.books], dates))
        return list(result.values())

    def _record_found(self, found):
        for key, edition in found.items():
            if edition and key not in self.store.editions:
                self.store.set_edition(key, edition)
        self._count_dates()

    @staticmethod
    def _biblio_title(shelf):
        if not shelf.child:
            return shelf.name
        name = without_section(shelf.name)
        # 「カラー版」「完全版」だけの子棚。その名前だけでは調べられない
        return shelf.parent + ' ' + name if name and re.fullmatch(r'\S{1,8}版|(?:フル|オール)?カラー', name) else name or shelf.parent

    def _plan_targets(self, shelves=None, again=False):
        """新刊の予定を調べる [(work_key, 版の記録, 作者), ...]。shelves: 選んだ棚。None なら、最近新刊のあった作品すべて

        調べたばかりの作品は後回しにし、残りがなくなったら、もう一度全部を対象にする。again: その状態のときだけ返す
        """
        import upcoming
        result = {}
        for s in shelves if shelves is not None else self.shelves:
            edition = self.store.editions.get(s.work_key)
            if edition and s.work_key not in result and upcoming.last_volume(edition) and (shelves is not None or upcoming.running(edition)):
                result[s.work_key] = s.work_key, edition, self._full(s).author
        result = list(result.values())
        if shelves is None:
            left = [t for t in result if not upcoming.just_checked(t[1])]
            return ([] if left else result) if again else left or result
        return result

    def _start_plans(self, shelves):
        plan = self._planner()
        self.message.setText('新刊の予定を調べています…')
        plan.start(self._plan_targets(shelves))

    def _plans_found(self, found):
        import upcoming
        for key, (edition, plans, since) in found.items():
            if self.store.editions.get(key) is edition:     # 調べている間に版を選び直していたら、入れない
                self.store.set_edition(key, upcoming.merged(edition, plans, since, time.time()))
        self._count_dates()

    def _plans_done(self, error):
        self.message.setText('新刊の予定: ' + (error or ('途中でやめました' if self.plan.stopping.is_set() else '%d作品を調べました' % self.plan.state[1])))

    def _undated(self, shelves, skipped=False):
        import missing
        return missing.undated(shelves, self.store.editions, self.store.dates, self.store.skips, self.store.skip_works, skipped)

    def _skip_undated(self, shelves, books, on):
        """「発売日のない本」の一覧で無視するかやめる。棚の無視は、これから加わる巻にも効く。"""
        for s in shelves:
            self.store.set_skip_work(s.work_key, on)
        for b in books:
            self.store.set_skip(b.path, on)
        self._count_dates()

    def _check(self, title, about, columns, load, key='', **options):
        from check_dialog import CheckDialog
        dialog = CheckDialog(self, title, about, columns, load, lambda shelf, on: self._edit_biblio(shelf, on), key, **options)
        if dialog.exec() and dialog.goto:
            if not any(s.key == dialog.goto.key for s in self.view.shelves):      # 絞り込みで隠れている棚
                self.view.clear_selection()
                self._escape()
            self.view.reveal_shelf(dialog.goto.key)
        dialog.deleteLater()

    def _show_undated(self):
        from check_dialog import undated_rows
        self._check('発売日を取得していない本', '作品を選んで「調べる…」を押すと (ダブルクリックでも)、作者・発売日を調べられます。\n'
                    '右クリックで、本を開いたり、雑誌などを無視したりできます (Ctrl か Shift を押しながら選ぶと、まとめて無視できます)。',
                    ['作品', '発売日のない巻', '冊数', '状態'],
                    lambda: undated_rows(self._undated(self.shelves), self._undated(self.shelves, True)),
                    more='無視している作品も並べる (%d作品)', read=lambda b: self.open_book(b, True), skip=self._skip_undated)

    def _show_missing(self, key=''):
        import missing
        from check_dialog import lack_rows
        self._check('足りない巻', '発売日を調べたときに選んだ版の全巻と、棚にある巻を見比べています。その後に出た巻は、もう一度調べるか、新刊の予定を調べると分かります。\n'
                    '版の記録がない作品は、番号の抜けだけを出しています。',
                    ['作品', '棚にない巻', 'これから出る巻', '調べ方'],
                    lambda: lack_rows(missing.lacks(self.shelves, self.store.editions, self.store.dates)), key,
                    more='版の記録がない作品も並べる (%d作品。もう一度調べて保存すると、最後の巻まで確かめられます)',
                    plan=self._planner(), targets=self._plan_targets,
                    recorder=self._record_worker(), unrecorded=self._unrecorded)

    def _show_packed(self):
        menu = QMenu(self)
        packed = [b for s in self.shelves for b in s.books if b.volumes]
        if len(packed) > 1:
            menu.addAction('⚠ %d冊すべてを、まとめて解凍する…' % len(packed), lambda: self._extract_many(packed))
            menu.addSeparator()
        menu.addAction('選んだ書庫へ移動し、解凍するか確かめます').setEnabled(False)
        for s in self.shelves:
            for b in s.books:
                if b.volumes:
                    menu.addAction('%s  %s  (%d巻入り)' % (s.name.replace('&', '&&'), b.title.replace('&', '&&'), b.volumes),
                                   lambda s=s, b=b: (self.view.reveal_shelf(s.key), self.view.select_book(b.path), self._extract_book(b)))
        menu.exec(self.packed_button.mapToGlobal(self.packed_button.rect().topLeft()) - QPoint(0, menu.sizeHint().height()))

    def _show_deep(self):
        menu = QMenu(self)
        menu.addAction('選んだ作品へ移動し、取り出す本を一覧で確かめます').setEnabled(False)
        menu.addSeparator()
        for s in self.shelves:
            if s.key in self.view.deep:
                name = '%s %s' % (s.parent, s.name) if s.child else s.name
                menu.addAction('%s  (%d冊)' % (name.replace('&', '&&'), self.view.deep[s.key]),
                               lambda s=s: (self.view.reveal_shelf(s.key), self._lift(s)))
        menu.exec(self.deep_button.mapToGlobal(self.deep_button.rect().topLeft()) - QPoint(0, menu.sizeHint().height()))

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
        elif self.sort.currentData() in ('released', 'first'):
            shelves = by_date(shelves, self.store.dates, self.sort.currentData() == 'first')
        # 別の本棚の棚が混じるので、引っぱって動かせるのは1つの本棚を見ているときだけ
        self.view.movable = not wide
        names = {p['id']: p['name'] for p in self.settings['pages']} if wide else {}
        if names != self.view.page_names:
            self.view.page_names = names
            self._mark_lacks()
        self.view.set_shelves(with_headings(shelves))
        self._fill_index(shelves)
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

    # ---- 頭文字と年代のボタン ----
    def _index_items(self, shelves):
        """[(文字, 説明, 移る行か None, [(一覧の文字, 移る行か None), ...]), ...]"""
        shown = self.view.shelves

        def first(rows):
            return next(iter(rows), None)
        if self.sort.currentData() not in ('released', 'first'):
            letters, items = index_letters(shown, shelves), []
            for g, name in enumerate(GROUPS):
                at = {}
                for i, letter in enumerate(letters):
                    if letter and shown[i].group == g:
                        at.setdefault(letter, i)
                subs = [(c.upper(), at.get(c)) for c in (index_row(g) or sorted(at))]
                items.append((name, '「%s」の棚へ移動' % name, first(i for i, s in enumerate(shown) if s.group == g), subs if at else []))
            return items
        years = {}      # {年: 最初の行}。0 は発売日のない作品
        for i, date in enumerate(index_dates(shown, self.store.dates, self.sort.currentData() == 'first')):
            if date is not None:
                years.setdefault(int(date[:4]) if date else 0, i)
        items, end = [], max([time.localtime().tm_year, *years])
        for start in range(FIRST_YEAR, end + 1, 5):
            inside = sorted(y for y in years if y and (start <= y or start == FIRST_YEAR) and y < start + 5)
            old = start == FIRST_YEAR
            items.append(("%s'%02d" % ('-' if old else '', start % 100), '%s%d年に%sの作品へ移動' % (
                '' if old else '%d～' % start, start + 4, '出るまで' if old else '出た'), first(sorted(years[y] for y in inside)),
                [('%d年' % y, years.get(y)) for y in (inside if old else range(start, min(start + 5, end + 1)))] if inside else []))
        return items + [('なし', '発売日を取得していない作品へ移動', years.get(0), [])]

    def _fill_index(self, shelves):
        items = self._index_items(shelves)
        self.index_list.close_list()
        while len(self.index_buttons) < len(items):
            button = IndexButton(self.index_list)
            self.index_buttons.append(button)
            self.index_row.addWidget(button)
            button.clicked.connect(lambda _=False, b=button: self.view.jump_to_row(b.row))
            button.picked.connect(lambda i, b=button: self.view.jump_to_row(b.rows[i]))
        for button, item in zip(self.index_buttons, items):
            text, about, row, subs = item
            button.setText(text)
            button.row, button.rows = row, [r for _, r in subs]
            button.subs = [(t, r is not None) for t, r in subs]
            button.setToolTip(about + ('\n長押しか、押したまま下へ引っぱると、%sで選べます' % ('1文字ごと' if '棚' in about else '1年ごと') if subs else ''))
            button.setEnabled(row is not None)
        for i, button in enumerate(self.index_buttons):
            button.setVisible(i < len(items))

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
        if self.scanner.running() or self.packing or self.tasks.running():
            self.rescan_wanted = True
            if self.tasks.running():
                self.message.setText('圧縮・解凍などの作業が終わったら、フォルダを確認します')
            return
        # 起動後の最初の1回だけは、すべてのフォルダの中まで確認する
        known = {b.path: b.mtime for b in self.books if b.kind == 'folder'} if self.scanned else {}
        self.scanner.start(self.settings['pages'], self.settings['hide_extracted'], known,
                           self.settings['split_archives'])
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
        self.scanner.untold = False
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
            still = self.reveal_spot is not None and self.reveal_spot == self._spot()
            self._place_added(books)
            self._date_added(books, {b.path for b in books} - old.keys())
            self._set_books(books)
            self._reveal_added(still)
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
    def open_book(self, book, peek=False):
        """ビューワーで開く。peek: 発行日を見るだけなので、既読にしない"""
        self.peek, self.reading = peek, book.path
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
                '  (1つの書庫に何巻も入っているため、書庫の最初から開きます)' if whole else
                '  (%d巻入りの書庫です。巻ごとに読むには解凍が必要です)' % book.volumes if book.volumes else ''))
        except OSError as e:
            QMessageBox.warning(self, APP_NAME, '本を開けませんでした。「設定」でビューワーを確認してください。\n\n%s' % e)

    def _opened(self, book):
        """ビューワーで開いた本を既読にする (設定で切れる)。新着の印もこれで消える。"""
        if not self.peek and self.settings['auto_read']:
            self._mark_read(book)

    def _follow(self):
        """NeeView の「次のブック」で進んだ本も既読にする。"""
        exe = self.settings['viewer']
        if os.path.basename(exe).lower() != 'neeview.exe' or not self.settings['auto_read'] or not self.settings['follow_neeview']:
            self.follower = Follower()
            return
        name = self.follower.see(shown_book(exe))
        book = find_shown(self.books, name, self.reading) if name else None
        if book is None or book.path == self.reading:       # 本棚から開いた本は、開いたときに済んでいる
            return
        self.reading = book.path
        if not self.store.is_read(book):
            self._mark_read(book)
            self.message.setText('NeeView で開いた本を既読にしました: ' + book.title)

    def _mark_read(self, book):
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
        if self._can_extract(book) and not foreign:
            menu.addAction('⚠ この書庫を解凍して%d巻に分ける…' % book.volumes if book.volumes else 'この書庫を解凍…', lambda: self._extract_book(book))
        if home and not home.single and book.kind != 'part' and not foreign:
            menu.addAction('この本の名前を書式にそろえる…', lambda: self._rename_many([book]))
        if book.kind == 'folder' and not foreign:
            menu.addAction('このフォルダを zip にまとめる…', lambda: self._pack([book]))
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
            menu.addAction('別の棚へ移す…', lambda: self._choose_shelf([book]))
            if book.path in (self.store.moves if home.single else self.store.places):
                menu.addAction('実際のフォルダの棚へ戻す', lambda: self._restore_books([book]))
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
        homes = [s for s in self._scope() for b in s.books if b in books]
        if self.view.movable and homes and not any(map(self._is_foreign, homes)):
            menu.addSeparator()
            menu.addAction('別の棚へ移す…', lambda: self._choose_shelf(books))
            placed = [b for b in books if b.path in (self.store.moves if self._page()['single'] else self.store.places)]
            if placed:
                menu.addAction('実際のフォルダの棚へ戻す', lambda: self._restore_books(placed))
        if any(b.kind == 'folder' for b in books) and not any(map(self._is_foreign, homes)):
            menu.addSeparator()
            menu.addAction('フォルダの本を zip にまとめる…', lambda: self._pack(books))
        if not self._page()['single'] and homes and not any(map(self._is_foreign, homes)):
            menu.addAction('選んだ%d冊の名前を書式にそろえる…' % len(books), lambda: self._rename_many(books))
        if all(b.volumes and self._can_extract(b) for b in books) and not any(map(self._is_foreign, homes)):
            menu.addSeparator()
            menu.addAction('⚠ 選んだ%d冊の書庫を、まとめて解凍する…' % len(books), lambda: self._extract_many(books))
        blank = [b for b in books if b.path not in self.store.dates]
        if self.settings['show_undated'] and not self._page()['single'] and blank:
            on = any(b.path not in self.store.skips for b in blank)
            menu.addSeparator()
            menu.addAction('「発売日のない本」の一覧で無視する' if on else '「発売日のない本」の一覧での無視をやめる', lambda: self._skip_undated([], blank, on))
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
                if any(self.settings['renames'].get(k, n)[:2] != n for k, n in self._folder_names_of(shelf).items()):
                    menu.addAction('フォルダの名前に戻す', lambda: self._reset_name(shelf))
                menu.addAction('ほかの棚の中へ入れる…', lambda: self._put_inside(shelf))
                if len(shelf.names) > 1:
                    menu.addAction('親棚にする', lambda: self._change_parent(shelf, []))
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
                if shelf.nested:
                    menu.addAction('独立した棚に戻す', lambda: self._take_out(shelf))
                else:
                    menu.addAction('この棚をなくす…', lambda: self._remove_child(shelf))
            elif len({s.key for s in self.shelves if not s.child}) > 1:
                menu.addAction('ほかの棚の子棚にする…', lambda: self._put_inside(shelf))
            menu.addSeparator()
        if not shelf.child and shelf.names and (not shelf.single or shelf.name != UNSORTED):
            if not shelf.single and not self._page()['single']:
                menu.addAction('棚の名前を変える…', lambda: self._edit_title(shelf))
            reading = shelf.reading if len(shelf.reading) <= 20 else shelf.reading[:20] + '…'
            menu.addAction('読みを変える… (%s)' % reading.replace('&', '&&') if reading else '読みを入力…',
                           lambda: self._edit_reading(shelf))
        if not shelf.heading:
            self._shelf_details(menu, shelf)
        if not self._page()['single'] and not shelf.heading:
            import lift
            full = self._full(shelf)
            deep = sum(len(d) for _, d, _ in lift.groups(full.books))
            if deep:
                menu.addAction('深いフォルダの本を取り出す… (%d冊)' % deep, lambda: self._lift(full))
            if any(b.folder and b.kind != 'part' for b in full.books):
                menu.addAction('フォルダ・ファイルの名前をそろえる…', lambda: self._lift(full, True))
        page_id = self._page()['id']
        everything = [b for b in self.books if b.page == page_id and b.kind == 'folder']
        if everything:
            packing = menu.addMenu('フォルダの本を zip にまとめる')
            here = [b for b in self._full(shelf).books if b.kind == 'folder'] if not shelf.heading else []
            if here:
                packing.addAction('この棚の%d冊…' % len(here), lambda: self._pack(here, True))
            packing.addAction('この本棚の%d冊すべて…' % len(everything), lambda: self._pack(everything, True))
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

    def _edit_title(self, shelf):
        """通常の本棚の、作品の棚の名前を変える。フォルダの名前は変えない。"""
        real = shelf.original or shelf.name
        text = ask_text(self, '棚の名前', '棚に出す名前 (「？」など、フォルダ名に使えない文字も使えます)\n'
                        'フォルダの名前は変わりません。空欄にすると「%s」に戻ります。' % real, shelf.name)
        if text is None or text == shelf.name:
            return
        self._set_title(shelf, text)
        self._show_page()
        self.view.reveal_shelf(shelf.key)

    def _set_title(self, shelf, text):
        key = shelf.work_key
        titles = {k: v for k, v in self.settings['titles'].items() if k != key}
        self.settings.update(titles={**titles, key: text} if text and text != (shelf.original or shelf.name) else titles)

    def _edit_reading(self, shelf):
        import yomi
        typed = self.settings['readings'].get(shelf.reading_key, '')
        now = typed or shelf.reading or yomi.guess(shelf.name)
        text = ask_text(self, '読み', '「%s」の読み (ひらがな)%s\n棚を五十音順に並べるときと、検索に使います。棚の名前には出ません。\n'
                        '空欄にすると、自動で推測した読みに戻ります。' % (
                            shelf.name, '' if typed or not now else '\n自動で推測したものです。違っていれば直してください。'), now)
        if text is None or text == now:
            return
        self._set_reading(shelf.reading_key, text)
        self._show_page()
        self.view.reveal_shelf(shelf.key)

    def _set_reading(self, work_key, text):
        readings = {k: v for k, v in self.settings['readings'].items() if k != work_key}
        self.settings.update(readings={**readings, work_key: text} if text else readings)

    def _shelf_details(self, menu, shelf):
        lines = menu.addMenu('この棚の段数')
        now = self.view.shelf_lines.get(shelf.key)
        choices = [('全体の設定に従う', None)] + [('%d段' % n, n) for n in (1, 2, 3, 4, 5)] + [('すべて', ALL_LINES)]
        for name, value in choices:
            action = lines.addAction(name, lambda v=value: self._set_shelf_lines(shelf, v))
            action.setCheckable(True)
            action.setChecked(now == value)
        menu.addSeparator()
        if not shelf.single and self._full(shelf).books:
            menu.addAction('作者・発売日を調べる…', lambda: self._edit_biblio(shelf))
            import missing
            full = self._full(shelf)
            skipped = full.work_key in self.store.skip_works
            if self.settings['show_undated'] and (skipped or self._undated([full])):
                action = menu.addAction('「発売日のない本」の一覧で無視する', lambda: self._skip_undated([full], [], not skipped))
                action.setCheckable(True)
                action.setChecked(skipped)
            lack = missing.lack_of(full, self.shelves, self.store.editions.get(full.work_key), self.store.dates)
            if self._plan_targets([full]) and not (self.plan and self.plan.active):
                menu.addAction('新刊の予定を調べる', lambda: self._start_plans([full]))
            if lack.volumes or lack.coming:
                menu.addAction('足りない巻を確かめる… (%s)' % ('%d冊' % len(lack.volumes) if lack.volumes else 'これから出る巻 %d冊' % len(lack.coming)),
                               lambda: self._show_missing(shelf.key))
        menu.addAction('出版社を入力…', lambda: self._edit_credit(shelf, 'publishers', '出版社', shelf.publisher))
        menu.addAction('作者を入力…', lambda: self._edit_credit(shelf, 'authors', '作者', shelf.author))

    # ---- 通常の本棚の子棚 ----
    def _add_child(self, key, name, folder=None, of=None):
        """子棚を作り、その番号を返す。同じ名前の子棚があれば、それを使う。of: 子棚にした作品のフォルダなら、その作品の key"""
        children = copy.deepcopy(self.settings['children'])
        page = next(p for p in self.settings['pages'] if p['id'] == int(key.split('/')[0]))
        main = next(s for s in self._build_shelves(page) if s.key == key)
        shelves = children.setdefault(key, {'name': main.original or main.name, 'kana': main.kana, 'shelves': []})['shelves']
        child = next((c for c in shelves if fold(c['name']) == fold(name)), None)
        if child is None:
            # 番号は全体で重ならないようにし、作品を別の本棚へ移しても変えずに済ませる
            used = [int(c['id']) for w in children.values() for c in w['shelves']]
            child = {'id': str(max(used, default=0) + 1), 'name': name, 'folders': [], **({'of': of} if of else {})}
            shelves.append(child)
        if folder and folder not in child['folders']:
            child['folders'].append(folder)
        self.settings.update(children=children)
        return child['id']

    @settled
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
        done = [f for w in self.settings['children'].values() for c in w['shelves'] for f in c['folders']]
        return bool(book.folder) and is_under(folder, book.folder) and \
            os.path.normcase(folder) not in map(os.path.normcase, done)

    @settled
    def _folder_to_child(self, book, folder):
        key, name = folder_place(book, self.settings['children'])[0], split_tag(os.path.basename(folder))[1]
        child_id = self._add_child(key, name, folder, None if key == book.series_key else book.series_key)
        for b in self.books:        # 1冊ずつ移してあった本も、フォルダに合わせる
            if b.series_key == book.series_key and is_under(b.path, folder) and self.store.places.get(b.path, [''])[0] == key:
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

    @settled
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

    @settled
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
            here, there = old.split('/')[0] + '/', new.split('/')[0] + '/'
            for c in work['shelves']:       # 子棚にした作品も、一緒に別の本棚へ移る
                if 'works' in c:
                    c['works'] = [there + k[len(here):] for k in c['works']]
                if 'of' in c:
                    c['of'] = there + c['of'][len(here):]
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

    def _move_book(self, book, names, page=None):
        """本を出す棚だけを変える。ファイルは動かさない。names: None なら実際のフォルダどおり。"""
        page = page or self._page()
        if not page['single']:
            place = [names[0][0], names[1][0] if len(names) > 1 else ''] if names else None
            self.store.set_place(book.path, None if place == folder_place(book, self.settings['children']) else place)
            return
        if names is not None:
            real = renamed(page['id'], folder_names(book, page_bases(page))[0], self.settings['renames'])
            if shelf_key(page['id'], names) == shelf_key(page['id'], real):
                names = None
        self.store.set_move(book, names)

    @settled
    def _drop_books(self, moved, shelf, before, after):
        """長押しで動かした本を落とした。before, after: 落とした位置の次と前の、動かしていない本。見出しに落としたら両方 None"""
        homes = {b.path: s for s in self.shelves for b in s.books}
        moved = [b for b in moved if b.path in homes]
        if not moved:
            return
        single = self._page()['single']
        key = shelf_key(self._page()['id'], shelf.names)[0] if single else shelf.key
        coming = [b for b in moved if homes[b.path].key != key]
        for b in coming:
            self._move_book(b, shelf.names)
        if before or after:
            books = self._full(shelf).books
            paths = {b.path for b in moved}
            order = [b for b in books if b.path not in paths]
            at = order.index(before) if before else order.index(after) + 1
            order[at:at] = moved
            if order == books:      # 元の位置
                return
            self.settings.update(orders={**self.settings['orders'], key: order_ids(order)})
        elif not coming:
            return
        self._show_page()
        if coming:
            self._tell_moved(coming, shelf.names)

    def _tell_moved(self, books, names):
        where = ' › '.join(n[1] for n in names) or UNSORTED
        self.message.setText('「%s」へ移しました: %s  (ファイルは動いていません)' % (
            where, books[0].title if len(books) == 1 else '%d冊' % len(books)))

    @settled
    def _choose_shelf(self, books):
        from move_dialog import MoveDialog
        homes = [next(s for s in self.shelves if b in s.books) for b in books]
        home, one = homes[0], len({s.key for s in homes}) == 1
        title = (home.label(books[0]) if home.single else books[0].title) if len(books) == 1 else '%d冊の本' % len(books)
        dialog = MoveDialog(self, title, self.shelves, home.names if one else [('', '\0')], self._page()['single'])
        if dialog.exec():
            if dialog.created and home.single:
                self._add_made(dialog.names)
            elif dialog.created:
                dialog.names[1] = self._add_child(dialog.names[0][0], dialog.names[1][1]), dialog.names[1][1]
            for b in books:
                self._move_book(b, dialog.names)
            self._show_page()
            self._tell_moved(books, dialog.names)
        dialog.deleteLater()

    # ---- 棚をほかの棚の中へ入れる ----
    @settled
    def _put_inside(self, shelf):
        """棚をまるごと、ほかの棚の子棚 (同人誌モードでは孫棚も) にする。ファイルは動かさない。"""
        from move_dialog import MoveDialog
        page = self._page()
        shelves = self.shelves if page['single'] else [s for s in self.shelves if not s.child]
        here = shelf.names if page['single'] else shelf.names[:1]
        dialog = MoveDialog(self, shelf.name, shelves, here, False, MAX_DEPTH if page['single'] else 2)
        names = dialog.names if dialog.exec() else None
        dialog.deleteLater()
        if not names:
            return
        if page['single']:
            self._change_parent(shelf, names)
            return
        key, target = shelf.key, next(s for s in self.shelves if s.key == names[0][0])
        children, places, child_id = nest_work(self.settings['children'], self.store.places, key, shelf.name,
                                               (target.key, target.original or target.name, target.kana))
        new = child_key(target.key, child_id)
        self._apply_children(children, places, lambda k: new if k == key else target.key + k[len(key):]
                             if k.startswith(key + '//') else k, {key})
        self.view.reveal_shelf(new)
        self.message.setText('「%s」を「%s」の子棚にしました (ファイルは動いていません)' % (shelf.name, target.name))

    @settled
    def _change_parent(self, shelf, above):
        """同人誌モードの棚の親を変える。above: 新しい親の names。空なら親棚にする。"""
        page_id, old = self._page()['id'], [list(n) for n in shelf.names]
        new = [list(n) for n in above] + [old[-1]]
        key = level_keys(page_id, new)[-1]
        if any(key in (s.key, s.parent_key) for s in self.shelves) and not confirm(
                self, '「%s」の棚はすでにあります。1つの棚にまとめますか?\nファイルは動きません。' % ' › '.join(n[1] for n in new), 'まとめる'):
            return
        deepest = max(len(s.names) for s in self._family(shelf)) - len(old) + len(new)
        if deepest > MAX_DEPTH and not confirm(
                self, '棚は%d段までなので、中のいちばん深い棚の本は、1つ上の棚にまとめて並べます。よろしいですか?\n'
                      'ファイルは動きません。' % MAX_DEPTH, 'まとめる'):
            return
        self._apply_name(old, new)
        self._show_page()
        self.view.reveal_shelf(key)
        self.message.setText('「%s」%s (ファイルは動いていません)' % (
            shelf.name, 'を「%s」の中へ入れました' % ' › '.join(n[1] for n in above) if above else 'を親棚にしました'))

    @settled
    def _take_out(self, shelf):
        """子棚にした作品を、独立した棚へ戻す。"""
        key, child_id = shelf.names[0][0], shelf.names[1][0]
        child = next(c for c in self.settings['children'][key]['shelves'] if c['id'] == child_id)
        old = child['works'][0]
        book = next((b for b in self.books if b.series_key == old), None)
        inner = {c['id'] for c in self.settings['children'][key]['shelves'] if c.get('of') == old}
        children, places = unnest_work(self.settings['children'], self.store.places, key, child_id,
                                       book.series_name if book else shelf.name, book.kana if book else '')
        before = child_key(key, child_id)
        self._apply_children(children, places, lambda k: old if k == before else child_key(old, k[len(key) + 2:])
                             if k.startswith(key + '//') and k[len(key) + 2:] in inner else k, {before})
        self.view.reveal_shelf(old)
        self.message.setText('「%s」を独立した棚へ戻しました (ファイルは動いていません)' % shelf.name)

    def _apply_children(self, children, places, swap, drop):
        """子棚の設定と本の移し先を入れ替える。swap: 棚の key の付け替え / drop: 並び順を引き継がない棚の key"""
        for path, place in places.items():
            if self.store.places.get(path) != place:
                self.store.set_place(path, place)
        self.settings.update(children=children, orders={swap(k): [swap(x) for x in v]
                                                        for k, v in self.settings['orders'].items() if k not in drop})
        for b in self.books:        # 戻した先が実際のフォルダと同じなら、覚えておかない
            if self.store.places.get(b.path) == folder_place(b, children):
                self.store.set_place(b.path, None)
        prefix = '%d/' % self._page()['id']
        for key, edition in list(self.store.editions.items()):
            to = swap(prefix + key)[len(prefix):]
            if to != key and prefix + key in {s.key for s in self.shelves}:
                self.store.set_edition(key, None)
                self.store.set_edition(to, edition)
        for key in list(self.store.skip_works):
            to = swap(prefix + key)[len(prefix):]
            if to != key and prefix + key in {s.key for s in self.shelves}:
                self.store.set_skip_work(key, False)
                self.store.set_skip_work(to, True)
        self.view.shelf_lines = {swap(k): v for k, v in self.view.shelf_lines.items()}
        self.view.collapsed = {swap(k) for k in self.view.collapsed}
        self._show_page()

    @settled
    def _restore_books(self, books):
        for b in books:
            self._move_book(b, None)
        self._show_page()
        self.message.setText('実際のフォルダの棚へ戻しました: ' + (books[0].title if len(books) == 1 else '%d冊' % len(books)))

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

    @settled
    def _make_shelf(self, kind, above):
        from move_dialog import ask_shelf_name
        names = ask_shelf_name(self, kind, above)
        if names:
            self._add_made(names)
            self._show_page()
            key = shelf_key(self._page()['id'], names)[0]
            self.view.reveal_shelf(key)

    @settled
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
        page = self._page()
        renames, change, made = rename_shelf([b for b in self.books if b.page == page['id']], page, old, names,
                                             self.store.moves, self.settings['renames'], self.settings['made'])
        for book, to in change.items():
            self.store.set_move(book, to)
        # 並び順・段数・最小化・出版社と作者は棚の key で覚えているので、新しい key に付け替える
        swap, prefix = moved_key(page['id'], old, names), '%d/' % page['id']

        def swap_work(key):
            return swap(prefix + key)[len(prefix):]
        self.settings.update(
            made=made, renames=renames,
            orders={swap(k, True): [swap(x) for x in v] for k, v in self.settings['orders'].items()},
            # 出版社と作者は別の本棚の同じ名前の棚とも共通なので、前の名前の分も残す
            **{kind: {**{swap_work(k): v for k, v in self.settings[kind].items()}, **self.settings[kind]}
               for kind in ('publishers', 'authors', 'readings')})
        self.view.shelf_lines = {swap(k): v for k, v in self.view.shelf_lines.items()}
        self.view.collapsed = {swap(k) for k in self.view.collapsed}

    def _folder_names_of(self, shelf):
        """{フォルダの名前による棚の key: その名前}。shelf に並ぶ、実際のフォルダの分。"""
        page, depth = self._page(), len(shelf.names)
        bases, found = page_bases(page), {}
        for b in self.books:
            if b.page == page['id']:
                real = folder_names(b, bases)[0]
                trace = traced(page['id'], real, self.settings['renames'])[:depth]
                if len(trace) == depth and trace[-1][1] is not None and \
                        shelf_key(page['id'], [n for n, _ in trace]) == shelf_key(page['id'], shelf.names):
                    at = trace[-1][1]
                    found.setdefault(level_keys(page['id'], real)[at], list(real[at]))
        return found

    @settled
    def _reset_name(self, shelf):
        """フォルダの名前どおりに戻す。まとめた棚は、また分かれる。"""
        found, old = self._folder_names_of(shelf), [list(n) for n in shelf.names]
        if all(k in self.settings['renames'] for k in found):
            self._apply_name(old, old[:-1] + [next(iter(found.values()))])
        # ほかの棚の中へ入れてあるものは、名前だけを戻す
        self.settings.update(renames={k: [*found[k], *v[2:]] if k in found else v for k, v in self.settings['renames'].items()
                                      if k not in found or len(v) > 2})
        self._show_page()

    @settled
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
            (key, volume_name(full.label(b)) if full.numbered else full.label(b), self.store.thumb_path(b) if b.state == READY else None)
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
            self._set_credit(shelf, key, name)
            self._show_page()

    def _set_credit(self, shelf, key, name):
        typed = dict(self.settings[key])
        typed.pop(shelf.work_key, None)
        name = clean_author([name]) if key == 'authors' else clean_publisher(name)
        if name:
            typed[shelf.work_key] = name
        self.settings.update(**{key: typed})

    def _edit_biblio(self, shelf, parent=None):
        """作者と発売日を調べて付ける。手で直すこともできる。保存したら真。parent: 一覧から開いたとき、その画面。すぐに調べ始める"""
        import missing
        from biblio_dialog import BiblioDialog
        shelf = self._full(shelf)
        title = self._biblio_title(shelf)
        books = list(zip((b.path for b in shelf.books), volume_labels(shelf.books)))
        now = {'authors': shelf.author, 'publishers': shelf.publisher, 'title': shelf.name}

        def save(dialog):
            if dialog.edition:
                import upcoming
                self.store.set_edition(shelf.work_key, upcoming.carried(self.store.editions.get(shelf.work_key), dialog.edition))
            for path, date in dialog.dates.items():
                if date != self.store.dates.get(path, ''):
                    self.store.set_date(path, date)
            for key, name in (('authors', dialog.author), ('publishers', dialog.publisher)):
                if name != now[key]:
                    self._set_credit(shelf, key, name)
                    now[key] = name
            if dialog.name is not None and dialog.name != now['title']:
                self._set_title(shelf, dialog.name)
                now['title'] = dialog.name
        dialog = BiblioDialog(parent or self, title, books, self.store.dates,
                              shelf.author, shelf.publisher, self.store.editions.get(shelf.work_key),
                              lambda volumes: missing.lack_of(shelf, self.shelves, {'volumes': volumes}, self.store.dates),
                              save, lambda path: self.open_book(next(b for b in shelf.books if b.path == path), True),
                              None if shelf.child or shelf.single else shelf.name, self.settings['biblio_view'])
        if parent:
            QTimer.singleShot(0, dialog.start)
        dialog.exec()
        self.settings.update(biblio_view=dialog.view())
        saved = dialog.saved                # 「適用」の後に「閉じる」を押しても、保存されている
        if saved:
            self._show_page()
            if not parent:
                self.view.reveal_shelf(shelf.key)
        dialog.deleteLater()
        return saved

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
        mine = [c for c in self.settings['children'].get(key, {}).get('shelves', ()) if not full.child or child_key(key, c['id']) == full.key]
        works = {k for c in mine for k in c.get('works', ())} | (set() if full.child else {key})
        others = [b.path for s in self.shelves for b in s.books if b.series_key in works | {key} and b.path not in inside]
        roots = {os.path.normcase(r) for p in self.settings['pages'] for r in p['roots']}
        folders = {b.folder for s in family for b in s.books
                   if b.series_key in works and b.folder and os.path.normcase(b.folder) not in roots}
        if full.child:
            folders |= {f for c in mine for f in c['folders']}
        folders = [f for f in folders if not any(is_under(p, f) for p in others)]
        outside = {b.file for s in self.shelves if s not in family for b in s.books if b.kind == 'part'}

        def place(b):       # 書庫の中の巻は、すべてこの棚にあれば書庫ごと扱う
            return b.path if b.file in outside else b.file
        return list(dict.fromkeys(next((f for f in folders if b.path == f or is_under(b.path, f)), place(b))
                                  for s in family for b in s.books))

    @settled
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

    @settled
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

    @settled
    def add_folder(self):
        path = QFileDialog.getExistingDirectory(self, '漫画フォルダを選ぶ')
        if path:
            self._add_roots([path])

    @settled
    def _add_roots(self, paths):
        new = [p for p in map(os.path.normpath, paths) if p not in self._page()['roots']]
        if new:
            self._edit_page(lambda page: page['roots'].extend(new))

    @settled
    def show_settings(self):
        dialog = SettingsDialog(self.settings, self._page()['id'], self)
        if not dialog.exec():
            return
        before = self.settings['pages'], self.settings['hide_extracted'], self.settings['split_archives']
        self.settings.update(**dialog.values())
        ids = {p['id'] for p in self.settings['pages']}
        self.settings.update(made=[m for m in self.settings['made'] if m[0] in ids],
                             **{kind: {k: v for k, v in self.settings[kind].items() if int(k.split('/')[0]) in ids}
                                for kind in ('renames', 'children')})
        self._apply_operation()
        self._count_dates()
        if self.read_filter.currentData() == 'new':
            self._apply_filter()
        self.view.viewport().update()
        if before != (self.settings['pages'], self.settings['hide_extracted'], self.settings['split_archives']):
            self._fill_tabs()
            self._show_page()
            self.rescan()

    # ---- 本を落として追加する ----
    @staticmethod
    def _accept_drop(event):
        # 「移動」と答えると、エクスプローラーが元のファイルを消すことがある。動かすのは確認の後なので「コピー」と答える
        event.setDropAction(Qt.CopyAction)
        event.accept()

    def _guide_texts(self, shelf):
        """落とす先の説明 (左, 右)。登録したフォルダのない本棚なら None"""
        page = self._page()
        if shelf and shelf.page_id != page['id']:
            page = next(p for p in self.settings['pages'] if p['id'] == shelf.page_id)
        if not page['roots'] or self.stack.currentWidget() is not self.view:
            return None
        names = [os.path.basename(os.path.normpath(r)) or r for r in page['roots']]
        return (('「%s」フォルダに追加' % names[0] if len(names) == 1 else '本棚のフォルダに追加', '下にある棚に関係なく、本棚に登録したフォルダへ入れます'),
                ('「%s」の棚に追加' % shelf.name, 'この作品のフォルダへ入れます') if shelf else ('棚に追加', '入れたい棚の上で離してください。ここで離すと、新しい作品になります'))

    def _shelf_under(self, pos):
        """その位置の棚。棚のないところなら None。左半分 (to_root) では、棚を囲まない"""
        view = self.view.viewport()
        at = view.mapFrom(self, pos.toPoint())
        on = self.stack.currentWidget() is self.view and view.rect().contains(at)
        self.edge = 0 if not on else -1 if at.y() < 50 else 1 if at.y() > view.height() - 50 else 0
        shelf = self.view.show_file_row(at.y() if on else None)
        texts = self._guide_texts(shelf)
        self.to_root = bool(texts) and pos.x() < self.width() / 2
        if self.to_root:
            self.view.show_file_row(None)
        if texts:
            self.guide.show_at(QRect(self.stack.pos(), self.stack.size()), 0 if self.to_root else 1, *texts)
        else:
            self.guide.hide()
        return shelf

    def dragEnterEvent(self, event):
        if any(u.isLocalFile() for u in event.mimeData().urls()):
            self._accept_drop(event)

    def dragMoveEvent(self, event):
        self._accept_drop(event)
        shelf = self._shelf_under(event.position())
        self.edge_timer.start() if self.edge else self.edge_timer.stop()
        self.message.setText('本棚に登録したフォルダに追加します' if self.to_root else '「%s」の棚に追加します' % shelf.name if shelf else
                             '新しい作品として追加します' if self._page()['roots'] else 'この本棚に登録します')

    def dragLeaveEvent(self, _):
        self._end_drop()

    def _end_drop(self):
        self.edge_timer.stop()
        self.guide.hide()
        self.view.show_file_row(None)
        self._update_status()

    def _edge_scroll(self):
        bar = self.view.verticalScrollBar()
        bar.setValue(bar.value() + self.edge * 14)
        self._shelf_under(QPointF(self.mapFromGlobal(QCursor.pos())))

    def dropEvent(self, event):
        shelf = self._shelf_under(event.position())
        to_root = self.to_root
        paths = [os.path.normpath(u.toLocalFile()) for u in event.mimeData().urls() if u.isLocalFile()]
        self._accept_drop(event)
        self._end_drop()
        # ここで確認画面を出すと、閉じるまでエクスプローラーが固まるので、受け取ってから出す
        QTimer.singleShot(0, lambda: self.add_books(paths, shelf, to_root))

    def add_books(self, paths, shelf=None, to_root=False):
        """落とされた本を、確認してから本棚のフォルダへ移す。shelf: 落とした棚 / to_root: 登録したフォルダを最初に選んでおく"""
        import add_books as adding
        pages = self.settings['pages']
        page = next(p for p in pages if p['id'] == (shelf.page_id if shelf else self._page()['id']))
        folders = [p for p in paths if os.path.isdir(p)]
        if not page['roots'] and not page['works']:
            if folders:
                self._add_roots(folders)
            else:
                QMessageBox.information(self, '本を追加', '先に、この本棚に並べるフォルダを選んでください。\n'
                                        'そのあとは、本を画面に落とすだけで追加できます。')
            return
        kinds = {p: adding.kind_of(p) for p in paths}
        good = [p for p in paths if kinds[p]]
        self.activateWindow()
        if not good:
            QMessageBox.information(self, '本を追加', '追加できる本がありません。\n'
                                    'zip / rar / 7z / cbz / pdf / epub などのファイルか、画像の入ったフォルダを落としてください。')
            return
        books = [b for b in self.books if b.page == page['id']]
        moved = self.store.moves if page['single'] else self.store.places
        found = adding.choices(pages, page, shelf.names if shelf else None, shelf.name if shelf else '', books,
                               {p: kinds[p] for p in good}, self.settings['renames'], self.settings['children'], moved)
        start = adding.root_choice(found, page, next((os.path.dirname(b.file) for b in shelf.books), '') if shelf else '',
                                   all(kinds[p] == 'file' for p in good)) if to_root else 0
        homes = {b.path: s.key for s in self._build_shelves(page) for b in s.books}
        dialog = adding.AddDialog(self, pages, page, good, kinds, found, self.books, self.settings['add_mode'],
                                  len(paths) - len(good), self.settings['extract_mode'], start or 0, self.settings['zip_added'], homes)
        ok, mode = dialog.exec(), dialog.mode
        dialog.deleteLater()
        if not ok:
            return
        if mode == 'register':
            if self.hold_back():
                return
            self._edit_page(lambda p: p['roots'].extend(x for x in good if x not in p['roots']), page['id'])
            return
        self.settings.update(add_mode=mode)
        if dialog.archives:
            self.settings.update(extract_mode=dialog.extract.currentData(), zip_added=dialog.zipped.isChecked())
        ops, names, reading = dialog.plan(), dialog.choice.names, dialog.typed_reading()
        child, above, folder = dialog.child_name(), dialog.choice.shelf, dialog.choice.folder
        bad = adding.problem(ops, pages, self.books)      # 確認画面を出している間に変わっていないか
        if bad:
            QMessageBox.information(self, '本を追加', bad)
            return
        spot = self._spot()

        def check(ops):         # 順番を待っている間に変わっていないか
            bad = adding.problem(ops, self.settings['pages'], self.books)
            return ([], [bad]) if bad else (ops, [])

        def ended(worker):
            made, where, shown = None, folder, names
            if child and worker.done and not page['single']:
                # 作ったフォルダと子棚を結び付ける。後からこのフォルダに増えた本も入る
                where = os.path.join(folder, adding.clean_name(child))
                old = {c['id'] for w in self.settings['children'].values() for c in w['shelves']}
                child_id, shown = self._add_child(above[0][0], split_tag(child)[1], where), None
                made = above[0][0], child_id, where, child_id not in old
            elif child and names:
                shown = names + [list(split_tag(child))]
            if shown:
                for op in worker.done:
                    self.placing[op.dst] = [page['id'], adding.shown_names(page, shown, op.dst, op.kind), set()]
            if reading and worker.done:
                self.reading_for[worker.done[0].dst] = reading
            self._finish_add(worker, page, spot)
            if made:
                self.added['child'] = made
        self.tasks.add(adding.AddTask(ops, check, ended, mode == 'move'))

    def _finish_add(self, worker, page, spot):
        """追加や解凍の後片付け。spot: 頼んだときに見ていたところ"""
        binned, still = worker.binned, spot == self._spot()
        if worker.done:
            self.added = {'ops': worker.done, 'made': worker.made, 'page': page['id'], 'binned': binned}
            self.revealing = worker.done[0].dst
            self.undo_button.show()
            self.undo_button.setToolTip('最後に追加した%d件を元に戻します' % len(worker.done))
            self.removed -= {op.dst for op in worker.done}
        gone = {b.path for b in self.books if b.file in binned}
        if gone:
            self.forget_books(gone)
        self.reveal_spot = self._spot() if still else None
        if worker.errors:
            self.tasks.tell('%s。うまくいかなかったものがあります。' % (
                '%d件を入れました' % len(worker.done) if worker.done else '本を入れられませんでした'), worker.errors)
        self._after_work()

    def _after_work(self):
        self.rescan_wanted = False
        self.rescan()

    def hold_back(self, parent=None):
        """圧縮・解凍などの作業が残っていれば、待つように伝えて True を返す。"""
        if not self.tasks.busy():
            return False
        QMessageBox.information(parent or self, '作業中です', '圧縮・解凍などの作業をしているところです。\n'
                                '本の削除・移動・名前の変更と、棚や設定の変更は、終わってからお試しください。\n\n'
                                '急ぐときは、本棚の画面の下で作業を中止できます。')
        return True

    def _work_changed(self):
        """作業の合間に呼ばれる。中止して閉じるところなら、片付けと記録が済んでから閉じる。"""
        if self.rescan_wanted and not (self.tasks.running() or self.scanner.untold or self.packing):
            self._after_work()
        if self.leaving and not self.tasks.busy():
            self.tasks.timer.start()        # フォルダの確認が終わるのを待つ
            if self.tasks.calm() and not self.scanner.untold and not self.rescan_wanted:
                self.tasks.timer.stop()
                if self.tasks.details:
                    self.tasks.show_details()
                self.close()

    def _can_extract(self, book):
        from extract import can_extract
        return book.kind in ('archive', 'part') and can_extract(book.file)

    def _extract_book(self, book):
        """棚にある書庫を、同じ場所に解凍する。"""
        import add_books as adding
        page = next(p for p in self.settings['pages'] if p['id'] == book.page)
        path = book.file
        if not os.path.exists(path):
            QMessageBox.information(self, '書庫を解凍', '書庫が見つかりません。\n' + path)
            return
        dialog = adding.ExtractDialog(self, page, path, self.settings['extract_trash'])
        ok = dialog.exec()
        dialog.deleteLater()
        if not ok:
            return
        self._unpack({path: book}, [dialog.plan()], dialog.trash.isChecked())

    def _extract_many(self, books):
        """棚にある何冊かの書庫を、まとめて解凍する。1冊がうまくいかなくても、残りは進める。"""
        import add_books as adding
        pages = {p['id']: p for p in self.settings['pages']}
        books = {b.file: b for b in books if self._can_extract(b)}
        dialog = adding.ExtractManyDialog(self, [(pages[b.page], path, b.title) for path, b in books.items()],
                                          self.settings['extract_trash'])
        ok = dialog.exec()
        dialog.deleteLater()
        if not ok:
            return
        self.view.clear_selection()
        self._unpack(books, dialog.ops, dialog.trash.isChecked(), True)

    def _unpack(self, books, ops, to_trash, many=False):
        """棚の書庫を解凍し、記録を引き継ぐ。books: {書庫の path: 本} / many: 終わったら冊数を出す"""
        import add_books as adding
        self.settings.update(extract_trash=to_trash)
        spot = self._spot()

        def check(ops):         # 順番を待っている間に変わっていないか
            ready, errors, used = [], [], {}
            for op in ops:
                try:
                    bad = adding.extract_clash(op, used)[0] if os.path.exists(op.src) else '書庫が見つかりません。前の作業で変わった本です'
                except OSError as e:
                    bad = str(e)
                if bad:
                    errors.append('%s\n  %s' % (os.path.basename(op.src), bad))
                else:
                    ready.append(op)
                    used.update(adding.made_by(op))
            return ready, errors
        self.tasks.add(adding.AddTask(ops, check, lambda worker: self._unpacked(books, worker, spot, len(ops) if many else 0), to_trash))

    def _unpacked(self, books, worker, spot, asked):
        import add_books as adding
        pages = {p['id']: p for p in self.settings['pages']}
        for done in worker.done:
            book = books[done.src]
            page = pages[book.page]
            # 巻のフォルダが直接できたか、1つのフォルダの中に並んでいるか
            self.store.carry_parts(done.src, [done.dst] + [e.path for e in os.scandir(done.dst) if e.is_dir()]
                                   if os.path.isdir(done.dst) else [])
            names = self.store.moves.get(book.path)
            if page['single'] and names and book.kind != 'part':        # アプリの中で移してあった本は、同じ棚に出す
                self.placing[done.dst] = [page['id'], adding.shown_names(page, names, done.dst, done.kind), set()]
            elif not page['single'] and book.path in self.store.places and book.kind != 'part':
                key, child = self.store.places[book.path]
                self.placing[done.dst] = [page['id'], [[key, '']] + ([[child, '']] if child else []), set()]
        self._finish_add(worker, pages[next(iter(books.values())).page], spot)
        if asked:
            left = asked - len(worker.extracted)
            self.tasks.tell('%d冊の書庫を解凍しました。%s' % (len(worker.extracted), '残りの%d冊はそのままです。' % left if left else ''))

    def _homes(self):
        """{本の path: 並んでいる棚の key}"""
        return {b.path: s.key for p in self.settings['pages'] for s in self._build_shelves(p) for b in s.books}

    def _rename_in_settings(self, homes, old, new):
        import pack
        changed = pack.renamed_settings(self.settings.values, homes.get(old), old, new)
        if changed:
            self.settings.update(**changed)

    def _swap_books(self, swapped):
        """場所や種類の変わった本を、走査を待たずに入れ替える。swapped: {元の path: 新しい本}"""
        if not swapped:
            return
        new = {b.path for b in swapped.values()}
        self.removed -= new
        for path in swapped:
            self.view.forget_thumb(path)
        if self.added and any(p == op.dst or is_under(p, op.dst) for p in swapped for op in self.added['ops']):
            self.added = None           # 追加した後で変えた本は、元の場所へ戻せない
            self.undo_button.hide()
        self.view.selected = [swapped[p].path if p in swapped else p for p in self.view.selected]
        if self.reading in swapped:
            self.reading = swapped[self.reading].path
        self._set_books([swapped.get(b.path, b) for b in self.books if b.path in swapped or b.path not in new])

    @settled
    def _lift(self, shelf, rename=False):
        """ほかの巻より深いフォルダにある本を同じ場所へ取り出し、名前をそろえる。rename: 名前をそろえるのが目的"""
        import lift
        title = '名前をそろえる' if rename else '深いフォルダの本を取り出す'
        if self.scanner.running():
            QMessageBox.information(self, title, 'フォルダを確認しているところです。終わってから、もう一度お試しください。')
            return
        credits, guessed = self._credits(shelf)
        dialog = lift.LiftDialog(self, title, shelf, 'title' if rename else self.settings['lift_names'],
                                 self.settings['name_format'], self.settings['name_digits'], credits)
        ok = dialog.exec()
        if ok and dialog.mode() == 'title':
            form, digits = dialog.form.value()
            self.settings.update(name_format=form, name_digits=digits)
            self._keep_parents([(shelf, dialog.parent_name.isChecked())])
        dialog.deleteLater()
        if not ok:
            return
        if not rename:
            self.settings.update(lift_names=dialog.mode())
        swapped, failed = self._rename_files(dialog.plan())
        if guessed and swapped:
            self._keep_author(shelf, guessed)
        self.rescan()
        self.view.reveal_shelf(shelf.key)
        self._tell_renamed(title, swapped, failed)

    def _credits(self, shelf):
        """({'作者': …, '出版社': …}, ファイル名から読んだ作者)。後のほうは、棚に作者が入っていないときだけ"""
        import rename_many
        main = next((s for s in self.shelves if s.key == shelf.parent_key), shelf) if shelf.child else shelf
        author = shelf.author or main.author
        guessed = '' if author else rename_many.named_author(shelf.books)
        return {'作者': author or guessed, '出版社': shelf.publisher or main.publisher}, guessed

    def _keep_parents(self, found):
        """名前をそろえるとき親棚の作品名を付けるかを、子棚ごとに覚える。found: [(棚, 付けるか)]"""
        children = copy.deepcopy(self.settings['children'])
        for shelf, on in found:
            if shelf.child and on != shelf.parent_first():
                (key, _), (child_id, _) = shelf.names
                next(c for c in children[key]['shelves'] if c['id'] == child_id)['with_parent'] = on
        if children != self.settings['children']:
            self.settings.update(children=children)

    def _keep_author(self, shelf, name):
        """ファイル名から読んだ作者を、名前を変えた後も分かるように、棚の作者として覚える。"""
        self._set_credit(shelf, 'authors', name)
        self._show_page()

    def _tell_renamed(self, title, swapped, failed):
        text = '%d冊の場所と名前を変えました' % len(swapped)
        self.message.setText(text)
        if failed:
            QMessageBox.warning(self, title, '%s。\n\nうまくいかなかった本:\n%s' % (text, '\n'.join(failed[:8])) +
                                ('\nほか%d冊' % (len(failed) - 8) if len(failed) > 8 else ''))

    def _rename_files(self, plan):
        """本の場所と名前を変えて、記録を引き継ぐ。plan: [(入れるフォルダ, [(本, 新しい名前)])]。({元の path: 新しい本}, [理由]) を返す。"""
        import lift
        from PySide6.QtWidgets import QProgressDialog
        log = os.path.join(os.path.dirname(self.store.thumb_dir), 'renamed.txt')
        keep = {os.path.normcase(os.path.normpath(x)) for p in self.settings['pages'] for x in p['roots'] + p['works'] + p['excludes']}
        homes, swapped, failed, done = self._homes(), {}, [], 0
        self.packing = True
        QApplication.setOverrideCursor(Qt.WaitCursor)
        box = QProgressDialog('名前を変えています…', '中止', 0, sum(len(items) for _, items in plan), self)
        box.setWindowTitle('名前を変えています')
        box.setWindowModality(Qt.ApplicationModal)
        box.setMinimumDuration(700)
        try:
            for home, items in plan:
                for book, name in lift.in_order(items, home):
                    box.setValue(done)
                    done += 1
                    if box.wasCanceled():
                        break
                    try:
                        path = lift.lift(book, home, name, keep)
                        lift.record(log, book.path, path)
                        self._rename_in_settings(homes, book.path, path)
                        swapped[book.path] = self.store.replaced(book, path, title=split_tag(name)[1])
                    except (OSError, lift.LiftError) as e:
                        failed.append('%s\n    %s' % (book.title, e))
            self.view.clear_selection()
            self._swap_books(swapped)
        finally:
            box.close()
            box.deleteLater()
            QApplication.restoreOverrideCursor()
            self.packing = False
            self.rescan_wanted = False
        return swapped, failed

    @settled
    def _rename_many(self, books=None):
        """開いている本棚の本の名前を、まとめて書式にそろえる。books: 対象の本。None なら本棚の全部"""
        import rename_many
        title = 'まとめて名前をそろえる'
        if self.scanner.running():
            QMessageBox.information(self, title, 'フォルダを確認しているところです。終わってから、もう一度お試しください。')
            return
        only = None if books is None else {b.path for b in books}
        works = [rename_many.Work(s, *self._credits(s), only) for s in self.shelves
                 if s.books and (only is None or any(b.path in only for b in s.books))]
        dialog = rename_many.RenameManyDialog(self, title, works, self.settings['name_format'], self.settings['name_digits'])
        ok = dialog.exec()
        dialog.deleteLater()
        if not ok:
            return
        form, digits = dialog.form.value()
        self.settings.update(name_format=form, name_digits=digits)
        self._keep_parents(dialog.parents())
        swapped, failed = self._rename_files(dialog.plan())
        for work, author, paths in dialog.authors():
            if paths & swapped.keys():
                self._keep_author(work.shelf, author)
        self.rescan()
        self._tell_renamed(title, swapped, failed)

    def _pack(self, books, warn=False):
        """フォルダの本を zip にまとめ、記録を引き継ぐ。warn: 深いフォルダの本が残っていれば知らせる"""
        import pack
        from PySide6.QtWidgets import QProgressDialog
        if self.scanner.running():
            QMessageBox.information(self, 'zip にまとめる', 'フォルダを確認しているところです。終わってから、もう一度お試しください。')
            return
        books = [b for b in books if b.kind == 'folder']
        counts, paths = self._deep_counts() if warn else {}, {b.path for b in books}
        left = [s for s in self.shelves if s.key in counts and any(b.path in paths for b in s.books)]
        if left:
            box = QMessageBox(QMessageBox.Warning, 'zip にまとめる',
                              'ほかの巻より深いフォルダに本がある作品が、%d作品あります。\n\n%s%s\n\n'
                              'NeeView の「次のブック」で飛ばされる本です。先に取り出しておくと、zip の名前もそろいます。\n'
                              '(zip にまとめた後でも取り出せます)' % (
                                  len(left), '\n'.join('  %s (%d冊)' % (s.name, counts[s.key]) for s in left[:12]),
                                  '\n  ほか%d作品' % (len(left) - 12) if len(left) > 12 else ''), QMessageBox.NoButton, self)
            box.setTextFormat(Qt.PlainText)
            go = box.addButton('このまま zip にまとめる', QMessageBox.AcceptRole)
            box.setDefaultButton(box.addButton('やめる (先に取り出す)', QMessageBox.RejectRole))
            box.exec()
            if box.clickedButton() is not go:
                return
        self.packing = True
        single = {p['id'] for p in self.settings['pages'] if p['single']}
        try:
            look = QProgressDialog('フォルダの中を確かめています…', '中止', 0, len(books), self)
            look.setWindowTitle('zip にまとめる')
            look.setWindowModality(Qt.ApplicationModal)
            look.setMinimumDuration(400)

            def note(done):
                look.setValue(done)
                return not look.wasCanceled()
            found = pack.plan(books, self.books, note, single)
            look.close()
            look.deleteLater()
        finally:
            self.packing = False
            if self.rescan_wanted and not self.tasks.running():
                self._after_work()
        if found is None or not pack.ask(self, *found):
            return
        homes, shown = {}, set()

        def current():
            homes.update(self._homes())
            shown.update(b.path for b in self.books)
            return list(self.books), single

        def finished(book, path):
            self._rename_in_settings(homes, book.path, path)
            self._swap_books({book.path: self.store.replaced(book, path, 'archive', shown=path in shown)})

        def ended(task):
            text, left = '%d冊を zip にまとめました。' % len(task.made), task.count - len(task.made) - len(task.failed)
            if left > 0:
                text += '残りの%d冊はそのままです。' % left
            if task.made:
                text += '元のフォルダはごみ箱にあります。zip が開けることを確かめてから、ごみ箱を空にしてください。'
            self.tasks.tell(text, [pack.reasons([x]) for x in task.failed])
            self._after_work()
        self.view.clear_selection()
        self.tasks.add(pack.PackTask(found[0], current, finished, ended))

    def _tell_errors(self, worker):
        if worker.errors:
            QMessageBox.warning(self, '本を追加', 'うまくいかなかったものがあります。\n\n' + '\n'.join(worker.errors[:8]) +
                                ('\nほか%d件' % (len(worker.errors) - 8) if len(worker.errors) > 8 else ''))

    def _place_added(self, books):
        """落とした棚が実際のフォルダと違うとき、アプリの中でその棚へ出す。"""
        for dst, (page_id, names, done) in self.placing.items():
            page = next((p for p in self.settings['pages'] if p['id'] == page_id), None)
            for b in books:
                if page and b.page == page_id and b.path not in done and (b.path == dst or is_under(b.path, dst)):
                    done.add(b.path)
                    self._move_book(b, names, page)
        for dst, reading in list(self.reading_for.items()):
            b = next((b for b in books if b.path == dst or is_under(b.path, dst)), None)
            if b:
                page = next(p for p in self.settings['pages'] if p['id'] == b.page)
                key = b.series_key
                if page['single']:
                    key = level_keys(page['id'], renamed(page['id'], folder_names(b, page_bases(page))[0],
                                                         self.settings['renames']))[:1]
                    key = key[0] if key else ''
                if key:
                    self._set_reading(key.split('/', 1)[1], reading)
                del self.reading_for[dst]

    def _date_added(self, books, new):
        """新しく加わった本に、前に調べた版の発売日を付ける。問い合わせはしない。"""
        if not new or not self.store.editions:
            return
        import missing
        self.books = books
        for page in self.settings['pages']:
            if not page['single'] and any(b.page == page['id'] and b.path in new for b in books):
                found = missing.fill(self._build_shelves(page), self.store.editions, self.store.dates, new)
                for path, date in found.items():
                    self.store.set_date(path, date)

    def _spot(self):
        """今見ているところ。"""
        return self.settings['page'], self.view.verticalScrollBar().value(), self.search.text(), tuple(self.view.selected)

    def _reveal_added(self, still=True):
        """追加した本を選んだ状態にして見せる。still: 頼んだときから、見ているところが変わっていないか"""
        book = next((b for b in self.books if self.revealing and (
            b.path == self.revealing or is_under(b.path, self.revealing))), None)
        if book is None:
            return
        self.revealing = self.reveal_spot = None
        shelf = next((s for s in self.shelves if book in s.books), None)
        if not still:           # ほかの棚を見ているところなら、画面は動かさない
            self.message.setText('追加しました: ' + book.title)
        elif shelf:
            self.view.reveal_shelf(shelf.key)
            self.view.select_book(book.path)
            self.message.setText('追加しました: ' + book.title)

    def _forget_child(self, key, child_id, folder, created):
        """追加と一緒に作った子棚を、元に戻すときに片付ける。ほかの本が入っていれば残す。"""
        if os.path.isdir(folder):
            return
        children = copy.deepcopy(self.settings['children'])
        child = next((c for c in children.get(key, {}).get('shelves', ()) if c['id'] == child_id), None)
        if child is None:
            return
        child['folders'] = [f for f in child['folders'] if f != folder]
        if created and not child['folders'] and [key, child_id] not in self.store.places.values():
            children[key]['shelves'].remove(child)
        self.settings.update(children={k: w for k, w in children.items() if w['shelves']})

    @settled
    def undo_add(self):
        """最後に追加した本を元へ戻す。コピーした本はごみ箱へ移す。"""
        import add_books as adding
        import trash
        last = self.added
        back_ops = [op for op in last['ops'] if op.how == 'move']
        others = [op for op in last['ops'] if op.how != 'move']
        lines = (['移動した%d件を、元の場所へ戻します。' % len(back_ops)] if back_ops else []) + (
            ['コピーや解凍でできた%d件を、ごみ箱へ移します。' % len(others)] if others else [])
        if last['binned']:
            lines.append('元の書庫はごみ箱にあります。必要なら、ごみ箱から「元に戻す」で戻してください。')
        if not confirm(self, '最後の追加を元に戻しますか?\n\n' + '\n'.join(lines), '元に戻す'):
            return
        back = set()
        if back_ops:
            worker = adding.run(self, [op._replace(src=op.dst, dst=op.src) for op in back_ops])
            back |= {op.src for op in worker.done}
            self._tell_errors(worker)
        if others:
            failed = []
            for dst in [op.dst for op in others]:
                try:
                    bad = trash.bin_problem(dst, sum(s for _, s in adding.contents(dst)[0]))
                except OSError as e:
                    bad = str(e)
                if not bad and trash.move(dst):
                    back.add(dst)
                else:
                    failed.append('%s\n  %s' % (os.path.basename(dst), bad or '使用中のため、ごみ箱へ移せませんでした。'))
            if failed:
                QMessageBox.warning(self, '本を追加', '戻せなかったものがあります。\n\n' + '\n'.join(failed[:8]))
        page = next((p for p in self.settings['pages'] if p['id'] == last['page']), None)
        for dst in back:
            if self.placing.pop(dst, None) and page:
                for b in self.books:
                    if b.path == dst or is_under(b.path, dst):
                        self._move_book(b, None, page)
        last['ops'] = [op for op in last['ops'] if op.dst not in back]
        if not last['ops']:
            adding.remove_empty(last['made'])
            if last.get('child'):
                self._forget_child(*last['child'])
            self.added = None
            self.undo_button.hide()
        self.revealing = None
        self.rescan()

    def closeEvent(self, event):
        if self.tasks.busy():
            event.ignore()
            if not self.leaving and confirm(self, '圧縮・解凍などの作業が残っています。中止して閉じますか?\n'
                                            '途中の本は元のまま残ります。片付けが終わってから閉じます。', '中止して閉じる'):
                self.leaving = True
                self.tasks.cancel(True)
            return
        g = self.normalGeometry()
        self.settings.update(cover_width=self.view.cover_w, lines=self.view.lines, spines=self.view.spines,
                             collapsed=sorted(self.view.collapsed), shelf_lines=self.view.shelf_lines,
                             maximized=self.isMaximized(),
                             window=[g.x(), g.y(), g.width(), g.height()])
        self.hide()
        if self.duplicates:
            self.duplicates.close()
        self.scanner.stop = True
        for worker in (self.plan, self.recorder):
            if worker:
                worker.stop()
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
