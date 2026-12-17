"""小説(本文が文字の epub)を、縦書きのページの PDF に変換する。漫画用のビューワーでも読めるようにするため。

epub の中身から、文字・ふりがな・挿絵と、傍点などの飾りだけを取り出して1つの html に組み直し、
Windows に入っている Edge (なければ Chrome) の印刷機能で PDF にする。元の epub は読むだけ。
"""
import hashlib
import html
import os
import posixpath
import re
import shutil
import subprocess
import tempfile
import time
import zipfile
from html.parser import HTMLParser
from io import BytesIO
from urllib.parse import unquote
from xml.etree import ElementTree

LAYOUT = 1              # 組み方を変えたら増やす。前の版で作った PDF は使わなくなる
MIN_TEXT = 3000         # 長い章から5つの文字数の合計。漫画の epub は数百字しかない
TIMEOUT = 180
PREFIX = 'MangaShelf_novel_'
KEEP = 1 << 30          # 変換した PDF を残す合計の大きさ
PAGE_EXTS = ('.xhtml', '.html', '.htm')
IMAGE_EXTS = ('.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp')

STYLE = '''
@page { size: 148mm 210mm; margin: 15mm 12mm 14mm;
        @bottom-center { content: counter(page); font: 7.5pt "Yu Mincho", serif; color: #777;
                          writing-mode: horizontal-tb; } }
@page picture { margin: 0; @bottom-center { content: none; } }
html { writing-mode: %s; font-family: "Yu Mincho", "BIZ UDMincho", "MS Mincho", serif; font-size: %.1fpt;
       line-height: 1.75; line-break: strict; overflow-wrap: anywhere; }
body, p, div, h1, h2, h3, h4, h5, h6, blockquote, ul, ol, dl, dd { margin: 0; padding: 0; }
ul, ol { list-style: none; }
h1, h2, h3, h4, h5, h6 { font-size: 1.25em; }
rt { font-size: .5em; }
section { break-after: page; }
section:last-child { break-after: auto; }
section.picture { page: picture; width: 147mm; height: 209mm; margin: 0 auto; overflow: hidden; }
section.picture img { width: 100%%; height: 100%%; object-fit: contain; }
img.inside { display: block; margin: auto; max-width: 122mm; max-height: 178mm; }
img.letter { width: 1em; height: 1em; object-fit: contain; vertical-align: middle; }
'''


class NovelError(Exception):
    pass


def _local(tag):
    return tag.rsplit('}', 1)[-1] if isinstance(tag, str) else ''


def _join(base, href):
    return posixpath.normpath(posixpath.join(posixpath.dirname(base), unquote(href.split('#')[0])))


def _text(raw):
    return raw.decode('utf-16' if raw[:2] in (b'\xff\xfe', b'\xfe\xff') else 'utf-8-sig', 'replace')


def is_novel(path):
    """本文が文字の epub か。長い章だけを見るので、漫画の epub でもすぐ終わる。"""
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            if 'META-INF/encryption.xml' in names:
                # 書体だけを保護した本は読める。本文まで保護された本は変換できない
                lock = _text(z.read('META-INF/encryption.xml')).lower()
                if not re.search(r'cipherreference', lock) or re.search(r'uri="[^"]*\.x?html?"', lock):
                    return False
            pages = sorted((i for i in z.infolist() if i.filename.lower().endswith(PAGE_EXTS)),
                           key=lambda i: -i.file_size)[:5]
            count = 0
            for i in pages:
                body = re.sub(r'<head\b.*?</head>|<(script|style|rt)\b.*?</\1>|<[^>]+>|\s', '', _text(z.read(i)), flags=re.S | re.I)
                count += len(body)
            return count >= MIN_TEXT
    except (OSError, ValueError, RuntimeError, NotImplementedError, zipfile.BadZipFile, zipfile.zlib.error):
        return False


# ---- 組み直し ---------------------------------------------------------

