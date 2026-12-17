"""本の情報・タグ・評価・メモの入力画面 (1冊ずつと、まとめて)。タグの一覧の部品もここに置く。"""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QPlainTextEdit, QToolButton, QVBoxLayout, QWidget)

from library import DETAILS, fold

LABELS = {'title': '作品名', 'author': '作者名', 'circle': 'サークル名'}


def clean_tag(text):
    return ' '.join(text.split())


class TagList(QListWidget):
    """タグを横に並べ、幅で折り返す一覧。クリックすると picked にタグの名前が出る。"""
    picked = Signal(str)

    def __init__(self, tip):
        super().__init__()
        self.tip = tip
        self.setFlow(QListWidget.LeftToRight)
        self.setWrapping(True)
        self.setResizeMode(QListWidget.Adjust)
        self.setSpacing(3)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.setStyleSheet('QListWidget::item { background: #4a3828; border-radius: 4px; padding: 4px 9px; }'
                           'QListWidget::item:hover { background: #6b4f35; }'
                           'QListWidget::item:selected { background: #a8713a; color: #fff6e9; }')
        self.itemClicked.connect(lambda item: self.picked.emit(item.data(Qt.UserRole)))

    def fill(self, rows):
        """rows: [(タグ, 表示する文字)]"""
        self.clear()
        for tag, text in rows:
            item = QListWidgetItem(text, self)
            item.setData(Qt.UserRole, tag)
            item.setToolTip(self.tip % tag)

    def tags(self):
        return [self.item(i).data(Qt.UserRole) for i in range(self.count())]

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and self.currentItem():
            self.picked.emit(self.currentItem().data(Qt.UserRole))
        else:
            super().keyPressEvent(event)


class TagInput(QLineEdit):
    """Enter で決定、↓ で候補へ移る入力欄。"""
    entered = Signal()
    down = Signal()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and self.text().strip():
            self.entered.emit()         # 画面の「保存」を押したことにはしない
        elif event.key() == Qt.Key_Down:
            self.down.emit()
        else:
            super().keyPressEvent(event)


def matching(counts, text):
    """文字を含むタグだけの [(タグ, 「タグ (冊数)」)]。空欄ならすべて。"""
    text = fold(clean_tag(text))
    return [(t, '%s (%d)' % (t, n)) for t, n in counts.items() if text in fold(t)]


class Stars(QWidget):
    """☆☆☆☆☆ の評価。同じ星をもう一度押すと評価なしに戻る。"""
    changed = Signal(int)

    def __init__(self, value=0):
        super().__init__()
        self.value = value
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.buttons = []
        for n in range(1, 6):
            button = QToolButton(objectName='star')
            button.setToolTip('★%d (もう一度押すと評価なし)' % n)
            button.clicked.connect(lambda _=False, n=n: self.set_value(0 if self.value == n else n, True))
            row.addWidget(button)
            self.buttons.append(button)
        self.note = QLabel(objectName='note')
        row.addSpacing(8)
        row.addWidget(self.note)
        row.addStretch()
        self.set_value(value)

    def set_value(self, value, by_user=False):
        self.value = value
        for n, button in enumerate(self.buttons, 1):
            button.setText('★' if n <= value else '☆')
            button.setStyleSheet('QToolButton { border: none; background: transparent; font-size: 22px; padding: 0 2px;'
                                 ' color: %s; } QToolButton:hover { background: #4d3c2e; }'
                                 % ('#ffb454' if n <= value else '#8a7766'))
        self.note.setText('%d / 5' % value if value else '評価なし')
        if by_user:
            self.changed.emit(value)


def focus_first(tag_list):
    if tag_list.count():
        tag_list.setFocus()
        tag_list.setCurrentRow(0)


