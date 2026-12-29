"""画面に落とした本を、本棚のフォルダへ移すかコピーする。書庫は解凍して入れることもできる。

何をどこへ移すかを必ず確認画面で見せてから動かす。同じ名前のものがあれば、上書きせずに止める。
"""
import filecmp
import os
import re
import shutil
import stat
import threading
import time
import unicodedata
from collections import Counter, namedtuple
from types import SimpleNamespace

from PySide6.QtCore import QEventLoop, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
                               QHeaderView, QLineEdit, QProgressDialog, QPushButton, QRadioButton, QScrollArea, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

import extract as unzip
import trash
import yomi
from library import (BOOK_EXTS, COLOR, FOLDER_BOOK_MIN_IMAGES, IMAGE_EXTS, MAX_DEPTH, child_key, fold, folder_names, guess_series, is_bundle, is_under,
                     new_page, page_bases, parse_volume, scan, shelf_key, traced, split_folder_name, split_issue, split_tag)
from tasks import Task

TEMP = '.追加中_'       # コピーしている間の名前。「.」で始まるものは走査で読み飛ばされる
CHUNK = 4 * 2 ** 20
WIDE = str.maketrans('\\/:*?"<>|', '＼／：＊？”＜＞｜')


# 1つ分の作業。how: move / copy / extract。kind: 棚に出るときの kind_of()
# loose: tops のうち、フォルダに入っていないファイル
# spread: 解凍した中身 (tops) を、dst の中へ直接並べる。そうでなければ dst というフォルダになる
# zipped: 解凍してできた画像フォルダの巻を、1冊ずつ zip にまとめる
# only: 書庫の中の一部の巻だけを解凍するとき、その tops。空ならすべて
Op = namedtuple('Op', 'src dst how kind spread tops size loose zipped only', defaults=(False, (), 0, (), False, ()))


class Stopped(Exception):
    """利用者が途中でやめた。"""


# ---- 移動先を決める (画面に依存しない) ----------------------------------

def same(a, b):
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def inside(path, folder):
    return same(path, folder) or is_under(os.path.normpath(path), os.path.normpath(folder))


def kind_of(path):
    """'file' (本のファイル), 'images' (画像フォルダの本), 'folder' (本の入ったフォルダ), '' (本ではない)"""
    if os.path.isfile(path):
        return 'file' if os.path.splitext(path)[1].lower() in BOOK_EXTS else ''
    if not os.path.isdir(path):
        return ''
    try:
        exts = [os.path.splitext(n)[1].lower() for n in os.listdir(path)]
    except OSError:
        return ''
    loose = sum(e in IMAGE_EXTS for e in exts) >= FOLDER_BOOK_MIN_IMAGES and not any(e in BOOK_EXTS for e in exts)
    return 'images' if loose else 'folder'


def owner(pages, folder):
    """そのフォルダの本が並ぶ本棚の番号。どの本棚にも並ばないなら None。"""
    best = max(((len(os.path.normpath(place)), p) for p in pages for place in p['roots'] + p['works']
                if inside(folder, place)), key=lambda x: x[0], default=None)
    if best is None:
        return None
    hidden = [x for x in best[1]['excludes'] if inside(folder, x)]
    return None if hidden else best[1]['id']


def work_name(path):
    """本の名前から作る、作品フォルダの名前。"""
    name = os.path.basename(path)
    if os.path.isfile(path):
        name = os.path.splitext(name)[0]
    return clean_name(guess_series(split_tag(name)[1]))


def clean_name(name):
    """フォルダ名に使えない文字は、全角にして残す。"""
    return re.sub(r'[\x00-\x1f]', '_', name.translate(WIDE)).strip().rstrip('. ')


class Choice:
    """移動先の候補。"""

    def __init__(self, label, folder, names=None, new=False, shelf=None):
        self.label = label
        self.folder = folder        # 移動先。new なら、この中に作品フォルダを作る
        self.names = names          # アプリの中で出す棚の names。フォルダどおりでよければ None
        self.new = new
        self.shelf = shelf          # 子棚を作るなら、その親になる棚の names。作れない場所なら None


def shelf_folders(page, names, books, renames={}, children={}, moved=()):
    """棚の本が実際に入っているフォルダ。[(フォルダ, names のうち実際のフォルダで表せる段数), ...] よく使う順。

    books: その本棚の本 / moved: アプリの中で別の棚へ移した本の path。フォルダを決める手がかりにしない。
    """
    books = [b for b in books if b.path not in moved]
    if page['single']:
        bases = page_bases(page)
        reals = []
        for b in books:
            norm = os.path.normcase(b.file)
            base = next((to for at, to in bases if norm == at or norm.startswith(at + os.sep)), None)
            if base is not None:
                real = folder_names(b, bases)[0]
                reals.append((b, base, traced(page['id'], real, renames)))
        for depth in range(len(names), 0, -1):
            found = Counter()
            for b, base, trace in reals:
                shown = [n for n, _ in trace[:depth]]
                if len(shown) == depth and trace[depth - 1][1] is not None and \
                        shelf_key(page['id'], shown) == shelf_key(page['id'], names[:depth]):
                    folders = b.file[len(base.rstrip(os.sep)) + 1:].split(os.sep)[:trace[depth - 1][1] + 1]
                    found[os.path.join(base.rstrip(os.sep) + os.sep, *folders)] += 1
            if found:
                return [(f, depth) for f, _ in found.most_common()]
        return []
    if not names:
        return []
    key, child = names[0][0], names[1][0] if len(names) > 1 else ''
    result = []
    for c in children.get(key, {}).get('shelves', ()):
        if child and c['id'] == child:
            result += [(f, 2) for f in c['folders']]
            result += [(f, 2) for f in dict.fromkeys(b.folder for b in books if b.folder and b.series_key in c.get('works', ()))]
    mine = [b for b in books if b.series_key == key]
    for folders in (Counter(b.folder for b in mine if b.folder), Counter(os.path.dirname(b.file) for b in mine)):
        result += [(f, 1) for f, _ in folders.most_common() if not any(same(f, x) for x, _ in result)]
    return result


def choices(pages, page, names, title, books, kinds, renames={}, children={}, moved=()):
    """移動先の候補を、おすすめの順に返す。

    names: 落とした棚の names。棚のないところなら None / title: その棚の名前 / kinds: {落とした path: kind_of()}
    """
    def usable(folder):
        return os.path.isdir(folder) and owner(pages, folder) == page['id'] and not any(
            b.kind == 'folder' and inside(folder, b.path) for b in books)
    result = []

    def add(label, folder, names=None, new=False, shelf=None):
        if usable(folder) and not any(same(folder, c.folder) and new == c.new for c in result):
            result.append(Choice(label, folder, names, new, shelf if shelf and len(shelf) < MAX_DEPTH else None))
    single = [p for p, k in kinds.items() if k in ('file', 'images')]
    above = [list(n) for n in (names or ()) if n][:None if page['single'] else 1]      # 通常の本棚では、子棚の中に子棚は作れない
    if names:
        for folder, depth in shelf_folders(page, names, books, renames, children, moved)[:8]:
            natural = page['single'] and depth == len(names)
            add(('「%s」のフォルダ' if depth >= len(names) else '「%s」の棚に表示') % title, folder,
                None if natural else [list(n) for n in names], shelf=above)
    elif not page['single'] and single:       # 棚のないところでも、同じ作品の棚があればそこへ
        works = {fold(work_name(p)) for p in single}
        if len(works) == 1 and len(single) == len(kinds):
            found = {b.series_key: b.series_name for b in books if fold(b.series_name) in works}
            for key, name in found.items():
                for folder, _ in shelf_folders(page, [(key, name)], books, moved=moved)[:3]:
                    add('「%s」のフォルダ' % name, folder, [[key, name]], shelf=[[key, name]])
    roots = [os.path.normpath(r) for r in page['roots']]
    if names and not result:        # アプリの中で作っただけで、まだどのフォルダとも結び付いていない棚
        for r in roots:
            add('「%s」の棚に表示' % title, r, [list(n) for n in names], shelf=above)
    if not page['single'] and single:
        for r in roots:
            add('新しい作品フォルダを作る', r, new=True)
    for r in roots:
        add('本棚に登録したフォルダ', r)
    return result


