"""設定の保存と、設定画面。"""
import copy
import json
import os
import traceback

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QGridLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPushButton, QSlider, QSpinBox, QTabWidget, QVBoxLayout, QWidget)

import naming
import news
from library import NEW_DAYS, new_page

NOVEL_SIZES = [('小さめ', 100), ('標準', 115), ('大きめ', 130), ('特大', 150)]        # 小説の文字の大きさ (0.1pt)


TIPS = (('title', '題名'), ('author', '作者・サークル'), ('publisher', '出版社'), ('released', '発売日'), ('tags', 'タグ'), ('marks', 'お気に入り・評価'),
        ('new', '新着'), ('read', '既読にした日'), ('added', '追加した日'), ('memo', 'メモ'))

HEADS = (('subs', '中の棚の数'), ('count', '冊数'), ('author', '作者'), ('publisher', '出版社'), ('released', '発売日'), ('lack', '足りない巻'),
         ('packed', '解凍が必要な書庫'))


class Settings:
    DEFAULTS = {
        'pages': [], 'page': 1,                                 # 本棚と、開いている本棚
        'cover_width': 130, 'lines': 1, 'spines': False,        # 表紙の幅 / 1作品の段数 (0 はすべて) / 背表紙表示
        'shelf_lines': {}, 'collapsed': [], 'publishers': {}, 'authors': {},   # 棚ごとの段数 / 最小化 / 入力した出版社・作者
        'not_duplicates': [], 'orders': {}, 'made': [],         # 重複ではない組か本 (duplicates.group_key) / 手動の並び / 作った棚 [本棚の番号, names]
        'renames': {},                                          # 変えた棚の名前 {フォルダの名前による棚の key: [頭文字, 名前]}
        'children': {},                                         # 通常の本棚の子棚 (library.build_shelves を参照)
        'double_click': True, 'scroll_speed': 1.5, 'hide_extracted': True,
        'viewer': '', 'viewer_args': '"{path}"', 'reuse_neeview': True,
        'novel_pages': True, 'novel_size': 115,                 # 小説を縦書きのページにして NeeView で開く / 文字の大きさ
        'search_all': False,                                    # すべての本棚から検索する
        'search_memo': False,                                   # 巻ごとのメモも検索する
        'sort': 'name',                                         # 棚の並び: 名前順 (name) / 追加日順 (added) / 発売日順 (released, first)
        'new_days': NEW_DAYS, 'auto_read': True, 'follow_neeview': True,                # 新着の印を付けておく日数 (0 で付けない) / 開いた本を既読にする
        'titles': {},                                           # 通常の本棚で変えた棚の名前 {棚の work_key: 名前}
        'yomi': {},                                             # 推測した読みの控え {棚の名前: 読み}
        'readings': {},                                         # 棚の読み {棚の work_key: ひらがな}。並べ替えに使う
        'name_format': naming.DEFAULT, 'name_digits': 2,        # 名前をそろえるときの書式 / 巻数の桁
        'split_archives': False,                                # 何巻も入っている書庫を、棚では巻ごとに分けて並べる
        'show_undated': False, 'show_missing': False,           # 下の欄に、発売日のない本・足りない巻のある作品の数を出す
        'show_deep': True,                                      # 深いフォルダに本がある棚に印を付ける
        'lift_names': 'title',                                  # 取り出した本の名前: 書式 (title) / ほかの巻に合わせる (beside) / そのまま (keep)
        'zip_added': True,                                      # 解凍して追加した巻を、1冊ずつ zip にまとめる
        'show_news': True, 'news_days': news.DAYS, 'news_seen': [],      # 発売日が来た巻を上に出す / その日数 / 閉じたお知らせ (news.key_of)
        'extract_mode': 'many', 'extract_trash': False,         # 落とした書庫の扱い (none / many / all) / 解凍後に元をごみ箱へ
        'tips': [k for k, _ in TIPS if k != 'added'],           # 本にカーソルを重ねたときに出す項目
        'heads': [k for k, _ in HEADS],                         # 棚の見出しの、作品名の横に出す項目
        'add_mode': 'move',                                     # 落とした本を移動する (move) かコピーする (copy)
        'text_sizes': {},                                       # 見出しと棚板の文字の大きさ (%) {本棚の番号: 値}
        'biblio_view': {},                                      # 「作者・発売日を調べる」の窓の大きさと列の幅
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


def _checks(items, chosen):
    """3列に並べたチェックボックスと {項目: QCheckBox}"""
    grid, boxes = QGridLayout(), {}
    for i, (key, name) in enumerate(items):
        boxes[key] = box = QCheckBox(name)
        box.setChecked(key in chosen)
        grid.addWidget(box, i // 3, i % 3)
    return grid, boxes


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
        self.tabs.addTab(self._names_tab(settings), '名前の書式')
        self.saved_form = settings['name_format'], settings['name_digits']
        layout.addWidget(self.tabs)
        buttons = QDialogButtonBox()
        buttons.addButton('保存', QDialogButtonBox.AcceptRole)
        buttons.addButton('キャンセル', QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._fill_pages(next((i for i, p in enumerate(self.pages) if p['id'] == page_id), 0))

    def values(self):
        form = self.saved_form if self.form.problem() else self.form.value()       # 使えない書式は保存しない
        return {'name_format': form[0], 'name_digits': form[1],
                'pages': self.pages, 'hide_extracted': self.hide_extracted.isChecked(),
                'split_archives': self.split_archives.isChecked(),
                'double_click': self.open_with.currentData(), 'scroll_speed': self.speed.value() / 10,
                'viewer': self.viewer.text().strip().strip('"'), 'viewer_args': self.args.text(),
                'reuse_neeview': self.reuse.isChecked(), 'novel_pages': self.novel.isChecked(),
                'novel_size': self.novel_size.currentData(),
                'new_days': self.new_days.value(), 'auto_read': self.auto_read.isChecked(), 'follow_neeview': self.follow.isChecked(), 'show_deep': self.show_deep.isChecked(),
                'show_undated': self.show_undated.isChecked(), 'show_missing': self.show_missing.isChecked(),
                'show_news': self.show_news.isChecked(), 'news_days': self.news_days.value(), 'zip_added': self.zip_added.isChecked(),
                'heads': [k for k, box in self.heads.items() if box.isChecked()],
                'tips': [k for k, box in self.tips.items() if box.isChecked()]}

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
        self.split_archives = QCheckBox('何巻も入っている zip / rar などを、棚では巻ごとに分けて並べる')
        self.split_archives.setToolTip('NeeView で次の巻へ続けて読むには、分けて並べても解凍が必要です')
        self.split_archives.setChecked(settings['split_archives'])
        form.addRow('', self.split_archives)
        self.zip_added = QCheckBox('何巻も入った書庫を解凍して追加するとき、1冊ずつ zip にまとめる')
        self.zip_added.setToolTip('画像フォルダのままになる巻だけが対象です。無圧縮なので画質は変わりません')
        self.zip_added.setChecked(settings['zip_added'])
        form.addRow('', self.zip_added)
        self.new_days = QSpinBox(minimum=0, maximum=365, suffix=' 日', specialValueText='付けない')
        self.new_days.setValue(max(0, min(settings['new_days'], 365)))
        self.new_days.setToolTip('再読み込みで新しく見つかった本に「新着」の印を付けておく日数。開くか既読にすると消えます')
        form.addRow('新着の印', self.new_days)
        self.auto_read = QCheckBox('ビューワーで開いた本を既読にする')
        self.auto_read.setChecked(settings['auto_read'])
        form.addRow('', self.auto_read)
        self.follow = QCheckBox('NeeView で「次のブック」へ進んだ本も既読にする')
        self.follow.setToolTip('本棚を開いている間だけ、NeeView の窓の題名から見分けます。数秒で通り過ぎた本は既読にしません')
        self.follow.setChecked(settings['follow_neeview'])
        self.follow.setEnabled(settings['auto_read'])
        self.auto_read.toggled.connect(self.follow.setEnabled)
        form.addRow('', self.follow)
        self.show_deep = QCheckBox('ほかの巻より深いフォルダに本がある棚に印を付ける')
        self.show_deep.setToolTip('NeeView の「次のブック」で飛ばされる本です。棚の見出しの右クリックで取り出せます')
        self.show_deep.setChecked(settings['show_deep'])
        form.addRow('', self.show_deep)
        self.show_undated = QCheckBox('発売日を取得していない本の数を、画面の下に出す')
        self.show_undated.setToolTip('押すと一覧が開き、そこから調べられます。同人誌モードの本棚には出ません')
        self.show_undated.setChecked(settings['show_undated'])
        form.addRow('', self.show_undated)
        self.show_missing = QCheckBox('足りない巻のある作品の数を、画面の下に出す')
        self.show_missing.setToolTip('発売日を調べたときに選んだ版と、棚にある巻を見比べます。同人誌モードの本棚には出ません')
        self.show_missing.setChecked(settings['show_missing'])
        form.addRow('', self.show_missing)
        self.show_news = QCheckBox('調べてある「これから出る巻」の発売日が来たら、画面の上に知らせる')
        self.show_news.setToolTip('「閉じる」を押すと「新刊 ▶」に縮みます。棚に加えた巻は消えます')
        self.show_news.setChecked(settings['show_news'])
        form.addRow('', self.show_news)
        self.news_days = QSpinBox(minimum=1, maximum=365, prefix='発売から ', suffix=' 日間')
        self.news_days.setValue(max(1, min(settings['news_days'], 365)))
        self.news_days.setToolTip('この日数を過ぎた巻は、お知らせから消えます。「足りない巻」の一覧には残ります')
        self.news_days.setEnabled(self.show_news.isChecked())
        self.show_news.toggled.connect(self.news_days.setEnabled)
        form.addRow('新刊を知らせる期間', self.news_days)
        grid, self.heads = _checks(HEADS, settings['heads'])
        self.heads['lack'].setToolTip('発売日を調べたときに選んだ版と、棚にある巻を見比べます。版の記録がない作品は、番号の抜けだけです')
        form.addRow('棚の名前の横に\n出す項目', grid)
        grid, self.tips = _checks(TIPS, settings['tips'])
        form.addRow('カーソルを重ねたときに\n出す項目', grid)
        return tab

    # ---- 名前の書式 ----
    def _names_tab(self, settings):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.addWidget(QLabel('棚の見出しの右クリックの「フォルダ・ファイルの名前をそろえる…」と\n'
                                '「深いフォルダの本を取り出す…」で使う、名前の付け方です。ここを変えただけでは、名前は変わりません。'))
        self.form = naming.FormatRow(settings['name_format'], settings['name_digits'])
        layout.addWidget(self.form)
        about = QLabel('使える項目:\n' + '\n'.join('  {%s}%s' % (name, '  … ' + text if text else '') for name, text in naming.FIELDS) +
                       '\n\n・作者や出版社が分からない棚では、囲む括弧ごと省きます\n'
                       '・巻数の桁は、100巻以上ある作品だけ3桁にそろえます (「1」を選んだときを除く)\n'
                       '・部ごとに1巻へ戻る作品は、作品名に「第6部 ○○」も入ります')
        layout.addWidget(about)
        layout.addStretch(1)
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