class DetailsDialog(QDialog):
    """exec() が真なら、values に作品名など、tags にタグの一覧、rating, favorite, memo が入る。"""

    def __init__(self, parent, file_name, now, auto, tags, counts, rating=0, favorite=False, memo=''):
        """now, auto: 今の値と自動で読んだ値。None なら名前の欄は出さない (通常の本棚)
        counts: {これまでに使ったタグ: 冊数}"""
        super().__init__(parent)
        self.setWindowTitle('作品の情報とタグ' if now is not None else 'メモ・タグ・評価')
        self.resize(600, 700 if now is not None else 600)
        self.counts = counts
        form = QFormLayout(self)
        note = QLabel('ファイル名: %s\nこのアプリでの表示と検索だけに使います。ファイル名は変わりません。' % file_name,
                      objectName='note')
        note.setTextFormat(Qt.PlainText)
        note.setWordWrap(True)
        form.addRow(note)
        self.edits = {}
        for key in DETAILS if now is not None else ():
            self.edits[key] = QLineEdit(now[key], clearButtonEnabled=True)
            self.edits[key].setCursorPosition(0)
            form.addRow(LABELS[key], self.edits[key])
        self.chosen = TagList('クリックで「%s」を外す')
        self.chosen.setFixedHeight(84)
        self.chosen.picked.connect(self._remove)
        form.addRow('付けたタグ', self.chosen)
        self.input = TagInput(clearButtonEnabled=True)
        self.input.setPlaceholderText('タグを入力して Enter、または下の候補をクリック')
        self.input.textChanged.connect(self._fill_choices)
        self.input.entered.connect(self._enter)
        self.input.down.connect(lambda: focus_first(self.choices))
        form.addRow('タグを追加', self.input)
        self.choices = TagList('クリックで「%s」を付ける')
        self.choices.picked.connect(self._pick)
        box = QVBoxLayout()
        box.addWidget(self.choices, 1)
        self.hint = QLabel(objectName='note')
        box.addWidget(self.hint)
        form.addRow('候補', box)
        self.stars = Stars(rating)
        form.addRow('評価', self.stars)
        self.favorite = QCheckBox('♥ お気に入り', checked=favorite)
        form.addRow('', self.favorite)
        self.memo = QPlainTextEdit(memo)
        self.memo.setPlaceholderText('この巻のメモ。検索欄の横の「メモも検索」を入れると、メモの言葉でも探せます')
        self.memo.setTabChangesFocus(True)
        self.memo.setFixedHeight(90)
        form.addRow('メモ', self.memo)
        buttons = QDialogButtonBox()
        plain = []
        if now is not None:
            reset = buttons.addButton('名前を自動のものに戻す', QDialogButtonBox.ResetRole)
            reset.setToolTip('作品名・作者名・サークル名を、ファイル名などから読んだものに戻します。タグはそのままです')
            reset.clicked.connect(lambda: [self.edits[k].setText(auto[k]) for k in DETAILS])
            plain.append(reset)
        save = buttons.addButton('保存', QDialogButtonBox.AcceptRole)
        cancel = buttons.addButton('キャンセル', QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        # 入力欄の Enter は必ず「保存」にする。既定の指定は、画面に載せた後でないと効かない
        for button in plain + [cancel]:
            button.setAutoDefault(False)
        save.setDefault(True)
        self._show_chosen(tags)

    def _show_chosen(self, tags):
        self.chosen.fill([(t, t + '  ×') for t in tags])
        self._fill_choices()

    def _fill_choices(self):
        chosen = self.chosen.tags()
        rows = [r for r in matching(self.counts, self.input.text()) if r[0] not in chosen]
        self.choices.fill(rows)
        typed = clean_tag(self.input.text())
        self.hint.setText('' if rows else '「%s」は Enter で新しいタグとして付けられます' % typed if typed else
                          'ほかのタグはまだありません' if chosen else 'まだタグはありません。上の欄に入力して作ります')

    def _add(self, tag):
        tag = clean_tag(tag)
        # 全角・半角や、ひらがな・カタカナだけが違うときは、前から使っているタグにそろえる
        tag = next((t for t in self.chosen.tags() + list(self.counts) if fold(t) == fold(tag)), tag)
        if tag and tag not in self.chosen.tags():
            self._show_chosen(self.chosen.tags() + [tag])

    def _enter(self):
        self._add(self.input.text())
        self.input.clear()

    def _pick(self, tag):
        self._add(tag)
        self.input.clear()
        self.input.setFocus()

    def _remove(self, tag):
        self._show_chosen([t for t in self.chosen.tags() if t != tag])

    def _save(self):
        self._enter()       # 入力したまま Enter を押していないタグも付ける
        self.values = {k: ' '.join(e.text().split()) for k, e in self.edits.items()}
        self.tags = self.chosen.tags()
        self.rating, self.favorite_on, self.memo_text = self.stars.value, self.favorite.isChecked(), self.memo.toPlainText()
        self.accept()


class BulkDialog(QDialog):
    """選んだ何冊かを、まとめて編集する。触っていない項目は変えない。

    exec() が真なら names ({'author': 名前} など変える項目だけ)、add と remove (付ける・外すタグ)、
    rating (None は変えない、0 は評価なし)、favorite (None は変えない) が入る。
    """

    def __init__(self, parent, count, names, tag_counts, counts):
        """names: {'author': [各冊の値]...} 同人誌モードだけ。空なら名前の欄は出さない
        tag_counts: {選んだ本に付いているタグ: 冊数} / counts: {これまでに使ったタグ: 冊数}"""
        super().__init__(parent)
        self.setWindowTitle('%d冊をまとめて編集' % count)
        self.resize(600, 620)
        self.count, self.tag_counts, self.counts = count, tag_counts, counts
        self.add, self.remove = [], set()
        form = QFormLayout(self)
        note = QLabel('選んだ %d冊に、まとめて同じ情報を付けます。チェックを入れた項目だけを変えます。\n'
                      'このアプリでの表示と検索だけに使います。ファイル名は変わりません。' % count, objectName='note')
        note.setWordWrap(True)
        form.addRow(note)
        self.names = {}
        for key, values in names.items():
            same = values[0] if len(set(values)) == 1 else ''
            check = QCheckBox(LABELS[key] + 'を変える')
            edit = QLineEdit(same, clearButtonEnabled=True)
            edit.setPlaceholderText('(本ごとにばらばら)' if len(set(values)) > 1 else '(空欄にすると消します)')
            edit.textEdited.connect(lambda _=None, c=check: c.setChecked(True))
            self.names[key] = check, edit
            form.addRow(check, edit)
        self.chosen = TagList('クリックで「%s」を外す')
        self.chosen.setFixedHeight(84)
        self.chosen.picked.connect(self._drop)
        form.addRow('付いているタグ', self.chosen)
        self.input = TagInput(clearButtonEnabled=True)
        self.input.setPlaceholderText('全冊に付けるタグを入力して Enter、または下の候補をクリック')
        self.input.textChanged.connect(self._fill_choices)
        self.input.entered.connect(self._enter)
        self.input.down.connect(lambda: focus_first(self.choices))
        form.addRow('タグを追加', self.input)
        self.choices = TagList('クリックで「%s」を全冊に付ける')
        self.choices.picked.connect(self._pick)
        form.addRow('候補', self.choices)
        self.rate = QCheckBox('評価を変える')
        self.stars = Stars(0)
        self.stars.changed.connect(lambda _: self.rate.setChecked(True))
        form.addRow(self.rate, self.stars)
        self.favorite = QCheckBox('♥ お気に入り')
        self.favorite.setTristate(True)
        self.favorite.setCheckState(Qt.PartiallyChecked)
        self.favorite.setToolTip('■ は変えない、✓ はすべてお気に入りに、空はすべて外します')
        self.favorite_note = QLabel(objectName='note')
        self.favorite.stateChanged.connect(self._show_favorite)
        row = QHBoxLayout()
        row.addWidget(self.favorite)
        row.addWidget(self.favorite_note, 1)
        form.addRow('', row)
        self._show_favorite()
        buttons = QDialogButtonBox()
        save = buttons.addButton('保存', QDialogButtonBox.AcceptRole)
        cancel = buttons.addButton('キャンセル', QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        for button in [cancel]:
            button.setAutoDefault(False)
        save.setDefault(True)
        self._show_tags()

    def _show_favorite(self):
        state = self.favorite.checkState()
        self.favorite_note.setText('変えない' if state == Qt.PartiallyChecked else
                                   'すべてお気に入りにする' if state == Qt.Checked else 'すべてお気に入りから外す')

    def _show_tags(self):
        rows = [(t, '%s (%d/%d)  ×' % (t, n, self.count)) for t, n in self.tag_counts.items() if t not in self.remove]
        rows += [(t, '%s (追加)  ×' % t) for t in self.add]
        self.chosen.fill(rows)
        self._fill_choices()

    def _shown(self):
        return [t for t in self.tag_counts if t not in self.remove] + self.add

    def _fill_choices(self):
        full = {t for t, n in self.tag_counts.items() if n == self.count and t not in self.remove}
        self.choices.fill([r for r in matching(self.counts, self.input.text()) if r[0] not in full and r[0] not in self.add])

    def _add(self, tag):
        tag = clean_tag(tag)
        tag = next((t for t in self._shown() + list(self.counts) if fold(t) == fold(tag)), tag)
        if not tag:
            return
        self.remove.discard(tag)
        if tag not in self.add and self.tag_counts.get(tag) != self.count:
            self.add.append(tag)
        self._show_tags()

    def _drop(self, tag):
        if tag in self.add:
            self.add.remove(tag)
        else:
            self.remove.add(tag)
        self._show_tags()

    def _enter(self):
        self._add(self.input.text())
        self.input.clear()

    def _pick(self, tag):
        self._add(tag)
        self.input.clear()
        self.input.setFocus()

    def _save(self):
        self._enter()
        self.values = {k: ' '.join(e.text().split()) for k, (c, e) in self.names.items() if c.isChecked()}
        self.rating = self.stars.value if self.rate.isChecked() else None
        state = self.favorite.checkState()
        self.favorite_on = None if state == Qt.PartiallyChecked else state == Qt.Checked
        self.accept()


class TagPanel(QDialog):
    """頭文字の並びの [タグ] から開く一覧。exec() が真なら tag に選んだタグが入る。"""

    def __init__(self, parent, counts):
        super().__init__(parent, Qt.Popup)
        self.resize(460, 340)
        self.counts = counts
        layout = QVBoxLayout(self)
        self.input = TagInput(clearButtonEnabled=True)
        self.input.setPlaceholderText('タグを絞り込む')
        self.input.textChanged.connect(self._fill)
        self.input.entered.connect(self._first)
        self.input.down.connect(lambda: focus_first(self.list))
        layout.addWidget(self.input)
        self.list = TagList('「%s」の付いた本だけを表示')
        self.list.picked.connect(self._pick)
        layout.addWidget(self.list, 1)
        if not counts:
            layout.addWidget(QLabel('この本棚にはまだタグがありません。\n本を右クリックして「…タグ…を編集」で付けられます。\n'
                                    'Ctrl か Shift を押しながら本を選ぶと、何冊かにまとめて付けられます。',
                                    objectName='note'))
        self._fill()
        self.input.setFocus()

    def _fill(self):
        self.list.fill(matching(self.counts, self.input.text()))

    def _first(self):
        if self.list.count():
            self._pick(self.list.tags()[0])

    def _pick(self, tag):
        self.tag = tag
        self.accept()
