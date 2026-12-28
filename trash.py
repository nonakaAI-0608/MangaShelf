"""重複した本をごみ箱へ移す。このアプリで本のファイルを動かすのは、ここだけ。完全な削除はしない。"""
import ctypes
import os
import shutil
import stat
import time
import winreg

from PySide6.QtCore import QFile, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QDialogButtonBox, QHeaderView, QLabel, QMessageBox,
                               QProgressDialog, QTableWidget, QTableWidgetItem, QVBoxLayout)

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
    return measure(book, others, books)[:2]


def measure(book, others, books):
    """(移せない理由, 確認画面に出す注意, 容量)"""
    problem, notes, size = _measure(book, others, books)
    return problem or bin_problem(book.path, size), notes, size


def _measure(book, others, books):
    path = book.path
    if book.kind == 'part':
        return '1つの書庫に何巻も入っている本なので、この巻だけを消すことはできません。', [], 0
    if book.kind == 'tree':
        return '展開したフォルダは、ここからは消せません。書庫のほうを選んでください。', [], 0
    if not os.path.lexists(path):
        return 'ファイルが見つかりません。すでに消したか、移動した本です。', [], 0
    if os.lstat(path).st_reparse_tag in (stat.IO_REPARSE_TAG_SYMLINK, stat.IO_REPARSE_TAG_MOUNT_POINT):
        return 'ショートカット(リンク)なので、ここからは消せません。', [], 0
    left = remaining(book, others)
    if getattr(book, 'volumes', 0) and len(left) < len(others):
        return '中の巻のうち、1冊だけの本が見つからないものがあります。', [], 0
    if not left:
        return 'ほかに同じ本が見つかりません。最後の1冊は消せないようにしています。', [], 0
    notes = []
    try:
        if os.path.isdir(path):
            if any(is_under(b.path, path) for b in books):
                return 'このフォルダの中には、別の本も入っています。エクスプローラーで中を確かめてください。', [], 0
            size, _, extra = look_inside(path)
            if extra:
                notes.append('画像ではないファイルも%d個入っています: %s' % (
                    len(extra), '、'.join(extra[:5]) + (' など' if len(extra) > 5 else '')))
        else:
            size = os.path.getsize(path)
    except OSError as e:
        return '中を確かめられませんでした。\n%s' % e, [], 0
    return '', notes, size


def remaining(book, others):
    """book を消した後に残る、同じ組の本。"""
    return [b for b in others if b.path != book.path and not is_under(b.path, book.path) and os.path.exists(real_file(b.path))]


def records(store, book):
    """この本に付けた記録の名前。"""
    names = {'tags': 'タグ', 'ratings': '評価', 'favorites': 'お気に入り', 'memos': 'メモ', 'reads': '既読', 'dates': '発売日'}
    return [names[t] for t in NAMED if t in names and not (t == 'dates' and getattr(book, 'volumes', 0)) and book.path in getattr(store, t)]


def ask_and_move(parent, main, book, others, warning=''):
    """確かめてから、ごみ箱へ移す。移したら True。"""
    problem, notes = check(book, others, main.books)
    if not problem:
        kept = [b for b in others if b.path != book.path and os.path.exists(real_file(b.path))]
        kept_text = '\n'.join('  ' + b.path.rstrip(os.sep) for b in kept)
        marks = records(main.store, book)
        if warning:
            notes.insert(0, warning)
        box = QMessageBox(QMessageBox.Warning if notes else QMessageBox.Question, 'ごみ箱へ移す',
                          'この%sをごみ箱へ移しますか?\n\n  %s\n\n残る本:\n%s%s\n\nごみ箱から「元に戻す」で戻せます。' % (
                              'フォルダ' if os.path.isdir(book.path) else 'ファイル', book.path, kept_text,
                              ''.join('\n\n※ ' + n for n in notes)), QMessageBox.NoButton, parent)
        carry = QCheckBox('この本に付けた記録(%s)を、残す本へ引き継ぐ' % '・'.join(marks))
        carry.setChecked(True)
        if marks:
            box.setCheckBox(carry)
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
    if carry.isChecked():
        main.store.inherit(book, [b.path.rstrip(os.sep) for b in remaining(book, others)])
    main.forget_books({book.path})
    return True


