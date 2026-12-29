"""本から表紙を取り出して縮小画像を作る。

画面とは別のプロセスで動かす(worker_main)。壊れた本で異常終了しても、
本棚の画面は落ちない。本のファイルは読み取り専用で開く。
"""
import base64
import ctypes
import io
import json
import os
import posixpath
import re
import struct
import sys
import time
import zipfile
from urllib.parse import unquote
from xml.etree import ElementTree

from library import IMAGE_EXTS, inner_volumes, natural_key, real_file

THUMB_BOX = (400, 600)
MAX_MEMBER = 300 * 1024 * 1024


class CoverError(Exception):
    pass


# ---- 書庫の読み取り ---------------------------------------------------

class ZipBook:
    def __init__(self, path, encoding=None):
        # 名前の文字コードの指定は Python 3.11 から
        options = {'metadata_encoding': encoding} if encoding and sys.version_info >= (3, 11) else {}
        self.zip = zipfile.ZipFile(path, **options)
        self.infos = {i.filename: i for i in self.zip.infolist() if not i.is_dir()}
        self.names = list(self.infos)
        self.sizes = {n: i.file_size for n, i in self.infos.items()}

    def read(self, name):
        info = self.infos[name]
        if info.flag_bits & 1:
            raise CoverError('パスワード付きの本です')
        if info.file_size > MAX_MEMBER:
            raise CoverError('画像が大きすぎます')
        return self.zip.read(info)

    def close(self):
        self.zip.close()


_lib = None


def _libarchive():
    """Windows 標準の libarchive (tar.exe の中身)。rar / 7z などを読める。"""
    global _lib
    if _lib is None:
        path = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32', 'archiveint.dll')
        try:
            lib = ctypes.CDLL(path)
        except OSError:
            raise CoverError('このWindowsでは rar / 7z を読めません')
        p = ctypes.c_void_p
        for name, res, args in (
                ('archive_read_new', p, []),
                ('archive_read_support_filter_all', ctypes.c_int, [p]),
                ('archive_read_support_format_all', ctypes.c_int, [p]),
                ('archive_read_open_filename_w', ctypes.c_int, [p, ctypes.c_wchar_p, ctypes.c_size_t]),
                ('archive_read_next_header', ctypes.c_int, [p, ctypes.POINTER(p)]),
                ('archive_entry_pathname_w', ctypes.c_wchar_p, [p]),
                ('archive_entry_pathname', ctypes.c_char_p, [p]),
                ('archive_entry_size', ctypes.c_int64, [p]),
                ('archive_entry_filetype', ctypes.c_ushort, [p]),
                ('archive_read_data', ctypes.c_ssize_t, [p, ctypes.c_void_p, ctypes.c_size_t]),
                ('archive_error_string', ctypes.c_char_p, [p]),
                ('archive_read_free', ctypes.c_int, [p])):
            func = getattr(lib, name)
            func.restype = res
            func.argtypes = args
        _lib = lib
    return _lib


