"""画像フォルダの本を、1冊ずつ無圧縮の zip にまとめる。

元のフォルダは、できた zip を読み直して中身がすべて一致すると確かめてから、ごみ箱へ移す。
途中で失敗したり止めたりしたら、作りかけの zip を消し、元のフォルダはそのまま残す。
"""
import ctypes
import hashlib
import os
import shutil
import stat
import threading
import time
import zipfile

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox

import trash
from add_books import TEMP, Stopped
from extract import JUNK, ExtractError, compare
from library import ARCHIVE_EXTS, BOOK_EXTS, is_under, split_folder_name, split_tag
from tasks import Task

CHUNK = 1 << 20
SPARE = 200 * 2 ** 20       # ドライブに残しておく空き


class PackError(Exception):
    """まとめられない理由。"""


LINKS = (stat.IO_REPARSE_TAG_SYMLINK, stat.IO_REPARSE_TAG_MOUNT_POINT)


def _is_link(path):
    return os.lstat(path).st_reparse_tag in LINKS


def listing(folder):
    """フォルダの中のすべて。({'/' 区切りの名前: (容量, 更新日時)}, 空のフォルダの一覧)

    容量と日時は、フォルダを読むと一緒に分かるものを使う。1つずつ調べると、数万ファイルでは何分もかかる。
    """
    files, empty = {}, []

    def look(path, inside):
        with os.scandir(path) as it:
            entries = list(it)
        if inside and not entries:
            empty.append(inside)
        for e in entries:
            st = e.stat(follow_symlinks=False)
            if st.st_reparse_tag in LINKS:
                raise PackError('中にショートカット(リンク)があります')
            if e.is_dir(follow_symlinks=False):
                look(e.path, inside + e.name + '/')
            elif e.name.lower() not in JUNK:
                files[inside + e.name] = st.st_size, st.st_mtime_ns
    look(folder, '')
    return files, empty


def target(folder):
    return folder + '.zip'


def twins(folder):
    """同じ場所にある、同じ名前の書庫。解凍した後に残してあるもの。"""
    return [folder + e for e in sorted(ARCHIVE_EXTS, key=lambda e: (e != '.zip', e)) if e != '.epub' and os.path.isfile(folder + e)]


def problem(book, books, single=()):
    """この本をまとめられない理由。まとめられるなら ''。

    books: 棚にあるすべての本 / single: 同人誌モードの本棚の番号。棚は場所だけで決まるので、まとめても変わらない
    """
    path = book.path
    if book.kind != 'folder':
        return '画像フォルダの本ではありません'
    if not os.path.isdir(path):
        return 'フォルダが見つかりません'
    if _is_link(path):
        return 'ショートカット(リンク)です'
    if os.path.lexists(path + '.epub'):
        return '同じ名前の epub がすでにあります'
    if any(b is not book and is_under(b.path, path) for b in books):
        return '中に別の本も入っています'
    # 頭文字の印のないフォルダは、本のファイルが直接入ると「作品」とみなされ、その下の別の作品まで同じ棚になる
    parent = os.path.dirname(path)
    name = os.path.basename(parent)
    if book.page not in single and os.path.normcase(book.folder) == os.path.normcase(parent) and not split_tag(name)[0] and not split_folder_name(name)[2] \
            and any(b.page == book.page and b.series_key != book.series_key and is_under(b.path, parent) for b in books) \
            and not any(b.kind != 'folder' and os.path.normcase(os.path.dirname(b.file)) == os.path.normcase(parent) for b in books):
        return '同じ場所に別の作品のフォルダもあるため、まとめると別々の棚が1つになってしまいます'
    return ''