class TrashManyDialog(QDialog):
    """何冊かの重複した本を、まとめてごみ箱へ移す確認。どの本を消して、どの本が残るかを1冊ずつ見せる。"""

    def __init__(self, parent, main, items):
        """items: [(本, 同じ組のほかの本, 注意)]。注意のある本は、最初はチェックを外しておく。"""
        super().__init__(parent)
        from duplicates import size_text
        self.size_text, self.used = size_text, {}
        self.setWindowTitle('まとめてごみ箱へ移す')
        self.resize(1000, 560)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel('チェックの付いた本をごみ箱へ移します。ごみ箱から「元に戻す」で戻せます。'))
        chosen, self.rows, marks = {b.path for b, _, _ in items}, [], set()
        for book, others, warning in items:
            kept = [b for b in others if b.path not in chosen]
            bad, notes, size = measure(book, kept, main.books)
            if others and not kept:
                bad = '同じ組の本がすべて選ばれています。1冊は残してください。'
            self.rows.append((book, kept, bad, ([warning] if warning else []) + notes, size))
            marks.update(records(main.store, book))
        self.table = QTableWidget(len(items), 4)
        self.table.setHorizontalHeaderLabels(['ごみ箱へ移す本', '残る本', '容量', '確かめたこと'])
        self.table.verticalHeader().hide()
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.ElideMiddle)     # 長い名前でも、末尾の巻数が読めるようにする
        self.table.setStyleSheet('QTableWidget { background: #33281f; border: 1px solid #55422f; gridline-color: #4a3828; }'
                                 'QHeaderView::section { background: #3d2f24; border: none; padding: 4px; }')
        for column in (0, 1, 3):
            self.table.horizontalHeader().setSectionResizeMode(column, QHeaderView.Stretch)
        for i, (book, kept, bad, notes, size) in enumerate(self.rows):
            left = remaining(book, kept)
            texts = [self._name(book), '、'.join(map(self._name, left)), size_text(size) if size else '', '']
            for column, text in enumerate(texts):
                cell = QTableWidgetItem(text)
                cell.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable if column == 0 and not bad else Qt.ItemIsEnabled)
                self.table.setItem(i, column, cell)
            self.table.item(i, 0).setToolTip(book.path)
            self.table.item(i, 1).setToolTip('\n'.join(b.path.rstrip(os.sep) for b in left))
            if not bad:
                self.table.item(i, 0).setCheckState(Qt.Unchecked if notes else Qt.Checked)
        layout.addWidget(self.table, 1)
        self.carry = QCheckBox('付けた記録(%s)を、残る本へ引き継ぐ' % '・'.join(sorted(marks)))
        self.carry.setChecked(True)
        self.carry.setVisible(bool(marks))
        layout.addWidget(self.carry)
        self.note = QLabel()
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        buttons = QDialogButtonBox()
        self.ok = buttons.addButton('ごみ箱へ移す', QDialogButtonBox.AcceptRole)
        self.ok.setObjectName('primary')
        buttons.addButton('キャンセル', QDialogButtonBox.RejectRole).setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.table.itemChanged.connect(self._update)
        self._update()

    @staticmethod
    def _name(book):
        folder, name = os.path.split(book.path.rstrip(os.sep))
        return os.path.join(os.path.basename(folder), name)

    def _full(self, path, size, filled):
        """ごみ箱に入りきらないか。上限を超えると、Windows は古いものから完全に消してしまう"""
        from pack import bin_used
        drive = os.path.splitdrive(path)[0].lower()
        if drive not in self.used:
            self.used[drive] = bin_used(path)
        total = filled.get(drive, self.used[drive]) + size
        if bin_problem(path, total):
            return True
        filled[drive] = total
        return False

    def _update(self):
        self.plan, total, filled, full, off = [], 0, {}, 0, 0
        self.table.blockSignals(True)
        for i, (book, kept, bad, notes, size) in enumerate(self.rows):
            on = not bad and self.table.item(i, 0).checkState() == Qt.Checked
            off += bool(notes) and not bad and not on
            if on and self._full(book.path, size, filled):
                bad, full = 'ごみ箱に入りきらないので、残します。', full + 1
            elif on:
                self.plan.append((book, kept))
                total += size
            cell = self.table.item(i, 3)
            cell.setText(bad or ' / '.join(notes))
            cell.setToolTip(bad or '\n'.join(notes))
            cell.setForeground(QColor('#ff8a70') if bad or notes else self.palette().text())
        self.table.blockSignals(False)
        refused = sum(bool(r[2]) for r in self.rows)
        text = ['%d冊 (%s) をごみ箱へ移します。' % (len(self.plan), self.size_text(total))]
        if off:
            text.append('注意のある%d冊は、チェックを外してあります。消してよければ付けてください。' % off)
        if refused:
            text.append('消せない%d冊は、そのまま残します。' % refused)
        if full:
            text.append('ごみ箱に入りきらない%d冊は残します。ごみ箱を空にすると移せます。' % full)
        self.note.setText('\n'.join(text))
        self.ok.setEnabled(bool(self.plan))


def ask_and_move_many(parent, main, items):
    """確かめてから、まとめてごみ箱へ移す。items: TrashManyDialog と同じ。移した本の path を返す。"""
    QApplication.setOverrideCursor(Qt.WaitCursor)       # 画像フォルダの本は、中を1枚ずつ数える
    try:
        dialog = TrashManyDialog(parent, main, items)
    finally:
        QApplication.restoreOverrideCursor()
    ok, plan, carry = dialog.exec(), dialog.plan, dialog.carry.isChecked()
    dialog.deleteLater()
    if not ok:
        return set()
    gone, errors = set(), []
    box = QProgressDialog('', '中止', 0, len(plan), parent)
    box.setWindowTitle('ごみ箱へ移しています')
    box.setWindowModality(Qt.WindowModal)
    box.setMinimumWidth(420)
    box.setMinimumDuration(400)
    for i, (book, kept) in enumerate(plan):
        box.setLabelText(os.path.basename(book.path))
        box.setValue(i)
        QApplication.processEvents()
        if box.wasCanceled():
            break
        problem = check(book, kept, main.books)[0]      # 確認画面を出している間に変わっていないか
        if not problem and not move(book.path):
            problem = 'ビューワーなどで開いているようです。'
        if problem:
            errors.append('%s\n  %s' % (os.path.basename(book.path), problem))
            continue
        gone.add(book.path)
        if carry:
            main.store.inherit(book, [b.path.rstrip(os.sep) for b in remaining(book, kept)])
    box.close()
    box.deleteLater()
    if gone:
        main.forget_books(gone)
    if errors:
        QMessageBox.information(parent, 'ごみ箱へ移す', '移せなかった本があります。\n\n' + '\n'.join(errors[:8]) +
                                ('\nほか%d冊' % (len(errors) - 8) if len(errors) > 8 else ''))
    return gone


def move(path):
    for wait in (0, 0.3, 0.6):          # 表紙やページを読んでいる途中なら、少し待つと移せる
        time.sleep(wait)
        result = QFile.moveToTrash(path)
        if (result[0] if isinstance(result, tuple) else result) and not os.path.lexists(path):
            return True
    return False