_VALUE = {
    'text-combine-upright': r'all|digits( \d)?', 'text-orientation': r'mixed|upright|sideways',
    'text-emphasis-style': r'[a-z ]+|[\'"].[\'"]', 'font-weight': r'bold|normal|\d00', 'font-style': r'italic|normal|oblique',
    'text-align': r'left|right|center|start|end|justify', 'text-decoration': r'underline|line-through|overline|none',
    'text-indent': r'-?[\d.]+em|0', 'margin-top': r'\d?(\.?\d+)em', 'margin-bottom': r'\d?(\.?\d+)em',
    'margin-left': r'\d?(\.?\d+)em', 'margin-right': r'\d?(\.?\d+)em',
    'padding-top': r'\d?(\.?\d+)em', 'padding-bottom': r'\d?(\.?\d+)em',
    'font-size': r'[0-3]?(\.\d+)?em|[1-3]?\d\d%'}


def pick_styles(css, vertical):
    """本に付いている飾りの指定のうち、読むのに要るもの(傍点・縦中横・字下げなど)だけを {class: 指定} で返す。"""
    found = {}
    css = re.sub(r'/\*.*?\*/', '', css, flags=re.S)
    for selectors, body in re.findall(r'([^{}]+)\{([^{}]*)\}', css):
        rules = []
        for name, value in re.findall(r'([\w-]+)\s*:\s*([^;]+)', body):
            name = re.sub(r'^-(epub|webkit|ms|moz)-', '', name.lower())
            value = value.replace('!important', '').strip().lower()
            if name == 'text-combine':
                name, value = 'text-combine-upright', 'none' if value == 'none' else 'all'
            if name == 'font-family' and re.search(r'sans|gothic|ゴシック', value):
                rules.append('font-family:"Yu Gothic","BIZ UDGothic",sans-serif')
            elif name in _VALUE and re.fullmatch(_VALUE[name], value):
                rules.append('%s:%s' % (name, value))
        if not rules:
            continue
        for selector in selectors.split(','):
            *outer, last = selector.split() or ['']
            m = re.fullmatch(r'[a-z\d]*\.([\w-]+)', last)
            if m and all(o in ('html', 'body', '.vrtl' if vertical else '.hltr') for o in outer):
                found.setdefault(m.group(1), []).extend(rules)
    return {k: ';'.join(dict.fromkeys(v)) for k, v in found.items()}


class _Body(HTMLParser):
    """本文のうち、決めた種類のタグだけを写す。プログラムや外部への参照は残らない。"""
    KEEP = {'p', 'div', 'span', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ruby', 'rb', 'rt', 'em', 'strong', 'b', 'i', 'u', 's',
            'sub', 'sup', 'small', 'blockquote', 'ul', 'ol', 'li', 'dl', 'dt', 'dd', 'table', 'tr', 'td', 'th',
            'section', 'article', 'aside', 'figure', 'figcaption'}
    RENAME = {'section': 'div', 'article': 'div', 'aside': 'div', 'figure': 'div', 'figcaption': 'div'}
    SKIP = {'head', 'script', 'style', 'title', 'rp', 'nav', 'iframe', 'object', 'audio', 'video'}

    def __init__(self, styles, image):
        super().__init__(convert_charrefs=True)
        self.styles, self.image = styles, image
        self.out, self.open, self.skip, self.letters, self.pictures = [], [], [], 0, []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if self.skip or tag in self.SKIP:
            if tag in self.SKIP:
                self.skip.append(tag)
            return
        if tag in ('img', 'image'):
            ref = attrs.get('src') or attrs.get('xlink:href') or attrs.get('href')
            found = self.image(ref, (attrs.get('class') or '').split()) if ref else None
            if found:
                name, small = found
                if not small:
                    self.pictures.append(name)
                self.out.append('<img class="%s" src="%s">' % ('letter' if small else 'inside', name))
        elif tag in ('br', 'hr'):
            self.out.append('<%s>' % tag)
        elif tag in self.KEEP:
            style = ';'.join(self.styles[c] for c in (attrs.get('class') or '').split() if c in self.styles)
            name = self.RENAME.get(tag, tag)
            self.out.append('<%s%s>' % (name, ' style="%s"' % html.escape(style) if style else ''))
            self.open.append(tag)

    def handle_startendtag(self, tag, attrs):
        if tag not in self.SKIP:
            self.handle_starttag(tag, attrs)
            if tag in self.KEEP and not self.skip:
                self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.skip:
            if tag == self.skip[-1]:
                self.skip.pop()
        elif tag in self.open:
            while True:
                last = self.open.pop()
                self.out.append('</%s>' % self.RENAME.get(last, last))
                if last == tag:
                    break

    def handle_data(self, data):
        if not self.skip:
            self.letters += len(data.strip())
            self.out.append(html.escape(data))

    def result(self):
        self.close()
        return ''.join(self.out) + ''.join('</%s>' % self.RENAME.get(t, t) for t in reversed(self.open))