def renamed_settings(values, shelf_key, old, new):
    """設定の中で本の場所や名前を覚えているところを、old から new に直した分だけ返す。shelf_key: 本のある棚"""
    before, after = os.path.normcase(old), os.path.normcase(new)
    names = {before: after, os.path.basename(before): os.path.basename(after)}
    changed = {}
    order = values['orders'].get(shelf_key)
    if order and any(n in names for n in order):
        changed['orders'] = {**values['orders'], shelf_key: [names.get(n, n) for n in order]}
    if any(before in group.split('|') for group in values['not_duplicates']):
        changed['not_duplicates'] = ['|'.join(sorted(after if p == before else p for p in group.split('|')))
                                     for group in values['not_duplicates']]

    def swap(paths):
        return [new if os.path.normcase(os.path.normpath(p)) == before else p for p in paths]
    pages = [{**p, 'works': swap(p['works']), 'excludes': swap(p['excludes'])} for p in values['pages']]
    if pages != values['pages']:
        changed['pages'] = pages
    return changed


def _copy(source, sink, digest, progress, stopped):
    size = 0
    while True:
        if stopped():
            raise Stopped
        data = source.read(CHUNK)
        if not data:
            return size
        digest.update(data)
        if sink:
            sink.write(data)
        size += len(data)
        progress(len(data))


def make_zip(folder, progress=lambda size: None, stopped=lambda: False):
    """folder.zip を作り、読み直して照合する。({名前: (容量, 更新日時)}) を返す。元のフォルダには触らない。"""
    files, empty = listing(folder)
    if not files:
        raise PackError('中にファイルがありません')
    if any(os.path.splitext(n)[1].lower() in BOOK_EXTS for n in files):
        raise PackError('中に別の本のファイルが入っています')
    out, parent = target(folder), os.path.dirname(folder)
    if shutil.disk_usage(parent).free < sum(s for s, _ in files.values()) + SPARE:
        raise PackError('ドライブの空きが足りません')
    if os.path.lexists(out):
        raise PackError('同じ名前の zip がすでにあります')
    temp = os.path.join(parent, TEMP + os.path.basename(out))
    if os.path.lexists(temp):
        raise PackError('前に途中で止まった zip が残っています。確かめて消してください: ' + temp)
    try:
        wrote = {}
        with open(temp, 'xb') as raw:
            with zipfile.ZipFile(raw, 'w', zipfile.ZIP_STORED) as z:
                for name in empty:
                    z.writestr(zipfile.ZipInfo(name), b'')
                for name, (size, changed) in files.items():
                    when = time.localtime(changed / 1e9)[:6]
                    info = zipfile.ZipInfo(name, min(max(when, (1980, 1, 1, 0, 0, 0)), (2107, 12, 31, 23, 59, 58)))
                    info.file_size = size
                    digest = hashlib.sha1()
                    with open(os.path.join(folder, *name.split('/')), 'rb') as f, z.open(info, 'w') as sink:
                        if _copy(f, sink, digest, progress, stopped) != size:
                            raise PackError('途中で中身が変わりました: ' + name)
                    wrote[name] = digest.digest()
            raw.flush()
            os.fsync(raw.fileno())
        with zipfile.ZipFile(temp) as z:        # できたファイルを読み直して、すべて一致するか
            if {i.filename for i in z.infolist() if not i.is_dir()} != set(files):
                raise PackError('できた zip の中身が元のフォルダと一致しませんでした')
            for name, expected in wrote.items():
                digest = hashlib.sha1()
                with z.open(name) as f:
                    _copy(f, None, digest, progress, stopped)
                if digest.digest() != expected:
                    raise PackError('できた zip の中身が元のフォルダと一致しませんでした: ' + name)
        if listing(folder) != (files, empty):
            raise PackError('作っている間に、元のフォルダの中身が変わりました')
        os.rename(temp, out)        # 同じ名前のファイルがあれば失敗し、上書きはしない
    except BaseException:
        if os.path.lexists(temp):
            os.remove(temp)
        raise
    return files, empty


def use_twin(folder, progress, stopped):
    """前からある同じ名前の書庫の中身がフォルダと同じなら、(書庫, listing の結果) を返す。書庫がなければ None。"""
    found = twins(folder)
    if not found:
        return None
    before, why = listing(folder), ''
    for path in found:
        why = compare(path, folder, progress, stopped)
        if why is None:
            raise Stopped
        if not why:
            return path, before
    raise PackError('同じ名前の %s がありますが、%s。どちらを残すか確かめてください' % (os.path.splitext(found[-1])[1][1:], why))


