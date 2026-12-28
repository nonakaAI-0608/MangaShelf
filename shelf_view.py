"""棚を描く部品。見えている分だけを描くので、冊数が増えても重くならない。"""
import threading
import zlib
from bisect import bisect_right
from collections import OrderedDict
from functools import lru_cache

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QImage, QLinearGradient, QPainter, QPainterPath, QPen,
                           QPixmap, QPolygonF)
from PySide6.QtWidgets import QAbstractScrollArea, QToolTip

import time

from library import FAILED, NEW_DAYS, READY, issue_lines, show_date, split_issue, volume_name

HEADER, BOARD, GAP, MARGIN = 40, 24, 14, 26     # 見出しと棚板の高さは、文字の大きさに合わせて変わる (ShelfView.header)
LONG_PRESS = 380    # 本が浮かび上がるまでの長押し (ミリ秒)
EDGE = 56           # 本を引っぱったまま近づけると、自動で送る端の幅
LINE_GAP = 10       # 同じ作品の段と段の間
TITLE_X = 48        # 見出しの文字の左端
INDENT = 22         # 子棚の見出しの字下げ
ALL_LINES = 0       # 段数「すべて」
CACHE_BYTES = 160 * 1024 * 1024

WALL = QColor('#2b211b')
TITLE = QColor('#f6ead9')
MUTED = QColor('#b9a28a')
ACCENT = QColor('#ffb454')
NEW_MARK = QColor('#ff6b4a')      # 新着の印
READ_MARK = QColor('#8fd18b')     # 既読の印
FAVORITE = QColor('#ff6f8a')
PLACEHOLDERS = ['#5b6f82', '#7a5c68', '#5f7560', '#80694c', '#625f85', '#4f7577']
SIDEWAYS = set('ー～〜-‐―…‥()（）[]［］【】「」『』<>＜＞=＝:：')   # 縦書きの背で横倒しにする文字

_fonts = {}


def ui_font(size, bold=False):
    """(フォント, 寸法)。作り直すと重いので使い回す。"""
    if (size, bold) not in _fonts:
        font = QFont('Yu Gothic UI')
        font.setPixelSize(size)
        font.setBold(bold)
        _fonts[size, bold] = font, QFontMetrics(font)
    return _fonts[size, bold]


ALL_HEADS = ('subs', 'count', 'author', 'publisher', 'released', 'lack', 'packed')
LACK_WIDTH = 260        # 見出しに足りない巻を並べる幅。超えるときは冊数だけにする


@lru_cache(maxsize=20000)
def fit_text(text, size, bold, width):
    """幅に収まるように省略した文字と、その幅。"""
    metrics = ui_font(size, bold)[1]
    if metrics.horizontalAdvance(text) > width:
        text = metrics.elidedText(text, Qt.ElideRight, width)
    return text, metrics.horizontalAdvance(text)


def base_color(book):
    return QColor(PLACEHOLDERS[zlib.crc32(book.series_key.encode('utf-8', 'replace')) % len(PLACEHOLDERS)])


class ThumbLoader(QObject):
    """表紙画像を裏のスレッドで読む。画面から外れた依頼は捨てる。"""
    loaded = Signal(object, QImage)

    def __init__(self):
        super().__init__()
        self.cond = threading.Condition()
        self.wanted = OrderedDict()
        self.busy = set()
        self.closing = False
        for _ in range(2):
            threading.Thread(target=self._run, daemon=True).start()

    def request(self, items):
        """items: {(本のpath, 背表紙か): (画像のパス, 幅, 高さ)}"""
        with self.cond:
            self.wanted = OrderedDict((k, v) for k, v in items.items() if k not in self.busy)
            self.cond.notify_all()

    def close(self):
        with self.cond:
            self.closing = True
            self.cond.notify_all()

    def _run(self):
        while True:
            with self.cond:
                while not self.wanted and not self.closing:
                    self.cond.wait()
                if self.closing:
                    return
                key, (path, w, h) = self.wanted.popitem(last=False)
                self.busy.add(key)
            image = QImage(path)
            if not image.isNull():
                image = image.scaled(w, h, Qt.IgnoreAspectRatio if key[1] else Qt.KeepAspectRatio,
                                     Qt.SmoothTransformation)
                image = image.convertToFormat(QImage.Format_RGB32)
            with self.cond:
                self.busy.discard(key)
                if self.closing:
                    return
            self.loaded.emit(key, image)