class LibarchiveBook:
    def __init__(self, path):
        self.path = path
        self.truncated = False      # 最後まで読めなかった (古い rar のソリッド圧縮など)
        self.lib = _libarchive()
        self.index, self.sizes = {}, {}
        for i, (_, name, size) in enumerate(self._entries()):
            if self.is_file:
                self.index.setdefault(name, i)
                self.sizes.setdefault(name, size)
        self.names = list(self.index)

    def _entries(self):
        lib = self.lib
        a = lib.archive_read_new()
        try:
            lib.archive_read_support_filter_all(a)
            lib.archive_read_support_format_all(a)
            if lib.archive_read_open_filename_w(a, self.path, 1 << 16) < -20:
                raise CoverError(self._message(a))
            entry = ctypes.c_void_p()
            count = 0
            while True:
                r = lib.archive_read_next_header(a, ctypes.byref(entry))
                if r == 1:
                    break
                if r < -20:     # -20 は警告だけなので続行
                    if count == 0:
                        raise CoverError(self._message(a))
                    self.truncated = True
                    break       # 途中まで読めた分で表紙を探す
                name = lib.archive_entry_pathname_w(entry)
                if name is None:
                    raw = lib.archive_entry_pathname(entry) or b''
                    name = raw.decode('cp932', 'replace')
                count += 1
                self.is_file = lib.archive_entry_filetype(entry) in (0, 0o100000)     # フォルダやリンクではないか
                yield a, name.replace('\\', '/'), lib.archive_entry_size(entry)
        finally:
            lib.archive_read_free(a)

    def _message(self, a):
        raw = self.lib.archive_error_string(a) or b''
        text = raw.decode('utf-8', 'replace')
        if 'ncrypt' in text or 'assphrase' in text:
            return 'パスワード付きの本です'
        return '書庫を開けません' + (' (%s)' % text if text else '')

    def read(self, name):
        target = self.index[name]
        buf = ctypes.create_string_buffer(1 << 18)
        entries = self._entries()
        try:
            for i, (a, _, size) in enumerate(entries):
                if i != target:
                    continue
                if size > MAX_MEMBER:
                    raise CoverError('画像が大きすぎます')
                out = bytearray()
                while True:
                    n = self.lib.archive_read_data(a, buf, len(buf))
                    if n < 0:
                        raise CoverError(self._message(a))
                    if n == 0:
                        return bytes(out)
                    out += buf.raw[:n]
                    if len(out) > MAX_MEMBER:
                        raise CoverError('画像が大きすぎます')
        finally:
            entries.close()
        raise CoverError('画像を読めません')

    def stream(self):
        """先頭から順に (名前, 大きさ, 中身を少しずつ返すもの)。解凍に使う。"""
        buf = ctypes.create_string_buffer(1 << 20)

        def chunks(a):
            while True:
                n = self.lib.archive_read_data(a, buf, len(buf))
                if n < 0:
                    raise CoverError(self._message(a))
                if n == 0:
                    return
                yield buf.raw[:n]
        for a, name, size in self._entries():
            if self.is_file:
                yield name, size, chunks(a)

    def read_many(self, names):
        """まとめて読む。1枚ずつ読むと、毎回先頭から展開し直しになる。"""
        wanted, buf, out = {self.index[n]: n for n in names}, ctypes.create_string_buffer(1 << 18), {}
        entries = self._entries()
        try:
            for i, (a, _, size) in enumerate(entries):
                if i not in wanted or size > MAX_MEMBER:
                    continue
                data = bytearray()
                while len(data) <= MAX_MEMBER:
                    n = self.lib.archive_read_data(a, buf, len(buf))
                    if n <= 0:
                        break
                    data += buf.raw[:n]
                out[wanted[i]] = bytes(data)
                if len(out) == len(wanted):
                    break
        finally:
            entries.close()
        return out

    def close(self):
        pass


class FolderBook:
    def __init__(self, path):
        self.path = path
        with os.scandir(path) as it:
            self.names = [e.name for e in it if e.is_file()]

    def read(self, name):
        with open(os.path.join(self.path, name), 'rb') as f:
            return f.read(MAX_MEMBER)

    def close(self):
        pass


class TreeBook(FolderBook):
    """中のフォルダも含めて1冊とみなす。書庫と、それを展開したフォルダを比べるときに使う。"""

    def __init__(self, path):
        self.path = path
        self.names = [os.path.relpath(os.path.join(folder, n), path).replace(os.sep, '/')
                      for folder, _, names in os.walk(path) for n in names]


def open_named(path):
    """中のフォルダ名を正しく読んで開く。日本語の古い zip は、名前が Shift_JIS で入っている。"""
    for encoding in ('cp932', None):
        try:
            return ZipBook(path, encoding)
        except UnicodeDecodeError:
            continue
        except zipfile.BadZipFile:
            break
    return LibarchiveBook(path)


