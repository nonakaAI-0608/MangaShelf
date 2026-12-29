"""書庫 (zip / rar / 7z) をフォルダへ解凍する。

読み取りは、表紙作りと同じ Windows 標準の部品と Python の zipfile で行うので、追加のソフトは要らない。
壊れた書庫で落ちても本棚に影響しないよう、裏方プロセス (covers.worker_main) の中で動かす。
"""
import collections
import hashlib
import json
import os
import re
import subprocess
import threading
import time
import unicodedata
from collections import Counter

from library import (_CHAPTER, _STRICT_VOLUME, ARCHIVE_EXTS, BOOK_EXTS, FOLDER_BOOK_MIN_IMAGES, IMAGE_EXTS, natural_key,
                     parse_volume, volume_span)

JUNK = {'.ds_store', 'thumbs.db', 'desktop.ini'}
RESERVED = re.compile(r'(con|prn|aux|nul|com\d|lpt\d)(\..*)?$', re.I)
CHUNK = 1 << 20


class ExtractError(Exception):
    pass


# ---- 失敗の記録 --------------------------------------------------------

log = None              # 解凍できなかった書庫を書き足すファイル。画面を開いたときに決まる
LOG_MAX = 512 * 1024    # これより大きくなったら、古いほうの半分を消す


def _vint(data, at):
    """rar5 の可変長の整数。(値, 次の位置)"""
    value = shift = 0
    while True:
        value |= (data[at] & 0x7f) << shift
        shift += 7
        at += 1
        if not data[at - 1] & 0x80:
            return value, at


def describe(path):
    """拡張子ではなく中身の先頭から見た形式。「rar (古い形式・ソリッド圧縮)」など"""
    try:
        with open(path, 'rb') as f:
            data = f.read(256)
    except OSError as e:
        return '開けません (%s)' % (e.strerror or e)
    try:
        if data.startswith(b'Rar!\x1a\x07\x00'):
            flags = data[10] | data[11] << 8
            marks = ['古い形式'] + [t for bit, t in ((8, 'ソリッド圧縮'), (1, '分割'), (0x80, '目次も暗号化')) if flags & bit]
        elif data.startswith(b'Rar!\x1a\x07\x01\x00'):
            _, at = _vint(data, 12)
            kind, at = _vint(data, at)
            marks = ['新しい形式']
            if kind == 4:
                marks.append('目次も暗号化')
            else:
                extra, at = _vint(data, at)
                for bit in (1, 2):
                    if extra & bit:
                        _, at = _vint(data, at)
                flags, _ = _vint(data, at)
                marks += [t for bit, t in ((4, 'ソリッド圧縮'), (1, '分割')) if flags & bit]
        else:
            return next((name for head, name in ((b'PK\x03\x04', 'zip'), (b'PK\x05\x06', 'zip (空)'), (b'PK\x07\x08', 'zip (分割)'),
                                                 (b"7z\xbc\xaf'\x1c", '7z')) if data.startswith(head)), '不明 (先頭: %s)' % data[:8].hex(' '))
        return 'rar (%s)' % '・'.join(marks)
    except IndexError:
        return 'rar (途中で切れています)'


