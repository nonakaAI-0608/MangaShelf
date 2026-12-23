"""本の一覧: 名前の解釈、フォルダの走査、保存(SQLite)。画面には依存しない。"""
import copy
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import unicodedata
from functools import lru_cache

IMAGE_EXTS = {'.jpg', '.jpeg', '.jpe', '.jfif', '.png', '.webp', '.avif', '.gif', '.bmp', '.tif', '.tiff'}
ARCHIVE_EXTS = {'.epub', '.zip', '.cbz', '.rar', '.cbr', '.7z', '.cb7'}
BOOK_EXTS = ARCHIVE_EXTS | {'.pdf'}
FOLDER_BOOK_MIN_IMAGES = 3      # これ未満の画像しかないフォルダは本とみなさない

PENDING, READY, FAILED = 0, 1, 2

GROUPS = ['あ', 'か', 'さ', 'た', 'な', 'は', 'ま', 'や', 'ら', 'わ', 'A-Z', '他']
_ROWS = ['あいうえお', 'かきくけこ', 'さしすせそ', 'たちつてと', 'なにぬねの',
         'はひふへほ', 'まみむめも', 'やゆよ', 'らりるれろ', 'わゐゑをん']
_SMALL = str.maketrans('ぁぃぅぇぉっゃゅょゎゕゖ', 'あいうえおつやゆよわかけ')


# ---- 名前の解釈 -------------------------------------------------------

def fold(text):
    """検索・並べ替え用に、全角半角・大小・カタカナひらがなの違いをなくす。"""
    text = unicodedata.normalize('NFKC', text).lower()
    return ''.join(chr(ord(c) - 0x60) if 'ァ' <= c <= 'ヶ' else c for c in text)


def natural_key(text):
    """2 が 10 より前に来る並び順。"""
    # 記号 → 数字 → 文字 の順。「#_000a」は「01_001」より前に来る(NeeView やエクスプローラーと同じ)
    return [(1, int(p), '') if p[0].isdecimal() else (2, 0, p) if p[0].isalpha() else (0, 0, p)
            for p in re.findall(r'\d+|[^\W\d_]+|[\W_]', fold(text))]


_TAG = re.compile(r'^\s*[\[［【]\s*([ぁ-ゖァ-ヶ]{1,4}|[A-Za-z0-9Ａ-Ｚａ-ｚ０-９])\s*[\]］】]\s*(?=\S)')


def split_tag(name):
    """'[さ]さよなら絶望先生' → ('さ', 'さよなら絶望先生')。印がなければ ('', 名前)。"""
    m = _TAG.match(name)
    return (fold(m.group(1)), name[m.end():].strip()) if m else ('', name.strip())


_RANGE = re.compile(r'[\s_]*(?:(?:第|vol\.?|v)?\s*\d+\s*[-~〜～]\s*\d+\s*巻|(?:vol\.?|v)\s*\d+\s*[-~〜～]\s*\d+'
                    r'|全\s*\d+\s*巻)\s*$', re.I)


def split_folder_name(name):
    """作品フォルダ名 → (頭文字, 棚に出す名前, 作品フォルダと言い切れるか)。"""
    kana, clean = split_tag(name)
    short = _RANGE.sub('', clean).strip()       # 「銀魂 第01-77巻」→「銀魂」
    return kana, short or clean, bool(kana) or (bool(short) and short != clean)


def group_of(kana, name):
    head = (kana or fold(name).lstrip(' 「『【([<"\'・~-'))[:1]
    base = unicodedata.normalize('NFD', head)[:1].translate(_SMALL)
    for i, row in enumerate(_ROWS):
        if base and base in row:
            return i
    return 10 if base and base.isascii() and base.isalnum() else 11


_NUM = r'(\d+(?:\.\d+)?)'
_VOLUME = [re.compile(p) for p in (
    r'第\s*' + _NUM + r'\s*(?:[巻集冊部話]|$)',
    _NUM + r'\s*[巻集冊]',
    r'(?:vol(?:ume)?|v)[\s._]*' + _NUM,
    r'[(#]\s*' + _NUM + r'\s*\)?',
    r'(?:^|[\s_\-])' + _NUM + r'(?=$|[\s_\-\[(上中下前後])',
)]
_PART = re.compile(r'(?:^|[\s_(\d巻])(上|中|下|前|後)(?:[巻編]|(?=$|[\s_)\[(]))')
_PART_NO = {'上': 1, '前': 1, '中': 2, '下': 3, '後': 3}


# 雑誌の号。「2024年7月号」「2024年4・5月合併号」「2024年12月25日号」「2024年12号」「2024年春号」
_ISSUE = re.compile(r'(\d{2,4})\s*年\s*(?:(?:第\s*)?(\d{1,2})\s*月?(?:\s*(\d{1,2})\s*日|\s*[・/&+,、~\-]\s*(\d{1,2})\s*月?)?'
                    r'|(新春|新年|[春夏秋冬]))\s*[^\W\d_]{0,6}?号(?:\s*増刊)?')
_SEASONS = {'新春': 1, '新年': 1, '春': 4, '夏': 7, '秋': 10, '冬': 12}


def split_issue(title):
    """雑誌の名前 → (雑誌名, 並び順に使う値, 「2024年7月号」)。雑誌の号でなければ None。"""
    text = unicodedata.normalize('NFKC', title).strip()
    m = _ISSUE.search(text)
    if not m:
        return None
    year, month, day, second, season = m.groups()
    number = int(year) * 100 + (int(month) if month else _SEASONS[season])
    name = re.sub(r'^(?:\s*(?:\([^)]*\)|\[[^\]]*\]))+', '', text[:m.start()]).strip(' _-')   # 先頭の「[雑誌]」などを除く
    return name, (0, float(number), int(day or second or 0)), re.sub(r'\s+', '', m.group())


def issue_lines(book):
    """幅の狭い背表紙用の2行。「2024年10月号」→ ('24年', '10月')。雑誌でなければ None。"""
    issue = split_issue(book.title)
    if not issue:
        return None
    year, rest = issue[2].split('年', 1)
    number = re.search(r'\d+', rest)
    return year[-2:] + '年', number.group() + ('月' if '月' in rest else '号') if number else re.split('号', rest)[0][:2]


def _volume_match(text):
    for pattern in _VOLUME:
        m = pattern.search(text)
        if m:
            return m
    return None


def parse_volume(title, series=''):
    """(並び順に使う値, 表示用の巻名) を返す。"""
    issue = split_issue(title)
    if issue:
        return issue[1:]
    text = unicodedata.normalize('NFKC', title).strip()
    prefix = unicodedata.normalize('NFKC', series).strip()
    if prefix and text.lower().startswith(prefix.lower()):
        text = text[len(prefix):]       # 「20世紀少年 01」の 20 を巻数にしない
    m = _volume_match(text.lower())
    if not m:
        m = re.search(_NUM + r'\s*$', text) or (re.search(_NUM, text) if prefix else None)
    part = _PART.search(text)
    part_no = _PART_NO[part.group(1)] if part else 0
    if m:
        number = float(m.group(1))
        label = ('%g' % number) + (part.group(1) if part else '')
        return (0, number, part_no), label
    if part:
        return (0, 0.0, part_no), part.group(1)
    return (1, 0.0, 0), text.strip(' _-') or title