class PartBook:
    """書庫の中の1つのフォルダを1冊とみなす。"""

    def __init__(self, path):
        file = real_file(path)
        self.book = open_named(file)
        self.prefix = path[len(file) + 1:].replace(os.sep, '/') + '/'
        self.names = [n[len(self.prefix):] for n in self.book.names if n.startswith(self.prefix)]
        self.truncated = getattr(self.book, 'truncated', False)

    def read(self, name):
        try:
            return self.book.read(self.prefix + name)
        except NotImplementedError:         # 標準 zipfile が知らない圧縮方式
            if not isinstance(self.book, ZipBook):
                raise
            return LibarchiveBook(self.book.zip.filename).read(self.prefix + name)

    def read_many(self, names):
        if isinstance(self.book, LibarchiveBook):
            found = self.book.read_many([self.prefix + n for n in names])
            return {n[len(self.prefix):]: data for n, data in found.items()}
        return {n: self.read(n) for n in names}

    def total(self):
        return sum(self.book.sizes[self.prefix + n] for n in self.names)

    def close(self):
        self.book.close()


def look_inside(path):
    """書庫の中の、1冊ずつに分けるフォルダ。"""
    book = open_named(path)
    try:
        return inner_volumes([n for n in book.names if _is_image(n)])
    finally:
        book.close()


def open_book(path, kind):
    if kind == 'part':
        return PartBook(path)
    if kind == 'folder':
        return FolderBook(path)
    if kind == 'tree':
        return TreeBook(path)
    try:
        return ZipBook(path)
    except zipfile.BadZipFile:
        return LibarchiveBook(path)     # rar / 7z と、拡張子が違う本・壊れ気味の zip


# ---- 表紙選び ---------------------------------------------------------

def _is_image(name):
    base = posixpath.basename(name)
    return (os.path.splitext(base)[1].lower() in IMAGE_EXTS
            and not base.startswith('.') and '__MACOSX' not in name)


def image_candidates(names):
    """表紙らしい順の画像と、そのうち表紙とみられる先頭の枚数を返す。"""
    images = sorted(filter(_is_image, names), key=natural_key)
    sharps = [n for n in images if posixpath.basename(n).startswith('#')]
    sharps = sharps if len(sharps) <= 10 else []    # 全ページに # が付く本では目印にならない

    def score(name):
        base = posixpath.basename(name).lower()
        if re.search(r'裏|back|背|帯|しおり', base):
            return 0
        if re.search(r'カバー|jacket', base):
            return 3            # 「表紙」と両方あるとき、表紙はカバーを外した本体を指す
        if '表紙' in base or 'cover' in base:
            return 2
        return 1 if name in sharps else 0

    # 途中のページ名にたまたま cover が入る本があるので、先頭のほうだけを見る
    marked = [n for n in images[:8] + sharps if score(n)]
    marked = sorted(dict.fromkeys(marked), key=lambda n: -score(n))     # 同点なら元の順
    return marked + [n for n in images if n not in marked], len(marked)


def _local(tag):
    return tag.rsplit('}', 1)[-1] if isinstance(tag, str) else ''


def read_epub(book):
    """EPUB の目録(OPF)から (表紙の候補, 出版社, [作者]) を返す。候補は 指定された表紙 → 先頭ページの画像 の順。"""
    names = set(book.names)
    found = []

    def join(base, href):
        return posixpath.normpath(posixpath.join(posixpath.dirname(base), unquote(href.split('#')[0])))

    def images_in(page):
        if page not in names:
            return []
        if _is_image(page):
            return [page]
        text = book.read(page).decode('utf-8', 'replace')
        refs = re.findall(r'<(?:img|image)\b[^>]*?(?:src|href)\s*=\s*["\']([^"\']+)', text, re.I | re.S)
        return [join(page, r) for r in refs]

    container = ElementTree.fromstring(book.read('META-INF/container.xml'))
    opf = next(e.get('full-path') for e in container.iter() if _local(e.tag) == 'rootfile')
    root = ElementTree.fromstring(book.read(opf))
    items, spine, cover_id, guide, publisher, authors = {}, [], None, None, '', []
    for e in root.iter():
        tag = _local(e.tag)
        if tag == 'item' and e.get('href'):
            items[e.get('id')] = join(opf, e.get('href'))
            if 'cover-image' in (e.get('properties') or '').split():
                found.append(items[e.get('id')])
        elif tag == 'meta' and (e.get('name') or '').lower() == 'cover':
            cover_id = e.get('content')
        elif tag == 'publisher' and e.text and not publisher:
            publisher = e.text.strip()
        elif tag == 'creator' and e.text:
            authors.append(e.text)
        elif tag == 'itemref':
            spine.append(e.get('idref'))
        elif tag == 'reference' and (e.get('type') or '').lower() == 'cover' and e.get('href'):
            guide = join(opf, e.get('href'))
    if cover_id in items:
        found.append(items[cover_id])
    if guide:
        found += images_in(guide)
    for idref in spine[:3]:
        if not found and idref in items:
            found += images_in(items[idref])
    return [n for n in dict.fromkeys(found) if n in names and _is_image(n)], publisher, authors