def root_choice(found, page, shelf_folder='', files=False):
    """候補 found のうち、本棚に登録したフォルダへ入れるものの番号。なければ None

    登録したフォルダが複数あれば、落とした棚の本があるほう (shelf_folder)。
    files: 落としたのが本のファイルだけか。そのまま置くより、名前を付けた作品フォルダに入れるほうを先に選ぶ。
    """
    roots = [os.path.normpath(r) for r in page['roots']]
    roots.sort(key=lambda r: not (shelf_folder and inside(shelf_folder, r)))
    for r in roots:
        fresh = next((i for i, c in enumerate(found) if same(c.folder, r) and c.new), None)
        if files and fresh is not None:
            return fresh
        here = [i for i, c in enumerate(found) if same(c.folder, r) and not c.new]
        if here and all(found[i].names is not None for i in here):      # 「棚に表示」の候補だけがあるとき
            here = [len(found)]
            found.append(Choice('本棚に登録したフォルダ', r))
        if here:
            return next(i for i in here if found[i].names is None)
    return None


def item_name(path):
    """入れるときのフォルダ名の、最初の値。書庫なら解凍してできるフォルダの名前。"""
    name = os.path.basename(path)
    return os.path.splitext(name)[0] if os.path.isfile(path) else name


def mixes(folder, page, books):
    """このフォルダに本のファイルを直接入れると、中の別の作品まで1つの棚にまとまってしまうか。

    画像フォルダの本だけなら起きないが、zip にすると「本が直接入っているフォルダ」になる (library.scan の作品の決め方)。
    """
    name = os.path.basename(folder)
    if page['single'] or split_tag(name)[0] or split_folder_name(name)[2] or any(same(folder, r) for r in page['roots']):
        return False
    here = [b for b in books if is_under(b.path, folder)]
    return any(b.folder and not same(b.folder, folder) for b in here) and \
        not any(b.kind != 'folder' and same(os.path.dirname(b.file), folder) for b in here)


def targets(paths, kinds, choice, page, how='move', name='', names={}, infos={}, child='', zipped=False, books=(), works={}):
    """[Op, ...]。

    name: 作る作品フォルダの名前。空なら本ごとに決める / works: 作品が何種類かあるとき {work_name(): 作る作品フォルダの名前}
    names: {path: 入れるときのフォルダ名}
    infos: {解凍する書庫: extract.inspect() の結果} / child: 中に作る子棚の名前。その名前のフォルダを作って入れる
    zipped: 何巻も入った書庫を解凍したら、1冊ずつ zip にまとめる / books: 棚にあるすべての本
    """
    result = []
    for p in paths:
        folder = os.path.join(choice.folder, clean_name(child)) if child else choice.folder
        if choice.new and kinds[p] in ('file', 'images'):
            folder = os.path.join(folder, clean_name(name) or clean_name(works.get(work_name(p), '')) or work_name(p))
        info = infos.get(p)
        if info is None:
            result.append(Op(p, os.path.join(folder, clean_name(names.get(p, '')) or os.path.basename(p)), how, kinds[p]))
            continue
        own = clean_name(names.get(p, '')) or item_name(p)
        # 通常の本棚では、作品フォルダの中に巻のフォルダを直接並べる。間にフォルダを挟むと別の作品になることがある
        spread = info['many'] and not page['single'] and (
            choice.new or not any(same(folder, r) for r in page['roots']))
        if spread and choice.names and taken(folder, info, zipped):
            spread = False      # 同じ名前の巻がある。書庫の名前のフォルダに入れ、アプリの中で同じ棚に出す
        result.append(Op(p, folder if spread else os.path.join(folder, own), 'extract',
                         'folder' if info['many'] else 'images', spread, tuple(info['tops']), info['size'], tuple(info.get('loose', ())),
                         zipped and info['many'] and not (spread and mixes(folder, page, books)), tuple(info.get('only', ()))))
    return result


def taken(folder, info, zipped):
    """解凍してできる巻のうち、folder に同じ名前のものがすでにあるもの。"""
    return [t for t in info['tops'] if t not in info.get('loose', ()) and (
        os.path.lexists(os.path.join(folder, t)) or zipped and os.path.lexists(os.path.join(folder, t + '.zip')))]


def shown_names(page, names, src, kind):
    """アプリの中で出す棚。同人誌モードで、本の入ったフォルダを入れたときは、その名前の棚を中に作る。"""
    if page['single'] and kind == 'folder' and len(names) < MAX_DEPTH:
        return names + [list(split_folder_name(os.path.basename(src))[:2])]
    return names


def problem(ops, pages, books):
    """動かせない理由。なければ ''。"""
    used = {}
    for op, src, dst in [(op, op.src, os.path.join(op.dst, t) if op.spread else op.dst)
                         for op in ops for t in (op.tops if op.spread else ('',))]:
        name = os.path.basename(dst if op.how == 'extract' else src)
        if not os.path.lexists(src):
            return '見つかりません: ' + name
        if op.how != 'extract' and same(src, dst):
            return 'すでにこのフォルダにあります: ' + name
        if inside(os.path.dirname(dst), src):
            return '自分の中へは移せません: ' + name
        if any(inside(b.file, src) for b in books) or any(inside(r, src) for p in pages for r in p['roots'] + p['works']):
            return 'すでに本棚にある本です: %s\n棚の間の移動は、本の長押しか右クリックの「別の棚へ移す」で行えます。' % name
        if op.zipped and op.spread and name not in op.loose and os.path.lexists(dst + '.zip'):
            return '同じ名前のものがすでにあります: %s.zip\n上書きはしません。どちらかの名前を変えてから、もう一度お試しください。' % name
        loose = op.how == 'extract' and op.spread and name in op.loose      # 配布元の案内など。解凍するときに中身を確かめる
        if os.path.lexists(dst) and not (loose and os.path.isfile(dst)):
            return '同じ名前のものがすでにあります: %s\n上書きはしません。どちらかの名前を変えてから、もう一度お試しください。' % name
        if used.get(os.path.normcase(dst), loose) and loose:
            pass
        elif os.path.normcase(dst) in used:
            return '同じ名前のものが2つあります: ' + name
        used[os.path.normcase(dst)] = loose
    return ''


def twins(paths, choice, books, infos={}):
    """移す本のうち、その作品の棚にすでに同じ巻があるもの。infos: 解凍する書庫の中身。中の巻も1冊ずつ調べる"""
    if not choice.names or '/' not in str(choice.names[0][0]):
        return []
    key = choice.names[0][0]
    have = {b.order for b in books if b.series_key == key and b.order[0] < 1}
    series = next((b.series_name for b in books if b.series_key == key), '')
    result = []
    names = []
    for p in paths:
        info, name = infos.get(p), os.path.basename(p)
        if info and info['many']:
            names += [(t, os.path.splitext(t)[0] if os.path.splitext(t)[1].lower() in BOOK_EXTS else t)
                      for t in info['tops'] if t not in info.get('loose', ()) or os.path.splitext(t)[1].lower() in BOOK_EXTS]
        elif kind_of(p) != 'folder':
            names.append((name, os.path.splitext(name)[0] if os.path.isfile(p) else name))
    for name, title in names:
        title = split_tag(title)[1]
        if parse_volume(title, series)[0] in have:
            result.append(name)
    return result