def volume_name(label):
    """棚板に出す巻名。「12」→「第12巻」、「3上」→「第3巻 上」、「上」→「上巻」。ほかはそのまま。"""
    m = re.fullmatch(r'(\d+(?:\.\d+)?)([上中下前後]?)', label)
    if m:
        return '第%s巻' % m.group(1) + (' ' + m.group(2) if m.group(2) else '')
    return label + '巻' if label in _PART_NO else label


def guess_series(title):
    """フォルダ分けされていない本の作品名を、ファイル名から推測する。"""
    issue = split_issue(title)
    if issue and issue[0]:
        return issue[0]
    text = unicodedata.normalize('NFKC', title).strip()
    text = _RANGE.sub('', text).strip() or text     # 「作品 全11巻」
    m = _volume_match(text.lower()) or re.search(_NUM + r'\s*$', text)
    cut = m.start() if m else None
    if cut is None:
        part = _PART.search(text)
        cut = part.start() if part else None
    name = text[:cut].strip(' _-(#第') if cut else text
    return name or text


_COMPANY = re.compile(r'株式会社|有限会社|合同会社|\(株\)|\(有\)')


def clean_publisher(text):
    """「株式会社ＫＡＤＯＫＡＷＡ」→「KADOKAWA」"""
    return ' '.join(_COMPANY.sub(' ', unicodedata.normalize('NFKC', text or '')).split())


def clean_author(names):
    """作者名の一覧 → 「中村力斗、野澤ゆき子」。日本語の名前の間の空白は、書き方がそろうように除く。"""
    found = []
    for name in names:
        name = ' '.join(unicodedata.normalize('NFKC', name or '').split())
        name = re.sub(r'(?<=[^\x00-\x7f]) (?=[^\x00-\x7f])', '', name)
        if name and name not in found:
            found.append(name)
    return '、'.join(found)


_HEAD = re.compile(r'\s*(?:\([^()]*\)|（[^（）]*）|\[[^\[\]]*\]|［[^［］]*］|【[^【】]*】|[CＣ][0-9０-９]{2,3}(?=[\s_\-]))[\s_\-]*', re.I)
_TAIL = re.compile(r'\s*(?:\[[^\[\]]*\]|［[^［］]*］|【[^【】]*】)\s*$')


@lru_cache(maxsize=20000)
def work_title(title):
    """「(C95) [サークル (作者)] 題名 (元の作品) [DL版]」→「題名 (元の作品)」。残りがなければ元のまま。"""
    text = title
    for pattern, at_end in ((_HEAD, False), (_TAIL, True)):
        while True:
            m = pattern.search(text) if at_end else pattern.match(text)
            rest = m and (text[:m.start()] if at_end else text[m.end():]).strip()
            if not rest:
                break
            text = rest
    return text


@lru_cache(maxsize=20000)
def name_credits(title):
    """同人誌のファイル名の先頭から (作者, サークル) を読む。「[サークル (作者)] 題名」「[サークル] 題名」"""
    text = title
    while True:
        m = _HEAD.match(text)
        if not m or not text[m.end():].strip():
            return '', ''
        head = m.group().strip(' _-')
        if head[0] in '[［【' and not re.search(r'DL版|同人|^.C\d+.$', head, re.I):
            both = re.fullmatch(r'(.+?)\s*[(（]([^()（）]+)[)）]', head[1:-1].strip())
            return (both.group(2).strip(), both.group(1)) if both else ('', head[1:-1].strip())
        text = text[m.end():]


DETAILS = ('title', 'author', 'circle')


def auto_details(book):
    """利用者が編集する前の、作品名・作者名・サークル名。"""
    author, circle = name_credits(book.title)
    return {'title': work_title(book.title), 'author': author or book.author, 'circle': circle}


# ---- 書庫の中の巻 -----------------------------------------------------
# 1つの書庫に何巻分も入っているときは、巻ごとに1冊 (kind は 'part') とし、
# 「作品.zip\\フォルダ\\第01巻」のように続けた path で表す。NeeView はこの形のまま開ける。

def real_file(path):
    """実際にあるファイルの path。書庫の中の巻なら、その書庫。"""
    end = path.find(os.sep)
    while end >= 0:
        if os.path.splitext(path[:end])[1].lower() in BOOK_EXTS:
            return path[:end]
        end = path.find(os.sep, end + 1)
    return path


_STRICT_VOLUME = re.compile(r'\d\s*巻|(?:^|[^a-z])v(?:ol(?:ume)?)?[\s._]*\d', re.I)
_CHAPTER = re.compile(r'\d\s*[話章]|(?:^|[^a-z])(?:ch(?:apter)?|ep(?:isode)?)[\s._]*\d', re.I)


# 「01-05巻」「第01巻～第05巻」「v01-05」「01-05」のような、何巻分かをまとめたフォルダ
_SPAN = re.compile(r'(?:^|[^\d.])(\d+)\s*巻?\s*[-~〜–]\s*(?:第|v(?:ol)?\.?)?\s*(\d+)\s*(?:巻|[^\w\s]|$)', re.I)


def volume_span(name):
    """「作品 01-05巻」→ (1, 5)。何巻分かをまとめた名前でなければ None。"""
    m = _SPAN.search(unicodedata.normalize('NFKC', name).strip())
    first, last = map(int, m.groups()) if m else (0, 0)
    return (first, last) if first < last else None


def inner_volumes(images):
    """書庫の中の画像の名前 ('/' 区切り) から、1冊ずつに分けるフォルダを返す。分けないほうがよければ空。

    章ごとのフォルダや、画集の中の小分けは分けない。
    「作品/01-05巻/第01巻」のように、何巻分かをまとめたフォルダがあれば、その中の巻に分ける。
    """
    return sorted(_volumes([n.split('/') for n in images], []), key=natural_key)


def _volumes(names, base):
    while True:
        inside, loose = {}, 0
        for n in names:
            if n[:len(base)] == base:
                if len(n) == len(base) + 1:
                    loose += 1
                else:
                    inside.setdefault(n[len(base)], []).append(n)
        if loose >= FOLDER_BOOK_MIN_IMAGES:
            return []
        inside = {k: v for k, v in inside.items() if len(v) >= FOLDER_BOOK_MIN_IMAGES}
        if len(inside) != 1:
            break
        base = base + [next(iter(inside))]
    span = volume_span(base[-1]) if base else None
    found, volumes = [], []
    for name, files in inside.items():
        parts = _volumes(files, base + [name]) if volume_span(name) else []
        if parts:
            found += parts
            volumes += [parse_volume(p.rsplit('/', 1)[1])[0] for p in parts]
            continue
        found.append('/'.join(base + [name]))
        text = unicodedata.normalize('NFKC', name)
        order = parse_volume(name)[0]
        # 「作品 01」のような数字だけの名前は、1巻分の厚みがあるか、「01-05巻」の中にあってその範囲の数字のときだけ巻とみなす
        if order[0] == 0 and (_STRICT_VOLUME.search(text) or not _CHAPTER.search(text) and (
                len(files) >= 50 or span and span[0] <= order[1] <= span[1])):
            volumes.append(order)
    if len(volumes) < 2 or len(set(volumes)) < len(volumes) or len(volumes) * 2 <= len(found):
        return []
    return found


