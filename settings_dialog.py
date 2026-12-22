"""設定の保存と、設定画面。"""
import copy
import json
import os
import traceback

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPushButton, QSlider, QSpinBox, QTabWidget, QVBoxLayout, QWidget)

from library import NEW_DAYS, new_page

NOVEL_SIZES = [('小さめ', 100), ('標準', 115), ('大きめ', 130), ('特大', 150)]        # 小説の文字の大きさ (0.1pt)


class Settings:
    DEFAULTS = {
        'pages': [], 'page': 1,                                 # 本棚と、開いている本棚
        'cover_width': 130, 'lines': 1, 'spines': False,        # 表紙の幅 / 1作品の段数 (0 はすべて) / 背表紙表示
        'shelf_lines': {}, 'collapsed': [], 'publishers': {}, 'authors': {},   # 棚ごとの段数 / 最小化 / 入力した出版社・作者
        'not_duplicates': [], 'orders': {}, 'made': [],         # 重複ではない組 / 手動の並び / 作った棚 [本棚の番号, names]
        'renames': {},                                          # 変えた棚の名前 {フォルダの名前による棚の key: [頭文字, 名前]}
        'children': {},                                         # 通常の本棚の子棚 (library.build_shelves を参照)
        'double_click': True, 'scroll_speed': 1.5, 'hide_extracted': True,
        'viewer': '', 'viewer_args': '"{path}"', 'reuse_neeview': True,
        'novel_pages': True, 'novel_size': 115,                 # 小説を縦書きのページにして NeeView で開く / 文字の大きさ
        'search_all': False,                                    # すべての本棚から検索する
        'search_memo': False,                                   # 巻ごとのメモも検索する
        'sort': 'name',                                         # 棚の並び: 名前順 (name) / 追加日順 (added)
        'new_days': NEW_DAYS, 'auto_read': True,                # 新着の印を付けておく日数 (0 で付けない) / 開いた本を既読にする
        'text_sizes': {},                                       # 見出しと棚板の文字の大きさ (%) {本棚の番号: 値}
        'window': None, 'maximized': False}

    def __init__(self, path):
        self.path = path
        self.first = not os.path.exists(path)       # 初めての起動か
        self.values = copy.deepcopy(self.DEFAULTS)
        saved = {}
        try:
            with open(path, encoding='utf-8-sig') as f:
                saved = json.load(f)
        except (OSError, ValueError):
            pass
        if not isinstance(saved, dict):
            saved = {}
        for k, default in self.DEFAULTS.items():
            if k in saved and (default is None or type(saved[k]) is type(default)):
                self.values[k] = saved[k]
        pages = []
        for p in self.values['pages']:
            if isinstance(p, dict) and isinstance(p.get('id'), int):
                lists = [[x for x in p.get(k) or [] if isinstance(x, str)] for k in ('roots', 'works', 'excludes')]
                pages.append(new_page(p['id'], str(p.get('name') or '本棚'), *lists, single=p.get('single') is True))
        if not pages:       # 初回と、本棚を分けられなかった v0.1 の設定
            pages = [new_page(1, '漫画', [r for r in saved.get('roots') or [] if isinstance(r, str)])]
        self.values['pages'] = pages

    def __getitem__(self, key):
        return self.values[key]

    def update(self, **values):
        self.values.update(values)
        tmp = self.path + '.tmp'
        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(self.values, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except OSError:
            traceback.print_exc()


def ask_text(parent, title, label, text=''):
    """1行の入力。キャンセルなら None。"""
    dialog = QInputDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setLabelText(label)
    dialog.setTextValue(text)
    dialog.setOkButtonText('決定')
    dialog.setCancelButtonText('キャンセル')
    dialog.resize(380, 120)
    return dialog.textValue().strip() if dialog.exec() else None


def confirm(parent, text, action):
    box = QMessageBox(QMessageBox.Question, '確認', text, QMessageBox.NoButton, parent)
    yes = box.addButton(action, QMessageBox.AcceptRole)
    box.addButton('キャンセル', QMessageBox.RejectRole)
    box.exec()
    return box.clickedButton() is yes


def _button(text, action):
    button = QPushButton(text)
    button.clicked.connect(lambda: action())
    return button


def _row(*widgets):
    row = QHBoxLayout()
    for w in widgets:
        row.addWidget(w)
    row.addStretch()
    return row


def _note(text):
    note = QLabel(text, objectName='note')
    note.setWordWrap(True)
    return note


class SettingsDialog(QDialog):
    def __init__(self, settings, page_id, parent):
        super().__init__(parent)
        self.setWindowTitle('設定')
        self.resize(760, 580)
        self.pages = copy.deepcopy(settings['pages'])
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._pages_tab(), '本棚')
        self.tabs.addTab(self._view_tab(settings), '表示と操作')
        self.tabs.addTab(self._viewer_tab(settings), 'ビューワー')
        layout.addWidget(self.tabs)
        buttons = QDialogButtonBox()
        buttons.addButton('保存', QDialogButtonBox.AcceptRole)
        buttons.addButton('キャンセル', QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._fill_pages(next((i for i, p in enumerate(self.pages) if p['id'] == page_id), 0))

    def values(self):
        return {'pages': self.pages, 'hide_extracted': self.hide_extracted.isChecked(),
                'double_click': self.open_with.currentData(), 'scroll_speed': self.speed.value() / 10,
                'viewer': self.viewer.text().strip().strip('"'), 'viewer_args': self.args.text(),
                'reuse_neeview': self.reuse.isChecked(), 'novel_pages': self.novel.isChecked(),
                'novel_size': self.novel_size.currentData(),
                'new_days': self.new_days.value(), 'auto_read': self.auto_read.isChecked()}

    # ---- 本棚 ----
    def _pages_tab(self):
        tab = QWidget()
        box = QHBoxLayout(tab)
        left, right = QVBoxLayout(), QVBoxLayout()
        self.page_list = QListWidget()
        self.page_list.setDragDropMode(QListWidget.InternalMove)
        self.page_list.setDefaultDropAction(Qt.MoveAction)
        self.page_list.setToolTip('引っぱって並び替えられます。上から順に、画面の左からのタブになります')
        self.page_list.currentRowChanged.connect(self._show_page)
        self.page_list.model().rowsMoved.connect(self._pages_dragged)
        left.addWidget(self.page_list)
        self.delete_button = _button('削除', self._delete_page)
        left.addLayout(_row(_button('追加', self._add_page), _button('名前', self._rename_page), self.delete_button))
        self.up_button = _button('↑ 上へ', lambda: self._move_page(-1))
        self.down_button = _button('↓ 下へ', lambda: self._move_page(1))
        left.addLayout(_row(self.up_button, self.down_button))
        self.places, self.excludes = QListWidget(), QListWidget()
        for w in (self.places, self.excludes):
            w.setSelectionMode(QListWidget.ExtendedSelection)
        self.single = QCheckBox('同人誌モード')
        self.single.toggled.connect(lambda on: self._page().update(single=on))
        right.addWidget(self.single)
        right.addWidget(_note('「作品名\\作者名など\\本」のフォルダ分けを親棚と子棚で表示し、巻数の代わりに題名を出します。'
                              '本は長押ししてから引っぱると、並び替えや別の棚への移動ができます。'))
        right.addWidget(QLabel('この本棚に並べるフォルダ'))
        right.addWidget(self.places, 3)
        right.addLayout(_row(_button('フォルダを追加…', lambda: self._add_to('roots', '並べるフォルダを選ぶ')),
                             _button('一覧から外す', lambda: self._remove(self.places))))
        right.addWidget(QLabel('表示しないサブフォルダ・本'))
        right.addWidget(self.excludes, 2)
        right.addLayout(_row(_button('フォルダを追加…', lambda: self._add_to('excludes', '表示しないフォルダを選ぶ')),
                             _button('一覧から外す', lambda: self._remove(self.excludes))))
        right.addWidget(_note('ある本棚に追加したフォルダは、それを含む別の本棚には自動で出なくなります。'
                              '例えば「Comic」の中の「小説」フォルダを小説の本棚に追加すれば、'
                              'ファイルを移動しなくても分けられます。'))
        box.addLayout(left, 2)
        box.addLayout(right, 5)
        return tab

    def _page(self):
        return self.pages[max(0, self.page_list.currentRow())]

    def _move_page(self, step):
        row = self.page_list.currentRow()
        if 0 <= row + step < len(self.pages):
            self.pages.insert(row + step, self.pages.pop(row))
            self._fill_pages(row + step)

    def _pages_dragged(self):
        ids = [self.page_list.item(i).data(Qt.UserRole) for i in range(self.page_list.count())]
        self.pages.sort(key=lambda p: ids.index(p['id']))
        self._show_page(self.page_list.currentRow())

    def _fill_pages(self, row):
        self.page_list.clear()
        for p in self.pages:
            item = QListWidgetItem(p['name'], self.page_list)
            item.setData(Qt.UserRole, p['id'])
            item.setFlags(item.flags() & ~Qt.ItemIsDropEnabled)
        self.page_list.setCurrentRow(max(0, min(row, len(self.pages) - 1)))
        self.delete_button.setEnabled(len(self.pages) > 1)

    def _show_page(self, row):
        self.places.clear()
        self.excludes.clear()
        if row < 0:
            return
        page = self.pages[row]
        with QSignalBlocker(self.single):
            self.single.setChecked(page['single'])
        self.up_button.setEnabled(row > 0)
        self.down_button.setEnabled(row < len(self.pages) - 1)
        for kind, widget, mark in (('roots', self.places, ''), ('works', self.places, '  (作品)'),
                                   ('excludes', self.excludes, '')):
            for path in page[kind]:
                QListWidgetItem(path + mark, widget).setData(Qt.UserRole, (kind, path))

    def _add_page(self):
        name = ask_text(self, '新しい本棚', '本棚の名前 (例: 小説)')
        if name:
            self.pages.append(new_page(max(p['id'] for p in self.pages) + 1, name))
            self._fill_pages(len(self.pages) - 1)

    def _rename_page(self):
        name = ask_text(self, '本棚の名前', '新しい名前', self._page()['name'])
        if name:
            self._page()['name'] = name
            self._fill_pages(self.page_list.currentRow())

    def _delete_page(self):
        page, row = self._page(), self.page_list.currentRow()
        if (page['roots'] or page['works']) and not confirm(
                self, '「%s」の本棚を削除しますか?\n漫画のファイルは消えません。' % page['name'], '削除する'):
            return
        self.pages.remove(page)
        self._fill_pages(row)

    def _add_to(self, kind, title):
        path = QFileDialog.getExistingDirectory(self, title, next(iter(self._page()['roots']), ''))
        path = os.path.normpath(path) if path else ''
        if path and path not in self._page()[kind]:
            self._page()[kind].append(path)
            self._show_page(self.page_list.currentRow())

    def _remove(self, widget):
        for item in widget.selectedItems():
            kind, path = item.data(Qt.UserRole)
            self._page()[kind].remove(path)
        self._show_page(self.page_list.currentRow())

    # ---- 表示と操作 ----
    def _view_tab(self, settings):
        tab = QWidget()
        form = QFormLayout(tab)
        form.setVerticalSpacing(14)
        self.open_with = QComboBox()
        self.open_with.addItem('ダブルクリック', True)
        self.open_with.addItem('シングルクリック', False)
        self.open_with.setCurrentIndex(0 if settings['double_click'] else 1)
        form.addRow('本を開く操作', self.open_with)
        self.speed = QSlider(Qt.Horizontal, minimum=5, maximum=50)
        speed_text = QLabel()
        speed_text.setFixedWidth(50)
        self.speed.valueChanged.connect(lambda v: speed_text.setText('%.1f倍' % (v / 10)))
        self.speed.setValue(round(settings['scroll_speed'] * 10))
        line = QHBoxLayout()
        line.addWidget(self.speed)
        line.addWidget(speed_text)
        form.addRow('スクロールの速さ', line)
        self.hide_extracted = QCheckBox('同じ名前の展開済みフォルダがある zip / rar などは表示しない')
        self.hide_extracted.setChecked(settings['hide_extracted'])
        form.addRow('', self.hide_extracted)
        self.new_days = QSpinBox(minimum=0, maximum=365, suffix=' 日', specialValueText='付けない')
        self.new_days.setValue(max(0, min(settings['new_days'], 365)))
        self.new_days.setToolTip('再読み込みで新しく見つかった本に「新着」の印を付けておく日数。開くか既読にすると消えます')
        form.addRow('新着の印', self.new_days)
        self.auto_read = QCheckBox('ビューワーで開いた本を既読にする')
        self.auto_read.setChecked(settings['auto_read'])
        form.addRow('', self.auto_read)
        return tab

    # ---- ビューワー ----
    def _viewer_tab(self, settings):
        tab = QWidget()
        form = QFormLayout(tab)
        form.setVerticalSpacing(14)
        self.viewer = QLineEdit(settings['viewer'])
        self.viewer.setPlaceholderText('空欄なら Windows の関連付けで開きます')
        line = QHBoxLayout()
        line.addWidget(self.viewer)
        line.addWidget(_button('参照…', self._browse))
        form.addRow('ビューワー', line)
        self.args = QLineEdit(settings['viewer_args'])
        form.addRow('起動時の引数', self.args)
        form.addRow('', _note('{path} が本の場所に置き換わります。通常は "{path}" のままで使えます。'))
        self.reuse = QCheckBox('NeeView が開いていれば、その画面へ直接渡して速く切り替える')
        self.reuse.setChecked(settings['reuse_neeview'])
        form.addRow('', self.reuse)
        form.addRow('', _note('NeeView 45 以降で使えます。うまく開けないときや、NeeView を複数の窓で使うときは'
                              '外してください。'))
        self.novel = QCheckBox('小説 (本文が文字の epub) は、縦書きのページに変換して NeeView で開く')
        self.novel.setChecked(settings['novel_pages'])
        form.addRow('', self.novel)
        self.novel_size = QComboBox()
        for name, size in NOVEL_SIZES:
            self.novel_size.addItem(name, size)
        self.novel_size.setCurrentIndex(max(0, self.novel_size.findData(settings['novel_size'])))
        self.novel_size.setEnabled(self.novel.isChecked())
        self.novel.toggled.connect(self.novel_size.setEnabled)
        form.addRow('小説の文字の大きさ', self.novel_size)
        form.addRow('', _note('NeeView は画像だけを表示するため、そのままでは本文が出ません。初めて開くときは数秒かかります。'
                              '変換には Windows の Microsoft Edge を使い、元の epub は変更しません。'
                              '文字の大きさを変えると変換し直すので、NeeView が覚えている読みかけの位置は引き継がれません。'))
        return tab

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(self, 'ビューワーを選ぶ', os.path.dirname(self.viewer.text()),
                                              'アプリ (*.exe)')
        if path:
            self.viewer.setText(os.path.normpath(path))