class ShelfView(QAbstractScrollArea):
    open_book = Signal(object)
    book_menu = Signal(object, object)      # Book, 画面上の位置。複数選んでいれば selected_books() も見る
    shelf_menu = Signal(object, object)     # Series, 画面上の位置
    collapse_toggled = Signal(object)       # Series
    visible_changed = Signal(list)          # 見えている本の path
    books_dropped = Signal(list, object, object, object)    # [Book, ...], 落とした棚, 次の本, 前の本
    thumb_missing = Signal(object)          # 画像が消えていた本

    def __init__(self, store, parent=None):
        super().__init__(parent)
        self.store = store
        self.shelves = []
        self.offsets = {}           # 棚の key -> 横スクロール量
        self.cover_w = 130
        self.lines = 1              # 1作品の最大段数 (ALL_LINES で制限なし)
        self.shelf_lines = {}       # 棚の key -> その棚だけの段数
        self.collapsed = set()      # 最小化した棚の key
        self.deep = {}              # ほかの巻より深いフォルダにある本の数 {棚の key: 冊数}
        self.page_names = {}        # 見出しに出す本棚の名前 {本棚の番号: 名前}。いくつもの本棚の棚を並べるときだけ
        self.spines = False         # 背表紙で並べる
        self.text_scale = 1.0       # 見出しと棚板の文字の大きさ (本棚ごと)
        self.selected = []          # Ctrl・Shift を押しながら選んだ本の path (選んだ順)
        self.anchor = None          # Shift で範囲を選ぶときの起点 (棚番号, 本番号)
        self.double_click = True
        self.new_days = NEW_DAYS    # 新着の印を付けておく日数
        self.heads = set(ALL_HEADS)     # 見出しの作品名の横に出す項目 (settings_dialog.HEADS)
        self.lacks = {}             # 見出しに出す足りない巻 {棚の key: (「5～19、21～23」, 冊数)}
        self.tips = set()           # カーソルを重ねたときに出す項目 (settings_dialog.TIPS)
        self.speed = 1.5            # スクロールの速さ
        self.layout_rows = []       # 棚ごとの (上端, 高さ, 段数, 1段の冊数)
        self.tops = []
        self.total_h = 0
        self.hover = None           # (棚番号, 本番号)
        self.hover_row = None
        self.current = None
        self.press = None
        self.movable = False        # 長押しで本を動かせるか
        self.drag = None            # 動かしている本 {books, book (押した本), home, grab, pos, start, moved, target}
        self.file_row = None    # エクスプローラーから本を引っぱってきているとき、その下の棚
        self.lift = 0.0             # 浮かび上がりの度合い 0～1
        self.lift_anim = QVariantAnimation(self, duration=130, startValue=0.0, endValue=1.0)
        self.lift_anim.valueChanged.connect(self._lifted)
        self.hold_timer = QTimer(self, singleShot=True, interval=LONG_PRESS)
        self.hold_timer.timeout.connect(self._begin_drag)
        self.edge_timer = QTimer(self, interval=16)
        self.edge_timer.timeout.connect(self._edge_scroll)
        self.cache = OrderedDict()  # (path, 背表紙か) -> (QPixmap, 要求した幅)
        self.cache_bytes = 0
        self.books = {}
        self.anim = None
        self.last_visible = None
        self.loader = ThumbLoader()
        self.loader.loaded.connect(self._thumb_loaded)
        self.viewport().setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFrameShape(QAbstractScrollArea.NoFrame)
        self.repaint_timer = QTimer(self, singleShot=True, interval=30)
        self.repaint_timer.timeout.connect(self.viewport().update)

    # ---- 寸法 ----
    @property
    def cell_h(self):
        return round(self.cover_w * 1.45)

    @property
    def cell_w(self):
        return max(18, round(self.cell_h * 0.105)) if self.spines else self.cover_w

    @property
    def step(self):
        return self.cell_w + self.spacing

    @property
    def spacing(self):
        return 2 if self.spines else 14

    @property
    def header(self):
        return max(HEADER, round(HEADER * self.text_scale))

    @property
    def board(self):
        return max(20, round(BOARD * self.text_scale))

    def _px(self, size):
        """文字の大きさの設定を反映した字の大きさ。"""
        return max(8, round(size * self.text_scale))

    @property
    def line_h(self):
        return self.cell_h + self.board + LINE_GAP

    def _relayout(self):
        """棚ごとの段数と位置を決める。1段で収まる作品は1段のまま。"""
        y, rows = 0, []
        for row, s in enumerate(self.shelves):
            fit = max(1, (self.viewport().width() - self._left(row) - MARGIN + self.spacing) // self.step)
            limit = self.shelf_lines.get(s.key, self.lines)
            n = len(s.books)
            need = max(1, -(-n // fit))     # 作ったばかりで空の棚も、1段ぶん見せる
            lines = need if limit == ALL_LINES else min(need, limit)
            per_line = fit if lines == need else -(-n // lines)
            if s.parent and s.parent_key in self.collapsed or s.above_key in self.collapsed:
                height = 0          # 最小化した親棚か子棚の中
            elif s.heading or s.key in self.collapsed or s.subs and not n:      # 孫棚だけの子棚は見出しだけ
                height = self.header + 4
            else:
                height = self.header + lines * self.line_h - LINE_GAP + GAP
            rows.append((y, height, lines, per_line))
            y += height
        self.layout_rows, self.tops, self.total_h = rows, [r[0] for r in rows], y
        bar = self.verticalScrollBar()
        bar.setRange(0, max(0, y - self.viewport().height()))
        bar.setPageStep(self.viewport().height())
        bar.setSingleStep(60)

    def relayout(self, change=lambda: None):
        """見ている棚の位置を保ったまま、並べ方を変える。"""
        anchor, row = None, self._row_at(0)
        if row is not None:
            top, height = self.layout_rows[row][:2]
            anchor = self.shelves[row].key, (self.verticalScrollBar().value() - top) / height
        change()
        self._relayout()
        for s, (top, height, _, _) in zip(self.shelves, self.layout_rows):
            if anchor and s.key == anchor[0]:
                self.verticalScrollBar().setValue(round(top + anchor[1] * height))
                break
        self.last_visible = None
        self.viewport().update()

    def _is_open(self, row):
        """本が並んで見える棚か。"""
        s = self.shelves[row]
        return not s.heading and s.key not in self.collapsed and self.layout_rows[row][1] > 0 and \
            bool(s.books or not s.subs)

    def _indent(self, row):
        s = self.shelves[row]
        return INDENT * 2 if s.above_key else INDENT if s.parent else 0

    def _left(self, row):
        """1冊目の左端。孫棚は、子棚の中だと分かるように表紙半冊分 (背表紙なら見出しに合わせた幅) 右から並べる。"""
        if not self.shelves[row].above_key:
            return MARGIN
        return MARGIN + (INDENT * 2 if self.spines else self.step // 2)

    def _title_px(self, row):
        return self._px(14 if self.shelves[row].above_key else 17)

    def _max_offset(self, row):
        if not self._is_open(row):
            return 0
        per_line = self.layout_rows[row][3]
        return max(0, self._left(row) + MARGIN + per_line * self.step - self.spacing - self.viewport().width())

    def _offset(self, row):
        return min(self.offsets.get(self.shelves[row].key, 0), self._max_offset(row))

    def _top(self, row):
        return self.tops[row] - self.verticalScrollBar().value()

    def _book_rect(self, row, i):
        line, col = divmod(i, self.layout_rows[row][3])
        return QRectF(self._left(row) + col * self.step - self._offset(row),
                      self._top(row) + self.header + line * self.line_h, self.cell_w, self.cell_h)

    def _row_at(self, y):
        y += self.verticalScrollBar().value()
        return bisect_right(self.tops, y) - 1 if self.shelves and 0 <= y < self.total_h else None

    def _hit(self, pos):
        """その位置の本を (棚番号, 本番号) で返す。"""
        row = self._row_at(pos.y())
        if row is None or not self._is_open(row):
            return None
        _, _, lines, per_line = self.layout_rows[row]
        line = int((pos.y() - self._top(row) - self.header) // self.line_h)
        col = int((pos.x() + self._offset(row) - self._left(row)) // self.step)
        i = line * per_line + col
        if 0 <= line < lines and 0 <= col < per_line and i < len(self.shelves[row].books):
            slack = self.spacing if self.spines else 0      # 背表紙は細いので、すき間も本の一部とみなす
            if self._book_rect(row, i).adjusted(0, 0, slack, 0).contains(pos):
                return row, i
        return None

    def _header(self, row):
        """見出しの文字と配置。(作品名, 冊数など, 作品名の幅, 補足の幅, 横スクロールバーの範囲)"""
        s = self.shelves[row]
        width = self.viewport().width()
        limit = self._max_offset(row)
        items = {'subs': '%d棚' % (s.heading or s.subs) if s.heading or s.subs else '',
                 'count': '%d冊' % (s.total if s.heading or s.subs else len(s.books))}
        if not s.heading:
            items.update(author=s.author, publisher=s.publisher, released=show_date(s.released))
        author = s.author if 'author' in self.heads and not s.heading else ''
        deep = self._deep_mark(s)
        page = '' if s.parent else self.page_names.get(s.page_id)
        texts = ('【%s】' % page if page else '',) + tuple(t for k, t in items.items() if k in self.heads)
        lack = self._lack_mark(s)
        if lack:        # 作品名が縮まない幅があるときだけ、足りない巻を並べる。なければ冊数だけ
            rest = fit_text('   '.join(t for t in texts + (deep, lack) if t), 13, False, 9999)[1]
            room = width - MARGIN - TITLE_X - self._indent(row) - 12 - (200 if limit else 0)
            if fit_text(lack, 13, False, 9999)[1] > LACK_WIDTH or fit_text(s.name, self._title_px(row), True, 9999)[1] + rest > room:
                lack = '足りない巻: %d冊' % self.lacks[s.key][1]
        texts, space = [t for t in texts + (lack, deep) if t], max(260, min(460, int(width * 0.4))) + (150 * deep.count('⚠') if deep else 0) + (fit_text(lack, 13, False, 9999)[1] + 12 if lack else 0)
        note, note_w = fit_text('   '.join(texts), 13, False, 9999)
        if note_w > space and author:       # 長い作者名だけを縮めて、後ろの出版社と発売日を残す
            i, author_w = texts.index(author), fit_text(author, 13, False, 9999)[1]
            texts[i] = fit_text(author, 13, False, max(60, space - (note_w - author_w)))[0]
        note, note_w = fit_text('   '.join(texts), 13, False, space)
        left = TITLE_X + self._indent(row)
        room = width - MARGIN - left - note_w - 12 - (200 if limit else 0)
        name, name_w = fit_text(s.name, self._title_px(row), True, max(60, room))
        track = None
        if limit:
            x = left + name_w + 12 + note_w + 28
            track = QRectF(x, self._top(row) + self.header / 2 - 6, max(80, width - MARGIN - x), 8)
        return name, note, name_w, note_w, track

    def _lack_mark(self, shelf):
        shown = 'lack' in self.heads and not shelf.heading and shelf.key in self.lacks
        return '足りない巻: ' + self.lacks[shelf.key][0] if shown else ''

    def _deep_mark(self, shelf):
        count = 0 if shelf.heading else self.deep.get(shelf.key, 0)
        packed = sum(b.volumes > 0 for b in shelf.books) if 'packed' in self.heads else 0
        return '   '.join(['⚠ 解凍が必要な書庫 %d冊' % packed] * (packed > 0) + ['⚠ 深いフォルダに%d冊' % count] * (count > 0))

    def _thumb(self, row, track):
        """横スクロールバーのつまみ。"""
        limit, width = self._max_offset(row), self.viewport().width()
        size = max(36, track.width() * width / (width + limit))
        return QRectF(track.x() + (track.width() - size) * self._offset(row) / limit, track.y(), size, track.height())

    def _arrow_rects(self, row):
        """棚の左右端に出す送りボタン。"""
        offset, limit = self._offset(row), self._max_offset(row)
        body = self.layout_rows[row][1] - self.header - GAP - self.board
        y = self._top(row) + self.header + body / 2 - 22
        rects = {}
        if offset > 0:
            rects[-1] = QRectF(8, y, 44, 44)
        if offset < limit:
            rects[1] = QRectF(self.viewport().width() - 52, y, 44, 44)
        return rects

    def _control_at(self, pos):
        """その位置の操作部品: ('arrow', 棚, 向き) / ('track', 棚, 範囲) / ('title', 棚, None)"""
        row = self._row_at(pos.y())
        if row is None:
            return None
        for side, rect in self._arrow_rects(row).items():
            if rect.contains(pos):
                return 'arrow', row, side
        if pos.y() - self._top(row) < self.header:
            _, _, name_w, note_w, track = self._header(row)
            if track and track.adjusted(-4, -10, 4, 10).contains(pos):
                return 'track', row, track
            if pos.x() < TITLE_X + self._indent(row) + name_w + 12 + note_w + 8:
                return 'title', row, None
        return None

    # ---- 外からの操作 ----
    def set_shelves(self, shelves):
        self.cancel_drag()
        selected = self.current_book()

        def change():
            self.shelves = shelves
            self.books = {b.path: b for s in shelves for b in s.books}
            self.selected = [p for p in self.selected if p in self.books]
            self.anchor = None
            self.hover = self.hover_row = self.current = self.press = None
            for i, s in enumerate(shelves):
                if selected and self.current is None:
                    self.current = next(((i, j) for j, b in enumerate(s.books) if b.path == selected.path), None)
        self.relayout(change)

    def set_cover_width(self, width):
        self.relayout(lambda: setattr(self, 'cover_w', width))

    def set_lines(self, lines):
        self.relayout(lambda: setattr(self, 'lines', lines))

    def set_spines(self, on):
        self.relayout(lambda: setattr(self, 'spines', on))

    def set_text_scale(self, scale):
        self.relayout(lambda: setattr(self, 'text_scale', scale))

    def selected_books(self):
        """選んだ本。2冊以上選んでいなければ空。"""
        books = [self.books[p] for p in self.selected if p in self.books]
        return books if len(books) > 1 else []

    def clear_selection(self):
        if self.selected:
            self.selected, self.anchor = [], None
            self.viewport().update()
            return True
        return False

    def select_all(self, shelf):
        """その棚の本をすべて選ぶ。"""
        self.selected = list(dict.fromkeys(self.selected + [b.path for b in shelf.books]))
        self.viewport().update()

    def _pick(self, hit, modifiers):
        """Ctrl で1冊ずつ、Shift で範囲を選ぶ。"""
        path = self.shelves[hit[0]].books[hit[1]].path
        if modifiers & Qt.ShiftModifier and self.anchor:
            rows = [(r, i) for r in range(len(self.shelves)) for i in range(len(self.shelves[r].books))
                    if self._is_open(r)]
            a, b = sorted((rows.index(self.anchor) if self.anchor in rows else rows.index(hit), rows.index(hit)))
            add = [self.shelves[r].books[i].path for r, i in rows[a:b + 1]]
            if not modifiers & Qt.ControlModifier:
                self.selected = []
            self.selected = list(dict.fromkeys(self.selected + add))
        else:
            if not self.selected and self.current and self.current != hit:     # 先に選んでいた本も含める
                self.selected = [self.current_book().path]
            if path in self.selected:
                self.selected.remove(path)
            else:
                self.selected.append(path)
            self.anchor = hit
        self.current = hit
        self.viewport().update()

    def forget_thumb(self, path):
        for key in ((path, False), (path, True)):
            old = self.cache.pop(key, None)
            if old:
                self.cache_bytes -= self._cost(old[0])
        if path in self.books:
            self.repaint_timer.start()

    def jump_to_row(self, row):
        if 0 <= row < len(self.tops):
            self.verticalScrollBar().setValue(self.tops[row])

    def reveal_shelf(self, key):
        """その棚が見えるところまで動かす。閉じていれば開く。"""
        row = next((i for i, s in enumerate(self.shelves) if s.key == key), None)
        if row is None:
            return
        self.relayout(lambda: self.collapsed.difference_update({key, self.shelves[row].parent_key, self.shelves[row].above_key}))
        bar, (top, height) = self.verticalScrollBar(), self.layout_rows[row][:2]
        bar.setValue(max(min(bar.value(), top), top + height - self.viewport().height()))

    def show_file_row(self, y):
        """エクスプローラーから引っぱってきたファイルの下にある棚を囲む。y: 画面の中の高さ。None なら消す。"""
        row = self._row_at(y) if y is not None else None
        if row != self.file_row:
            self.file_row = row
            self.viewport().update()
        return self.shelves[row] if row is not None else None

    def select_book(self, path):
        """その本を選んだ状態にして、見えるところまで動かす。"""
        for row, s in enumerate(self.shelves):
            i = next((i for i, b in enumerate(s.books) if b.path == path), None)
            if i is not None and self._is_open(row):
                self.current = row, i
                self._reveal(row, i)
                return

    def current_book(self):
        if self.current is None:
            return None
        row, i = self.current
        return self.shelves[row].books[i]

    def close_loader(self):
        self.loader.close()

    # ---- 画像 ----
    @staticmethod
    def _cost(pixmap):
        return pixmap.width() * pixmap.height() * 4

    def _thumb_loaded(self, key, image):
        book = self.books.get(key[0])
        if book is None:
            return
        if image.isNull():
            if book.state == READY:
                self.thumb_missing.emit(book)
            return
        old = self.cache.pop(key, None)
        if old:
            self.cache_bytes -= self._cost(old[0])
        pixmap = QPixmap.fromImage(image)
        pixmap.setDevicePixelRatio(self.devicePixelRatioF())
        self.cache[key] = pixmap, self.cover_w
        self.cache_bytes += self._cost(pixmap)
        while self.cache_bytes > CACHE_BYTES and len(self.cache) > 1:
            _, (old_pixmap, _) = self.cache.popitem(last=False)
            self.cache_bytes -= self._cost(old_pixmap)
        self.repaint_timer.start()

    def _pixmap(self, book, spine, wanted):
        """手元の画像を返す。ないか大きさが違えば、読み込みを頼む。"""
        key = book.path, spine
        cached = self.cache.get(key)
        if cached:
            self.cache.move_to_end(key)
        if book.state == READY and (cached is None or cached[1] != self.cover_w):
            ratio = self.devicePixelRatioF()
            path = self.store.spine_path(book) if spine else self.store.thumb_path(book)
            wanted[key] = path, round((self.cell_w if spine else self.cover_w) * ratio), round(self.cell_h * ratio)
        return cached[0] if cached else None

    # ---- 描画 ----
    def paintEvent(self, event):
        p = QPainter(self.viewport())
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        width, height = self.viewport().width(), self.viewport().height()
        p.fillRect(self.viewport().rect(), WALL)
        wanted, visible = {}, []
        first = self._row_at(0)
        for row in range(len(self.shelves) if first is None else first, len(self.shelves)):
            if self._top(row) >= height:
                break
            if not self.layout_rows[row][1]:
                continue
            self._paint_header(p, row)
            if not self._is_open(row):
                continue
            offset, left = self._offset(row), self._left(row)
            books = self.shelves[row].books
            _, _, lines, per_line = self.layout_rows[row]
            lo = max(0, int((offset - left) // self.step))
            hi = min(per_line - 1, int((offset + width - left) // self.step))
            for line in range(lines):
                y = self._top(row) + self.header + line * self.line_h
                if y >= height or y + self.line_h < 0:
                    continue
                self._paint_board(p, y + self.cell_h, width)
                if not books:
                    p.setFont(ui_font(13)[0])
                    p.setPen(MUTED)
                    p.drawText(QRectF(max(TITLE_X + self._indent(row), left), y, width, self.cell_h), Qt.AlignVCenter,
                               '空の棚です。本を長押しして、ここへ引っぱると入ります。')
                for i in range(line * per_line + lo, min(len(books), line * per_line + hi + 1)):
                    book = books[i]
                    visible.append(book.path)
                    p.setOpacity(0.25 if self.drag and book.path in self.drag['paths'] else 1)
                    if self.spines:
                        real = bool(book.spine) and book.path not in self.store.plain_spines
                        self._paint_spine(p, row, i, book, self._pixmap(book, True, wanted) if real else None)
                    else:
                        self._paint_book(p, row, i, book, self._pixmap(book, False, wanted))
                p.setOpacity(1)
            if row == self.hover_row:
                self._paint_arrows(p, row)
        if self.spines and self.hover:
            self._paint_preview(p, wanted)
        if self.drag:
            self._paint_drag(p, wanted)
        if self.file_row is not None and self.file_row < len(self.shelves):
            p.setPen(QPen(ACCENT, 2))
            p.setBrush(QColor(255, 180, 84, 45))
            row_h = max(self.header, self.layout_rows[self.file_row][1] - GAP)
            p.drawRoundedRect(QRectF(4, self._top(self.file_row) + 2, self.viewport().width() - 8, row_h - 4), 5, 5)
        p.end()
        self.loader.request(wanted)
        if visible != self.last_visible:
            self.last_visible = visible
            self.visible_changed.emit(visible)

    def _paint_header(self, p, row):
        y = self._top(row)
        s, indent = self.shelves[row], self._indent(row)
        is_open = s.key not in self.collapsed
        name, note, name_w, note_w, track = self._header(row)
        if s.heading:
            p.fillRect(QRectF(0, y + 1, self.viewport().width(), self.header), QColor('#46342a'))
            p.fillRect(QRectF(0, y + 1, 5, self.header), ACCENT)
        elif s.above_key and is_open:       # 孫棚。左に細い線を引いて、子棚の中だと分かるようにする
            p.fillRect(QRectF(MARGIN + INDENT + 6, y + 4, 2, self.header - 10), QColor('#7d624a'))
        elif not is_open:
            p.fillRect(QRectF(0, y, self.viewport().width(), self.header), QColor(255, 255, 255, 10))
        c = QPointF(MARGIN + 7 + indent, y + self.header / 2 - 2)
        points = ((-6, -3), (6, -3), (0, 5)) if is_open else ((-3, -6), (-3, 6), (5, 0))
        triangle = QPainterPath()
        triangle.addPolygon(QPolygonF([c + QPointF(*q) for q in points]))
        p.fillPath(triangle, ACCENT if self.hover_row == row else MUTED)
        p.setFont(ui_font(self._title_px(row), True)[0])
        p.setPen(TITLE)
        p.drawText(QRectF(TITLE_X + indent, y, name_w + 4, self.header - 4), Qt.AlignVCenter | Qt.AlignLeft, name)
        p.setFont(ui_font(13)[0])
        p.setPen(MUTED)
        p.drawText(QRectF(TITLE_X + indent + name_w + 12, y + 1, note_w + 4, self.header - 4),
                   Qt.AlignVCenter | Qt.AlignLeft, note)
        mark = self._deep_mark(s)
        if mark and note.endswith(mark):
            mark_w = fit_text(mark, 13, False, 9999)[1]
            p.fillRect(QRectF(TITLE_X + indent + name_w + 12 + note_w - mark_w, y + 1, mark_w + 4, self.header - 4), QColor('#2a211a'))
            p.setPen(ACCENT)
            p.drawText(QRectF(TITLE_X + indent + name_w + 12 + note_w - mark_w, y + 1, mark_w + 4, self.header - 4),
                       Qt.AlignVCenter | Qt.AlignLeft, mark)
        if track:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor('#1a1410'))
            p.drawRoundedRect(track, 4, 4)
            p.setBrush(ACCENT if self.hover_row == row else QColor('#7d624a'))
            p.drawRoundedRect(self._thumb(row, track), 4, 4)

    def _paint_board(self, p, by, width):
        shade = QLinearGradient(0, by - 26, 0, by)
        shade.setColorAt(0, QColor(0, 0, 0, 0))
        shade.setColorAt(1, QColor(0, 0, 0, 80))
        p.fillRect(QRectF(0, by - 26, width, 26), shade)
        wood = QLinearGradient(0, by, 0, by + self.board)
        wood.setColorAt(0, QColor('#a97c50'))
        wood.setColorAt(0.12, QColor('#8d6440'))
        wood.setColorAt(1, QColor('#6d4b2f'))
        p.fillRect(QRectF(0, by, width, self.board), wood)
        under = QLinearGradient(0, by + self.board, 0, by + self.board + 9)
        under.setColorAt(0, QColor(0, 0, 0, 130))
        under.setColorAt(1, QColor(0, 0, 0, 0))
        p.fillRect(QRectF(0, by + self.board, width, 9), under)

    @staticmethod
    def _cover_rect(cell, pixmap):
        ratio = pixmap.devicePixelRatio()
        w, h = pixmap.width() / ratio, pixmap.height() / ratio
        scale = min(cell.width() / w, cell.height() / h)    # 大きさ変更中は仮に伸縮して見せる
        w, h = w * scale, h * scale
        return QRectF(cell.x() + (cell.width() - w) / 2, cell.bottom() - h, w, h)

    def _paint_book(self, p, row, i, book, pixmap):
        cell = self._book_rect(row, i)
        if pixmap is not None:
            rect = self._cover_rect(cell, pixmap)
        else:
            rect = QRectF(cell.x(), cell.y() + cell.height() * 0.04, cell.width(), cell.height() * 0.96)
        if self.hover == (row, i):
            rect.translate(0, -4)
        p.fillRect(rect.translated(3, 2), QColor(0, 0, 0, 90))
        if pixmap is not None:
            p.drawPixmap(rect, pixmap, QRectF(pixmap.rect()))
        else:
            self._paint_placeholder(p, rect, book, self._book_title(row, book))
        self._paint_marks(p, row, i, book, cell, rect, 12)

    def _book_title(self, row, book):
        s = self.shelves[row]
        return s.label(book) if s.titled and not s.numbered else book.title

    def _paint_marks(self, p, row, i, book, cell, rect, size):
        """選択の枠、お気に入りと評価の印、棚板の巻数。"""
        picked = book.path in self.selected
        if picked:
            p.fillRect(rect, QColor(255, 180, 84, 70))
        if picked or self.current == (row, i) or self.hover == (row, i):
            p.setPen(QPen(ACCENT, 3 if picked else 2))
            p.setBrush(Qt.NoBrush)
            p.drawRect(rect.adjusted(-1, -1, 1, 1))
        self._paint_badges(p, book, rect, picked)
        size = self._px(size)
        shelf = self.shelves[row]
        name = shelf.label(book) if shelf.numbered else book.label
        if shelf.titled and not shelf.numbered:
            if not self.spines:     # 背表紙では背に題名があるので、棚板には書かない
                self._paint_title(p, QRectF(cell.x() - 4, cell.bottom(), cell.width() + 8, self.board),
                                  self.shelves[row].label(book))
            return
        if self.spines:
            lines = issue_lines(book)
            if lines:
                p.setFont(ui_font(9)[0])
                p.setPen(QColor('#fff3e0'))
                for n, text in enumerate(lines):
                    p.drawText(QRectF(cell.x() - 4, cell.bottom() + self.board * n / 2, cell.width() + 8, self.board / 2),
                               Qt.AlignCenter, text)
                return
            label, width = fit_text(name, size, False, 100000)
        else:
            # 「第12巻」「2024年4・5月合併号」などは、省略せず字を小さくする。それでも入らなければ数字だけにする
            label = volume_name(name)
            while size > 9 and fit_text(label, size, False, 100000)[1] > self.cell_w:
                size -= 1
            if fit_text(label, size, False, 100000)[1] > self.cell_w and not split_issue(book.title):
                label = name
            label, width = fit_text(label, size, False, self.cell_w)
        if width <= self.step:
            p.setFont(ui_font(size)[0])
            p.setPen(QColor('#fff3e0'))
            p.drawText(QRectF(cell.x() - 2, cell.bottom(), cell.width() + 4, self.board), Qt.AlignCenter, label)

    def _paint_reading(self, p, book, rect):
        """左下に「新着」か既読の印。背表紙では小さな印だけ。"""
        new = self.store.is_new(book, self.new_days)
        read = not new and self.store.is_read(book)
        if not (new or read):
            return
        if self.spines:
            p.setPen(Qt.NoPen)
            p.setBrush(NEW_MARK if new else READ_MARK)
            c = QPointF(rect.center().x(), rect.bottom() - 6)      # 背の下端 (巻数の下)
            if new:
                p.drawEllipse(c, 3.5, 3.5)
            else:
                p.setPen(QPen(READ_MARK, 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                p.setBrush(Qt.NoBrush)
                p.drawPolyline(QPolygonF([c + QPointF(-3.5, 0), c + QPointF(-1, 2.5), c + QPointF(3.5, -2.5)]))
            return
        size = max(9, min(13, round(self.cover_w / 11)))
        p.setFont(ui_font(size, True)[0])
        text = '新着' if new else '✓既読'
        box = QRectF(rect.x() + 2, rect.bottom() - size * 1.8 - 2, fit_text(text, size, True, 1000)[1] + 10, size * 1.8)
        p.setPen(Qt.NoPen)
        p.setBrush(NEW_MARK if new else QColor(20, 14, 10, 190))
        p.drawRoundedRect(box, 4, 4)
        p.setPen(QColor('#fffaf2') if new else READ_MARK)
        p.drawText(box, Qt.AlignCenter, text)

    def _paint_volumes(self, p, book, rect):
        """何巻も入っている書庫の帯。"""
        size = max(9, min(14, round(self.cover_w / 11)))
        box = QRectF(rect.x(), rect.center().y() - size * 1.7, rect.width(), size * 3.4)
        p.fillRect(box, QColor(20, 14, 10, 215))
        p.setFont(ui_font(size, True)[0])
        p.setPen(QColor('#fff3e0'))
        p.drawText(QRectF(box.x(), box.y() + size * 0.1, box.width(), size * 1.6), Qt.AlignCenter, '%d巻入りの書庫' % book.volumes)
        p.setPen(ACCENT)
        p.drawText(QRectF(box.x(), box.center().y(), box.width(), size * 1.6), Qt.AlignCenter, '解凍が必要')

    def _paint_badges(self, p, book, rect, picked):
        """お気に入りのハートと評価の星、新着・既読の印。背表紙では小さな印だけ。"""
        self._paint_reading(p, book, rect)
        if book.volumes and not self.spines:
            self._paint_volumes(p, book, rect)
        rating = self.store.ratings.get(book.path)
        favorite = book.path in self.store.favorites
        if picked:      # 選んだ印
            c = QPointF(rect.right() - 12, rect.bottom() - 12)
            p.setPen(Qt.NoPen)
            p.setBrush(ACCENT)
            p.drawEllipse(c, 9, 9)
            p.setPen(QPen(QColor('#1f1814'), 2.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPolyline(QPolygonF([c + QPointF(-4.5, 0), c + QPointF(-1.2, 3.5), c + QPointF(4.5, -3.5)]))
        if not (rating or favorite):
            return
        if self.spines:
            if favorite:
                p.setPen(Qt.NoPen)
                p.setBrush(FAVORITE)
                p.drawEllipse(QPointF(rect.center().x(), rect.y() + 6), 3.5, 3.5)
            return
        size = max(10, min(14, round(self.cover_w / 10)))
        font = ui_font(size, True)[0]
        p.setFont(font)
        if favorite:
            box = QRectF(rect.right() - size * 2 - 2, rect.y() + 2, size * 2, size * 1.8)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(20, 14, 10, 190))
            p.drawRoundedRect(box, 4, 4)
            p.setPen(FAVORITE)
            p.drawText(box, Qt.AlignCenter, '♥')
        if rating:
            text = '★%d' % rating
            box = QRectF(rect.x() + 2, rect.y() + 2, fit_text(text, size, True, 1000)[1] + 10, size * 1.8)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(20, 14, 10, 190))
            p.drawRoundedRect(box, 4, 4)
            p.setPen(ACCENT)
            p.drawText(box, Qt.AlignCenter, text)

    def _paint_title(self, p, rect, title):
        """棚板に題名を書く。1行に収まらなければ字を小さくして2行にする。"""
        p.setPen(QColor('#fff3e0'))
        width = int(rect.width())
        big, small = self._px(12), self._px(10)
        if fit_text(title, big, False, 100000)[1] <= width:
            p.setFont(ui_font(big)[0])
            p.drawText(rect, Qt.AlignCenter, title)
            return
        font, metrics = ui_font(small)
        cut = len(title)
        while cut > 1 and metrics.horizontalAdvance(title[:cut]) > width:
            cut -= 1
        p.setFont(font)
        half = rect.height() / 2
        for n, text in enumerate((title[:cut], fit_text(title[cut:].strip(), small, False, width)[0])):
            p.drawText(QRectF(rect.x(), rect.y() + half * n, rect.width(), half), Qt.AlignCenter | Qt.TextDontClip, text)

    def _paint_spine(self, p, row, i, book, pixmap):
        cell = self._book_rect(row, i)
        rect = cell.translated(0, -6) if self.hover == (row, i) else cell
        if pixmap is not None:
            p.drawPixmap(rect, pixmap, QRectF(pixmap.rect()))
        else:
            color = QColor(book.color) if book.color else base_color(book)
            p.fillRect(rect, color)
            s = self.shelves[row]
            self._paint_vertical(p, rect, *((s.label(book), '') if s.titled and not s.numbered else
                                             (s.name, s.label(book))), color)
        shade = QLinearGradient(rect.left(), 0, rect.right(), 0)    # 背の丸み
        for at, value in ((0, QColor(0, 0, 0, 95)), (0.2, QColor(255, 255, 255, 35)), (0.6, QColor(0, 0, 0, 0)),
                          (1, QColor(0, 0, 0, 85))):
            shade.setColorAt(at, value)
        p.fillRect(rect, shade)
        self._paint_marks(p, row, i, book, cell, rect, 11)

    def _paint_vertical(self, p, rect, name, label, color):
        """背に書名を縦書きし、下に巻数を入れる。"""
        p.setPen(QColor('#241a12') if color.lightness() > 140 else QColor('#fffaf2'))
        size = max(9, min(round(rect.width() * 0.62), 20))
        room = rect.height() - size * 0.7 - 30
        chars = [c for c in name if not c.isspace()]
        step = size * 1.12
        if len(chars) * step > room:        # 長い書名は字を小さくし、それでも余れば切る
            size = max(8, int(room / len(chars) / 1.08))
            step = size * 1.08
            chars = chars[:int(room // step)]
        p.setFont(ui_font(size, True)[0])
        y = rect.y() + size * 0.7
        for c in chars:
            box = QRectF(rect.x() - 4, y, rect.width() + 8, step)
            if c in SIDEWAYS:
                p.save()
                p.translate(box.center())
                p.rotate(90)
                p.drawText(QRectF(-20, -20, 40, 40), Qt.AlignCenter, c)
                p.restore()
            else:
                p.drawText(box, Qt.AlignCenter, c)
            y += step
        if fit_text(label, 11, True, 100000)[1] <= rect.width():
            p.setFont(ui_font(11, True)[0])
            p.drawText(QRectF(rect.x() - 2, rect.bottom() - 24, rect.width() + 4, 16), Qt.AlignCenter, label)

    def _paint_preview(self, p, wanted):
        """背表紙に触れたとき、横に表紙を出す。"""
        row, i = self.hover
        pixmap = self._pixmap(self.shelves[row].books[i], False, wanted)
        if pixmap is None:
            return
        spine = self._book_rect(row, i)
        x = spine.right() + 12
        if x + self.cover_w > self.viewport().width() - 8:
            x = spine.left() - 12 - self.cover_w
        rect = self._cover_rect(QRectF(x, spine.y() - 6, self.cover_w, self.cell_h), pixmap)
        p.fillRect(rect.adjusted(-5, -5, 5, 5), QColor(15, 10, 7, 235))
        p.drawPixmap(rect, pixmap, QRectF(pixmap.rect()))

    def _paint_drag(self, p, wanted):
        """落とす位置の印と、浮かび上がった本。"""
        drag = self.drag
        if drag['moved'] and drag['target']:
            row, place = drag['target']
            p.setPen(Qt.NoPen)
            if place is None:       # 見出しの上。棚の中の位置は決めない
                p.setPen(QPen(ACCENT, 2))
                p.setBrush(QColor(255, 180, 84, 45))
                # 巻数順の棚は、棚のどこに落としても同じなので、棚全体を囲む
                whole = self._is_open(row) and not self.shelves[row].titled
                height = self.layout_rows[row][1] - GAP if whole else self.header
                p.drawRoundedRect(QRectF(4, self._top(row) + 2, self.viewport().width() - 8, height - 4), 5, 5)
            else:
                line, col = place
                x = self._left(row) + col * self.step - self._offset(row) - self.spacing / 2
                y = self._top(row) + self.header + line * self.line_h
                p.setBrush(ACCENT)
                p.drawRoundedRect(QRectF(x - 2, y - 5, 4, self.cell_h + 8), 2, 2)
        book, row, i = drag['book'], *drag['home']
        real = self.spines and book.spine and book.path not in self.store.plain_spines
        pixmap = self._pixmap(book, bool(real), wanted) if real or not self.spines else None
        p.save()
        p.translate(drag['pos'])
        p.scale(1 + 0.1 * self.lift, 1 + 0.1 * self.lift)
        cell = QRectF(-drag['grab'], self._book_rect(row, i).size())
        rect = self._cover_rect(cell, pixmap) if pixmap is not None else cell
        count = len(drag['books'])
        for n in range(min(count, 3) - 1, 0, -1):       # 後ろに重なっている本
            p.setPen(QPen(ACCENT, 1))
            p.setBrush(QColor('#5a432f'))
            p.drawRect(rect.translated(7 * n, -7 * n))
        for n in range(6):          # ぼかした影
            spread = n * 2.5 * self.lift
            p.fillRect(rect.translated(5 * self.lift, 9 * self.lift).adjusted(-spread, -spread, spread, spread),
                       QColor(0, 0, 0, 32))
        if pixmap is not None:
            p.drawPixmap(rect, pixmap, QRectF(pixmap.rect()))
        elif self.spines:
            color = QColor(book.color) if book.color else base_color(book)
            p.fillRect(rect, color)
            self._paint_vertical(p, rect, self._book_title(row, book), '', color)
        else:
            self._paint_placeholder(p, rect, book, self._book_title(row, book))
        p.setPen(QPen(ACCENT, 2))
        p.setBrush(Qt.NoBrush)
        p.drawRect(rect)
        if count > 1:
            p.setFont(ui_font(15)[0])
            text = '%d冊' % count
            box = QRectF(0, 0, p.fontMetrics().horizontalAdvance(text) + 18, 26)
            box.moveCenter(rect.center())
            p.setPen(Qt.NoPen)
            p.setBrush(ACCENT)
            p.drawRoundedRect(box, 13, 13)
            p.setPen(QColor('#2a1c10'))
            p.drawText(box, Qt.AlignCenter, text)
        p.restore()

    def _paint_placeholder(self, p, rect, book, title):
        color = base_color(book)
        p.fillRect(rect, color)
        p.fillRect(QRectF(rect.x(), rect.y(), 5, rect.height()), color.darker(130))
        p.setFont(ui_font(max(11, self.cover_w // 10))[0])
        p.setPen(QColor('#ffffff'))
        p.save()
        p.setClipRect(rect)
        p.drawText(rect.adjusted(13, 12, -8, -30), Qt.TextWrapAnywhere | Qt.AlignTop | Qt.AlignLeft, title)
        p.setFont(ui_font(11)[0])
        note = '表紙なし' if book.state == FAILED else '' if book.state == READY else '読み込み待ち'
        p.setPen(QColor(255, 255, 255, 190))
        p.drawText(rect.adjusted(13, 0, -8, -8), Qt.AlignBottom | Qt.AlignLeft, note)
        p.restore()

    def _paint_arrows(self, p, row):
        for side, rect in self._arrow_rects(row).items():
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(20, 14, 10, 215))
            p.drawEllipse(rect)
            c = rect.center()
            path = QPainterPath(QPointF(c.x() - 4 * side, c.y() - 8))
            path.lineTo(c.x() + 4 * side, c.y())
            path.lineTo(c.x() - 4 * side, c.y() + 8)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(TITLE, 2.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPath(path)

    # ---- 長押しで本を動かす ----
    def _begin_drag(self):
        if not self.press or self.press[0] != 'shelf' or not self.press[4]:
            return
        pos, hit = self.press[2], self.press[4]
        self.press = None
        book = self.shelves[hit[0]].books[hit[1]]
        books = [book]
        if book.path in self.selected:      # 選んだ本をまとめて動かす。棚に並んでいる順のまま入れる
            books = list({b.path: b for s in self.shelves for b in s.books if b.path in self.selected}.values())
        paths = {b.path for b in books}
        self.drag = {'books': books, 'book': book, 'paths': paths, 'home': hit,
                     # inside: 全部が押した棚の本か
                     'inside': paths <= {b.path for b in self.shelves[hit[0]].books},
                     'start': pos, 'pos': pos, 'moved': False,
                     'grab': pos - self._book_rect(*hit).topLeft(), 'target': None}
        self.hover = self.hover_row = None
        QToolTip.hideText()
        self.viewport().setCursor(Qt.ClosedHandCursor)
        self.lift_anim.start()
        self.edge_timer.start()

    def _lifted(self, value):
        self.lift = value
        self.viewport().update()

    def _move_drag(self, pos):
        drag = self.drag
        drag['pos'] = pos
        if (pos - drag['start']).manhattanLength() > 8:
            drag['moved'] = True
        drag['target'] = self._drop_target(pos) if drag['moved'] else None
        self.viewport().update()

    def _drop_target(self, pos):
        """落とす位置: (棚番号, (段, その段の何冊目の前か))。見出しや閉じた棚の上なら (棚番号, None)"""
        row = self._row_at(pos.y()) if self.viewport().rect().contains(pos.toPoint()) else None
        if row is None:
            return None
        if not self.shelves[row].titled and row == self.drag['home'][0] and self.drag['inside']:
            return None             # 巻数順の棚の中では並び替えない
        y = pos.y() - self._top(row) - self.header
        if y < 0 or not self._is_open(row) or not self.shelves[row].titled:
            return row, None
        _, _, lines, per_line = self.layout_rows[row]
        line = max(0, min(int(y // self.line_h), lines - 1))
        count = max(0, min(per_line, len(self.shelves[row].books) - line * per_line))
        col = round((pos.x() + self._offset(row) - self._left(row) + self.spacing / 2) / self.step)
        return row, (line, max(0, min(col, count)))

    def _edge_scroll(self):
        """端に近づけている間、近いほど速く送る。"""
        if not self.drag or not self.drag['moved']:
            return
        pos, size = self.drag['pos'], self.viewport().size()

        def push(at, length):
            near = max(0, EDGE - at) - max(0, at - (length - EDGE))
            near = max(-1, min(near / EDGE, 1))
            return -round(near * abs(near) * 24)
        down, right = push(pos.y(), size.height()), push(pos.x(), size.width())
        bar = self.verticalScrollBar()
        bar.setValue(bar.value() + down)
        row = self._row_at(pos.y())
        if right and not down and row is not None and self._max_offset(row):
            self._set_offset(row, self._offset(row) + right)
        if down or right:
            self._move_drag(pos)

    def cancel_drag(self):
        """動かすのをやめる。動かしていたら True。"""
        self.hold_timer.stop()
        active, self.drag = self.drag is not None, None
        if active:
            self.edge_timer.stop()
            self.lift_anim.stop()
            self.viewport().setCursor(Qt.ArrowCursor)
            self.viewport().update()
        return active

    def _drop(self):
        drag = self.drag
        self.cancel_drag()
        if not drag['moved'] or not drag['target']:
            return
        row, place = drag['target']
        shelf, before, after = self.shelves[row], None, None
        if place is not None:
            i = place[0] * self.layout_rows[row][3] + place[1]
            before = next((b for b in shelf.books[i:] if b.path not in drag['paths']), None)
            after = next((b for b in reversed(shelf.books[:i]) if b.path not in drag['paths']), None)
        self.books_dropped.emit(drag['books'], shelf, before, after)

    def focusOutEvent(self, event):
        self.cancel_drag()
        super().focusOutEvent(event)

    # ---- 操作 ----
    def resizeEvent(self, event):
        self.relayout()

    def scrollContentsBy(self, dx, dy):
        if self.drag:
            self._move_drag(self.drag['pos'])
            return
        self._update_hover(QPointF(self.viewport().mapFromGlobal(self.cursor().pos())))
        self.viewport().update()

    def _set_offset(self, row, value):
        self.offsets[self.shelves[row].key] = max(0, min(round(value), self._max_offset(row)))
        self.viewport().update()

    def _stop_slide(self):
        if self.anim:
            self.anim.stop()

    def _page(self, row, side):
        """送りボタン: 見えている冊数ぶん、なめらかに動かす。"""
        count = max(1, (self.viewport().width() - self._left(row) - MARGIN) // self.step - 1)
        target = self._offset(row) + side * count * self.step
        key = self.shelves[row].key
        self.anim = QVariantAnimation(self, duration=220)
        self.anim.setStartValue(float(self._offset(row)))
        self.anim.setEndValue(float(max(0, min(target, self._max_offset(row)))))

        def step(value):
            self.offsets[key] = round(value)
            self.viewport().update()
        self.anim.valueChanged.connect(step)
        self.anim.start()

    def _drag_track(self, row, x, grab):
        track = self._header(row)[4]
        if track:
            size = self._thumb(row, track).width()
            self._set_offset(row, (x - grab - track.x()) / max(1, track.width() - size) * self._max_offset(row))

    def wheelEvent(self, event):
        delta = event.angleDelta()
        pos = event.position()
        row = self._row_at(pos.y())
        control = self._control_at(pos)
        # Shift を押しているか、見出しの横スクロールバーの上なら横に動かす
        on_track = control is not None and control[0] == 'track'
        sideways = delta.x() or (delta.y() if event.modifiers() & Qt.ShiftModifier or on_track else 0)
        if sideways and row is not None:
            self._stop_slide()
            self._set_offset(row, self._offset(row) - sideways / 120 * 150 * self.speed)
        elif not sideways:
            bar = self.verticalScrollBar()
            bar.setValue(bar.value() - round(delta.y() / 120 * 130 * self.speed))
        event.accept()

    def _update_hover(self, pos):
        inside = self.viewport().rect().contains(pos.toPoint())
        control = self._control_at(pos) if inside else None
        hover = self._hit(pos) if inside and not control else None
        row = self._row_at(pos.y()) if inside else None
        if (hover, row) != (self.hover, self.hover_row):
            self.hover, self.hover_row = hover, row
            self.viewport().update()
        self.viewport().setCursor(Qt.PointingHandCursor if hover or control else Qt.ArrowCursor)

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        pos = event.position()
        self._stop_slide()
        control = self._control_at(pos)
        if control:
            kind, row, detail = control
            if kind == 'arrow':
                self._page(row, detail)
            elif kind == 'title':
                self.collapse_toggled.emit(self.shelves[row])
            else:
                thumb = self._thumb(row, detail)
                # つまみの外を押したら、つまみの中央をそこへ移す
                grab = pos.x() - thumb.x() if thumb.left() <= pos.x() <= thumb.right() else thumb.width() / 2
                self._drag_track(row, pos.x(), grab)
                self.press = ('track', row, grab)
            return
        row, hit = self._row_at(pos.y()), self._hit(pos)
        if hit and event.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier):
            self._pick(hit, event.modifiers())
            return
        self.press = ('shelf', row, pos, self._offset(row) if row is not None else 0, hit, False)
        if hit and self.shelves[hit[0]].books[hit[1]].path not in self.selected:
            self.clear_selection()
        if hit:
            self.anchor = hit
            self.current = hit
            self.viewport().update()
            if self.movable:
                self.hold_timer.start()

    def mouseMoveEvent(self, event):
        pos = event.position()
        if self.drag:
            self._move_drag(pos)
            return
        if self.press and event.buttons() & Qt.LeftButton:
            if self.press[0] == 'track':
                self._drag_track(self.press[1], pos.x(), self.press[2])
                return
            kind, row, start, offset, hit, dragging = self.press
            dx = pos.x() - start.x()
            if dragging or abs(dx) > 8:     # 横に引っぱったら棚を動かす。本は開かない
                self.hold_timer.stop()
                self.press = (kind, row, start, offset, hit, True)
                if row is not None:
                    self._set_offset(row, offset - dx)
            return
        self._update_hover(pos)

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        self.hold_timer.stop()
        if self.drag:
            self._drop()
            self._update_hover(event.position())
            return
        if not self.press:
            return
        press, self.press = self.press, None
        pos = event.position()
        if press[0] == 'shelf' and press[4] and not press[5] and self.selected:
            self.clear_selection()      # 選んだ本の1冊を普通に押したら、選ぶのをやめる
        if press[0] == 'shelf' and not self.double_click:
            hit, dragging = press[4:]
            if hit and not dragging and self._hit(pos) == hit:
                self.open_book.emit(self.shelves[hit[0]].books[hit[1]])
        self._update_hover(pos)

    def mouseDoubleClickEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        if self._control_at(event.position()):      # 見出しや送りボタンの連打は、押した回数だけ効かせる
            self.mousePressEvent(event)
            return
        hit = self._hit(event.position())
        if hit and self.double_click:
            self.current = hit
            self.open_book.emit(self.shelves[hit[0]].books[hit[1]])

    def contextMenuEvent(self, event):
        if self.cancel_drag():
            return
        pos, where = QPointF(event.pos()), event.globalPos()
        hit = self._hit(pos)
        if event.reason() == event.Reason.Keyboard:
            hit = self.current
            if hit:
                where = self.viewport().mapToGlobal(self._book_rect(*hit).center().toPoint())
        if hit:
            if self.shelves[hit[0]].books[hit[1]].path not in self.selected:
                self.clear_selection()
            self.current = hit
            self.viewport().update()
            self.book_menu.emit(self.shelves[hit[0]].books[hit[1]], where)
        else:
            row = self._row_at(pos.y())
            if row is not None:
                self.shelf_menu.emit(self.shelves[row], where)

    def _tip(self, s, book):
        """カーソルを重ねたときに出す文字。設定で選んだ項目だけを出す。"""
        def day(name, when):
            return '%s %s' % (name, time.strftime('%Y/%m/%d', time.localtime(when)))
        info = s.info(book) if s.single else {'title': book.title, 'circle': '', 'author': ''}
        rating, read = self.store.ratings.get(book.path), self.store.reads.get(book.path)
        memo = self.store.memos.get(book.path, '')
        tags = self.store.tags.get(book.path)
        marks = [('marks', '♥ お気に入り' if book.path in self.store.favorites else ''),
                 ('marks', '★' * rating + '☆' * (5 - rating) if rating else ''),
                 ('new', '新着' if self.store.is_new(book, self.new_days) else ''),
                 ('read', day('既読', read) if isinstance(read, int) else ''),
                 ('added', day('追加', book.added) if book.added else '')]
        lines = [('title', info['title']),
                 ('publisher', '' if s.single else book.publisher or s.publisher),
                 ('released', '発売: ' + show_date(self.store.dates[book.path]) if book.path in self.store.dates else ''),
                 ('author', info['circle'] and 'サークル: ' + info['circle']),
                 ('author', (info['author'] and '作者: ' + info['author']) if s.single else book.author or s.author),
                 ('tags', 'タグ: ' + '、'.join(tags) if tags else ''),
                 ('title', book.title if book.title != info['title'] else '')]
        texts = [text for kind, text in lines if kind in self.tips]
        texts.append('   '.join(text for kind, text in marks if text and kind in self.tips))
        if 'memo' in self.tips and memo:
            texts.append('メモ: ' + (memo if len(memo) <= 200 else memo[:200] + '…'))
        texts.append(book.error if book.state == FAILED else '')
        if book.volumes:
            texts.append('⚠ 1つの書庫に%d巻入っています。NeeView では全巻で1冊になります。\n'
                         '   巻ごとに読むには、右クリックの「この書庫を解凍…」で分けてください' % book.volumes)
        return '\n'.join(filter(None, texts))

    def viewportEvent(self, event):
        if event.type() == QEvent.ToolTip:
            hit = None if self.drag else self._hit(QPointF(event.pos()))
            if hit:
                text = self._tip(self.shelves[hit[0]], self.shelves[hit[0]].books[hit[1]])
                if text:
                    QToolTip.showText(event.globalPos(), text, self.viewport())
                else:
                    QToolTip.hideText()
            else:
                QToolTip.hideText()
            return True
        if event.type() == QEvent.Leave and (self.hover or self.hover_row is not None):
            self.hover = self.hover_row = None
            self.viewport().update()
        return super().viewportEvent(event)

    def keyPressEvent(self, event):
        key = event.key()
        bar = self.verticalScrollBar()
        if key in (Qt.Key_Return, Qt.Key_Enter) and self.current:
            self.open_book.emit(self.current_book())
        elif key in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down) and self.shelves:
            self._move_selection(key)
        elif key in (Qt.Key_Home, Qt.Key_End):
            bar.setValue(bar.minimum() if key == Qt.Key_Home else bar.maximum())
        else:
            super().keyPressEvent(event)

    def _move_selection(self, key):
        opened = [r for r in range(len(self.shelves)) if self._is_open(r) and self.shelves[r].books]
        if not opened:
            return
        if self.current is None or self.current[0] not in opened:
            start = self._row_at(0) or 0
            self.current = next((r for r in opened if r >= start), opened[-1]), 0
        else:
            row, i = self.current
            per_line, count = self.layout_rows[row][3], len(self.shelves[row].books)
            at = opened.index(row)
            if key in (Qt.Key_Left, Qt.Key_Right):
                i = max(0, min(i + (1 if key == Qt.Key_Right else -1), count - 1))
            elif key == Qt.Key_Down:
                if i // per_line < (count - 1) // per_line:
                    i += per_line
                elif at + 1 < len(opened):
                    row, i = opened[at + 1], i % per_line
            elif i >= per_line:
                i -= per_line
            elif at > 0:
                row = opened[at - 1]
                above, total = self.layout_rows[row][3], len(self.shelves[row].books)
                i = (total - 1) // above * above + i % per_line
            self.current = row, min(i, len(self.shelves[row].books) - 1)
        self._reveal(*self.current)

    def _reveal(self, row, i):
        bar, height = self.verticalScrollBar(), self.viewport().height()
        line, col = divmod(i, self.layout_rows[row][3])
        top = self.tops[row] + (self.header + line * self.line_h if line else 0)
        bottom = self.tops[row] + self.header + (line + 1) * self.line_h
        if top < bar.value():
            bar.setValue(top)
        elif bottom > bar.value() + height:
            bar.setValue(bottom - height)
        x, offset = col * self.step, self._offset(row)
        right = x + self.cell_w + self._left(row) + MARGIN - self.viewport().width()
        if x < offset or right > offset:
            self._set_offset(row, x if x < offset else right)
        self.viewport().update()