# ---- データ -----------------------------------------------------------

class Book:
    __slots__ = ('path', 'kind', 'title', 'series_key', 'series_name', 'kana', 'mtime', 'size',
                 'state', 'error', 'page', 'folder', 'spine', 'color', 'publisher', 'author',
                 'order', 'label', 'search', 'added', 'fresh')

    def __init__(self, path, kind, title, series_key, series_name, kana, mtime, size,
                 state=PENDING, error='', page=1, folder='', spine=0, color='', publisher='', author='', added=0, fresh=0):
        self.path, self.kind, self.title = path, kind, title
        self.series_key, self.series_name, self.kana = series_key, series_name, kana
        self.mtime, self.size, self.state, self.error = mtime, size, state, error
        self.page, self.folder = page, folder       # 本棚の番号 / 作品フォルダ
        self.spine, self.color, self.publisher = spine, color, publisher    # 背表紙画像の有無 / 地の色 / 出版社
        self.author = author
        self.added = added or 0     # 棚に加わった日時 (走査で初めて見つけたとき)。0 は未記録
        self.fresh = fresh or 0     # 1: 前からある本棚に後から加わった本 (新着の印の対象)。0: 初回の走査・移行で日時を推測した本
        self.order, self.label = parse_volume(title, series_name)
        self.search = fold(title)

    def row(self):
        return (self.path, self.kind, self.title, self.series_key, self.series_name, self.kana,
                self.mtime, self.size, self.state, self.error, self.page, self.folder, self.spine, self.color,
                self.publisher, self.author, self.added, self.fresh)

    @property
    def file(self):
        """実際にあるファイル。書庫の中の巻なら、その書庫。"""
        return real_file(self.path) if self.kind == 'part' else self.path

    def copy_cover(self, other):
        for name in ('state', 'error', 'spine', 'color', 'publisher', 'author'):
            setattr(self, name, getattr(other, name))

    @property
    def cover_id(self):
        raw = '%s|%d|%d' % (self.path.lower(), self.mtime, self.size)
        return hashlib.sha1(raw.encode('utf-8', 'surrogatepass')).hexdigest()


class Series:
    __slots__ = ('key', 'name', 'kana', 'group', 'books', 'search', 'publisher', 'author',
                 'single', 'details', 'parent', 'parent_key', 'places', 'heading', 'total', 'names', 'made', 'child',
                 'above', 'above_key', 'subs')

    def __init__(self, key, name, kana):
        self.key, self.name, self.kana = key, name, kana
        self.group = group_of(kana, name)
        self.books = []
        self.search = fold(name)
        self.publisher = self.author = ''
        self.single = False         # 同人誌モードの棚。巻数ではなく題名を出す
        self.details = {}           # 利用者が編集した作品名など (Store.details)
        self.child = False          # 通常の本棚の作品の中に、利用者が作った子棚
        self.parent = self.parent_key = ''      # 親棚の名前と key
        self.above = self.above_key = ''        # 孫棚なら、子棚の名前と key (parent は孫棚でも親棚)。孫棚は同人誌モードだけ
        self.subs = 0               # 子棚の中に出ている孫棚の数 (with_headings で決まる)。total は孫棚も合わせた冊数
        self.places = []            # 実際の場所 (同人誌モードだけ)
        self.names = []             # 親棚・子棚・孫棚の (頭文字, 名前)。本を移す先として使う。通常の本棚では (key か番号, 名前)
        self.made = False           # 利用者が作った棚。本がなくても残る
        self.total = 0              # 親棚の見出しに出す冊数
        self.heading = 0            # 親棚の見出しなら、中の棚の数。見出しは本を持たない

    @property
    def titled(self):
        """巻数ではなく題名を出す棚か。"""
        return self.single or self.child

    def label(self, book):
        if self.child:
            return auto_details(book)['title']
        return self.info(book)['title'] if self.single else book.label

    def info(self, book):
        """作品名・作者名・サークル名。編集した項目はそれを、ほかはファイル名などから読んだものを使う。"""
        return {**auto_details(book), **self.details.get(book.path, {})}

    def search_text(self, book):
        words = [self.search, book.search]
        return ' '.join(words + [fold(v) for v in self.info(book).values()] if self.single else words)

    def with_books(self, books):
        part = copy.copy(self)
        part.books = books
        return part

    @property
    def page_id(self):
        return int(self.key.split('/', 1)[0])

    @property
    def work_key(self):
        """本棚の番号を除いた key。別の本棚へ移しても変わらない。"""
        return self.key.split('/', 1)[-1]

    def sort_key(self):
        head = self.kana or (fold(self.name)[:1] if self.group < 11 else '')
        return self.group, unicodedata.normalize('NFD', head)[:1], head, natural_key(self.name)


def set_credits(shelf, publishers, authors):
    """棚の出版社と作者を決める。利用者の入力がなければ、本に書かれたもののうち一番多いものにする。"""
    def choose(typed, names):
        names = [n for n in names if n]
        return typed.get(shelf.work_key) or max(names, key=names.count, default='')
    shelf.publisher = choose(publishers, [b.publisher for b in shelf.books])
    shelf.author = choose(authors, [b.author for b in shelf.books])
    shelf.search = fold(' '.join((shelf.parent, shelf.above, shelf.name, shelf.publisher, shelf.author)))


def in_order(items, saved, name):
    """利用者が並べた順にする。並べた後に増えたものは、元の順のまま最後に置く。"""
    rank = {n: i for i, n in enumerate(saved or ())}
    return sorted(items, key=lambda x: rank.get(name(x), len(rank)))


def book_name(book):
    return os.path.normcase(os.path.basename(book.path))


def order_ids(books):
    """手動の並びとして記録する名前。同じ名前の本が1つの棚にあるときだけ、場所まで含めて区別する。"""
    names = [book_name(b) for b in books]
    return [n if names.count(n) == 1 else os.path.normcase(b.path) for n, b in zip(names, books)]


def by_title(books, saved):
    """題名の順か、利用者が並べた順 (order_ids)。"""
    rank = {n: i for i, n in enumerate(saved or ())}
    books = sorted(books, key=lambda b: (natural_key(b.title), b.path))
    return sorted(books, key=lambda b: rank.get(os.path.normcase(b.path), rank.get(book_name(b), len(rank))))


def is_under(path, folder):
    return os.path.normcase(path).startswith(os.path.normcase(folder).rstrip(os.sep) + os.sep)


# ---- 通常の棚 ---------------------------------------------------------

def child_key(key, child_id):
    return key + '//' + child_id if child_id else key


def folder_place(book, children):
    """フォルダから決まる場所 [作品の key, 子棚の番号]。子棚でなければ番号は空。"""
    inside = [(len(f), c['id']) for c in children.get(book.series_key, {}).get('shelves', ())
              for f in c['folders'] if is_under(book.path, f)]
    return [book.series_key, max(inside)[1] if inside else '']


