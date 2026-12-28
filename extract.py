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

from library import ARCHIVE_EXTS, BOOK_EXTS, FOLDER_BOOK_MIN_IMAGES, IMAGE_EXTS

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


def layout(names):
    """{書庫の中の名前: 解凍した後の相対 path} と、何巻も入っているか。

    全体を包むだけのフォルダは省く。「01-02巻」の中の「第01巻」のように深いところの巻も、1段目にそろえる
    (走査では、深さがまちまちだと別の作品に分かれることがあるため)。
    """
    files = {}
    for n in names:
        parts = [p for p in n.replace('\\', '/').split('/') if p not in ('', '.')]
        if parts and '__MACOSX' not in parts and parts[-1].lower() not in JUNK:
            files[n] = [safe_part(p) for p in parts]
    while files and all(len(p) > 1 for p in files.values()) and len({p[0].lower() for p in files.values()}) == 1:
        files = {n: p[1:] for n, p in files.items()}
    images = {}
    for p in files.values():
        if os.path.splitext(p[-1])[1].lower() in IMAGE_EXTS:
            images[tuple(p[:-1])] = images.get(tuple(p[:-1]), 0) + 1
    volumes = []        # 画像が直接入っているフォルダ。その中のフォルダは同じ巻とみなす
    for v in sorted((v for v, n in images.items() if n >= FOLDER_BOOK_MIN_IMAGES), key=len):
        if not any(v[:len(w)] == w for w in volumes):
            volumes.append(v)
    leaves = [v[-1].lower() for v in volumes if v]
    home = {v: '' if len(volumes) == 1 or not v else v[-1] if leaves.count(v[-1].lower()) == 1 else ' - '.join(v)
            for v in volumes}
    result, used = {}, set()
    for n, p in files.items():
        v = next((v for v in volumes if tuple(p[:len(v)]) == v), None)
        out = p if v is None else ([home[v]] if home[v] else []) + p[len(v):]
        path, count = '/'.join(out), 1
        while path.lower() in used:         # 使えない文字を直したら同じ名前になったもの
            count += 1
            stem, ext = os.path.splitext(out[-1])
            path = '/'.join(out[:-1] + ['%s (%d)%s' % (stem, count, ext)])
        used.add(path.lower())
        result[n] = path
    books = any(os.path.splitext(p[-1])[1].lower() in BOOK_EXTS for p in files.values())
    return result, len(volumes) > 1 or books


# ---- 裏方プロセスの中 --------------------------------------------------

def _open(path):
    from covers import CoverError, open_named
    book = open_named(path)
    if getattr(book, 'truncated', False):
        book.close()
        raise CoverError('この書庫は最後まで読めません。壊れているか、対応していない形式です。')
    return book


def contents(path):
    """{'tops': 解凍すると1段目に並ぶ名前, 'loose': そのうちフォルダに入っていないファイル, 'many': 何巻も入っているか, 'size': 解凍した大きさ, 'files': ファイルの数}"""
    from covers import CoverError
    book = _open(path)
    try:
        files, many = layout(book.names)
        if not files:
            raise CoverError('中にファイルがありません')
        return {'loose': [p for p in files.values() if '/' not in p], 'tops': list(dict.fromkeys(p.split('/', 1)[0] for p in files.values())), 'many': many,
                'size': sum(book.sizes[n] for n in files), 'files': len(files)}
    finally:
        book.close()


def unpack(path, out, progress):
    """path を、空のフォルダ out の中へ解凍する。1つでも読めなければ失敗にする。"""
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
    return _each(path, save, progress)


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
        sizes = {n: book.sizes[n] for n in layout(book.names)[0]}
    finally:
        book.close()
    left, right = (collections.Counter(map(_is_image, x))[True] for x in (here, sizes))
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
    _each(path, look, progress)
    outside = collections.Counter()
    for name in here:
        digest = hashlib.sha1()
        with open(name, 'rb') as f:
            for data in iter(lambda: f.read(CHUNK), b''):
                digest.update(data)
        outside[_is_image(name), digest.digest()] += 1
    return '中身が違います' if outside - inside else ''


def _each(path, save, progress):
    """書庫のすべてのファイルを順に save(解凍した後の相対 path, 中身を少しずつ返すもの) へ渡し、その数を返す。"""
    from covers import CoverError, LibarchiveBook, ZipBook
    book = _open(path)
    try:
        files, _ = layout(book.names)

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
        if left:
            raise CoverError('読めないファイルがありました: ' + sorted(left)[0])
        return len(files)
    finally:
        book.close()


# ---- 本棚の側 ----------------------------------------------------------

def _talk(job, progress=lambda size: None, stopped=lambda: False):
    """裏方プロセスに1つ頼み、返事を待つ。stopped() が真になったら止めて None を返す。"""
    from cover_jobs import COMMAND      # 裏方プロセスで PySide6 を読み込まないように、ここで
    proc = subprocess.Popen(COMMAND, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    done = threading.Event()

    def watch():
        while not done.wait(0.1):
            if stopped():
                proc.kill()
                return
    threading.Thread(target=watch, daemon=True).start()
    reply = None
    try:
        proc.stdin.write((json.dumps(job) + '\n').encode('ascii'))
        proc.stdin.flush()
        for line in proc.stdout:
            data = json.loads(line)
            if 'progress' in data:
                progress(data['progress'])
            else:
                reply = data
                break
    except (OSError, ValueError):
        pass
    finally:
        done.set()
        proc.kill()
        proc.wait()
        for f in (proc.stdin, proc.stdout):
            try:
                f.close()
            except OSError:
                pass
    if stopped():
        return None
    if reply is None:
        raise ExtractError('書庫を読めませんでした')
    if not reply['ok']:
        raise ExtractError(reply['error'])
    return reply


def inspect(path, stopped=lambda: False):
    return _talk({'do': 'contents', 'path': path}, stopped=stopped)


def extract(path, out, progress, stopped):
    """解凍したら True、止められたら False。"""
    return _talk({'do': 'extract', 'path': path, 'out': out}, progress, stopped) is not None


def compare(path, folder, progress, stopped):
    """書庫とフォルダの中身が違う理由。同じなら ''、止められたら None。"""
    reply = _talk({'do': 'differs', 'path': path, 'folder': folder}, progress, stopped)
    return None if reply is None else reply['why']