def replace(folder, before, archive=None):
    """できた zip を残して、元のフォルダをごみ箱へ移す。移せなければ zip を消して、元どおりにする。

    before: make_zip の結果 / archive: 前からあった書庫を使うなら、その場所。これは消さない
    """
    def undo():
        if not archive:
            os.remove(target(folder))
    if listing(folder) != before:
        undo()
        raise PackError('作った後に、元のフォルダの中身が変わりました')
    if trash.move(folder):
        return
    try:
        whole = listing(folder) == before
    except (OSError, PackError):
        whole = False
    if whole:
        undo()
        raise PackError('元のフォルダをごみ箱へ移せませんでした。ビューワーなどで開いていれば閉じてください')
    raise PackError('元のフォルダの一部だけがごみ箱へ移りました。書庫は中身を確かめてあるので残しました')


class _BinInfo(ctypes.Structure):
    _fields_ = [('cbSize', ctypes.c_uint32), ('size', ctypes.c_int64), ('count', ctypes.c_int64)]


def bin_used(path):
    """そのドライブのごみ箱に、今入っている容量。"""
    info = _BinInfo(ctypes.sizeof(_BinInfo))
    ok = ctypes.windll.shell32.SHQueryRecycleBinW(os.path.splitdrive(path)[0] + os.sep, ctypes.byref(info))
    return info.size if ok == 0 else 0


def plan(books, everything, note=lambda done: True, single=()):
    """(まとめる本 [(本, 容量)], できない本 [(本, 理由)])。ごみ箱に入りきる分だけにする。

    note が偽を返したら、途中でやめて None を返す。
    """
    ready, refused, used, free = [], [], {}, {}
    for i, b in enumerate(books):
        if not note(i):
            return None
        try:
            reason = problem(b, everything, single)
            size = 0 if reason else sum(s for s, _ in listing(b.path)[0].values())
        except (OSError, PackError) as e:
            reason = str(e)
        if not reason:
            drive = os.path.splitdrive(b.path)[0].lower()
            if drive not in used:
                used[drive], free[drive] = bin_used(b.path), shutil.disk_usage(b.path).free - SPARE
            # 上限を超えると、Windows はごみ箱の古いものから完全に消してしまう
            reason = trash.bin_problem(b.path, size)
            if not reason and trash.bin_problem(b.path, used[drive] + size):
                reason = 'ごみ箱がいっぱいになります。ごみ箱を空にしてから、もう一度お試しください'
            need = 0 if reason or twins(b.path) else size
            if not reason and need > free[drive]:
                reason = 'ドライブの空きが足りません'
            if not reason:
                used[drive] += size
                free[drive] -= need
        if reason:
            refused.append((b, reason))
        else:
            ready.append((b, size))
    return ready, refused


def reasons(items, limit=8):
    lines = ['%s\n    %s' % (b.title, reason) for b, reason in items[:limit]]
    return '\n'.join(lines + (['ほか%d冊' % (len(items) - limit)] if len(items) > limit else []))


def size_text(size):
    return '%.1f GB' % (size / 2 ** 30) if size >= 2 ** 30 else '%d MB' % max(1, round(size / 2 ** 20))


