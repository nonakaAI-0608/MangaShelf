"""本の名前の書式。「[{作者}] {作品名} 第{巻}巻」のような形から、フォルダやファイルの名前を作る。"""
import re

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QMenu, QSizePolicy, QToolButton, QVBoxLayout, QWidget

WIDE = str.maketrans('\\/:*?"<>|', '＼／：＊？”＜＞｜')     # ファイル名に使えない文字
DEFAULT = '{作品名} 第{巻}巻'
PRESETS = (DEFAULT, '[{作者}] {作品名} 第{巻}巻', '[{作者}]{作品名} 第{巻}巻', '{作品名} {巻}', '{作品名} v{巻}',
           '{作品名} 第{巻}巻 [{作者}]')
FIELDS = (('作品名', ''), ('作者', ''), ('出版社', ''), ('巻', '巻数だけ。「第」や「巻」は書式に書く'),
          ('上下', '「上」「下」など。書式になければ、巻数の後ろに付く'), ('版', '「特装版」など。書式になければ、最後に付く'))
DIGITS = ((2, '01'), (1, '1'), (3, '001'))
EXAMPLE = {'作品名': 'だがしかし', '作者': 'コトヤマ', '出版社': '小学館'}


def problem(text):
    """この書式を使えない理由。使えるなら ''。"""
    known = {name for name, _ in FIELDS}
    for name in re.findall(r'\{([^{}]*)\}', text):
        if name not in known:
            return '「{%s}」という項目はありません。' % name
    if re.search(r'[{}]', re.sub(r'\{[^{}]*\}', '', text)):
        return '「{」と「}」の組が合っていません。'
    return '' if text.count('{巻}') == 1 else '巻数の場所に「{巻}」を1つ入れてください。'


def width_for(digits, top):
    """巻数の桁。top: いちばん大きい巻数。3桁の巻があれば、並び順が崩れないように3桁にそろえる"""
    return digits if digits == 1 or top < 100 else max(3, digits)


def build(text, fields, number, point='', part='', edition='', width=2):
    """書式から名前を作る。number, point: 「10」「.5」。分からない項目は、囲む括弧ごと省く。"""
    text = text.translate(WIDE)
    if not number:      # 「上巻」「下巻」だけの本
        text = re.sub(r'(?:第|vol\.?|v|#)?\s*\{巻\}\s*巻?', lambda m: ' {上下}巻', text.replace('{上下}', ''), count=1, flags=re.I)
    elif '{上下}' not in text:
        text = re.sub(r'\{巻\}巻?', lambda m: m.group() + ' {上下}', text, count=1)
    if '{版}' not in text:
        text += ' {版}'
    values = {k: v.translate(WIDE).strip() for k, v in fields.items()}
    values.update({'巻': number.zfill(width) + point, '上下': part, '版': edition})
    name = re.sub(r'\{([^{}]*)\}', lambda m: values.get(m[1], ''), text)
    before = None
    while before != name:
        before, name = name, re.sub(r'[\[(（【「『]\s*[\])）】」』]', '', name)
    name = re.sub(r'\s+', ' ', name).strip()
    return name if all(values.get(k) for k in re.findall(r'\{(作者|出版社)\}', text)) else name.strip(' -_・')


class FormatRow(QWidget):
    """書式の入力欄。例か、使えない理由をすぐ下に出す。"""
    changed = Signal()

    def __init__(self, text, digits, example=True):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        line = QHBoxLayout()
        line.addWidget(QLabel('書式:'))
        self.text = QComboBox(editable=True)
        self.text.addItems(PRESETS)
        self.text.setCurrentText(text)
        self.text.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.text.setToolTip('▼から選ぶか、直接書き換えられます')
        line.addWidget(self.text, 1)
        add = QToolButton(text='項目を入れる ▾')
        add.clicked.connect(lambda: self._menu(add))
        line.addWidget(add)
        line.addWidget(QLabel('巻数の桁:'))
        self.digits = QComboBox()
        for value, name in DIGITS:
            self.digits.addItem(name, value)
        self.digits.setCurrentIndex(max(0, self.digits.findData(digits)))
        line.addWidget(self.digits)
        layout.addLayout(line)
        self.note = QLabel()
        layout.addWidget(self.note)
        self.example = example
        self.text.currentTextChanged.connect(self._update)
        self.digits.currentIndexChanged.connect(self._update)
        self._update()

    def _menu(self, button):
        menu = QMenu(self)
        for name, about in FIELDS:
            menu.addAction('{%s}' % name + ('  … ' + about if about else ''),
                           lambda name=name: (self.text.lineEdit().insert('{%s}' % name), self.text.setFocus()))
        menu.exec(button.mapToGlobal(button.rect().bottomLeft()))

    def value(self):
        return self.text.currentText().strip(), self.digits.currentData()

    def problem(self):
        return problem(self.value()[0])

    def _update(self):
        text, digits = self.value()
        bad = problem(text)
        self.note.setText(bad or '例: %s' % build(text, EXAMPLE, '1', width=digits))
        self.note.setStyleSheet('color: #ff8a70;' if bad else '')
        self.note.setVisible(bool(bad or self.example))
        self.changed.emit()