def build_shelves(books, publishers={}, authors={}, orders={}, children={}, places={}):
    """作品ごとの棚。利用者が作った子棚は、その作品のすぐ後に並ぶ。

    publishers, authors: {作品の work_key: 利用者が入力した出版社・作者}
    children: {作品の key: {'name', 'kana', 'shelves': [{'id', 'name', 'folders': [中の本を入れるフォルダ]}]}}
    places: {本の path: アプリの中で移した先 [作品の key, 子棚の番号]}
    """
    works = {k: (w['name'], w['kana']) for k, w in children.items()}
    works.update((b.series_key, (b.series_name, b.kana)) for b in books)
    shelves = {}
    for key, (name, kana) in works.items():
        main = Series(key, name, kana)
        main.names = [(key, name)]
        shelves[key] = {'': main}
        for c in children.get(key, {}).get('shelves', ()):
            s = shelves[key][c['id']] = Series(child_key(key, c['id']), c['name'], '')
            s.child, s.group, s.parent, s.parent_key = True, main.group, name, key
            s.names = main.names + [(c['id'], c['name'])]
    for b in books:
        key, child_id = places.get(b.path, ('', ''))
        if child_id not in shelves.get(key, ()):        # 移した先の棚がもうない
            key, child_id = folder_place(b, children)
        shelves[key][child_id].books.append(b)
    result = []
    for family in sorted(shelves.values(), key=lambda f: f[''].sort_key()):
        main, *inside = family.values()
        if not any(s.books for s in family.values()):
            continue
        main.books.sort(key=lambda b: (b.order, natural_key(b.title), b.path))
        for s in inside:
            s.books = by_title(s.books, orders.get(s.key))
        result += [main] + in_order(inside, orders.get(main.key), lambda s: s.key)
    for s in result:
        set_credits(s, publishers, authors)
    return result


def whole_works(shelves):
    """子棚の本を、元の作品の棚に合わせる。作品全体を1つとして調べるときに使う。"""
    result = []
    for s in shelves:
        if s.child:
            result[-1].books += s.books
        else:
            result.append(s.with_books(list(s.books)))
    return result


# ---- 同人誌モードの棚 -------------------------------------------------

UNSORTED = '分類なし'
MAX_DEPTH = 3       # 親棚・子棚・孫棚。それより深いフォルダの本は孫棚にまとめる


def page_bases(page):
    """[(登録した場所, 作品フォルダが並んでいる場所)]"""
    bases = []
    roots = list(map(os.path.normpath, page['roots']))
    for place in roots + list(map(os.path.normpath, page['works'])):
        single = place not in roots or split_tag(os.path.basename(place))[0]
        bases.append((os.path.normcase(place).rstrip(os.sep), os.path.dirname(place) if single else place))
    return sorted(bases, key=lambda x: -len(x[0]))      # 登録フォルダが入れ子なら、内側を使う


def folder_names(book, bases):
    """実際のフォルダから決まる棚。([親棚・子棚・孫棚の (頭文字, 名前)], 棚の実際の場所)"""
    path = book.file
    norm = os.path.normcase(path)
    base = next((to for at, to in bases if norm == at or norm.startswith(at + os.sep)), os.path.dirname(path))
    base = base.rstrip(os.sep)
    folders = path[len(base) + 1:].split(os.sep)[:-1][:MAX_DEPTH]
    # 親棚のすぐ下の本は、フォルダを場所にすると子棚まで巻き込むので、本そのものを場所にする
    place = os.path.join(base + os.sep, *folders) if len(folders) > 1 else path
    return [split_folder_name(f)[:2] for f in folders], place


def shelf_key(page_id, names):
    """(子棚か孫棚の key, 親棚の key)。別のドライブにあっても、名前が同じなら1つにまとめる。"""
    ids = [fold('%s|%s' % tuple(n)) for n in names]
    parent_key = '%s/single:%s' % (page_id, ids[0] if ids else '')
    return parent_key + '//' + '//'.join(ids[1:]), parent_key


def level_keys(page_id, names):
    """names の親棚・子棚・孫棚それぞれの key。"""
    return [shelf_key(page_id, names[:i + 1])[0 if i else 1] for i in range(len(names))]


def subs_key(key):
    """子棚の中の孫棚の並びを覚える key。子棚の key は、その棚の本の並びに使っている。"""
    return key + '//'


def renamed(page_id, names, renames):
    """フォルダから決まる names を、利用者が付けた棚の名前に置き換える。

    renames: {フォルダの名前から作った棚の key: [頭文字, 名前]}。フォルダごとに覚えるので、後から増えた本にも効く。
    """
    return [renames.get(k, n) for k, n in zip(level_keys(page_id, names), names)]


def rename_shelf(books, page, old, new, moves, renames, made):
    """棚の名前を変えた後の (renames, {動かす本: names}, made)。old, new: 変える前と後の names"""
    page_id, bases, depth = page['id'], page_bases(page), len(old)

    def same(names):
        return len(names) >= depth and shelf_key(page_id, names[:depth]) == shelf_key(page_id, old)
    new = [list(n) for n in new]
    renames, change = dict(renames), {}
    reals = [folder_names(b, bases)[0] for b in books]
    # 名前を変えながら比べると、同じフォルダの2冊目から一致しなくなるので、先に調べておく
    for real in [r for r in reals if same(renamed(page_id, r, renames))]:
        key = shelf_key(page_id, real[:depth])[0 if depth > 1 else 1]
        if list(real[depth - 1]) == new[-1]:
            renames.pop(key, None)
        else:
            renames[key] = new[-1]
    for b, real in zip(books, reals):
        if b.path in moves and same(moves[b.path]):
            names = new + [list(n) for n in moves[b.path][depth:]]
            stay = shelf_key(page_id, names) == shelf_key(page_id, renamed(page_id, real, renames))
            change[b] = None if stay else names
    result = []
    for i, names in made:
        entry = [i, new + names[depth:] if i == page_id and same(names) else names]
        if entry not in result:
            result.append(entry)
    return renames, change, result


