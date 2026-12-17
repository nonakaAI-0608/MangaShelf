"""表紙作りの裏方プロセスを管理する。落ちたり固まったりしても、その本だけ失敗にして続ける。"""
import json
import os
import subprocess
import sys
import threading
import traceback

from PySide6.QtCore import QObject, Signal

from library import FAILED, READY, clean_author, clean_publisher

WORKERS = 3
TIMEOUT = 90        # 1冊にかける最大秒数

if getattr(sys, 'frozen', False):
    COMMAND = [sys.executable, '--worker']
else:
    COMMAND = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'launcher.py'), '--worker']


class NovelJobs(QObject):
    """小説を、裏で1冊ずつ PDF に変換する。"""
    done = Signal(object, str, str)     # Book, PDF の場所, 失敗した理由 (どちらかは空)

    def __init__(self, folder):
        super().__init__()
        self.folder = folder
        self.lock = threading.Lock()
        self.waiting = set()            # 変換中と順番待ちの本の path
        self.closing = False
        self.threads = []

    def start(self, book, size):
        if book.path not in self.waiting:
            self.waiting.add(book.path)
            self.threads = [t for t in self.threads if t.is_alive()]
            self.threads.append(threading.Thread(target=self._run, args=(book, size), daemon=True))
            self.threads[-1].start()

    def _run(self, book, size):
        import novel        # 小説を開くときだけ読み込み、起動を遅くしない
        pdf = error = ''
        with self.lock:
            if self.closing:
                return
            try:
                pdf = novel.convert(self.folder, book.path, size, lambda: self.closing)
            except Exception as e:
                error = str(e) or type(e).__name__
                if not isinstance(e, novel.NovelError):
                    traceback.print_exc()
        if not self.closing:
            self.done.emit(book, pdf, error)

    def close(self):
        self.closing = True
        for t in self.threads:
            t.join(8)


class CoverJobs(QObject):
    finished_one = Signal(object)       # 終わった本 (Book)

    def __init__(self, store):
        super().__init__()
        self.store = store
        self.lock = threading.Condition()
        self.pending = {}               # path -> Book (順番つき)
        self.urgent = []                # 画面に見えている本の path
        self.closing = False
        self.procs = set()
        self.threads = [threading.Thread(target=self._run, daemon=True) for _ in range(WORKERS)]
        for t in self.threads:
            t.start()

    def set_books(self, books):
        with self.lock:
            self.pending = {b.path: b for b in books}
            self.lock.notify_all()

    def add(self, book):
        with self.lock:
            self.pending[book.path] = book
            self.lock.notify()

    def set_urgent(self, paths):
        with self.lock:
            self.urgent = list(paths)

    def close(self):
        with self.lock:
            self.closing = True
            self.pending = {}
            self.lock.notify_all()
            procs = list(self.procs)
        for p in procs:
            try:
                p.kill()
            except OSError:
                pass
        for t in self.threads:
            t.join(2)

    def _next(self, wait):
        """次の本。見えている本を先にする。"""
        with self.lock:
            if not self.pending and not self.closing:
                self.lock.wait(wait)
            if self.closing or not self.pending:
                return None
            for path in self.urgent:
                if path in self.pending:
                    return self.pending.pop(path)
            return self.pending.pop(next(iter(self.pending)))

    def _job(self, book):
        return {'path': book.path, 'kind': book.kind, 'out': self.store.thumb_path(book),
                'position': self.store.crops.get(book.path), 'image': self.store.covers.get(book.path)}

    def _finish(self, book, reply):
        book.state, book.error = (READY, '') if reply['ok'] else (FAILED, reply['error'])
        book.spine, book.color = reply.get('spine', 0), reply.get('color', '')
        book.publisher = clean_publisher(reply.get('publisher', ''))
        book.author = clean_author(reply.get('authors', []))
        self.store.save_cover(book)

    def _start(self):
        proc = subprocess.Popen(
            COMMAND, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
        with self.lock:
            self.procs.add(proc)
            if self.closing:
                proc.kill()
        return proc

    def _stop(self, proc):
        if proc is None:
            return
        with self.lock:
            self.procs.discard(proc)
        for step in (proc.stdin.close, proc.kill, proc.wait, proc.stdout.close):
            try:
                step()
            except OSError:
                pass

    def _run(self):
        proc = None
        while True:
            book = self._next(5 if proc else None)
            if self.closing:
                self._stop(proc)
                return
            if book is None:
                self._stop(proc)        # 仕事がなくなったらプロセスを片付けてメモリを空ける
                proc = None
                continue
            reply, timed_out = None, []
            try:
                if proc is None or proc.poll() is not None:
                    self._stop(proc)
                    proc = self._start()
                job = self._job(book)
                timer = threading.Timer(TIMEOUT, lambda p=proc: (timed_out.append(1), p.kill()))
                timer.daemon = True
                timer.start()
                try:
                    proc.stdin.write((json.dumps(job) + '\n').encode('ascii'))
                    proc.stdin.flush()
                    reply = json.loads(proc.stdout.readline())
                finally:
                    timer.cancel()
            except (OSError, ValueError):
                self._stop(proc)
                proc = None
            if self.closing:
                continue
            if reply is None:
                reply = {'ok': False, 'error': '時間がかかりすぎたため中止しました' if timed_out
                         else '読み込み中に異常終了しました(壊れている可能性)'}
            self._finish(book, reply)
            self.finished_one.emit(book)


class InsideJobs(CoverJobs):
    """書庫の中に何巻も入っていないかを調べる。一度調べた書庫は、変わるまで調べ直さない。"""

    def _job(self, book):
        return {'do': 'inside', 'path': book.path}

    def _finish(self, book, reply):
        self.store.set_inside(book, reply.get('volumes', []))


class MeasureJobs(CoverJobs):
    """重複の比較用に、画像の大きさ・枚数・容量を調べる。"""

    def _job(self, book):
        return {'do': 'measure', 'path': book.path, 'kind': book.kind}

    def _finish(self, book, reply):
        self.store.save_measure(book, reply)