def trim_margin(im):
    """四隅がすべて白い画像から、まわりの余白を除く。"""
    from PIL import Image, ImageChops
    small = im.convert('L')
    small.thumbnail((400, 400))
    w, h = small.size
    if min(small.getpixel(p) for p in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))) < 245:
        return im
    mask = ImageChops.difference(small, Image.new('L', small.size, 255)).point(lambda v: 255 if v > 16 else 0)
    box = mask.getbbox()
    if not box or box[3] - box[1] < h * 0.8:
        return im
    k = im.width / w
    return im.crop((round(box[0] * k), round(box[1] * k), min(im.width, round(box[2] * k)),
                    min(im.height, round(box[3] * k))))


def _edges(im):
    """縦の境目の強さを、左端からの位置ごとに返す(高さ300に縮めた画像で)。"""
    from PIL import Image, ImageChops
    k = 300 / im.height
    small = im.resize((max(2, round(im.width * k)), 300), Image.Resampling.BOX)
    shifted = ImageChops.offset(small, 1, 0)
    line = ImageChops.difference(small, shifted).convert('L').resize((small.width, 1), Image.Resampling.BOX)
    return [0] + list(line.tobytes())[1:]


def split_jacket(im, position=None):
    """カバーを広げたスキャンから (表表紙の範囲, 背表紙の範囲) を返す。ない部分は None。

    右とじの本のカバーは、左から 折り返し・表・背・裏・折り返し の順に並ぶ。
    position: 利用者が選んだ表の位置。0(左端)～1(右端)、負なら切り出さない。
    """
    w, h = im.size
    if w <= h or (position is not None and position < 0):
        return None, None
    if position is not None:
        width = min(w, h * 0.67)
        left = (w - width) * position
        right = left + width
        spine = (round(right), 0, round(right + h * 0.09), h) if right + h * 0.09 <= w else None
        return (round(left), 0, round(right), h), spine
    if w < h * 1.06:            # 折り返し + 表 だけ
        return (round(w - min(w, h * 0.67)), 0, w, h), None
    at_end = w < h * 1.28       # 折り返し + 表 + 背。これより横長なら中央が背
    want_l, want_r = (w - h * 0.09, w) if at_end else (w / 2 - h * 0.045, w / 2 + h * 0.045)
    # 予想位置の近くで、背の左右の折り目(はっきりした縦の境目)を探す
    edges, k = _edges(im), 300 / h
    typical = sorted(edges)[len(edges) // 2] + 1
    best, best_score = (want_l, want_r), 0
    for a in range(max(1, round(want_l * k) - 14), min(len(edges), round(want_l * k) + 15)):
        ends = [len(edges)] if at_end else range(a + 14, min(len(edges), a + 40))
        for b in ends:
            if not 14 <= b - a <= 40:
                continue
            right_edge = edges[a] if at_end else edges[b]
            score = min(edges[a], 90) + min(right_edge, 90) - abs(a - want_l * k) * 0.8 - abs(b - want_r * k) * 0.8
            if score > best_score and min(edges[a], right_edge) > typical * 2:
                best, best_score = (a / k, b / k), score
    left, right = best
    return ((round(max(0, left - h * 0.67)), 0, round(left), h), (round(left), 0, min(w, round(right)), h))


def color_variety(im):
    """色相の散らばり。単色刷りの本体表紙は 0 に近く、カラーのカバーは大きい。"""
    small = im.convert('RGB')
    small.thumbnail((80, 80))
    bins = [0] * 12
    data = small.convert('HSV').tobytes()
    for i in range(0, len(data), 3):
        if data[i + 1] > 60 and data[i + 2] > 60:
            bins[data[i] * 12 // 256] += 1
    total = sum(bins)
    if total * 3 < len(data) * 0.03:
        return 0.0
    return 1 - max(bins[i] + bins[(i + 1) % 12] for i in range(12)) / total


def load_image(data):
    from PIL import Image, ImageOps
    Image.MAX_IMAGE_PIXELS = 200_000_000
    with Image.open(io.BytesIO(data)) as im:
        im.draft('RGB', (THUMB_BOX[0] * 2, THUMB_BOX[1] * 2))   # JPEG は縮小しながら読むので速い
        im = ImageOps.exif_transpose(im)
        if im.mode in ('RGBA', 'LA', 'PA') or 'transparency' in im.info:
            im = im.convert('RGBA')
            base = Image.new('RGB', im.size, 'white')
            base.paste(im, mask=im.getchannel('A'))
            im = base
        im = im.convert('RGB')
        im.load()
    if im.width > im.height * 3:
        raise CoverError('表紙に使える画像がありません')    # 帯や背だけの画像。次の画像を試す
    return im


def _save(im, out):
    os.makedirs(os.path.dirname(out), exist_ok=True)
    tmp = '%s.%d.tmp' % (out, os.getpid())
    im.save(tmp, 'JPEG', quality=86)
    os.replace(tmp, out)


def cut_cover(im, position=None):
    """(余白を除いた画像, 表表紙の範囲, 背表紙の範囲) を返す。"""
    if im.width > im.height and position is None:
        im = trim_margin(im)
    return (im, *split_jacket(im, position))


def save_cover(im, out, position=None):
    """表紙と背表紙の画像を保存し、{'spine': 背があるか, 'color': 背の地の色} を返す。"""
    from PIL import Image
    im, front_box, spine_box = cut_cover(im, position)
    spine_out = out[:-4] + '_s.jpg'
    if spine_box:
        spine = im.crop(spine_box)
        spine.thumbnail((200, 600), Image.Resampling.LANCZOS)
        _save(spine, spine_out)
    elif os.path.exists(spine_out):
        os.remove(spine_out)
    front = im.crop(front_box) if front_box else im
    # 背がない本は、表紙の右端(背につながる側)の色を背の色にする
    strip = front.crop((front.width - max(1, front.width // 25), 0, front.width, front.height))
    color = strip.resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))
    if front is im:
        front = im.copy()
    front.thumbnail(THUMB_BOX, Image.Resampling.LANCZOS, reducing_gap=2.0)
    _save(front, out)
    return {'spine': int(bool(spine_box)), 'color': '#%02x%02x%02x' % color}


def create_cover(path, kind, out, position=None, info=None, image=None):
    """表紙を作る。info には、失敗したときも分かった情報(出版社と作者)を入れる。

    image: 利用者が選んだ画像の名前。本の中身が変わってなくなっていれば、自動で選ぶ。
    """
    info = {} if info is None else info
    if kind == 'pdf':
        raise CoverError('PDFの表紙表示には未対応です(開くことはできます)')
    book = open_book(path, kind)
    try:
        protected = 'META-INF/encryption.xml' in book.names
        images, marked = image_candidates(book.names)
        if 'META-INF/container.xml' in book.names:
            try:
                listed, info['publisher'], info['authors'] = read_epub(book)
                if listed:
                    images, marked = list(dict.fromkeys(listed + images)), 0
            except (ElementTree.ParseError, StopIteration, KeyError, TypeError):
                pass
        if image in book.names:
            images, marked = [image] + images, 0
        if not images:
            raise CoverError('画像が入っていません')

        def load(name):
            try:
                return load_image(book.read(name))
            except NotImplementedError:     # 標準 zipfile が知らない圧縮方式
                if not isinstance(book, ZipBook):
                    raise
                return load_image(LibarchiveBook(path).read(name))

        error = None
        for i, name in enumerate(images[:4]):
            try:
                im = load(name)
            except Exception as e:
                error = e
                continue
            if i < marked and color_variety(im) < 0.12:
                # 単色なら、カバーを外した本体かもしれない。ほかの表紙候補にカラーがあればそちらを使う
                for other in images[i + 1:min(marked, i + 5)]:
                    try:
                        candidate = load(other)
                    except Exception:
                        continue
                    if color_variety(candidate) > 0.2:
                        im = candidate
                        break
            info.update(save_cover(im, out, position))
            return info
        if protected:
            raise CoverError('保護(DRM)された本の可能性があります')
        if isinstance(error, CoverError):
            raise error
        raise CoverError('画像が壊れているか未対応の形式です (%s)' % type(error).__name__)
    finally:
        book.close()


def count_rar4_images(path):
    """古い rar の目次だけを読んで画像を数える。中身は展開しない。数えられなければ None。"""
    size, count = os.path.getsize(path), 0
    with open(path, 'rb') as f:
        if f.read(7) != b'Rar!\x1a\x07\x00':
            return None
        while f.tell() + 7 <= size:
            start = f.tell()
            head = f.read(7)
            kind, flags, length = struct.unpack('<BHH', head[2:])
            if length < 7 or (kind == 0x73 and flags & 0x80):       # 壊れているか、目次が暗号化されている
                return None
            body = f.read(length - 7)
            if kind == 0x7b:        # 終わりの印
                break
            extra = struct.unpack_from('<I', body)[0] if flags & 0x8000 or kind == 0x74 else 0
            if kind == 0x74:
                if flags & 3:       # 複数のファイルに分割された rar
                    return None
                name_at = 25
                if flags & 0x100:
                    extra += struct.unpack_from('<I', body, 25)[0] << 32
                    name_at += 8
                name = body[name_at:name_at + struct.unpack_from('<H', body, 19)[0]].split(b'\0')[0]
                if flags & 0xE0 != 0xE0 and _is_image(name.decode('latin-1').replace('\\', '/')):
                    count += 1
            f.seek(start + length + extra)
    return count


def measure(path, kind):
    """画像の枚数・代表的な大きさ・容量を調べる。大きさは中ほどの数枚の中央値。"""
    from PIL import Image
    if kind == 'pdf':
        raise CoverError('PDFは比べられません')
    if kind == 'tree':          # 展開先のフォルダ。中のフォルダも含めて画像を数える
        count = total = 0
        for folder, _, names in os.walk(path):
            for name in filter(_is_image, names):
                count += 1
                total += os.path.getsize(os.path.join(folder, name))
        return {'pages': count, 'bytes': total}
    book = open_book(path, kind)
    try:
        images = sorted(filter(_is_image, book.names), key=natural_key)
        if not images:
            raise CoverError('画像が入っていません')
        if kind == 'folder':
            total = sum(os.path.getsize(os.path.join(path, n)) for n in book.names)
        elif kind == 'part':
            total = book.total()
        else:
            total = os.path.getsize(path)
        if getattr(book, 'truncated', False):
            count = count_rar4_images(path) if kind != 'part' else None
            if not count:
                raise CoverError('最後まで読めない形式です')
            return {'pages': count, 'bytes': total}     # 大きさは調べられない
        picks = list(dict.fromkeys(images[len(images) * k // 10] for k in (2, 3, 4, 5, 6, 7, 8)))
        sizes = []
        loaded = book.read_many(picks) if isinstance(book, (LibarchiveBook, PartBook)) else None
        for name in picks:
            try:
                with Image.open(io.BytesIO(loaded[name] if loaded is not None else book.read(name))) as im:
                    sizes.append(im.size)
            except CoverError:
                raise
            except Exception:
                continue        # 読めないページは飛ばす
        if not sizes:
            raise CoverError('画像を読めません')
        width, height = sorted(sizes, key=lambda s: s[1])[len(sizes) // 2]
        return {'pages': len(images), 'width': width, 'height': height, 'bytes': total}
    finally:
        book.close()


# ---- 並べて比べる画面用 -----------------------------------------------

_opened = {}        # rar / 7z は目次を読むだけでも時間がかかるので覚えておく (ファイルは開いたままにしない)


def open_pages(path, kind):
    if kind == 'pdf':
        raise CoverError('PDFは比べられません')
    stamp = os.stat(real_file(path) if kind == 'part' else path).st_mtime
    if _opened.get(path, (0, None))[0] == stamp:
        return _opened[path][1]
    book = open_book(path, kind)
    if isinstance(book, LibarchiveBook) or isinstance(book, PartBook) and isinstance(book.book, LibarchiveBook):
        _opened[path] = stamp, book
    return book


def page_names(book):
    return sorted(filter(_is_image, book.names), key=natural_key)


def list_pages(path, kind):
    book = open_pages(path, kind)
    try:
        names = page_names(book)
        if not names:
            raise CoverError('画像が入っていません')
        return {'names': names, 'truncated': getattr(book, 'truncated', False)}
    finally:
        book.close()


def read_page(path, kind, name, box=None):
    """box: この大きさに収まるまで縮小する。None なら元の画像のまま。"""
    from PIL import Image
    book = open_pages(path, kind)
    try:
        data = book.read(name)
    finally:
        book.close()
    size = len(data)
    with Image.open(io.BytesIO(data)) as im:
        info = {'width': im.width, 'height': im.height, 'format': im.format, 'bytes': size}
        if box:
            data = _small_jpeg(im, box)
        elif im.format not in ('JPEG', 'PNG', 'WEBP', 'GIF', 'BMP') or im.mode == 'CMYK':      # 画面側で読めない形式
            out = io.BytesIO()
            im.convert('RGB').save(out, 'PNG', compress_level=1)
            data = out.getvalue()
    return {**info, 'data': base64.b64encode(data).decode('ascii')}


def _small_jpeg(im, box):
    from PIL import Image
    im.draft('RGB', (box[0] * 2, box[1] * 2))
    im = im.convert('RGB')
    im.thumbnail(box, Image.Resampling.BOX)
    out = io.BytesIO()
    im.save(out, 'JPEG', quality=85)
    return out.getvalue()


def preview_cover(path, kind, name, position):
    """この画像を表紙に選んだときの仕上がり。"""
    book = open_pages(path, kind)
    try:
        im = load_image(book.read(name))
    finally:
        book.close()
    im, front, _ = cut_cover(im, position)
    return {'data': base64.b64encode(_small_jpeg(im.crop(front) if front else im, THUMB_BOX)).decode('ascii')}


def page_signature(data):
    """絵の特徴。余白・大きさ・明るさの違いに左右されにくい、粗い濃淡。ほぼ無地なら None。"""
    from PIL import Image
    with Image.open(io.BytesIO(data)) as im:
        im.draft('L', (200, 300))
        im = trim_margin(im.convert('L')).resize((24, 32), Image.Resampling.BOX)
    values = list(im.tobytes())
    mean = sum(values) / len(values)
    values = [v - mean for v in values]
    norm = sum(v * v for v in values) ** 0.5
    return [v / norm for v in values] if norm > 24 * 32 * 0.25 else None


def find_shift(left, right, samples, shift=0, reach=(2, 5, 12)):
    """left の samples 枚目と同じ絵が、right では何枚ずれているか。見つからなければ None。

    版によって広告や表紙の枚数が違い、枚数だけでは同じページにならないため、絵を比べて決める。
    """
    books = [open_pages(b['path'], b['kind']) for b in (left, right)]
    try:
        names = [page_names(b) for b in books]
        known = [{}, {}]

        def signatures(side, indexes):
            todo = [i for i in indexes if 0 <= i < len(names[side]) and i not in known[side]]
            book = books[side]
            many = book.read_many([names[side][i] for i in todo]) if isinstance(book, (LibarchiveBook, PartBook)) and todo else None
            for i in todo:
                try:
                    known[side][i] = page_signature(many[names[side][i]] if many is not None else book.read(names[side][i]))
                except Exception:
                    known[side][i] = None       # 読めないページは飛ばす
            return {i: known[side][i] for i in indexes if known[side].get(i)}

        def best(sample, around, width):
            a = signatures(0, [sample]).get(sample)
            if not a:
                return None
            found = signatures(1, range(sample + around - width, sample + around + width + 1))
            scores = sorted(((sum(x * y for x, y in zip(a, b)), i - sample) for i, b in found.items()), reverse=True)
            if not scores or scores[0][0] < 0.75 or (len(scores) > 1 and scores[0][0] - scores[1][0] < 0.08):
                return None
            return scores[0][1]

        votes = []
        for sample in samples:
            # 1つ見つかったら、残りはその近くだけを調べる
            # 最初は近くから順に広げて探す。調べたページの特徴は覚えているので二度読まない
            tries = [(votes[0], 2)] if votes else [(shift, width) for width in reach]
            vote = next((v for v in (best(sample, *t) for t in tries) if v is not None), None)
            if vote is not None:
                votes.append(vote)
        return max(votes, key=votes.count, default=None)
    finally:
        for b in books:
            b.close()


class _Gone(BaseException):
    """結果を受け取る本棚が、もういない。処理の途中でも止めるため、Exception にはしない。"""


def _reply(message):
    try:
        sys.stdout.buffer.write((json.dumps(message) + '\n').encode('ascii'))
        sys.stdout.buffer.flush()
    except OSError:
        raise _Gone


def worker_main():
    try:
        _work()
    except _Gone:
        os._exit(0)     # 本棚が強制終了された。ふつうに終わると、送り残しをもう一度送ろうとしてエラーの窓が出る


def _work():
    """1行1件の JSON を受け取り、結果を1行で返す。標準入力が閉じたら終わる。"""
    source = io.TextIOWrapper(sys.stdin.buffer, encoding='utf-8')
    for line in source:
        job = json.loads(line)
        info = {}
        try:
            if job.get('do') == 'contents':
                import extract
                info = extract.contents(job['path'])
            elif job.get('do') in ('extract', 'differs'):
                import extract
                size = [0, time.monotonic()]

                def progress(n):
                    size[0] += n
                    if time.monotonic() - size[1] > 0.1:        # 細かく知らせると、そのぶん遅くなる
                        _reply({'progress': size[0]})
                        size[:] = 0, time.monotonic()
                info = {'files': extract.unpack(job['path'], job['out'], progress, job.get('only', ()))} if job['do'] == 'extract' else \
                    {'why': extract.differs(job['path'], job['folder'], progress)}
            elif job.get('do') == 'inside':
                info = {'volumes': look_inside(job['path'])}
            elif job.get('do') == 'measure':
                info = measure(job['path'], job['kind'])
            elif job.get('do') == 'pages':
                info = list_pages(job['path'], job['kind'])
            elif job.get('do') == 'page':
                info = read_page(job['path'], job['kind'], job['name'], job.get('box'))
            elif job.get('do') == 'preview':
                info = preview_cover(job['path'], job['kind'], job['name'], job['position'])
            elif job.get('do') == 'match':
                info = {'shift': find_shift(job['left'], job['right'], job['samples'], job['shift'])}
            else:
                create_cover(job['path'], job['kind'], job['out'], job.get('position'), info, job.get('image'))
            reply = {'ok': True}
        except CoverError as e:
            reply = {'ok': False, 'error': str(e)}
        except PermissionError:
            reply = {'ok': False, 'error': 'ファイルを開く権限がないか、使用中です'}
        except OSError as e:
            reply = {'ok': False, 'error': 'ファイルを読めません (%s)' % (e.strerror or e)}
        except Exception as e:
            reply = {'ok': False, 'error': '読み込みエラー (%s)' % type(e).__name__}
        _reply({**info, **reply})