def build_single_shelves(books, page, publishers={}, authors={}, orders={}, details={}, moves={}, made=(),
                         renames={}):
    """登録フォルダの中を「作品名\\作者名など\\本」とみなし、作品名を親棚、その中のフォルダを子棚にする。

    子棚の中にさらにフォルダがあれば孫棚にし、その子棚のすぐ後に並べる。子棚に直接入った本がなくても、子棚は作る。
    orders: 手動の並び。{子棚の key: [本の名前], 親棚の key: [子棚の key], subs_key(子棚の key): [孫棚の key], top_key(page): [親棚の key]}
    details: {本の path: 編集した作品名など}
    moves: {本の path: アプリの中で移した先の names} / made: [利用者が作った棚の names]
    renames: 利用者が変えた棚の名前 (renamed を参照)
    返すのは子棚だけで、同じ親の棚は続けて並ぶ。見出しは with_headings で足す。
    """
    bases = page_bases(page)
    shelves, parents = {}, {}
    left = set()        # 本が別の棚へ移されたフォルダ

    def shelf(names):
        key, parent_key = shelf_key(page['id'], names)
        s = shelves.get(key)
        if s is None:
            kana, name = names[-1] if names else ('', UNSORTED)
            s = shelves[key] = Series(key, name, kana)
            s.single, s.details, s.parent_key, s.names = True, details, parent_key, [tuple(n) for n in names]
            top = Series(parent_key, names[0][1], names[0][0]) if names else s
            parents.setdefault(parent_key, (top, []))[1].append(s)
            if len(names) > 2:
                s.above, s.above_key = shelf(names[:2]).name, shelf_key(page['id'], names[:2])[0]
        return s

    for b in books:
        names, place = folder_names(b, bases)
        names = renamed(page['id'], names, renames)
        if b.path in moves:
            if place != b.path:
                left.add(place)
            names, place = moves[b.path], b.path
        s = shelf(names)
        s.books.append(b)
        if place not in s.places:
            s.places.append(place)
    for names in made:
        shelf(names).made = True
    for s in shelves.values():
        # フォルダごと扱うと移した本まで巻き込むので、1冊ずつにする。子棚のフォルダには、孫棚のフォルダも入っている
        mixed = [x for x in s.places if any(x == f or is_under(f, x) for f in left)]
        if mixed:
            s.places = [x for x in s.places if x not in mixed] + [
                b.path for b in s.books if b.path not in s.places and any(is_under(b.path, x) for x in mixed)]
    result = []
    tops = sorted(parents.items(), key=lambda p: (p[0].endswith('/single:'), p[1][0].sort_key()))
    for parent_key, (top, children) in in_order(tops, orders.get(top_key(page['id'])), lambda p: p[0]):
        if len(children) > 1:       # 作った親棚に子棚ができたら、空の「分類なし」は出さない
            children = [s for s in children if s.books or len(s.names) > 1]
        children.sort(key=lambda s: (s.key.endswith('//'), s.sort_key()))
        ordered = [x for s in in_order([s for s in children if not s.above_key], orders.get(parent_key), lambda s: s.key)
                   for x in [s] + in_order([g for g in children if g.above_key == s.key], orders.get(subs_key(s.key)),
                                           lambda g: g.key)]
        for s in ordered:
            s.group = top.group
            if len(children) > 1 or not s.key.endswith('//'):
                s.parent = top.name
                if s.key.endswith('//'):
                    s.name = UNSORTED
            s.books = by_title(s.books, orders.get(s.key))
            set_credits(s, publishers, authors)
            result.append(s)
    return result


def top_key(page_id):
    return '%s/single' % page_id


def with_headings(shelves):
    """親棚のある棚の前に、親棚の見出しを入れる。通常の本棚では、作品の棚に本が出ていないときだけ。

    孫棚だけが絞り込みに残ったときは、その子棚も本のない棚として補う。
    """
    result, heading, main, middle = [], None, None, None
    with_children = {s.parent_key for s in shelves if s.child}
    for s in shelves:
        if not s.parent:
            main = s.key
            if not s.books and main in with_children:       # 本をすべて子棚へ移した作品
                main = None
                continue
        elif not s.child or s.parent_key != main:
            if heading is None or heading.key != s.parent_key:
                heading = Series(s.parent_key, s.parent, '')
                heading.group, heading.parent_key, heading.names = s.group, s.parent_key, s.names[:1]
                result.append(heading)
            if s.above_key:
                if middle is None or middle.key != s.above_key:
                    middle = Series(s.above_key, s.above, '')
                    middle.single, middle.group, middle.names = True, s.group, s.names[:2]
                    middle.parent, middle.parent_key = s.parent, s.parent_key
                    heading.heading += 1
                    result.append(middle)
                middle.subs += 1
                middle.total += len(s.books)
            else:
                heading.heading += 1
            heading.total += len(s.books)
        if not s.above_key:
            middle, s.subs, s.total = s, 0, len(s.books)
        result.append(s)
    return result


def newest(books):
    return max((b.added for b in books), default=0)


def by_added(shelves):
    """新しく加わった本のある作品から順に並べる。子棚は元の作品と、同じ親棚の棚はまとめて動かす。"""
    families = []
    for s in shelves:
        family = s.parent_key if (s.child or s.parent_key and s.single) else s.key
        if families and families[-1][0] == family:
            families[-1][1].append(s)
        else:
            families.append((family, [s]))
    families.sort(key=lambda f: -newest([b for s in f[1] for b in s.books]))
    return [s for _, group in families for s in group]


# ---- 走査 -------------------------------------------------------------

class ScanResult:
    def __init__(self):
        self.books = []
        self.pairs = []         # 展開済みなので隠した書庫 (書庫, フォルダ, 容量, 本棚の番号)
        self.unreadable = []    # 読めなかったフォルダ。以前の記録を消さないために使う


def new_page(page_id, name, roots=(), works=(), excludes=(), single=False):
    """本棚1つ。

    roots: 作品フォルダが並んでいる場所 / works: 個別に追加した作品(フォルダか本)
    excludes: 棚に出さないフォルダや本 / single: 同人誌モード
    """
    return {'id': page_id, 'name': name, 'roots': list(roots), 'works': list(works), 'excludes': list(excludes),
            'single': single}


def _norm(path):
    return os.path.normcase(os.path.normpath(path))


def _is_link(entry):
    return entry.is_symlink() or (hasattr(entry, 'is_junction') and entry.is_junction())