def members(path, info=None):
    """落としたものに入っている本 [(名前, 巻数を読む題名)]。info: 何巻も入った書庫の中身"""
    def title(name):
        return split_tag(os.path.splitext(name)[0] if os.path.splitext(name)[1].lower() in BOOK_EXTS else name)[1]
    if info and info['many']:
        return [(t, title(t)) for t in info['tops'] if t not in info.get('loose', ()) or os.path.splitext(t)[1].lower() in BOOK_EXTS]
    return [(os.path.basename(path), title(os.path.basename(path)))]


EXTRA = re.compile(r'冊子|特典(?!付|つき)|おまけ|オマケ|番外|設定資料')      # 巻と同じ番号が付いていても、別の本


def surplus(paths, choice, books, homes, infos={}):
    """すでに棚にあるので、入れなくてよい巻 {path: {名前}}。まぎらわしいものは含めない (入れるほうに回す)。

    homes: {本の path: 並んでいる棚の key}。ほかの子棚にある同じ番号の巻は、文庫版など別の本かもしれないので数えない
    """
    from duplicates import is_color
    if not choice.names or '/' not in str(choice.names[0][0]):
        return {}
    key, here = choice.names[0][0], child_key(choice.names[0][0], choice.names[1][0] if len(choice.names) > 1 else '')

    def volume(title, order, color):
        issue = split_issue(title)
        return order, issue and (fold(issue[0]), issue[2]), color
    # 「第6部 3巻」のように部で見分けられる巻だけは、作品のどの棚にあってもよい
    have = {volume(b.title, b.order, is_color(b)) for b in books if b.series_key == key and b.order[0] < 1 and not b.volumes
            and not is_bundle(b) and (homes.get(b.path) == here or b.order[0] == 0.5)}
    series = next((b.series_name for b in books if b.series_key == key), '')
    result = {}
    for p in paths:
        if kind_of(p) == 'folder':
            continue
        for name, title in members(p, infos.get(p)):
            order = parse_volume(title, series)[0]
            v = volume(title, order, bool(COLOR.search(unicodedata.normalize('NFKC', os.path.basename(p) + ' ' + title))))
            if v in have and not is_bundle(SimpleNamespace(title=title, order=order)) and not EXTRA.search(title):
                result.setdefault(p, set()).add(name)
    return result


def without(info, names):
    """書庫の中身から、入れない巻 names を除く。"""
    left = [t for t in info['tops'] if t not in names]
    return {**info, 'tops': left, 'loose': [t for t in info.get('loose', ()) if t in left], 'only': left,
            'size': sum(info['sizes'][t] for t in left)}


# ---- 動かす (画面に依存しない) ------------------------------------------

def contents(path):
    """[(相対 path, 容量)] と [フォルダの相対 path]。リンクがあれば、先のものを巻き込まないように止める。"""
    def fail(error):
        raise error

    def check(p):
        if os.lstat(p).st_reparse_tag in (stat.IO_REPARSE_TAG_SYMLINK, stat.IO_REPARSE_TAG_MOUNT_POINT):
            raise OSError('リンクが含まれているので動かせません: ' + p)
    check(path)
    if os.path.isfile(path):
        return [('', os.path.getsize(path))], []
    files, folders = [], []
    for base, dirs, names in os.walk(path, onerror=fail):
        for d in dirs:
            check(os.path.join(base, d))
            folders.append(os.path.relpath(os.path.join(base, d), path))
        for n in names:
            check(os.path.join(base, n))
            files.append((os.path.relpath(os.path.join(base, n), path), os.path.getsize(os.path.join(base, n))))
    return files, folders


def make_folder(folder):
    """フォルダを作り、新しく作ったものを内側から順に返す。"""
    made = []
    while not os.path.isdir(folder):
        made.append(folder)
        folder = os.path.dirname(folder)
    for f in reversed(made):
        os.mkdir(f)
    return made


def remove_empty(folders):
    for f in folders:
        try:
            os.rmdir(f)         # 空でなければ失敗し、何も消えない
        except OSError:
            pass


def same_drive(a, b):
    return os.stat(a).st_dev == os.stat(b).st_dev


def _copy_file(src, dst, progress, stopped):
    with open(src, 'rb') as a, open(dst, 'xb') as b:
        while True:
            if stopped():
                raise Stopped
            data = a.read(CHUNK)
            if not data:
                break
            b.write(data)
            progress(len(data))
        b.flush()
        os.fsync(b.fileno())
    shutil.copystat(src, dst)


def transfer(src, dst, move, progress=lambda size: None, stopped=lambda: False):
    """src を dst にする。途中で失敗しても、元の本はそのまま残る。"""
    if os.path.lexists(dst):
        raise FileExistsError(17, '同じ名前のものがあります', dst)
    parent = os.path.dirname(dst)
    files, folders = contents(src)
    if move and same_drive(src, parent):
        os.rename(src, dst)     # 同じドライブの中。Windows では、同じ名前があれば失敗する
        return
    size = sum(s for _, s in files)
    if shutil.disk_usage(parent).free < size + 50 * 2 ** 20:
        raise OSError('移動先のドライブの空きが足りません')
    temp = os.path.join(parent, TEMP + os.path.basename(dst))
    if os.path.lexists(temp):
        raise OSError('前に途中で止まったコピーが残っています。確かめて消してください: ' + temp)
    try:
        if os.path.isdir(src):
            os.mkdir(temp)
            for f in folders:
                os.mkdir(os.path.join(temp, f))
        for name, _ in files:
            _copy_file(os.path.join(src, name) if name else src, os.path.join(temp, name) if name else temp,
                       progress, stopped)
        for f in reversed(folders):
            shutil.copystat(os.path.join(src, f), os.path.join(temp, f))
        if sorted(contents(temp)[0]) != sorted(files):
            raise OSError('コピーした大きさが元と違います')
        if stopped():
            raise Stopped
        os.rename(temp, dst)
    except BaseException:
        shutil.rmtree(temp, ignore_errors=True) if os.path.isdir(temp) else os.path.exists(temp) and os.remove(temp)
        raise
    if move:        # コピーがそろったので元を消す。コピーした後に増えたものは残る
        try:
            for name, _ in files:
                os.remove(os.path.join(src, name) if name else src)
            if os.path.isdir(src):
                for f in sorted(folders, key=len, reverse=True):
                    os.rmdir(os.path.join(src, f))
                os.rmdir(src)
        except OSError as e:
            raise Leftover(str(e)) from e


def clashes(folder, names):
    """names のうち、folder にすでにあるもの。{名前: 中身が同じか}。上書きできないものがあれば OSError。

    names: {名前: 解凍したもの}。中身の違う画像と本は、大事なものかもしれないので上書きしない。
    """
    result = {}
    for name, new in names.items():
        old = os.path.join(folder, name)
        if not os.path.lexists(old):
            continue
        if not (os.path.isfile(old) and os.path.isfile(new)):
            raise OSError('同じ名前のものがすでにあります: ' + name)
        result[name] = filecmp.cmp(old, new, shallow=False)
        if not result[name] and os.path.splitext(name)[1].lower() in IMAGE_EXTS | BOOK_EXTS:
            raise OSError('同じ名前で中身の違うファイルがすでにあります: ' + name)
    return result