def build_html(path, folder, size):
    """epub を folder の book.html と画像に組み直す。"""
    from PIL import Image
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        container = ElementTree.fromstring(z.read('META-INF/container.xml'))
        opf = next(e.get('full-path') for e in container.iter() if _local(e.tag) == 'rootfile')
        items, spine, rtl = {}, [], False
        for e in ElementTree.fromstring(z.read(opf)).iter():
            tag = _local(e.tag)
            if tag == 'item' and e.get('href'):
                items[e.get('id')] = _join(opf, e.get('href'))
            elif tag == 'itemref':
                spine.append(e.get('idref'))
            elif tag == 'spine':
                rtl = e.get('page-progression-direction') == 'rtl'
        css = '\n'.join(_text(z.read(n)) for n in z.namelist() if n.lower().endswith('.css'))
        vertical = rtl or bool(re.search(r'writing-mode\s*:\s*vertical-rl', css))
        styles, images = pick_styles(css, vertical), {}

        def take(page, ref, classes):
            """画像を取り出し、(ファイル名, 外字などの1文字ぶんの画像か) を返す。"""
            name = _join(page, ref)
            if name not in names or not name.lower().endswith(IMAGE_EXTS):
                return None
            if name not in images:
                data = z.read(name)
                try:
                    with Image.open(BytesIO(data)) as im:
                        side = max(im.size)
                except Exception:       # 壊れた画像は飛ばし、本文は読めるようにする
                    return None
                saved = '%d%s' % (len(images) + 1, posixpath.splitext(name)[1].lower())
                with open(os.path.join(folder, saved), 'wb') as f:
                    f.write(data)
                images[name] = saved, side
            saved, side = images[name]
            return saved, any('gaiji' in c for c in classes) or side <= 128

        parts = []
        for page in (items.get(i) for i in spine):
            if page not in names:
                continue
            if page.lower().endswith(IMAGE_EXTS):
                found = take(page, posixpath.basename(page), ())
                parts += ['<section class="picture"><img src="%s"></section>' % found[0]] if found else []
                continue
            body = _Body(styles, lambda ref, classes: take(page, ref, classes))
            body.feed(_text(z.read(page)))
            text = body.result()
            if body.letters < 5 and body.pictures:      # 挿絵だけのページは、余白なしで大きく出す
                parts += ['<section class="picture"><img src="%s"></section>' % name for name in body.pictures]
            elif body.letters or body.pictures:
                parts.append('<section>%s</section>' % text)
    if not parts:
        raise NovelError('本文が見つかりません')
    target = os.path.join(folder, 'book.html')
    with open(target, 'w', encoding='utf-8') as f:
        f.write('<!doctype html><html lang="ja"><meta charset="utf-8"><title>%s</title><style>%s</style><body>%s</body></html>' % (
            html.escape(os.path.splitext(os.path.basename(path))[0]),
            STYLE % ('vertical-rl' if vertical else 'horizontal-tb', size / 10), ''.join(parts)))
    return target