def ask(parent, ready, refused):
    """確かめる。進めるなら True。"""
    if not ready:
        QMessageBox.information(parent, 'zip にまとめる', 'まとめられる本がありません。\n\n' + reasons(refused))
        return False
    old = sum(bool(twins(b.path)) for b, _ in ready)
    box = QMessageBox(QMessageBox.Question, 'zip にまとめる',
                      '%d冊 (%s) のフォルダを、1冊ずつ zip にまとめますか?\n\n%s%s\n\n'
                      '・同じ場所に「フォルダ名.zip」を作ります。画像はそのままで、画質は変わりません\n'
                      '・中身がすべて一致することを確かめてから、元のフォルダをごみ箱へ移します\n'
                      '・発売日・既読・タグ・移した棚などの記録は、zip に引き継ぎます\n'
                      '・ごみ箱を空にするまでは、ドライブの空きが %s ほど減ります%s%s' % (
                          len(ready), size_text(sum(s for _, s in ready)), '\n'.join('  ' + b.title for b, _ in ready[:6]),
                          '\n  ほか%d冊' % (len(ready) - 6) if len(ready) > 6 else '', size_text(sum(s for _, s in ready)),
                          '\n・%d冊は、同じ名前の書庫が残っています。中身がフォルダと同じことを確かめて、その書庫を使います' % old
                          if old else '',
                          '\n\nまとめられない本 (%d冊):\n%s' % (len(refused), reasons(refused, 4)) if refused else ''),
                      QMessageBox.NoButton, parent)
    box.setTextFormat(Qt.PlainText)
    yes = box.addButton('zip にまとめる', QMessageBox.AcceptRole)
    box.setDefaultButton(box.addButton('キャンセル', QMessageBox.RejectRole))
    box.exec()
    return box.clickedButton() is yes


class PackTask(Task):
    """本棚を止めずに、1冊ずつまとめる。元のフォルダをごみ箱へ移すのと、本棚の入れ替えは、確認画面などが閉じているときに行う。"""
    after_scan = True

    def __init__(self, ready, current, finished, ended):
        """ready: plan の結果 / current(): (棚にあるすべての本, 同人誌モードの本棚の番号) / finished(本, 書庫): 1冊ごとに呼ぶ / ended(作業)"""
        super().__init__()
        self.ready, self.current, self.finished, self.ended = ready, current, finished, ended
        self.count = len(ready)
        self.made, self.failed = [], []         # できた本 / できなかった本 [(本, 理由)]
        self.asking, self.go = False, threading.Event()         # ごみ箱へ移してよいか
        self.result, self.turn = None, threading.Event()        # 入れ替えを待っている (本, 書庫)

    def prepare(self):
        self.books, self.single = self.current()
        books = {b.path: b for b in self.books}
        self.failed += [(b, '棚に見つかりません。前の作業で変わった本です') for b, _ in self.ready if b.path not in books]
        self.ready = [(books[b.path], size) for b, size in self.ready if b.path in books]
        return bool(self.ready)

    def work(self):
        if self.waited:         # 前の作業で、ごみ箱やドライブの空きが変わっている
            self.now = 'フォルダの中を確かめています…'
            found = plan([b for b, _ in self.ready], self.books, lambda done: not self.stop, self.single)
            if found is None:
                return
            self.ready = found[0]
            self.failed += found[1]
        self.total = sum(s for _, s in self.ready) * 2          # 書くのと、読み直すの
        for i, (b, size) in enumerate(self.ready):
            if self.stop:
                return
            start, self.now = self.size, 'zip にまとめています  %d / %d冊  %s' % (i + 1, len(self.ready), b.title)
            try:
                self._pack(b)
            except Stopped:
                return
            except ExtractError as e:
                self.failed.append((b, '同じ名前の書庫を確かめられませんでした (%s)' % e))
            except Exception as e:
                self.failed.append((b, '使用中か、書き込めない場所です' if isinstance(e, PermissionError) else str(e)))
            self.size = start + size * 2

    def _pack(self, b):
        def stopped():
            return self.stop
        archive, before = use_twin(b.path, self.add_size, stopped) or (None, make_zip(b.path, self.add_size, stopped))
        self.go.clear()
        self.asking = True
        while not self.go.wait(0.1):
            if self.stop:
                self.asking = False
                if not archive:
                    os.remove(target(b.path))
                raise Stopped
        replace(b.path, before, archive)
        self.turn.clear()
        self.result = b, archive or target(b.path)
        self.turn.wait()        # 本棚を入れ替えてから次へ。zip だけできた本を溜めない

    def tick(self):
        if self.asking:
            self.asking = False
            self.go.set()
        if self.result:
            (b, path), self.result = self.result, None
            try:
                self.finished(b, path)
            except Exception as e:
                self.failed.append((b, 'zip はできましたが、記録を引き継げませんでした (%s)' % e))
            self.made.append(b)
            self.turn.set()

    def finish(self):
        self.ended(self)