def zip_volumes(folder, progress=lambda size: None, stopped=lambda: False, note=lambda name: None):
    """解凍したばかりの folder の中の画像フォルダの巻を、1冊ずつ「巻の名前.zip」にする。まとめられなかった [(名前, 理由)] を返す。

    どれが1冊かは、棚に並べるときと同じ決め方にする。元のフォルダは今作ったものなので、中身を照合できたらごみ箱を通さずに消す。
    """
    import pack
    left = []
    books = scan([new_page(1, '', works=[folder])], hide_extracted=False).books
    for b in books:
        if b.kind != 'folder' or same(b.path, folder) or any(x is not b and is_under(x.path, b.path) for x in books):
            continue
        name = os.path.basename(b.path)
        note(name)
        try:
            pack.make_zip(b.path, progress, stopped)
        except (pack.PackError, OSError) as e:      # 中に別の本もあるときなど。フォルダのまま入れる
            left.append((name, str(e)))
            continue
        for wait in (0.5, 1, 0):        # ウイルス対策ソフトなどが読んでいる間は消せない
            shutil.rmtree(b.path, ignore_errors=bool(wait))
            if not os.path.lexists(b.path):
                break
            time.sleep(wait)
    return left


def unpack(op, progress=lambda size: None, stopped=lambda: False, note=lambda name: None, left=None):
    """書庫を解凍し、できたものの path を返す。そろってから名前を付けるので、途中の状態は棚に出ない。

    note: zip にまとめている巻の名前を受け取る / left: zip にまとめられなかった [(名前, 理由)] を足す一覧
    """
    parent = op.dst if op.spread else os.path.dirname(op.dst)
    if shutil.disk_usage(parent).free < op.size + 50 * 2 ** 20:
        raise OSError('解凍先のドライブの空きが足りません')
    temp = os.path.join(parent, TEMP + os.path.basename(op.src))
    if os.path.lexists(temp):
        raise OSError('前に途中で止まった解凍が残っています。確かめて消してください: ' + temp)
    done = []
    os.mkdir(temp)
    try:
        if not unzip.extract(op.src, temp, progress, stopped, op.only) or stopped():
            raise Stopped
        if op.zipped:
            failed = zip_volumes(temp, progress, stopped, note)
            if left is not None:
                left += failed
        if not op.spread:
            os.rename(temp, op.dst)
            return [op.dst]
        names = {n: os.path.join(temp, n) for n in sorted(os.listdir(temp))}
        there = clashes(op.dst, names)
        for name in names:
            if name not in there:
                os.rename(names[name], os.path.join(op.dst, name))
                done.append(name)
        for name, equal in there.items():       # 上書き。中身が違えば、前のものはごみ箱へ
            old = os.path.join(op.dst, name)
            if equal:
                os.remove(names[name])
                continue
            if not trash.move(old):
                raise OSError('前からあるファイルをごみ箱へ移せませんでした: ' + name)
            os.rename(names[name], old)
        os.rmdir(temp)
        return [os.path.join(op.dst, name) for name in done]
    except BaseException:
        for name in done:       # 途中で失敗したら、解凍した分だけを片付ける
            os.rename(os.path.join(op.dst, name), os.path.join(temp, name))
        shutil.rmtree(temp, ignore_errors=True)
        raise


class Leftover(Exception):
    """移動先にはそろったが、元のほうを消しきれなかった。"""


# ---- 画面 -------------------------------------------------------------

class Worker(QObject):
    """別のスレッドで動かす。"""
    moved = Signal(object)
    finished = Signal()

    def __init__(self, ops):
        super().__init__()
        self.ops = ops
        self.stop = False
        self.size = 0
        self.done, self.made, self.errors, self.current = [], [], [], ''
        self.extracted = []     # 解凍し終えた書庫
        self.to_bin = False     # 解凍し終えた書庫を、ごみ箱へ移すか
        self.crowded = False    # ほかの作業の後か。ごみ箱に入っている量も見る
        self.binned = set()     # ごみ箱へ移した書庫
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _progress(self, size):
        self.size += size

    def _zipping(self, name):
        self.current = 'zip にまとめています: ' + name

    def _run(self):
        for op in self.ops:
            if self.stop:
                break
            self.current = ('解凍しています: ' if op.how == 'extract' else '') + os.path.basename(op.src)
            made = []
            try:
                made = make_folder(op.dst if op.spread else os.path.dirname(op.dst))
                if op.how == 'extract':
                    left = []
                    self.done += [Op(op.src, d, 'extract', 'images' if op.spread else op.kind)
                                  for d in unpack(op, self._progress, lambda: self.stop, self._zipping, left)]
                    self.errors += ['%s\n  入れましたが、zip にはまとめず、フォルダのままにしました。(%s)' % x for x in left]
                    self.extracted.append(op.src)
                else:
                    transfer(op.src, op.dst, op.how == 'move', self._progress, lambda: self.stop)
                    self.done.append(op)
                self.made += made
            except Stopped:
                remove_empty(made)
                break
            except Leftover as e:
                self.done.append(op)
                self.made += made
                self.errors.append('%s\n  移動先にはそろいましたが、元のほうを消しきれませんでした。(%s)' % (self.current, e))
            except Exception as e:
                remove_empty(made)
                busy = isinstance(e, PermissionError)
                if op.how == 'extract':
                    unzip.record_failure(op.src, '%s (%s)' % (e, type(e).__name__), op.dst)
                self.errors.append('%s\n  %s' % (self.current, '使用中か、書き込めない場所です。' if busy else e))
        if self.to_bin:
            self._bin()
        self.finished.emit()

    def _bin(self):
        """解凍し終えた書庫をごみ箱へ移す。"""
        from pack import bin_used
        for path in self.extracted:
            name = os.path.basename(path)
            self.current = '元の書庫をごみ箱へ移しています: ' + name
            try:
                size = os.path.getsize(path)
                bad = trash.bin_problem(path, size) or self.crowded and trash.bin_problem(path, bin_used(path) + size) and \
                    'ごみ箱がいっぱいになるので、ごみ箱へは移しませんでした。'
                bad = bad or not trash.move(path) and '使用中のため、ごみ箱へ移せませんでした。'
            except OSError as e:
                bad = str(e)
            if bad:
                self.errors.append('%s\n  解凍はできましたが、元の書庫は残しました。%s' % (name, bad))
            else:
                self.binned.add(path)


def measure(ops):
    """進み具合の分母にする容量。"""
    total = 0
    for op in ops:
        try:
            total += op.size * (3 if op.zipped else 1) if op.how == 'extract' else sum(s for _, s in contents(op.src)[0])
        except OSError:
            pass            # 理由は動かすときに出る
    return total


class AddTask(Task):
    """本棚を止めずに、本を追加・解凍する。"""

    def __init__(self, ops, check, ended, to_bin=False):
        """check(ops): 始める直前に呼び、(進めるもの, [進めない理由]) を返す / ended(worker): 終わった後に呼ぶ"""
        super().__init__()
        self.check, self.ended = check, ended
        self.worker = Worker(ops)
        self.worker.to_bin = to_bin

    def prepare(self):
        self.worker.ops, self.worker.errors = self.check(self.worker.ops)
        self.worker.crowded = self.waited
        return bool(self.worker.ops)

    def work(self):
        self.total = measure(self.worker.ops)
        self.worker._run()

    def tick(self):
        self.worker.stop, self.size, self.now = self.stop, self.worker.size, self.worker.current

    def finish(self):
        self.ended(self.worker)