# ---- PDF にする -------------------------------------------------------

def find_browser():
    for app in (r'Microsoft\Edge\Application\msedge.exe', r'Google\Chrome\Application\chrome.exe'):
        for base in ('ProgramFiles(x86)', 'ProgramFiles', 'LOCALAPPDATA'):
            path = os.path.join(os.environ.get(base, ''), app)
            if os.path.isabs(path) and os.path.isfile(path):
                return path
    return None


def _finished(path):
    try:
        with open(path, 'rb') as f:
            f.seek(max(0, os.path.getsize(path) - 64))
            return b'%%EOF' in f.read()
    except OSError:
        return False


def print_pdf(source, target, work, stopped=lambda: False):
    browser = find_browser()
    if not browser:
        raise NovelError('変換に使う Microsoft Edge が見つかりません')
    # 普段使いの Edge とは別の設定で、画面を出さずに動かす
    process = subprocess.Popen(
        [browser, '--headless', '--disable-gpu', '--no-first-run', '--no-default-browser-check', '--disable-extensions',
         '--disable-sync', '--user-data-dir=' + os.path.join(work, 'profile'), '--no-pdf-header-footer',
         '--print-to-pdf=' + target, 'file:///' + source.replace('\\', '/')],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    # 起動した msedge.exe は先に終わることがあるので、PDF が書き終わるのを待つ
    end = time.monotonic() + TIMEOUT
    while not _finished(target):
        if stopped() or time.monotonic() > end:
            if process.poll() is None:
                process.kill()
            raise NovelError('時間内に変換が終わりませんでした')
        time.sleep(0.1)
    try:
        process.wait(5)
    except subprocess.TimeoutExpired:
        process.kill()


def _remove(folder):
    for _ in range(20):     # Edge が閉じるまで、少しの間つかんでいる
        shutil.rmtree(folder, ignore_errors=True)
        if not os.path.exists(folder):
            return
        time.sleep(0.25)


def pdf_path(store, path, size):
    """変換した PDF の置き場所。epub か文字の大きさが変われば、別の場所になる。"""
    st = os.stat(path)
    key = '|'.join(map(str, (os.path.normcase(path), st.st_size, st.st_mtime_ns, size, LAYOUT)))
    name = os.path.splitext(os.path.basename(path))[0]
    return os.path.join(store, hashlib.sha1(key.encode('utf-8', 'surrogatepass')).hexdigest()[:16], name + '.pdf')


def cached(store, path, size):
    """変換済みの PDF。なければ None。"""
    target = pdf_path(store, path, size)
    if not os.path.isfile(target):
        return None
    try:
        os.utime(os.path.dirname(target))       # 最近読んだ本を残すための印
    except OSError:
        pass
    return target


def convert(store, path, size, stopped=lambda: False):
    """小説を PDF にして、その場所を返す。"""
    target = pdf_path(store, path, size)
    for e in os.scandir(tempfile.gettempdir()):      # 変換の途中でパソコンの電源が切れたときなどの残り
        if e.name.startswith(PREFIX) and time.time() - e.stat().st_mtime > 3600:
            shutil.rmtree(e.path, ignore_errors=True)
    work = tempfile.mkdtemp(prefix=PREFIX)
    try:
        made = os.path.join(work, 'book.pdf')
        print_pdf(build_html(path, work, size), made, work, stopped)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copyfile(made, target + '.tmp')
        os.replace(target + '.tmp', target)
    finally:
        _remove(work)
    tidy(store, os.path.dirname(target))
    return target


def tidy(store, keep):
    """残す大きさを超えたら、長く読んでいない本の PDF から消す。"""
    folders = [e.path for e in os.scandir(store) if e.is_dir()]
    total = 0
    for folder in sorted(folders, key=lambda f: (f == keep, os.path.getmtime(f)), reverse=True):
        total += sum(e.stat().st_size for e in os.scandir(folder))
        if total > KEEP and folder != keep:
            shutil.rmtree(folder, ignore_errors=True)