def scan(pages, progress=lambda count, folder: None, stopped=lambda: False, hide_extracted=True, known={}, insides={}):
    """各本棚のフォルダをたどって本を集める。読み取りだけで、何も書き込まない。

    hide_extracted: 「第01巻.zip」と、それを展開した「第01巻」フォルダが並んでいたら書庫を隠す。
    known: {画像フォルダの本の path: 前回の更新日時}。変わっていなければ中を読まずに済ませる。
    insides: {書庫の path: (更新日時, 容量, [中の巻のフォルダ])} (Store.insides)。巻ごとに分けて並べる。
    ある本棚に登録した場所は、それを含む別の本棚には出さない。
    """
    result = ScanResult()
    seen = set()
    found = [0]                 # 二重に数えた分も含めて、見つけた本の数

    def add(page, path, kind, title, series, st, work=None):
        """work: 作品名を推測する元の名前。なければ title"""
        found[0] += 1
        norm = os.path.normcase(path)
        if norm in seen:
            return              # 登録フォルダが入れ子でも二重に数えない
        seen.add(norm)
        tag, clean = split_tag(title)
        if series is None:      # 登録フォルダ直下に置かれた本
            if work:
                tag, work = split_tag(work)
            name = guess_series(work or clean)
            kana, key = tag, 'name:' + fold(tag + '|' + name)
        else:
            kana, name, _ = split_folder_name(os.path.basename(series) or series)
            # 頭文字の印がある作品は、別ドライブに分かれていても同じ棚にまとめる
            key = 'name:' + fold(kana + '|' + name) if kana else 'dir:' + os.path.normcase(series)
        result.books.append(Book(path, kind, clean, '%s/%s' % (page, key), name, kana, int(st.st_mtime),
                                 0 if kind == 'folder' else st.st_size, page=page, folder=series or ''))

    def add_file(page, path, series, skip=(), only=None):
        """only: 書庫の中の巻のうち、並べる1つ"""
        stem, ext = os.path.splitext(os.path.basename(path))
        try:
            st = os.stat(path)
        except OSError:
            return
        mtime, size, inner = insides.get(os.path.normcase(path), (0, 0, ()))
        if not inner or (mtime, size) != (int(st.st_mtime), st.st_size):
            add(page, path, 'pdf' if ext.lower() == '.pdf' else 'archive', stem, series, st)
            return
        for name in inner:
            part = os.path.join(path, name.replace('/', os.sep))
            if os.path.normcase(part) not in skip and (only is None or os.path.normcase(part) == only):
                add(page, part, 'part', part.rsplit(os.sep, 1)[1], series, st, stem)

    def add_folder(page, folder, root, series):
        parent = series or os.path.dirname(folder)
        if _norm(parent) == _norm(root) and not split_tag(os.path.basename(root))[0]:
            parent = None
        try:
            add(page, folder, 'folder', os.path.basename(folder), parent, os.stat(folder))
        except OSError:
            result.unreadable.append(folder)

    def unchanged(folder):
        try:
            return folder in known and int(os.stat(folder).st_mtime) == known[folder]
        except OSError:
            return False

    def walk(folder, root, series, page, skip):
        if stopped():
            return
        progress(len(result.books), folder)
        if folder != root and unchanged(folder):
            add_folder(page, folder, root, series)
            return
        files, dirs, images = [], [], 0
        try:
            with os.scandir(folder) as it:
                for e in it:
                    try:
                        if e.name.startswith('.') or e.name.startswith('$'):
                            continue
                        if e.is_dir():
                            if not _is_link(e):
                                dirs.append(e)
                            continue
                        ext = os.path.splitext(e.name)[1].lower()
                        if ext in BOOK_EXTS:
                            files.append(e)
                        elif ext in IMAGE_EXTS:
                            images += 1
                    except OSError:
                        continue
        except OSError:
            result.unreadable.append(folder)
            return
        is_root = folder == root
        tagged, named = bool(split_tag(os.path.basename(folder))[0]), split_folder_name(os.path.basename(folder))[2]
        if images >= FOLDER_BOOK_MIN_IMAGES and not files and not is_root:
            add_folder(page, folder, root, series)
            return
        # 頭文字の印・巻数の範囲が名前にあるか、本が直接入っているフォルダを「作品」とし、
        # その下は全部同じ棚にする。ただし中に頭文字つきのフォルダがあれば、別の作品として分ける
        if tagged or (series is None and (named or (files and not is_root))):
            series = folder
        extracted = {}
        for d in dirs:
            if os.path.normcase(d.path) in skip:
                extracted[os.path.normcase(d.name)] = d.path    # 隠したフォルダの元の書庫が代わりに出ないように
                continue
            before = found[0]
            walk(d.path, root, series, page, skip)
            if found[0] > before:
                extracted[os.path.normcase(d.name)] = d.path
        for e in files:
            norm = os.path.normcase(e.path)
            if norm in skip:
                continue
            twin = extracted.get(os.path.normcase(os.path.splitext(e.name)[0]))
            if hide_extracted and twin:
                if norm not in seen:
                    seen.add(norm)
                    try:
                        result.pairs.append((e.path, twin, e.stat().st_size, page))
                    except OSError:
                        pass
                continue
            add_file(page, e.path, series, skip)

    for p in pages:
        skip = {_norm(x) for x in p['excludes']}
        for other in pages:
            if other is not p:
                skip |= {_norm(x) for x in other['roots'] + other['works']}
        for work in map(os.path.normpath, p['works']):
            if os.path.isfile(work):
                add_file(p['id'], work, None, skip)
            elif os.path.isfile(real_file(work)):       # 書庫の中の1巻だけを移したもの
                add_file(p['id'], real_file(work), None, skip, os.path.normcase(work))
            else:
                walk(work, os.path.dirname(work), None, p['id'], skip)
        for root in map(os.path.normpath, p['roots']):
            walk(root, root, None, p['id'], skip)
    return result


# ---- 保存 -------------------------------------------------------------

_COLUMNS = 'path, kind, title, series_key, series_name, kana, mtime, size, state, error, page, folder, '\
           'spine, color, publisher, author, added, fresh'
NAMED = ('tags', 'moves', 'places', 'ratings', 'favorites', 'memos', 'reads')     # 本ごとに覚える、利用者が付けた情報
NEW_DAYS = 7        # 新しく見つかった本に「新着」の印を付けておく日数 (開くか既読にすると消える)
INSIDE_RULE = 2      # 書庫の中の分け方を変えたら増やす。影響のある書庫だけ調べ直される
DB_VERSION = 2       # 表紙の作り方や記録する項目を変えたら増やす。一覧と表紙が作り直される