def run(parent, ops, title='本を追加しています'):
    """進み具合を出しながら動かす。終わった Worker を返す。"""
    total = measure(ops)
    worker = Worker(ops)
    box = QProgressDialog('準備しています…', '中止', 0, 1000, parent)
    box.setWindowTitle(title)
    box.setWindowModality(Qt.WindowModal)
    box.setMinimumWidth(460)
    box.setMinimumDuration(400)
    box.setAutoClose(False)
    box.setAutoReset(False)
    loop, timer = QEventLoop(), QTimer(interval=100)

    def tick():
        if box.wasCanceled():
            worker.stop = True
        else:
            box.setLabelText(worker.current)
            box.setValue(min(999, int(1000 * worker.size / max(1, total))))
    timer.timeout.connect(tick)
    worker.finished.connect(loop.quit)
    worker.thread.start()
    timer.start()
    loop.exec()
    timer.stop()
    worker.thread.join()
    box.close()
    box.deleteLater()
    return worker


class Looker(QObject):
    """書庫の中を、画面を止めずに調べる。"""
    found = Signal(str, object)     # path, extract.inspect() の結果か、読めない理由 (str)

    def __init__(self, paths):
        super().__init__()
        self.stop = False
        threading.Thread(target=self._run, daemon=True, args=(list(paths),)).start()

    def _run(self, paths):
        if not paths:
            return
        with unzip.Talker(lambda: self.stop) as talker:
            for p in paths:
                if self.stop:
                    return
                try:
                    info = unzip.inspect(p, talker)
                except (unzip.ExtractError, OSError) as e:
                    info = str(e)
                    unzip.record_failure(p, info)
                try:
                    if info is not None:
                        self.found.emit(p, info)
                except RuntimeError:
                    return      # 調べている間に画面が閉じられた


class LookDialog(QDialog):
    """書庫の中を調べながら出す確認画面。調べ終わる前に押しても、問題がなければ終わりしだい始める。"""
    looking = False         # まだ調べているか
    going = False           # 調べ終わるのを待って始めるか

    def look(self, paths):
        self.looker = Looker(paths)
        self.looker.found.connect(self._looked)
        self._update()

    def accept(self):
        if self.looking:
            self.going = True
            self._update()
        else:
            super().accept()

    def done(self, result):
        self.looker.stop, self.going = True, False
        super().done(result)

    def settle(self, bad, looking, care=False):
        """ボタンの状態を決める。bad: 始められないか / care: 始める前に見てほしい注意があるか"""
        self.looking = looking
        self.ok.setEnabled(not self.going if looking else not bad)
        if not self.going:
            return
        if looking:
            self.ok.setText('調べ終わったら始めます…')
        elif bad or care:
            self.going = False          # 始めずに、理由を見せる
            self._update()              # ボタンの文字を戻す
        else:
            self.going = False
            QTimer.singleShot(0, lambda: self.isVisible() and self.accept())


LOOKING = '書庫の中を調べています…'
EXTRACT = (('解凍せずに、書庫のまま入れる', 'none'), ('何巻も入った書庫だけ、解凍して入れる', 'many'), ('すべて解凍して入れる', 'all'))


