"""重複した本を左右に並べ、同じページを同時にめくって見比べる画面。本は読み取るだけ。"""
import base64
import json
import os
import subprocess
import threading
from collections import OrderedDict

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QSignalBlocker, Signal
from PySide6.QtGui import QColor, QImage, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QSlider, QVBoxLayout, QWidget)

from cover_jobs import COMMAND, TIMEOUT

MAX_PANES = 4
KEEP = 8                # 1冊につき覚えておくページ数
ZOOMS = (1, 1.5, 2, 3, 4, 6, 8)


class PageLoader(QObject):
    """1冊分のページを、裏方プロセスで読む。壊れた本で落ちても、この画面には影響しない。"""
    listed = Signal(object)             # 裏方の返事 (names か error)
    loaded = Signal(int, object, object)    # 何枚目か, QImage (失敗時 None), 裏方の返事
    matched = Signal(object)            # ask() / match() への返事。job に頼んだ内容が入る
    extra_first = False                 # ask() で頼んだ仕事を、ページより先にするか

    def __init__(self, book):
        super().__init__()
        self.book = {'path': book.path, 'kind': book.kind}
        self.cond = threading.Condition()
        self.names = None
        self.wanted = []                # 読むページ。前にあるものほど先
        self.extra = None               # ページ以外の仕事。次を頼むと、まだ始めていない前の分は捨てる
        self.closing = False
        self.proc = None
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def want(self, indexes):
        with self.cond:
            self.wanted = list(indexes)
            self.cond.notify()

    def match(self, job):
        self.ask({'do': 'match', **job, 'right': self.book})

    def ask(self, job):
        with self.cond:
            self.extra = job
            self.cond.notify()

    def _page_job(self, index):
        return {'do': 'page', **self.book, 'name': self.names[index]}

    @staticmethod
    def decode(reply):
        return base64.b64decode(reply.pop('data', ''))

    def close(self):
        with self.cond:
            self.closing = True
            self.cond.notify()
            if self.proc:
                self.proc.kill()
        self.thread.join(2)

    def _ask(self, job):
        timer = None
        try:
            with self.cond:
                if self.closing:
                    return {'ok': False, 'error': ''}
                if self.proc is None:
                    self.proc = subprocess.Popen(COMMAND, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                 stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
                proc = self.proc
            timer = threading.Timer(TIMEOUT, proc.kill)
            timer.daemon = True
            timer.start()
            proc.stdin.write((json.dumps(job) + '\n').encode('ascii'))
            proc.stdin.flush()
            return json.loads(proc.stdout.readline())
        except (OSError, ValueError):
            self._stop()
            return {'ok': False, 'error': 'ページを読めませんでした'}
        finally:
            if timer:
                timer.cancel()

    def _stop(self):
        with self.cond:
            proc, self.proc = self.proc, None
        if proc:
            for step in (proc.kill, proc.wait, proc.stdin.close, proc.stdout.close):
                try:
                    step()
                except OSError:
                    pass

    def _run(self):
        reply = self._ask({'do': 'pages', **self.book})
        self.names = reply.get('names', [])
        self._emit(self.listed, reply)
        while True:
            with self.cond:
                while not (self.closing or self.wanted or self.extra):
                    self.cond.wait()
                if self.closing:
                    break
                index = job = None
                if self.wanted and not (self.extra and self.extra_first):
                    index = self.wanted.pop(0)
                else:
                    job, self.extra = self.extra, None
            if job:
                self._emit(self.matched, {**self._ask(job), 'job': job})
            elif 0 <= index < len(self.names):
                reply = self._ask(self._page_job(index))
                image = QImage.fromData(self.decode(reply)) if reply['ok'] else QImage()
                if reply['ok'] and image.isNull():
                    reply = {'ok': False, 'error': 'この画像は表示できません'}
                self._emit(self.loaded, index, None if image.isNull() else image, reply)
        self._stop()

    @staticmethod
    def _emit(signal, *args):
        try:
            signal.emit(*args)
        except RuntimeError:
            pass                # 読んでいる間に画面が閉じられた


class PageView(QWidget):
    """1ページを描く。拡大率と位置は、すべての本で共通のものを使う。"""

    def __init__(self, window):
        super().__init__()
        self.window_ = window
        self.image, self.text = None, '読み込み中…'
        self.scaled, self.scaled_key = None, None
        self.drag = None
        self.setMinimumSize(160, 200)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def show_page(self, image, text=''):
        self.image, self.text, self.scaled_key = image, text, None
        self.update()

    def _size(self, zoom):
        """表示する大きさ。解像度が違っても、どの本も同じ大きさに見えるように画面へ合わせる。"""
        scale = min(self.width() / self.image.width(), self.height() / self.image.height()) * zoom
        return self.image.width() * scale, self.image.height() * scale

    def _rect(self):
        w, h = self._size(self.window_.zoom)
        cx, cy = (0.5 if size <= room else min(max(c, room / 2 / size), 1 - room / 2 / size)
                  for c, size, room in zip(self.window_.center, (w, h), (self.width(), self.height())))
        return QRectF(self.width() / 2 - cx * w, self.height() / 2 - cy * h, w, h)

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor('#15100d'))
        if self.image is None:
            p.setPen(QColor('#b9a28a'))
            p.drawText(self.rect(), Qt.AlignCenter | Qt.TextWordWrap, self.text)
            return
        rect, ratio = self._rect(), self.devicePixelRatioF()
        w, h = round(rect.width() * ratio), round(rect.height() * ratio)
        image = self.image
        if w < image.width():       # 縮めるときは、網点がちらつかないよう丁寧に縮小する
            if self.scaled_key != (w, h):
                self.scaled = image.scaled(max(1, w), max(1, h), Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
                self.scaled_key = (w, h)
            image = self.scaled
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.drawImage(rect, image, QRectF(image.rect()))

    def wheelEvent(self, event):
        steps = self.window_.wheel_steps(event.angleDelta().y())
        if steps and event.modifiers() & Qt.ControlModifier:
            self.zoom_at(event.position(), steps)
        elif steps:
            self.window_.turn(-steps)
        event.accept()

    def zoom_at(self, pos, steps):
        """カーソルの下の絵が動かないように拡大する。"""
        zoom = ZOOMS[min(max(ZOOMS.index(self.window_.zoom) + steps, 0), len(ZOOMS) - 1)]
        if self.image is None:
            return
        rect = self._rect()
        at = (pos.x() - rect.x()) / rect.width(), (pos.y() - rect.y()) / rect.height()
        w, h = self._size(zoom)
        self.window_.look(zoom, (at[0] - (pos.x() - self.width() / 2) / w, at[1] - (pos.y() - self.height() / 2) / h))

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.image is not None:
            rect = self._rect()
            center = ((self.width() / 2 - rect.x()) / rect.width(), (self.height() / 2 - rect.y()) / rect.height())
            self.drag = event.position(), center

    def mouseMoveEvent(self, event):
        if self.drag and self.image is not None:
            start, center = self.drag
            w, h = self._size(self.window_.zoom)
            move = event.position() - start
            self.window_.look(self.window_.zoom, (center[0] - move.x() / w, center[1] - move.y() / h))

    def mouseReleaseEvent(self, _):
        self.drag = None

    def mouseDoubleClickEvent(self, event):
        if self.window_.zoom > 1:
            self.window_.look(1, (0.5, 0.5))
        else:
            self.zoom_at(event.position(), ZOOMS.index(3))


class Pane:
    """1冊分の状態。"""

    def __init__(self, book):
        self.book = book
        self.shift = 0          # 先頭の本と比べて何枚ずらすか
        self.count = None       # 枚数。調べ終わるまで None
        self.note = ''          # 読めない理由など
        self.pages = OrderedDict()      # 何枚目か -> (QImage か None, 裏方の返事)
        self.loader = PageLoader(book)


class CompareWindow(QDialog):
    def __init__(self, main, title, books, parent):
        super().__init__(parent, Qt.Window)
        self.main = main
        self.setWindowTitle('並べて比べる - ' + title)
        self.resize(1280, 860)
        self.zoom, self.center = 1, (0.5, 0.5)
        self.page = 0           # 先頭の本の何枚目か
        self.wheel = 0
        self.waiting = self.failed = 0  # ずれ合わせの、返事待ちの数と見つからなかった数
        self.panes = [Pane(b) for b in books[:MAX_PANES]]

        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        row.setSpacing(6)
        for i, pane in enumerate(self.panes):
            row.addLayout(self._pane_ui(i, pane), 1)
        layout.addLayout(row, 1)
        bottom = QHBoxLayout()
        bottom.addWidget(self._button('前のページ', lambda: self.turn(-1)))
        bottom.addWidget(self._button('次のページ', lambda: self.turn(1)))
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 0)
        self.slider.valueChanged.connect(self.go)
        bottom.addWidget(self.slider, 1)
        self.align_button = self._button('今のページで合わせ直す', lambda: self.align([self.page]))
        self.align_button.setToolTip('左端の本の今のページと同じ絵を、ほかの本から探して合わせます')
        bottom.addWidget(self.align_button)
        layout.addLayout(bottom)
        self.message = QLabel(objectName='note')
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.help = 'ホイール・← →: めくる　　Ctrl+ホイール・ダブルクリック: 拡大(全部の本が同じ場所を拡大)　　' \
                    '引っぱる: 拡大中の移動　　「−1」「+1」: その本だけずらす'
        self.message.setText(self.help)
        for keys, action in ((('Right', 'PgDown', 'Space'), lambda: self.turn(1)),
                             (('Left', 'PgUp', 'Backspace'), lambda: self.turn(-1)),
                             (('Home',), lambda: self.go(self.slider.minimum())),
                             (('End',), lambda: self.go(self.slider.maximum()))):
            for key in keys:
                QShortcut(QKeySequence(key), self, action)
        self.slider.setFocusPolicy(Qt.NoFocus)

    @staticmethod
    def _button(text, action):
        button = QPushButton(text, autoDefault=False)
        button.setFocusPolicy(Qt.NoFocus)
        button.clicked.connect(lambda: action())
        return button

    def _pane_ui(self, i, pane):
        box = QVBoxLayout()
        book = pane.book
        path = book.path.rstrip(os.sep)
        name = QLabel('%s\n%s' % (os.path.basename(os.path.dirname(path)), os.path.basename(path)))
        name.setToolTip(path)
        name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        box.addWidget(name)
        pane.view = PageView(self)
        box.addWidget(pane.view, 1)
        pane.info = QLabel('')
        pane.info.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        box.addWidget(pane.info)
        line = QHBoxLayout()
        if i:
            line.addWidget(self._button('−1', lambda: self.move_pane(pane, -1)))
            line.addWidget(self._button('+1', lambda: self.move_pane(pane, 1)))
        line.addStretch()
        line.addWidget(self._button('エクスプローラーで表示',
                                    lambda: subprocess.Popen('explorer /select,"%s"' % path)))
        box.addLayout(line)
        pane.loader.listed.connect(lambda reply: self._listed(pane, reply))
        pane.loader.loaded.connect(lambda index, image, reply: self._loaded(pane, index, image, reply))
        pane.loader.matched.connect(lambda reply: self._matched(pane, reply))
        return box

    # ---- ページ ----
    def _listed(self, pane, reply):
        pane.count = len(reply.get('names', []))
        pane.note = reply.get('error', '')
        if reply.get('truncated'):
            pane.note = 'この形式の rar は最初の%d枚しか読めません' % pane.count
        self._set_range()
        self._show()
        if all(p.count is not None for p in self.panes):
            first = self.panes[0].count
            self.align(sorted({first * k // 10 for k in (3, 5, 7)}, key=lambda n: abs(n - first // 2)))

    def _set_range(self):
        known = [p for p in self.panes if p.count]
        with QSignalBlocker(self.slider):
            self.slider.setRange(min((-p.shift for p in known), default=0),
                                 max((p.count - 1 - p.shift for p in known), default=0))
            self.slider.setValue(self.page)
        self.page = self.slider.value()

    def wheel_steps(self, delta):
        self.wheel += delta
        steps = int(self.wheel / 120)
        self.wheel -= steps * 120
        return steps

    def turn(self, step):
        self.go(self.page + step)

    def go(self, page):
        page = min(max(page, self.slider.minimum()), self.slider.maximum())
        if page != self.page:
            self.page = page
            with QSignalBlocker(self.slider):
                self.slider.setValue(page)
            self._show()

    def move_pane(self, pane, step):
        pane.shift += step
        self._set_range()
        self._show()

    def look(self, zoom, center):
        self.zoom = zoom
        self.center = tuple(min(max(c, 0), 1) for c in center)
        for p in self.panes:
            p.view.update()

    def _show(self):
        for pane in self.panes:
            self._show_pane(pane)
            at = self.page + pane.shift
            near = [at, at + 1, at - 1, at + 2]
            pane.loader.want([n for n in near if n not in pane.pages and 0 <= n < (pane.count or 0)])

    def _show_pane(self, pane):
        at = self.page + pane.shift
        if pane.count is None:
            return
        if not 0 <= at < pane.count:
            pane.view.show_page(None, pane.note or 'この本には、ここに当たるページがありません')
            pane.info.setText('全%d枚' % pane.count if pane.count else '')
            return
        place = '%d / %d枚' % (at + 1, pane.count) + ('  (%+d枚ずらし)' % pane.shift if pane.shift else '')
        if at not in pane.pages:
            pane.info.setText(place + '   読み込み中…')      # 読めるまで前のページを出しておく
            return
        pane.pages.move_to_end(at)
        image, reply = pane.pages[at]
        pane.view.show_page(image, reply.get('error', ''))
        if image is not None:
            size = reply['bytes']
            place += '   %d×%d   %s   %s' % (reply['width'], reply['height'], reply['format'],
                                             '%.1f MB' % (size / 2 ** 20) if size >= 2 ** 20 else '%d KB' % (size / 1024))
        pane.info.setText(place + ('   ' + pane.note if pane.note else ''))

    def _loaded(self, pane, index, image, reply):
        pane.pages[index] = image, reply
        while len(pane.pages) > KEEP:
            pane.pages.popitem(last=False)
        if index == self.page + pane.shift:
            self._show_pane(pane)

    # ---- ずれを合わせる ----
    def align(self, samples):
        """先頭の本の samples 枚目と同じ絵を、ほかの本から探す。"""
        first = self.panes[0]
        if not first.count:
            return
        samples = [n for n in samples if 0 <= n < first.count]
        targets = [p for p in self.panes[1:] if p.count]
        if not samples or not targets:
            return
        self.waiting, self.failed = len(targets), 0
        self.align_button.setEnabled(False)
        self.message.setText('同じページを探しています…')
        for p in targets:
            p.loader.match({'left': first.loader.book, 'samples': samples, 'shift': p.shift})

    def _matched(self, pane, reply):
        self.waiting -= 1
        if reply.get('shift') is None:
            self.failed += 1
        elif reply['shift'] != pane.shift:
            pane.shift = reply['shift']
            self._set_range()
            self._show()
        if self.waiting <= 0:
            self.align_button.setEnabled(True)
            self.message.setText('同じ絵のページが見つかりません。中身の違う本か、片方だけ見開き2ページで1枚の本かもしれません。削除する前に確かめてください。'
                                 '同じ本なら「−1」「+1」でずらすか、別のページで「今のページで合わせ直す」を押してください。'
                                 if self.failed else self.help)

    def closeEvent(self, event):
        for p in self.panes:
            p.loader.close()
        event.accept()
        self.deleteLater()

    def reject(self):       # Esc でも closeEvent を通して裏方を片付ける
        self.close()