def record_failure(path, reason, out=''):
    """後から原因を調べられるように、解凍できなかった書庫の形式と理由を書き足す。out: 解凍先"""
    if not log:
        return
    try:
        size = '%.1f MB (%d バイト)' % (os.path.getsize(path) / 2 ** 20, os.path.getsize(path))
    except OSError:
        size = '不明'
    try:
        if os.path.exists(log) and os.path.getsize(log) > LOG_MAX:
            with open(log, encoding='utf-8', errors='replace') as f:
                text = f.read()
            with open(log, 'w', encoding='utf-8') as f:
                f.write(text[text.find('\n\n', len(text) // 2) + 2:])
        with open(log, 'a', encoding='utf-8', errors='replace') as f:
            f.write('%s\n  書庫: %s\n  形式: %s\n  大きさ: %s\n%s  理由: %s\n\n' % (
                time.strftime('%Y-%m-%d %H:%M:%S'), path, describe(path), size, '  解凍先: %s\n' % out if out else '', reason))
    except OSError:
        pass


def can_extract(path):
    ext = os.path.splitext(path)[1].lower()
    return ext in ARCHIVE_EXTS and ext != '.epub'


# ---- 並べ方を決める ----------------------------------------------------

def safe_part(name):
    """フォルダやファイルの名前として使える形にする。外のフォルダを指す名前は使わせない。"""
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', '_', name).strip().rstrip('. ')
    return '_' + name if not name or RESERVED.match(name) else name


COVERS = re.compile(r'cover|カバー|表紙|extra|omake|おまけ|オマケ', re.I)
PACKED = {'.jpg', '.jpeg', '.png', '.webp', '.gif', '.avif', '.jxl'}       # 大きさが絵の中身で決まる画像。bmp などは、違う絵でも同じになる


def _split(names):
    """{書庫の中の名前: フォルダごとに分けた名前}。全体を包むだけのフォルダは省く。"""
    files = {}
    for n in names:
        parts = [p for p in n.replace('\\', '/').split('/') if p not in ('', '.')]
        if parts and '__MACOSX' not in parts and parts[-1].lower() not in JUNK:
            files[n] = [safe_part(p) for p in parts]
    while files and all(len(p) > 1 for p in files.values()) and len({p[0].lower() for p in files.values()}) == 1:
        files = {n: p[1:] for n, p in files.items()}
    return files


def _of_chapters(names):
    """巻の中を話ごとに分けたフォルダの並びか。「Chapter 055」「第12話」と、表紙やおまけ"""
    chapters = sum(bool(_CHAPTER.search(n)) for n in names)
    return chapters >= 2 and all(not _STRICT_VOLUME.search(n) and (_CHAPTER.search(n) or COVERS.search(n)) for n in names)


def _of_numbers(names, outer):
    """「第01巻」の中の「001」「002」のように、1巻分の名前 outer の中の、番号だけの並びか"""
    outer = unicodedata.normalize('NFKC', outer)
    if not _STRICT_VOLUME.search(outer) or volume_span(outer) or any(_STRICT_VOLUME.search(n) for n in names):
        return False
    rest = [n for n in names if not COVERS.search(n)]
    orders = {parse_volume(n)[0] for n in rest}
    return len(rest) >= 2 and len(orders) == len(rest) and all(o[0] < 1 for o in orders)


def _of_archives(files, title):
    """{中が話ごとの書庫に分かれている巻のフォルダ}。title: いちばん外の書庫の名前。巻の中にさらに巻があるものは含めない"""
    inside, other = {}, set()
    for p in files.values():
        ext = os.path.splitext(p[-1])[1].lower()
        if can_extract(p[-1]):
            inside.setdefault(tuple(p[:-1]), []).append(unicodedata.normalize('NFKC', os.path.splitext(p[-1])[0]))
        elif ext in BOOK_EXTS:
            other.add(tuple(p[:-1]))
        elif ext in IMAGE_EXTS and len(p) > 1:
            other.add(tuple(p[:-1]) + ('',))        # 画像と並んでいてもよいが、下にフォルダがあれば別の本
    return {v for v, names in inside.items() if (_of_chapters(names) or _of_numbers(names, v[-1] if v else title))
            and v not in other and not any(len(w) > len(v) and w[:len(v)] == v and w != v + ('',) for w in other | set(inside))}


def _find_volumes(files, archived=frozenset()):
    """([1冊分のフォルダ], {そのうち、中が話ごとのフォルダに分かれているもの})。archived: 中が話ごとの書庫に分かれている巻"""
    images = Counter(tuple(p[:-1]) for p in files.values() if os.path.splitext(p[-1])[1].lower() in IMAGE_EXTS)
    found = {v for v, n in images.items() if n >= FOLDER_BOOK_MIN_IMAGES}
    inside = {}
    for v in found:
        if v:
            inside.setdefault(v[:-1], []).append(unicodedata.normalize('NFKC', v[-1]))
    chaptered = {v for v, names in inside.items() if v not in found and _of_chapters(names)}
    volumes = []        # 画像が直接入っているフォルダ。その中のフォルダは同じ巻とみなす
    for v in sorted(found | chaptered | archived, key=len):
        if not any(v[:len(w)] == w for w in volumes):
            volumes.append(v)
    return volumes, chaptered


def _flat(files, v):
    """話ごとのフォルダに分かれた巻を、1つのフォルダに並べ直す。{名前: ファイル名}。表紙が先頭で、話の順"""
    inside = {n: p[len(v):] for n, p in files.items() if tuple(p[:len(v)]) == v}

    def key(folder):
        return bool(folder) and not re.search('cover|カバー|表紙', folder[0], re.I), [natural_key(x) for x in folder]
    order = {f: i for i, f in enumerate(sorted({tuple(p[:-1]) for p in inside.values()}, key=key))}
    return {n: ' - '.join(['%03d' % order[tuple(p[:-1])]] + p) if len(p) > 1 else p[0] for n, p in inside.items()}


def layout(names, skip=(), title=''):
    """{書庫の中の名前: 解凍した後の相対 path} と、何巻も入っているか。skip: 解凍しない名前 / title: 書庫の名前"""
    return _plan(names, skip, title)[:2]


def _plan(names, skip=(), title=''):
    """layout() の結果と、話ごとの書庫が入っていて、後で1冊にまとめるフォルダ (解凍した後の相対 path)。

    全体を包むだけのフォルダは省く。「01-02巻」の中の「第01巻」のように深いところの巻も、1段目にそろえる
    (走査では、深さがまちまちだと別の作品に分かれることがあるため)。話ごとのフォルダに分かれた巻は、1冊にまとめる。
    """
    files = _split(n for n in names if n not in skip)
    archived = _of_archives(files, title)
    volumes, chaptered = _find_volumes(files, archived)
    leaves = [v[-1].lower() for v in volumes if v]
    home = {v: '' if len(volumes) == 1 or not v else v[-1] if leaves.count(v[-1].lower()) == 1 else ' - '.join(v)
            for v in volumes}
    if archived == {()}:        # 全体で1冊。書庫のままでは読めないので、書庫の名前のフォルダにまとめる
        home[()] = safe_part(title) if title else '1冊'
    flat = {n: x for v in volumes if v in chaptered for n, x in _flat(files, v).items()}
    result, used = {}, set()
    for n, p in files.items():
        v = next((v for v in volumes if tuple(p[:len(v)]) == v), None)
        out = p if v is None else ([home[v]] if home[v] else []) + ([flat[n]] if n in flat else p[len(v):])
        path, count = '/'.join(out), 1
        while path.lower() in used:         # 使えない文字を直したら同じ名前になったもの
            count += 1
            stem, ext = os.path.splitext(out[-1])
            path = '/'.join(out[:-1] + ['%s (%d)%s' % (stem, count, ext)])
        used.add(path.lower())
        result[n] = path
    books = any(os.path.splitext(p[-1])[1].lower() in BOOK_EXTS for p in files.values())
    return result, len(volumes) > 1 or books, [home[v] for v in volumes if v in archived]


def _title(path):
    return os.path.splitext(os.path.basename(path))[0]


def doubled(book, title=''):
    """同じ書庫に二重に入っている巻。({解凍しなくてよい名前}, [その巻のフォルダ名])

    巻の番号が同じで、画像の数と、1枚ずつの大きさ (zip なら照合用の値も) がすべて同じものだけ。浅いところにあるほうを残す。
    """
    files = _split(book.names)
    infos = getattr(book, 'infos', {})
    seen, skip, names = set(), set(), []
    for v in sorted(_find_volumes(files, _of_archives(files, title))[0], key=lambda v: (len(v), [natural_key(x) for x in v])):
        mine = sorted((n for n, p in files.items() if tuple(p[:len(v)]) == v), key=lambda n: natural_key('/'.join(files[n][len(v):])))
        order = parse_volume(v[-1])[0] if v else (1,)
        marks = tuple((book.sizes[n], infos[n].CRC if n in infos else 0) for n in mine)
        if order[0] >= 1 or len({m[0] for m in marks}) < 3 or any(os.path.splitext(n)[1].lower() not in PACKED for n in mine if _is_image(n)):
            continue
        if (order, marks) in seen:
            skip.update(mine)
            names.append(' - '.join(v))
        seen.add((order, marks))
    return skip, names


# ---- 裏方プロセスの中 --------------------------------------------------

def _open(path):
    from covers import CoverError, open_named
    book = open_named(path)
    if getattr(book, 'truncated', False):
        book.close()
        raise CoverError('この書庫は最後まで読めません。壊れているか、対応していない形式です。')
    return book


def contents(path):
    """{'tops': 解凍すると1段目に並ぶ名前, 'loose': そのうちフォルダに入っていないファイル, 'many': 何巻も入っているか, 'size': 解凍した大きさ, 'sizes': {1段目の名前: その大きさ}, 'files': ファイルの数,
    'doubled': 同じ巻が二重に入っているので、解凍しないもの}"""
    from covers import CoverError
    book = _open(path)
    try:
        skip, names = doubled(book, _title(path))
        files, many = layout(book.names, skip, _title(path))
        if not files:
            raise CoverError('中にファイルがありません')
        sizes = {}
        for n, p in files.items():
            top = p.split('/', 1)[0]
            sizes[top] = sizes.get(top, 0) + book.sizes[n]
        return {'doubled': names, 'sizes': sizes, 'loose': [p for p in files.values() if '/' not in p], 'tops': list(dict.fromkeys(p.split('/', 1)[0] for p in files.values())), 'many': many,
                'size': sum(book.sizes[n] for n in files), 'files': len(files)}
    finally:
        book.close()


def unpack(path, out, progress, only=()):
    """path を、空のフォルダ out の中へ解凍する。only があれば、その1段目の名前のものだけ。1つでも読めなければ失敗にする。"""
    made = set()

    def save(name, chunks):
        target = os.path.join(out, *name.split('/'))
        folder = os.path.dirname(target)
        if folder not in made:
            os.makedirs(folder, exist_ok=True)
            made.add(folder)
        with open(target, 'xb') as f:
            for data in chunks:
                f.write(data)
    count = _each(path, save, progress, only)
    book = _open(path)
    try:
        homes = _plan(book.names, doubled(book, _title(path))[0], _title(path))[2]
    finally:
        book.close()
    for home in homes:
        if not only or home in only:
            _join(os.path.join(out, home))
    return count


def _join(folder):
    """今解凍した巻のフォルダの中の、話ごとの書庫を、その場で1冊分の画像に並べ直す。表紙が先頭で、話の順"""
    from covers import CoverError
    names = [n for n in os.listdir(folder) if can_extract(n)]
    names.sort(key=lambda n: (not re.search('cover|カバー|表紙', n, re.I), natural_key(os.path.splitext(n)[0])))
    for i, name in enumerate(names):
        images = [0]

        def save(inner, chunks):
            if os.path.splitext(inner)[1].lower() in BOOK_EXTS:
                raise CoverError('話ごとの書庫の中に、さらに書庫があります: ' + name)
            images[0] += _is_image(inner)
            with open(os.path.join(folder, ' - '.join(['%03d' % i, os.path.splitext(name)[0], *inner.split('/')])), 'xb') as f:
                for data in chunks:
                    f.write(data)
        _each(os.path.join(folder, name), save, lambda size: None)
        if not images[0]:
            raise CoverError('話ごとの書庫の中に画像がありません: ' + name)
        os.remove(os.path.join(folder, name))       # 今解凍したもの


def _is_image(name):
    return os.path.splitext(name)[1].lower() in IMAGE_EXTS


def differs(path, folder, progress):
    """書庫 path と、それを解凍したはずの folder の中身が違うところ。同じなら ''。名前ではなく内容で比べる。"""
    here = {}
    for base, _, names in os.walk(folder):
        for n in names:
            if n.lower() not in JUNK:
                here[os.path.join(base, n)] = os.path.getsize(os.path.join(base, n))
    book = _open(path)
    try:
        left, skip = sum(map(_is_image, here)), doubled(book, _title(path))[0]
        for skip in (skip, ()):         # 二重に入っている巻を、両方とも解凍してあることもある
            sizes = {n: book.sizes[n] for n in layout(book.names, skip, _title(path))[0]}
            right = sum(map(_is_image, sizes))
            if left == right:
                break
    finally:
        book.close()
    if left != right:
        return '画像の数が違います (フォルダは%d枚、書庫は%d枚)' % (left, right)
    if collections.Counter(here.values()) - collections.Counter(sizes.values()) and min(sizes.values()) > 0:
        return '中身が違います'
    inside = collections.Counter()

    def look(name, chunks):
        digest = hashlib.sha1()
        for data in chunks:
            digest.update(data)
        inside[_is_image(name), digest.digest()] += 1
    _each(path, look, progress, skip=skip)
    outside = collections.Counter()
    for name in here:
        digest = hashlib.sha1()
        with open(name, 'rb') as f:
            for data in iter(lambda: f.read(CHUNK), b''):
                digest.update(data)
        outside[_is_image(name), digest.digest()] += 1
    return '中身が違います' if outside - inside else ''


def _each(path, save, progress, only=(), skip=None):
    """書庫のすべてのファイルを順に save(解凍した後の相対 path, 中身を少しずつ返すもの) へ渡し、その数を返す。

    only: 1段目の名前。あれば、その中のものだけを読む / skip: 読まない名前。省くと、二重に入っている巻
    """
    from covers import CoverError, LibarchiveBook, ZipBook
    book = _open(path)
    try:
        files = {n: p for n, p in layout(book.names, doubled(book, _title(path))[0] if skip is None else skip, _title(path))[0].items() if not only or p.split('/', 1)[0] in only}

        def write(name, size, chunks):
            done = [0]

            def counted():
                for data in chunks:
                    yield data
                    done[0] += len(data)
                    progress(len(data))
            save(files[name], counted())
            if size > 0 and done[0] != size:
                raise CoverError('途中までしか読めませんでした: ' + name)
        if isinstance(book, ZipBook):
            if any(book.infos[n].flag_bits & 1 for n in files):
                raise CoverError('パスワード付きの書庫です')
            if all(book.infos[n].compress_type in (0, 8, 12, 14) for n in files):
                for n in files:
                    with book.zip.open(book.infos[n]) as f:
                        write(n, book.sizes[n], iter(lambda: f.read(CHUNK), b''))
                return len(files)
            names = list(book.infos)            # 標準の zipfile が知らない圧縮方式。順番で対応を取る
            other = LibarchiveBook(path)
            if [s for s in other.sizes.values()] != [book.sizes[n] for n in names]:
                raise CoverError('対応していない圧縮方式です')
            alias = dict(zip(other.names, names))
            book.close()
            book = other
        else:
            alias = {n: n for n in book.names}
        left = {n for n in book.names if alias[n] in files}
        for name, size, chunks in book.stream():
            if name in left:
                left.discard(name)
                write(alias[name], size, chunks)
                if not left:
                    break           # 残りは要らない巻
        if left:
            raise CoverError('読めないファイルがありました: ' + sorted(left)[0])
        return len(files)
    finally:
        book.close()


# ---- 本棚の側 ----------------------------------------------------------

class Talker:
    """裏方プロセスと、続けて何度もやり取りする。1冊ごとに起動し直すと、そのたびに0.2秒ほどかかる。"""

    def __init__(self, stopped=lambda: False):
        self.stopped = stopped
        self.proc = None
        self.over = threading.Event()

    def __enter__(self):
        threading.Thread(target=self._watch, daemon=True).start()
        return self

    def __exit__(self, *_):
        self.over.set()
        self._quit()

    def _watch(self):
        while not self.over.wait(0.1):
            if self.stopped():
                proc = self.proc
                if proc:
                    proc.kill()

    def _quit(self):
        proc, self.proc = self.proc, None
        if proc is None:
            return
        proc.kill()
        proc.wait()
        for f in (proc.stdin, proc.stdout):
            try:
                f.close()
            except OSError:
                pass

    def ask(self, job, progress=lambda size: None):
        """1つ頼み、返事を待つ。stopped() が真になったら止めて None を返す。落ちていたら、次に頼むとき起動し直す。"""
        from cover_jobs import COMMAND      # 裏方プロセスで PySide6 を読み込まないように、ここで
        if self.stopped():
            return None
        if self.proc is None:
            self.proc = subprocess.Popen(COMMAND, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                         creationflags=subprocess.CREATE_NO_WINDOW)
        reply = None
        try:
            self.proc.stdin.write((json.dumps(job) + '\n').encode('ascii'))
            self.proc.stdin.flush()
            for line in self.proc.stdout:
                data = json.loads(line)
                if 'progress' in data:
                    progress(data['progress'])
                else:
                    reply = data
                    break
        except (OSError, ValueError):
            pass
        if reply is None:
            self._quit()
        if self.stopped():
            return None
        if reply is None:
            raise ExtractError('書庫を読めませんでした')
        if not reply['ok']:
            raise ExtractError(reply['error'])
        return reply


def _talk(job, progress=lambda size: None, stopped=lambda: False):
    with Talker(stopped) as talker:
        return talker.ask(job, progress)


def inspect(path, talker=None):
    """中の一覧だけを読む。続けて何冊も調べるときは、talker を渡して裏方プロセスを使い回す。"""
    job = {'do': 'contents', 'path': path}
    return talker.ask(job) if talker else _talk(job)


def extract(path, out, progress, stopped, only=()):
    """解凍したら True、止められたら False。"""
    return _talk({'do': 'extract', 'path': path, 'out': out, 'only': list(only)}, progress, stopped) is not None


def compare(path, folder, progress, stopped):
    """書庫とフォルダの中身が違う理由。同じなら ''、止められたら None。"""
    reply = _talk({'do': 'differs', 'path': path, 'folder': folder}, progress, stopped)
    return None if reply is None else reply['why']