class AddDialog(LookDialog):
    """何をどこへ、どんな名前で入れるかの確認。"""

    def __init__(self, parent, pages, page, paths, kinds, found, books, mode, skipped=0, extract='many', start=0, zipped=False, homes={}):
        """homes: {本の path: 並んでいる棚の key}"""
        super().__init__(parent)
        self.homes, self.extra = homes, {}      # extra: 「足りない巻だけ」で入れない巻 (surplus)
        self.lacks_only = False
        self.pages, self.page, self.paths, self.kinds, self.books = pages, page, paths, kinds, books
        self.archives = [p for p in paths if kinds[p] == 'file' and unzip.can_extract(p)]
        self.read_name = None   # 読みを推測した名前
        self.infos = {}         # 書庫の中身。調べ終わったものだけ
        self.setWindowTitle('本を追加')
        self.setMinimumWidth(660)
        layout = QVBoxLayout(self)
        names = [os.path.basename(p) for p in paths]
        text = '\n'.join('  ' + n for n in names[:6]) + ('\n  ほか%d件' % (len(names) - 6) if len(names) > 6 else '')
        label = QLabel('追加するもの:\n' + text)
        label.setWordWrap(True)
        layout.addWidget(label)
        if skipped:
            layout.addWidget(QLabel('本ではないファイル%d件は動かしません。画像はフォルダごと落としてください。' % skipped,
                                    objectName='note'))
        row = QHBoxLayout()
        row.addWidget(QLabel('入れる場所:'))
        self.combo = QComboBox()
        for c in found:
            self.combo.addItem('%s   %s' % (c.label, c.folder), c)
        self.combo.setCurrentIndex(start if found else -1)
        self.combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        row.addWidget(self.combo, 1)
        self.browse = QPushButton('ほかの場所…', autoDefault=False)
        self.browse.clicked.connect(self._browse)
        row.addWidget(self.browse)
        layout.addLayout(row)

        self.extract = QComboBox()
        for text, value in EXTRACT:
            self.extract.addItem(text, value)
        self.extract.setCurrentIndex(max(0, self.extract.findData(extract)))
        self.extract_label = QLabel('書庫の扱い:')
        row = QHBoxLayout()
        row.addWidget(self.extract_label)
        row.addWidget(self.extract, 1)
        layout.addLayout(row)
        self.zipped = QCheckBox('解凍した巻を、1冊ずつ zip にまとめる')
        self.zipped.setToolTip('何巻も入った書庫を解凍してできた画像フォルダを、「第01巻.zip」のように無圧縮でまとめます。画質は変わりません。\n'
                               'もともと1巻ずつ書庫になっているものは、そのまま入れます。「設定」の「表示と操作」でも変えられます')
        self.zipped.setChecked(zipped)
        layout.addWidget(self.zipped)
        self.extract.setVisible(bool(self.archives))
        self.extract_label.setVisible(bool(self.archives))

        works = {work_name(p) for p in paths if kinds[p] in ('file', 'images')}
        self.one_work = len(works) == 1
        self.name = QLineEdit(next(iter(works)) if self.one_work else '')
        self.name.setToolTip('「[あ]作品名」のように書くと、五十音順の位置を決められます')
        self.reading = QLineEdit(placeholderText='省略できます')
        self.reading.setToolTip('名前から推測して入れてあります。違っていれば直してください。\n棚を五十音順に並べるときだけに使います。フォルダの名前には付きません')
        self.form = QFormLayout()
        self.form.addRow('作品フォルダの名前:', self.name)
        self.form.addRow('作品の読み:', self.reading)
        layout.addLayout(self.form)
        self.make_child = QCheckBox()
        self.child = QLineEdit(placeholderText='子棚の名前')
        self.child.setToolTip('この名前のフォルダを作って、その中に入れます')
        row = QHBoxLayout()
        row.addWidget(self.make_child)
        row.addWidget(self.child, 1)
        layout.addLayout(row)
        # フォルダと、解凍してできるフォルダの名前
        self.names, inner = {}, QWidget()
        self.name_form = QFormLayout(inner)
        self.name_form.setContentsMargins(0, 0, 0, 0)
        self.works = {}         # 作品が何種類かあるときの、作品フォルダの名前
        for work in sorted(works) if not self.one_work else ():
            self.works[work] = QLineEdit(work)
            self.works[work].setToolTip('この作品フォルダに入れるもの:\n' + '\n'.join(
                os.path.basename(p) for p in paths if kinds[p] in ('file', 'images') and work_name(p) == work))
            self.name_form.addRow('作品フォルダの名前:', self.works[work])
        for p in paths:
            if os.path.isdir(p) or p in self.archives:
                self.names[p] = QLineEdit(item_name(p))
                self.names[p].setToolTip('元の名前: ' + os.path.basename(p))
                self.name_form.addRow('入れるときのフォルダ名:', self.names[p])
        self.scroll = QScrollArea(widgetResizable=True, frameShape=QScrollArea.NoFrame)
        self.scroll.setWidget(inner)
        layout.addWidget(self.scroll)

        self.move = QRadioButton('移動する')
        self.copy = QRadioButton('コピーする (元のファイルも残す)')
        self.register = QRadioButton('動かさずに、このフォルダを本棚に登録する (中の本がすべて並びます)')
        self.register.setVisible(all(os.path.isdir(p) for p in paths))
        for b in (self.move, self.copy, self.register):
            layout.addWidget(b)
        self.note = QLabel()
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        buttons = QDialogButtonBox()
        self.ok = buttons.addButton('移動する', QDialogButtonBox.AcceptRole)
        self.ok.setObjectName('primary')
        self.lack_button = buttons.addButton('足りない巻だけ入れる', QDialogButtonBox.ActionRole)
        self.lack_button.setObjectName('primary')
        self.lack_button.setAutoDefault(False)
        self.lack_button.clicked.connect(lambda: self._accept_lacks())
        self.lack_button.hide()
        buttons.addButton('キャンセル', QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        (self.register if not found and not self.register.isHidden() else self.copy if mode == 'copy' else self.move).setChecked(True)
        for signal in (self.combo.currentIndexChanged, self.extract.currentIndexChanged, self.zipped.toggled, self.name.textChanged,
                       self.make_child.toggled, self.child.textChanged,
                       self.move.toggled, self.copy.toggled, self.register.toggled,
                       *(e.textChanged for e in [*self.names.values(), *self.works.values()])):
            signal.connect(self._update)
        self.look(self.archives)

    @property
    def mode(self):
        return 'register' if self.register.isChecked() else 'copy' if self.copy.isChecked() else 'move'

    @property
    def choice(self):
        return self.combo.currentData()

    def _looked(self, path, info):
        self.infos[path] = info
        self._update()

    def unpacking(self):
        """解凍する書庫。"""
        how = self.extract.currentData()
        if self.mode == 'register' or how == 'none':
            return []
        return [p for p in self.archives if how == 'all' or isinstance(self.infos.get(p), dict) and self.infos[p]['many']]

    def _accept_lacks(self):
        self.lacks_only = True
        self.accept()

    def plan(self, lacks=None):
        """lacks: 足りない巻だけを入れるか。省くと、押したボタンのとおり"""
        paths, infos = self.paths, {p: self.infos[p] for p in self.unpacking()}
        if self.lacks_only if lacks is None else lacks:
            infos = {p: without(i, self.extra[p]) if p in self.extra else i for p, i in infos.items()}
            paths = [p for p in paths if p not in self.extra or p in infos and infos[p]['many'] and members(p, infos[p])]
        return targets(paths, self.kinds, self.choice, self.page, self.mode, self.name.text() if self.one_work else '',
                       {p: e.text() for p, e in self.names.items() if not e.isHidden()},
                       infos, self.child_name(), self.zipped.isChecked(), self.books,
                       {work: e.text() for work, e in self.works.items()})

    def can_child(self):
        return bool(self.choice and self.choice.shelf and self.mode != 'register')

    def child_name(self):
        """作る子棚の名前。作らないなら ''。"""
        return self.child.text().strip() if self.can_child() and self.make_child.isChecked() else ''

    def new_work(self):
        """新しい作品のフォルダができる入れ方か。読みを付けられる。"""
        c = self.choice
        if not c or c.names or self.mode == 'register':
            return False
        return c.new and self.one_work or len(self.paths) == 1 and any(same(c.folder, r) for r in self.page['roots']) \
            and (os.path.isdir(self.paths[0]) or self.paths[0] in self.unpacking())

    def _guess_reading(self):
        """利用者が読みを直すまでは、名前に合わせて推測し直す。"""
        if self.reading.isModified():
            return
        name = self.name.text() if self.choice.new else next((e.text() for e in self.names.values()), '')
        name = split_folder_name(name)[1] if name.strip() else ''
        if name != self.read_name:
            self.read_name = name
            self.reading.setText(yomi.guess(name))

    def typed_reading(self):
        """利用者が直した読み。推測のままなら ''。棚の側でも同じ推測をするので、覚えなくてよい。"""
        return self.reading.text().strip() if self.new_work() and self.reading.isModified() else ''

    def _browse(self):
        start = self.choice.folder if self.choice else (self.page['roots'] or [''])[0]
        folder = QFileDialog.getExistingDirectory(self, '本を入れる場所', start)
        if folder:
            folder = os.path.normpath(folder)
            self.combo.addItem('選んだ場所   ' + folder, Choice('選んだ場所', folder))
            self.combo.setCurrentIndex(self.combo.count() - 1)

    def _problem(self, unpacking):
        """このままでは入れられない理由。なければ ''。"""
        if self.mode == 'register':
            return ''
        if not self.choice:
            return '入れる場所を選んでください。'
        folder, at = self.choice.folder, owner(self.pages, self.choice.folder)
        if at is None:
            return 'この場所は本棚に登録されていないので、入れても棚に出ません。登録したフォルダの中を選んでください。'
        if at != self.page['id']:
            return 'この場所は、別の本棚「%s」のものです。' % next(p['name'] for p in self.pages if p['id'] == at)
        if any(b.kind == 'folder' and inside(folder, b.path) for b in self.books):
            return 'この場所は、1冊の本(画像フォルダ)の中です。'
        if self.choice.new and self.one_work and not clean_name(self.name.text()):
            return '作品フォルダの名前を入れてください。'
        if self.choice.new and not all(clean_name(e.text()) for e in self.works.values()):
            return '作品フォルダの名前を入れてください。'
        if self.can_child() and self.make_child.isChecked() and not clean_name(split_tag(self.child.text())[1]):
            return '作る子棚の名前を入れてください。'
        for p, edit in self.names.items():
            if not edit.isHidden() and not clean_name(edit.text()):
                return '入れるときのフォルダ名を入れてください。'
        if self.extract.currentData() != 'none':
            waiting = [p for p in self.archives if p not in self.infos]
            if waiting:
                return '%s (あと%d件)\n待たずに押しても、調べ終わりしだい始めます。' % (LOOKING, len(waiting))
            for p in unpacking:
                if isinstance(self.infos[p], str):
                    return '解凍できない書庫があります: %s\n%s' % (os.path.basename(p), self.infos[p])
        return problem(self.plan(), self.pages, self.books)

    def _update(self):
        register, unpacking = self.mode == 'register', self.unpacking()
        for w in (self.combo, self.browse, self.extract):
            w.setEnabled(not register)
        self.zipped.setVisible(any(isinstance(self.infos.get(p), dict) and self.infos[p]['many'] for p in unpacking))
        new = bool(self.choice and self.choice.new and not register)
        self.form.setRowVisible(self.name, new and self.one_work)
        self.form.setRowVisible(self.reading, bool(self.new_work()))
        if self.new_work():
            self._guess_reading()
        self.make_child.setVisible(self.can_child())
        self.child.setVisible(self.can_child())
        self.child.setEnabled(self.make_child.isChecked())
        if self.can_child():
            self.make_child.setText('「%s」の中に%sを作って入れる:' % (self.choice.shelf[-1][1], '孫棚' if len(self.choice.shelf) > 1 else '子棚'))
        spread = set()
        if self.choice and not register:
            infos = {p: self.infos[p] for p in unpacking if isinstance(self.infos.get(p), dict)}
            spread = {o.src for o in targets(list(infos), self.kinds, self.choice, self.page, infos=infos, child=self.child_name(),
                                             zipped=self.zipped.isChecked(), books=self.books) if o.spread}
        for p, edit in self.names.items():      # 作品フォルダへ直接並べる書庫では、フォルダができないので名前は要らない
            self.name_form.setRowVisible(edit, not register and (os.path.isdir(p) or p in unpacking) and p not in spread)
        for edit in self.works.values():
            self.name_form.setRowVisible(edit, new)
        rows = sum(not e.isHidden() for e in [*self.names.values(), *self.works.values()])
        self.scroll.setVisible(rows > 0)
        self.scroll.setFixedHeight(min(rows, 5) * 40)
        self.ok.setText({'register': '登録する', 'copy': 'コピーする', 'move': '移動する'}[self.mode] if not unpacking or
                        len(unpacking) < len(self.paths) else '解凍して入れる')
        bad, notes, care, self.extra, lacks, whole = self._problem(unpacking), [], False, {}, [], False
        if not bad and not register:
            ops = self.plan()
            shown = list(dict.fromkeys(o.dst if o.spread else os.path.dirname(o.dst) for o in ops))
            notes.append('入る場所: ' + '\n　　　　　 '.join(shown[:5]) +
                         ('\n　　　　　 ほか%dか所' % (len(shown) - 5) if len(shown) > 5 else ''))
            for o in ops:
                if o.how == 'extract' and o.kind == 'folder':
                    notes.append('解凍すると%d個に分かれます: %s' % (len(o.tops), '、'.join(o.tops[:3]) + (
                        ' など' if len(o.tops) > 3 else '')))
            if self.zipped.isChecked() and any(o.how == 'extract' and o.kind == 'folder' and not o.zipped for o in ops):
                notes.append('※ 入れる場所の中に別の作品のフォルダもあり、zip にすると棚が1つにまとまってしまうので、フォルダのまま入れます。')
            for p in unpacking:
                if self.infos[p].get('doubled'):
                    notes.append(doubled_text(self.infos[p]))
            if unpacking:
                notes.append('解凍し終えたら、元の書庫はごみ箱へ移します。' if self.mode == 'move' else '元の書庫はそのまま残します。')
            have = twins(self.paths, self.choice, self.books, {p: self.infos[p] for p in unpacking})
            if have:
                care = True
                notes.append('※ 同じ巻がすでに棚にあります: ' + '、'.join(have[:3]) + (' など%d冊' % len(have) if len(have) > 3 else '') +
                             '\n　 入れた後に、画面の上の「重複」で見比べて、いらないほうをまとめてごみ箱へ移せます。')
            if not self.child_name() and self.choice.names and any(
                    o.how == 'extract' and o.kind == 'folder' and not o.spread and taken(os.path.dirname(o.dst), self.infos[o.src], o.zipped) for o in ops) \
                    and not self.page['single']:
                care = True
                notes.append('※ 同じ名前の巻があるので、上書きしないように、別のフォルダに入れます。棚では、ほかの巻と一緒に並びます。')
        looking = bad.startswith(LOOKING)
        # 全部を入れるのは名前が重なってできなくても、足りない巻だけなら入れられることがある
        infos = {p: self.infos.get(p) for p in unpacking}
        if self.choice and not register and not looking and not self.child_name() and all(isinstance(i, dict) for i in infos.values()):
            self.extra = surplus(self.paths, self.choice, self.books, self.homes, infos)
            left = [n for p in self.paths for n, _ in members(p, infos.get(p)) if n not in self.extra.get(p, ())]
            whole = bool(self.extra) and not left       # 入れるものが、すべて棚にある
            if whole or any(p in infos and infos[p]['many'] for p in self.extra):
                care, lacks = True, left
                notes.append(self._lack_note(lacks, infos))
        self.note.setText('\n'.join([bad] * bool(bad) + notes))
        self.note.setStyleSheet('color: #ff9d7a' if bad and not looking else '')
        self.lack_button.setVisible(bool(lacks) or whole)
        self.lack_button.setText('すべて棚にあります' if whole else '足りない%d冊だけ入れる' % len(lacks))
        if whole:
            self.lack_button.setEnabled(False)
        self.settle(bad, looking, care)
        self.adjustSize()

    def _lack_note(self, lacks, infos):
        def names(items, limit):
            return '、'.join(items[:limit]) + (' など%d冊' % len(items) if len(items) > limit else '')
        if not lacks:
            return '※ 追加する巻は、すべて棚にあります。足りない巻はないので、入れなくても大丈夫です。'
        extra = [n for p in self.paths for n, _ in members(p, infos.get(p)) if n in self.extra.get(p, ())]
        text = '◆「足りない%d冊だけ入れる」を押すと\n　 入れる巻: %s\n　 入れない巻 (棚にあるもの): %s' % (len(lacks), names(lacks, 8), names(extra, 8))
        orders = [parse_volume(t, self.choice.names[0][1])[0] for p in self.paths for n, t in members(p, infos.get(p)) if n not in self.extra.get(p, ())]
        if len(set(orders)) < len(orders):
            text += '\n　 同じ巻が何種類か入っています。どれも入れるので、後で「重複」で見比べてください。'
        bad = problem(self.plan(True), self.pages, self.books)
        self.lack_button.setEnabled(not bad)
        if bad:
            return text + '\n　 今は入れられません。' + bad
        if self.mode == 'move':
            text += '\n　 入れない巻は、元の書庫ごとごみ箱へ移します。'
        left = [os.path.basename(p) for p in self.extra if p not in infos or not infos[p]['many'] or not members(p, without(infos[p], self.extra[p]))]
        return text + ('\n　 全部が棚にあるものは、動かさずに残します: ' + names(left, 3) if left else '')


def extract_op(page, path, info, to_trash, name=''):
    """棚にある書庫を、同じ場所に解凍する作業。"""
    folder = os.path.dirname(path)
    # 書庫をなくすなら、作品フォルダの中に巻のフォルダを直接並べる。残すなら同じ名前のフォルダにまとめ、書庫のほうを隠す
    spread = info['many'] and to_trash and not page['single'] and not any(same(folder, r) for r in page['roots'])
    return Op(path, folder if spread else os.path.join(folder, clean_name(name or item_name(path))), 'extract',
              'folder' if info['many'] else 'images', spread, tuple(info['tops']), info['size'], tuple(info.get('loose', ())))


def extract_clash(op, used=()):
    """(解凍できない理由, 上書きするファイル)。used: 一緒に解凍するほかの書庫からできるもの {path: 単独のファイルか}"""
    over = []
    for path, loose in made_by(op).items():
        name = os.path.basename(path)
        if path in used and not (loose and used[path]):
            return '一緒に解凍する書庫に、同じ名前のものがあります: ' + name, []
        if os.path.lexists(path):
            if not (loose and os.path.isfile(path)):
                return '同じ名前のものがすでにあります: ' + name, []
            over.append(name)
    return '', over


def doubled_text(info):
    names = [n.rsplit(' - ', 1)[-1] for n in info['doubled']]
    return '同じ巻が二重に入っているので、片方だけを入れます: %s%s' % ('、'.join(names[:4]), ' など%d冊' % len(names) if len(names) > 4 else '')


def split_text(op):
    """「2個に分かれます: 第01巻、第02巻」。配布元の案内などのファイルは数えない"""
    names = [t for t in op.tops if t not in op.loose] or op.tops
    return '%d個に分かれます: %s' % (len(names), '、'.join(names[:3]) + (' など' if len(names) > 3 else ''))


def made_by(op):
    """解凍してできるもの。{path: フォルダに入っていないファイルか}"""
    if not op.spread:
        return {os.path.normcase(op.dst): False}
    return {os.path.normcase(os.path.join(op.dst, t)): t in op.loose for t in op.tops}


class ExtractDialog(LookDialog):
    """棚にある書庫を、その場で解凍する確認。"""

    def __init__(self, parent, page, path, trash):
        super().__init__(parent)
        self.page, self.path, self.info = page, path, None
        self.setWindowTitle('書庫を解凍')
        self.setMinimumWidth(600)
        layout = QVBoxLayout(self)
        label = QLabel('この書庫を、同じ場所に解凍します:\n  ' + path)
        label.setWordWrap(True)
        layout.addWidget(label)
        self.form = QFormLayout()
        self.name = QLineEdit(item_name(path))
        self.form.addRow('フォルダ名:', self.name)
        layout.addLayout(self.form)
        self.trash = QCheckBox('解凍し終えたら、元の書庫をごみ箱へ移す')
        self.trash.setChecked(trash)
        layout.addWidget(self.trash)
        self.note = QLabel()
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        buttons = QDialogButtonBox()
        self.ok = buttons.addButton('解凍する', QDialogButtonBox.AcceptRole)
        self.ok.setObjectName('primary')
        buttons.addButton('キャンセル', QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.name.textChanged.connect(self._update)
        self.trash.toggled.connect(self._update)
        self.look([path])

    def _looked(self, _, info):
        self.info = info
        self._update()

    def plan(self):
        return extract_op(self.page, self.path, self.info, self.trash.isChecked(), self.name.text())

    def _update(self):
        bad, notes, spread, care = '', [], False, False
        self.ok.setText('解凍する')
        if self.info is None:
            bad = LOOKING
        elif isinstance(self.info, str):
            bad = '解凍できません。' + self.info
        else:
            op = self.plan()
            spread = op.spread
            if not spread and not clean_name(self.name.text()):
                bad = 'フォルダ名を入れてください。'
            else:
                bad, over = extract_clash(op)
                if over:
                    care = True
                    notes.append('すでにあるファイルは、中身を確かめてから上書きします: %s\n'
                                 '(中身の違う画像や本なら、上書きせずに止めます)' % '、'.join(over[:3]))
            if self.info['many']:
                notes.append(split_text(op))
            if self.info.get('doubled'):
                notes.append(doubled_text(self.info))
            if not self.trash.isChecked():
                notes.append('元の書庫は残り、棚ではフォルダのほうだけを出します。「重複」の「展開済みの書庫」で整理できます。'
                             if clean_name(self.name.text()) == item_name(self.path) else
                             '※ フォルダ名を変えると、元の書庫も棚に残ります。')
        self.form.setRowVisible(self.name, not spread)
        self.note.setText(bad or '\n'.join(notes))
        self.settle(bad, bad == LOOKING, care)
        self.adjustSize()


class ExtractManyDialog(LookDialog):
    """何冊かの書庫を、まとめて解凍する確認。解凍できない書庫だけを外して、残りを進められる。"""

    def __init__(self, parent, items, trash):
        """items: [(本棚, 書庫の path, 一覧に出す名前)]"""
        super().__init__(parent)
        self.items, self.infos, self.ops = items, {}, []
        self.setWindowTitle('まとめて解凍')
        self.resize(900, 460)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel('チェックの付いた書庫を、それぞれ今ある場所に解凍します。'))
        self.table = QTableWidget(len(items), 2)
        self.table.setHorizontalHeaderLabels(['書庫', '解凍すると'])
        self.table.verticalHeader().hide()
        self.table.setWordWrap(False)
        self.table.setStyleSheet('QTableWidget { background: #33281f; border: 1px solid #55422f; gridline-color: #4a3828; }'
                                 'QHeaderView::section { background: #3d2f24; border: none; padding: 4px; }')
        for column in (0, 1):
            self.table.horizontalHeader().setSectionResizeMode(column, QHeaderView.Stretch)
        for i, (_, path, name) in enumerate(items):
            book, state = QTableWidgetItem(name), QTableWidgetItem()
            book.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
            book.setCheckState(Qt.Checked)
            book.setToolTip(path)
            state.setFlags(Qt.ItemIsEnabled)
            self.table.setItem(i, 0, book)
            self.table.setItem(i, 1, state)
        layout.addWidget(self.table, 1)
        self.trash = QCheckBox('解凍し終えたら、元の書庫をごみ箱へ移す')
        self.trash.setChecked(trash)
        layout.addWidget(self.trash)
        self.note = QLabel()
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        buttons = QDialogButtonBox()
        self.ok = buttons.addButton('解凍する', QDialogButtonBox.AcceptRole)
        self.ok.setObjectName('primary')
        buttons.addButton('キャンセル', QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.binned = {}        # {ドライブ: ごみ箱に今入っている容量}
        self.table.itemChanged.connect(self._update)
        self.trash.toggled.connect(self._update)
        self.look([path for _, path, _ in items])

    def _looked(self, path, info):
        self.infos[path] = info
        self._update()

    def _bin_problem(self, path, binned):
        """元の書庫をごみ箱へ移せない理由。上限を超えると、Windows はごみ箱の古いものから完全に消してしまう"""
        from pack import bin_used
        drive = os.path.splitdrive(path)[0].lower()
        if drive not in self.binned:
            self.binned[drive] = bin_used(path)
        size = os.path.getsize(path)
        bad = trash.bin_problem(path, size)
        if not bad and trash.bin_problem(path, binned.get(drive, self.binned[drive]) + size):
            bad = 'ごみ箱がいっぱいになります。空にするか、下のチェックを外してください'
        if not bad:
            binned[drive] = binned.get(drive, self.binned[drive]) + size
        return bad

    def _update(self):
        self.ops, waiting, refused, over = [], 0, 0, []
        used, binned, free = {}, {}, {}
        to_trash = self.trash.isChecked()
        self.table.blockSignals(True)
        for i, (page, path, _) in enumerate(self.items):
            info, bad, text = self.infos.get(path), '', ''
            on = self.table.item(i, 0).checkState() == Qt.Checked
            if info is None:
                waiting += on
                text = LOOKING
            elif isinstance(info, str):
                bad = '解凍できません。' + info
            else:
                op = extract_op(page, path, info, to_trash)
                text = split_text(op) if info['many'] else 'フォルダ「%s」' % os.path.basename(op.dst)
                if on:
                    drive = os.path.splitdrive(path)[0].lower()
                    try:
                        bad, files = extract_clash(op, used)
                        free.setdefault(drive, shutil.disk_usage(os.path.dirname(path)).free - 50 * 2 ** 20)
                        if not bad and op.size > free[drive]:
                            bad = '解凍先のドライブの空きが足りません'
                        if not bad and to_trash:
                            bad = self._bin_problem(path, binned)
                    except OSError as e:
                        bad = str(e)
                    if not bad:
                        self.ops.append(op)
                        used.update(made_by(op))
                        free[drive] -= op.size
                        over += files
            refused += bool(bad and on)
            state = self.table.item(i, 1)
            state.setText(bad or text)
            state.setToolTip(bad or text)
            state.setForeground(QColor('#ff8a70') if bad else self.palette().text())
        self.table.blockSignals(False)
        self.ok.setText('解凍する')
        notes = ['%s (あと%d冊)  待たずに押しても、調べ終わりしだい始めます。' % (LOOKING, waiting) if waiting else
                 '%d冊を解凍します。%s' % (len(self.ops), '赤い字の%d冊は、解凍せずにそのまま残します。' % refused if refused else '')]
        if over:
            notes.append('すでにあるファイルは、中身を確かめてから上書きします: %s\n'
                         '(中身の違う画像や本なら、その書庫は解凍せずに残します)' % '、'.join(list(dict.fromkeys(over))[:3]))
        if not to_trash:
            notes.append('元の書庫は残り、棚ではフォルダのほうだけを出します。「重複」の「展開済みの書庫」で整理できます。')
        self.note.setText('\n'.join(notes))
        self.settle(not self.ops, waiting > 0, bool(refused or over))