class Store:
    """本の一覧と表紙画像の置き場。アプリ側のデータフォルダだけに書き込む。"""

    def __init__(self, data_dir):
        self.thumb_dir = os.path.join(data_dir, 'thumbs')
        os.makedirs(self.thumb_dir, exist_ok=True)
        self.lock = threading.Lock()
        path = os.path.join(data_dir, 'library.db')
        try:
            self._open(path)
        except sqlite3.DatabaseError:
            # 一覧が壊れていたら作り直す(原本から何度でも作れる)
            self.db.close()
            os.replace(path, path + '.broken')
            self._open(path)

    def _open(self, path):
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=NORMAL')
        if self.db.execute('PRAGMA user_version').fetchone()[0] != DB_VERSION:
            self.db.execute('DROP TABLE IF EXISTS books')
            self.db.execute('PRAGMA user_version=%d' % DB_VERSION)
        self.db.execute('CREATE TABLE IF NOT EXISTS books (path TEXT PRIMARY KEY, kind TEXT, title TEXT, '
                        'series_key TEXT, series_name TEXT, kana TEXT, mtime INTEGER, size INTEGER, '
                        'state INTEGER, error TEXT, page INTEGER, folder TEXT, spine INTEGER, color TEXT, '
                        "publisher TEXT, author TEXT DEFAULT '')")
        if 'author' not in [r[1] for r in self.db.execute('PRAGMA table_info(books)')]:
            # v0.3.1 までの一覧。作者の書いてある epub だけ読み直す
            self.db.execute("ALTER TABLE books ADD COLUMN author TEXT DEFAULT ''")
            self.db.execute("UPDATE books SET state=0 WHERE path LIKE '%.epub'")
        if 'added' not in [r[1] for r in self.db.execute('PRAGMA table_info(books)')]:
            # v0.12.0 までの一覧。いつ加わったかは分からないので、ファイルの更新日時で代える
            self.db.execute('ALTER TABLE books ADD COLUMN added INTEGER DEFAULT 0')
            self.db.execute('UPDATE books SET added=mtime')
        if 'fresh' not in [r[1] for r in self.db.execute('PRAGMA table_info(books)')]:
            self.db.execute('ALTER TABLE books ADD COLUMN fresh INTEGER DEFAULT 0')
        # 横長の表紙を切り出す位置(利用者が選んだ本だけ)
        self.db.execute('CREATE TABLE IF NOT EXISTS crops (path TEXT PRIMARY KEY, position REAL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS plain_spines (path TEXT PRIMARY KEY)')
        # 表紙に使う画像(利用者が選んだ本だけ)
        self.db.execute('CREATE TABLE IF NOT EXISTS covers (path TEXT PRIMARY KEY, image TEXT)')
        # 同人誌モードで編集した作品名など。触っていない項目は NULL
        self.db.execute('CREATE TABLE IF NOT EXISTS details (path TEXT PRIMARY KEY, title TEXT, author TEXT, circle TEXT)')
        self.details = {r[0]: {k: v for k, v in zip(DETAILS, r[1:]) if v is not None}
                        for r in self.db.execute('SELECT path, title, author, circle FROM details')}
        # 付けたタグ、アプリの中で移した先の棚、評価 (1～5)、お気に入り、メモ、既読にした日時 (どれも JSON)
        for table in NAMED:
            self.db.execute('CREATE TABLE IF NOT EXISTS %s (path TEXT PRIMARY KEY, names TEXT)' % table)
        for table in NAMED:
            setattr(self, table, {p: json.loads(v) for p, v in self.db.execute('SELECT path, names FROM ' + table)})
        self.covers = dict(self.db.execute('SELECT path, image FROM covers'))
        self.plain_spines = {r[0] for r in self.db.execute('SELECT path FROM plain_spines')}
        self.db.execute('CREATE TABLE IF NOT EXISTS measures (path TEXT PRIMARY KEY, mtime INTEGER, size INTEGER, '
                        'pages INTEGER, width INTEGER, height INTEGER, bytes INTEGER, error TEXT)')
        self.measures = {r[0]: r[1:] for r in self.db.execute('SELECT * FROM measures')}
        self.crops = dict(self.db.execute('SELECT path, position FROM crops'))
        # 書庫の中の巻。調べた書庫はすべて記録し、分けないものは空にする
        self.db.execute('CREATE TABLE IF NOT EXISTS insides (path TEXT PRIMARY KEY, mtime INTEGER, size INTEGER, names TEXT)')
        self.db.execute('CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value INTEGER)')
        rule = self.db.execute("SELECT value FROM meta WHERE name='inside_rule'").fetchone()
        if rule != (INSIDE_RULE,):
            # 分けなかった書庫と、「01-05巻」のフォルダを1冊とみなした書庫。正しく分けてあるものは、棚から消えないよう残す
            old = [(p,) for p, names in self.db.execute('SELECT path, names FROM insides').fetchall()
                   if not json.loads(names) or any(volume_span(n.rsplit('/', 1)[-1]) for n in json.loads(names))]
            self.db.executemany('DELETE FROM insides WHERE path=?', old)
            self.db.execute("INSERT OR REPLACE INTO meta VALUES ('inside_rule', ?)", (INSIDE_RULE,))
        self.insides = {r[0]: (r[1], r[2], json.loads(r[3])) for r in self.db.execute('SELECT * FROM insides')}

    def close(self):
        with self.lock:
            self.db.close()

    def thumb_path(self, book):
        cid = book.cover_id
        return os.path.join(self.thumb_dir, cid[:2], cid + '.jpg')

    def spine_path(self, book):
        return self.thumb_path(book)[:-4] + '_s.jpg'

    def load(self):
        with self.lock:
            rows = self.db.execute('SELECT %s FROM books' % _COLUMNS).fetchall()
        return [Book(*r) for r in rows]

    def apply_scan(self, result, pages):
        """走査結果を記録に反映し、新しい一覧を返す。変わっていない本の表紙は使い回す。"""
        old = {os.path.normcase(b.path): b for b in self.load()}
        before = dict(old)
        pages_seen = {b.page for b in old.values()}
        now = int(time.time())
        books, gone, new = [], [], []
        for b in result.books:
            prev = old.pop(os.path.normcase(b.path), None)
            if prev is None:
                # 初めて並べる本棚(登録したばかりのフォルダ)の本は、全部が新着にならないよう更新日時にする
                b.added, b.fresh = (now, 1) if b.page in pages_seen else (b.mtime, 0)
                whole = before.get(os.path.normcase(b.file)) if b.kind == 'part' else None
                if whole:       # 1冊だった書庫を分けた
                    b.added, b.fresh = whole.added or b.added, whole.fresh
                new.append(b)
            else:
                b.added, b.fresh = prev.added or b.mtime, prev.fresh
                if prev.path != b.path:     # 大文字と小文字だけ変わった
                    self._carry(prev, b)
                if (prev.mtime, prev.size) == (b.mtime, b.size):
                    b.copy_cover(prev)
                else:
                    gone.append(prev)
            books.append(b)

        def under(path, folders):
            p = os.path.normcase(path)
            return any(p == f or p.startswith(f.rstrip('\\/') + os.sep) for f in folders)

        active = {p['id']: [_norm(r) for r in p['roots'] + p['works']] for p in pages}
        excluded = {p['id']: [_norm(r) for r in p['excludes']] for p in pages}
        unreadable = [os.path.normcase(f) for f in result.unreadable]
        for b in old.values():
            # 外付けドライブが外れている等で読めなかった場所の本は、消さずに残す
            if (under(b.path, active.get(b.page, [])) and under(b.path, unreadable)
                    and not under(b.path, excluded[b.page])):
                books.append(b)
            else:
                gone.append(b)
        self._follow_moved(gone, new)
        for b in new:
            if b.kind == 'part':        # 1冊だった書庫を分けたとき、付けたタグと移した先を引き継ぐ
                for table in NAMED:
                    values = getattr(self, table)
                    if b.file in values and b.path not in values:
                        self._set_names(table, b.path, values[b.file])
        with self.lock:
            self.db.execute('BEGIN')
            try:
                self.db.execute('DELETE FROM books')
                self.db.executemany('INSERT OR REPLACE INTO books (%s) VALUES (%s)' % (
                                        _COLUMNS, ','.join('?' * 18)),
                                    [b.row() for b in books])
                self.db.execute('COMMIT')
            except BaseException:
                self.db.execute('ROLLBACK')
                raise
        for b in gone:
            for path in (self.thumb_path(b), self.spine_path(b)):
                try:
                    os.remove(path)
                except OSError:
                    pass
        return books

    def _follow_moved(self, gone, new):
        """エクスプローラーなどで場所が変わった本を見つけ、入力した情報を引き継ぐ。"""
        def mark(b):    # 画像フォルダと書庫の中の巻は、容量では見分けられないので名前も見る
            return (b.kind, b.mtime, b.size, book_name(b) if b.kind in ('folder', 'part') else '')
        before, after = {}, {}
        for found, books in ((before, gone), (after, new)):
            for b in books:
                found.setdefault(mark(b), []).append(b)
        for key, books in after.items():
            olds = before.get(key, [])
            # 見分けのつかない本が複数あるときは、取り違えないように何もしない
            if len(books) == len(olds) == 1 and not os.path.exists(olds[0].file):
                self._carry(olds[0], books[0])

    def _carry(self, old, new):
        src, dst = old.path, new.path
        if old.added:
            new.added, new.fresh = old.added, old.fresh     # 場所が変わっただけの本は新着にしない

        def folder(path):
            return os.path.normcase(os.path.basename(os.path.dirname(path)))
        tables = {'crops': self.crops, 'covers': self.covers, 'details': self.details, 'tags': self.tags,
                  'ratings': self.ratings, 'favorites': self.favorites, 'memos': self.memos, 'reads': self.reads}
        if folder(old.file) == folder(new.file):      # 別のフォルダへ入れ直した本は、アプリ内の移動先よりそのフォルダに従う
            tables.update(moves=self.moves, places=self.places)
        with self.lock:
            for table, values in tables.items():
                if src in values and dst not in values:
                    self.db.execute('UPDATE OR REPLACE %s SET path=? WHERE path=?' % table, (dst, src))
                    values[dst] = values.pop(src)
            if src in self.plain_spines:
                self.db.execute('UPDATE OR REPLACE plain_spines SET path=? WHERE path=?', (dst, src))
                self.plain_spines.discard(src)
                self.plain_spines.add(dst)

    def _set_names(self, table, path, names):
        values = getattr(self, table)
        with self.lock:
            if names is None:
                values.pop(path, None)
                self.db.execute('DELETE FROM %s WHERE path=?' % table, (path,))
            else:
                values[path] = names
                self.db.execute('INSERT OR REPLACE INTO %s VALUES (?,?)' % table,
                                (path, json.dumps(names, ensure_ascii=False)))

    def needs_look(self, book):
        """中に何巻も入っていないか、まだ調べていない書庫か。"""
        return book.kind == 'archive' and not book.path.lower().endswith('.epub') and \
            self.insides.get(os.path.normcase(book.path), ())[:2] != (book.mtime, book.size)

    def set_inside(self, book, names):
        key, row = os.path.normcase(book.path), (book.mtime, book.size, list(names))
        with self.lock:
            self.insides[key] = row
            self.db.execute('INSERT OR REPLACE INTO insides VALUES (?,?,?,?)',
                            (key, *row[:2], json.dumps(row[2], ensure_ascii=False)))

    def set_tags(self, book, tags):
        self._set_names('tags', book.path, list(tags) or None)

    def set_rating(self, book, value):
        """value: 1～5。0 か None なら評価なし。"""
        self._set_names('ratings', book.path, value or None)

    def set_favorite(self, book, on):
        self._set_names('favorites', book.path, True if on else None)

    def set_memo(self, book, text):
        self._set_names('memos', book.path, text.strip() or None)

    def set_read(self, book, on, when=None):
        """既読にする (on) か未読に戻す。既読にした日時を覚える。"""
        self._set_names('reads', book.path, int(when or time.time()) if on else None)

    def is_read(self, book):
        return book.path in self.reads

    def is_new(self, book, days=NEW_DAYS, now=None):
        """新着か。走査で見つけてから days 日以内で、まだ開いて(既読にして)いない本。"""
        if days <= 0 or not book.fresh or not book.added or book.path in self.reads:
            return False
        return (now or time.time()) - book.added < days * 86400

    def set_move(self, book, names):
        """アプリの中での置き場所を決める。names: 移す先の棚の names。None なら実際のフォルダどおり。"""
        self._set_names('moves', book.path, None if names is None else [list(n) for n in names])

    def set_place(self, path, place):
        """通常の本棚での置き場所 [作品の key, 子棚の番号]。None ならフォルダどおり。"""
        self._set_names('places', path, place)

    def tag_counts(self, books=None):
        """{タグ: 付いている本の数}。名前の順。books を省くと全部の本。"""
        counts = {}
        for tags in list(self.tags.values()) if books is None else [self.tags.get(b.path, ()) for b in books]:
            for t in tags:
                counts[t] = counts.get(t, 0) + 1
        return dict(sorted(counts.items(), key=lambda x: natural_key(x[0])))

    def set_plain_spine(self, book, plain):
        """plain: 切り出した背表紙の画像を使わず、書名を描いた背にする。"""
        (self.plain_spines.add if plain else self.plain_spines.discard)(book.path)
        with self.lock:
            self.db.execute('INSERT OR IGNORE INTO plain_spines VALUES (?)' if plain else
                            'DELETE FROM plain_spines WHERE path=?', (book.path,))

    def measure_of(self, book):
        """重複の比較用に調べた結果。まだか、調べた後に本が変わっていれば None。"""
        row = self.measures.get(book.path)
        if row is None or row[:2] != (book.mtime, book.size):
            return None
        return dict(zip(('pages', 'width', 'height', 'bytes', 'error'), row[2:]))

    def save_measure(self, book, m):
        row = (book.mtime, book.size, m.get('pages', 0), m.get('width', 0), m.get('height', 0),
               m.get('bytes', book.size), m.get('error', ''))
        with self.lock:
            self.measures[book.path] = row
            try:
                self.db.execute('INSERT OR REPLACE INTO measures VALUES (?,?,?,?,?,?,?,?)', (book.path, *row))
            except sqlite3.Error:
                pass

    def set_cover_image(self, book, name):
        """表紙に使う画像を決める。name: 本の中の画像の名前。None なら自動。"""
        with self.lock:
            if name is None:
                self.covers.pop(book.path, None)
                self.db.execute('DELETE FROM covers WHERE path=?', (book.path,))
            else:
                self.covers[book.path] = name
                self.db.execute('INSERT OR REPLACE INTO covers VALUES (?,?)', (book.path, name))

    def set_details(self, book, values):
        """編集した作品名などを覚える。values: 自動で読んだものと違う項目だけ。空なら自動に戻す。"""
        with self.lock:
            if values:
                self.details[book.path] = dict(values)
                self.db.execute('INSERT OR REPLACE INTO details VALUES (?,?,?,?)',
                                (book.path, *(values.get(k) for k in DETAILS)))
            else:
                self.details.pop(book.path, None)
                self.db.execute('DELETE FROM details WHERE path=?', (book.path,))

    def set_crop(self, book, position):
        """position: 0(左端)～1(右端)、-1 は切り出さない、None は自動。"""
        with self.lock:
            if position is None:
                self.crops.pop(book.path, None)
                self.db.execute('DELETE FROM crops WHERE path=?', (book.path,))
            else:
                self.crops[book.path] = position
                self.db.execute('INSERT OR REPLACE INTO crops VALUES (?,?)', (book.path, position))

    def save_cover(self, book):
        """表紙作りの結果(状態・背表紙・出版社・作者)を記録する。"""
        with self.lock:
            try:
                self.db.execute('UPDATE books SET state=?, error=?, spine=?, color=?, publisher=?, author=? '
                                'WHERE path=?',
                                (book.state, book.error, book.spine, book.color, book.publisher, book.author,
                                 book.path))
            except sqlite3.Error:
                pass            # 次回起動時に作り直せばよいので、止めない
