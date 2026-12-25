"""重複した本をごみ箱へ移す。このアプリで本のファイルを動かすのは、ここだけ。完全な削除はしない。"""
import ctypes
import os
import shutil
import stat
import time
import winreg

from PySide6.QtCore import QFile
from PySide6.QtWidgets import QMessageBox

from library import NAMED, is_under, real_file

BIN = r'Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume'
FIXED = 3       # GetDriveTypeW: 内蔵・外付けのハードディスクや SSD
IMAGES = ('.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp', '.avif', '.jxl', '.tif', '.tiff')


def bin_problem(path, size):
    """ごみ箱へ入れられない理由。入るなら ''。入らないものは、Windows が完全に消してしまうことがある。"""
    drive = os.path.splitdrive(path)[0] + os.sep
    name = ctypes.create_unicode_buffer(64)
    kernel = ctypes.windll.kernel32
    if kernel.GetDriveTypeW(drive) != FIXED or not kernel.GetVolumeNameForVolumeMountPointW(drive, name, 64):
        return 'この場所(ネットワークや USB メモリなど)には、ごみ箱がありません。'
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, BIN + '\\' + name.value[name.value.index('{'):].rstrip('\\')) as key:
            if winreg.QueryValueEx(key, 'NukeOnDelete')[0]:
                return 'このドライブは、Windows の設定でごみ箱を使わないようになっています。'
            room = winreg.QueryValueEx(key, 'MaxCapacity')[0] * 2 ** 20
    except OSError:             # まだごみ箱を使ったことのないドライブ
        room = shutil.disk_usage(drive).total // 25
    return '' if size < room else 'ごみ箱の大きさの上限を超えるので、入りません。'


def look_inside(folder):
    """(容量, 画像の数, 画像以外のファイル名)。読めない場所があれば OSError。"""
    def fail(error):
        raise error
    size, images, others = 0, 0, []
    for base, _, files in os.walk(folder, onerror=fail):
        for f in files:
            size += os.path.getsize(os.path.join(base, f))
            if f.lower().endswith(IMAGES):
                images += 1
            elif f.lower() not in ('thumbs.db', 'desktop.ini'):
                others.append(f)
    return size, images, others


def check(book, others, books):
    """(移せない理由, 確認画面に出す注意)。others: 同じ組のほかの本、books: 棚にあるすべての本。"""
    path = book.path
    if book.kind == 'part':
        return '1つの書庫に何巻も入っている本なので、この巻だけを消すことはできません。', []
    if book.kind == 'tree':
        return '展開したフォルダは、ここからは消せません。書庫のほうを選んでください。', []
    if not os.path.lexists(path):
        return 'ファイルが見つかりません。すでに消したか、移動した本です。', []
    if os.lstat(path).st_reparse_tag in (stat.IO_REPARSE_TAG_SYMLINK, stat.IO_REPARSE_TAG_MOUNT_POINT):
        return 'ショートカット(リンク)なので、ここからは消せません。', []
    left = [b for b in others if b.path != path and not is_under(b.path, path) and os.path.exists(real_file(b.path))]
    if not left:
        return 'ほかに同じ本が見つかりません。最後の1冊は消せないようにしています。', []
    notes = []
    try:
        if os.path.isdir(path):
            if any(is_under(b.path, path) for b in books):
                return 'このフォルダの中には、別の本も入っています。エクスプローラーで中を確かめてください。', []
            size, _, extra = look_inside(path)
            if extra:
                notes.append('画像ではないファイルも%d個入っています: %s' % (
                    len(extra), '、'.join(extra[:5]) + (' など' if len(extra) > 5 else '')))
        else:
            size = os.path.getsize(path)
    except OSError as e:
        return '中を確かめられませんでした。\n%s' % e, []
    return bin_problem(path, size), notes


def records(store, book):
    """この本に付けた記録の名前。消しても、残した本へは引き継がれない。"""
    names = {'tags': 'タグ', 'ratings': '評価', 'favorites': 'お気に入り', 'memos': 'メモ', 'reads': '既読', 'dates': '発売日'}
    return [names[t] for t in NAMED if t in names and book.path in getattr(store, t)]


def ask_and_move(parent, main, book, others, warning=''):
    """確かめてから、ごみ箱へ移す。移したら True。"""
    problem, notes = check(book, others, main.books)
    if not problem:
        kept = [b for b in others if b.path != book.path and os.path.exists(real_file(b.path))]
        kept_text = '\n'.join('  ' + b.path.rstrip(os.sep) for b in kept)
        marks = records(main.store, book)
        if marks:
            notes.append('この本に付けた記録(%s)は、残す本には引き継がれません。' % '・'.join(marks))
        if warning:
            notes.insert(0, warning)
        box = QMessageBox(QMessageBox.Warning if notes else QMessageBox.Question, 'ごみ箱へ移す',
                          'この%sをごみ箱へ移しますか?\n\n  %s\n\n残る本:\n%s%s\n\nごみ箱から「元に戻す」で戻せます。' % (
                              'フォルダ' if os.path.isdir(book.path) else 'ファイル', book.path, kept_text,
                              ''.join('\n\n※ ' + n for n in notes)), QMessageBox.NoButton, parent)
        yes = box.addButton('ごみ箱へ移す', QMessageBox.AcceptRole)
        box.setDefaultButton(box.addButton('キャンセル', QMessageBox.RejectRole))
        box.exec()
        if box.clickedButton() is not yes:
            return False
        problem = check(book, others, main.books)[0]        # 確認画面を出している間に変わっていないか
    if not problem and not move(book.path):
        problem = 'ごみ箱へ移せませんでした。ビューワーなどで開いていれば、閉じてからもう一度お試しください。'
    if problem:
        QMessageBox.information(parent, 'ごみ箱へ移す', '%s\n\n%s' % (problem, book.path))
        return False
    main.forget_books({book.path})
    return True


def move(path):
    for wait in (0, 0.3, 0.6):          # 表紙やページを読んでいる途中なら、少し待つと移せる
        time.sleep(wait)
        result = QFile.moveToTrash(path)
        if (result[0] if isinstance(result, tuple) else result) and not os.path.lexists(path):
            return True
    return False
