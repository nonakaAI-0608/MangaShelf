"""ウィキペディア日本語版の「書誌情報」から、各巻の発売日を読む (画面に依存しない)。

送るのは作品名だけ。記事の書き方は、番号つきの箇条書きと表の2通りが多いので、その2つを読む。
結果は biblio.read() と同じ形の記録にして、版の分け方などは biblio.editions() に任せる。
"""
import html
import json
import re
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

import biblio

URL = 'https://ja.wikipedia.org/w/api.php?'
CREDIT = 'Wikipedia 日本語版の記事の「書誌情報」から読み取っています (CC BY-SA 4.0)。だれでも編集できるため、誤りが含まれることがあります。'
KINDS = '', ' (漫画)', ' (小説)', ' (ライトノベル)', ' (曖昧さ回避)'
_kept = {}


def search(title):
    """(記録の一覧, 読んだ記事の名前)。書誌の載っている記事がなければ ([], [])。同じ検索は結果を使い回す。"""
    title = re.sub(r'[|#<>\[\]{}]', ' ', title).strip()
    if title not in _kept:
        short = re.sub(r'\s*[(（][^()（）]*[)）]$', '', title)      # 「作品(原作)」
        names = dict.fromkeys(t + k for t in dict.fromkeys(filter(None, (title, short))) for k in KINDS)
        found = _articles(titles='|'.join(names), redirects=1)
        if not any(records for _, records in found):        # 記号の違いなどで、記事の名前が合わないとき
            want = biblio.plain(short or title)
            found = [(name, records) for name, records in
                     _articles(generator='search', gsrsearch=short or title, gsrlimit=5, gsrnamespace=0)
                     if any(t and (t in want or want in t) for t in [biblio.plain(re.sub(r'\s*\([^()]*\)$', '', name))] +
                            [biblio.plain(r['title']) for r in records])]
        found = [(name, records) for name, records in found if records]
        _kept[title] = [r for _, records in found for r in records], [name for name, _ in found]
    records, articles = _kept[title]
    return list(records), list(articles)


def _articles(**query):
    """[(記事の名前, 記録の一覧), ...]"""
    data = _ask({'action': 'query', 'format': 'json', 'formatversion': 2, 'prop': 'revisions', 'rvprop': 'content', 'rvslots': 'main', **query})
    try:
        pages = [p for p in data.get('query', {}).get('pages', ()) if p.get('revisions')]
        return [(p['title'], read(p['revisions'][0]['slots']['main']['content'], p['title'])) for p in sorted(pages, key=lambda p: p.get('index', 0))]
    except (KeyError, TypeError, AttributeError):
        raise biblio.BiblioError('Wikipedia の返事を読めませんでした。しばらく待ってから、もう一度お試しください。')


def _ask(query):
    try:
        request = urllib.request.Request(URL + urllib.parse.urlencode(query), headers={'User-Agent': 'MangaShelf (desktop bookshelf app)'})
        with urllib.request.urlopen(request, timeout=30) as reply:
            return json.loads(reply.read(20 * 2 ** 20))
    except urllib.error.HTTPError as e:
        raise biblio.BiblioError('Wikipedia が混み合っているか、エラーを返しました。しばらく待ってから、もう一度お試しください。(%d)' % e.code)
    except (OSError, ValueError) as e:
        raise biblio.BiblioError('Wikipedia につながりませんでした。しばらく待ってから、もう一度お試しください。(%s)' % e)


# ---- 記事を読む -------------------------------------------------------

def plain_text(text):
    """記事の書式を除く。"""
    text = re.sub(r'<!--.*?-->', '', text, flags=re.S)
    text = re.sub(r'<ref[^<>]*/>|<ref\b.*?</ref\s*>', '', text, flags=re.S | re.I)
    text = re.sub(r'\{\{\s*(?:ruby|ルビ|読み仮名|lang|nowrap)\s*\|(?:\s*[a-z]{2}\s*\|)?([^|{}]*)[^{}]*\}\}', r'\1', text, flags=re.I)
    for _ in range(4):          # 入れ子の内側から
        text, n = re.subn(r'\{\{[^{}]*\}\}', '', text)
        if not n:
            break
    text = re.sub(r'\[\[(?:[^\[\]|]*\|)?([^\[\]|]*)\]\]', r'\1', text)
    text = re.sub(r"<br\s*/?>", ' ', text, flags=re.I)
    text = re.sub(r"'{2,}|</?(?:small|span|div|nowiki|u|b|i|s|sup|sub|ruby|rb|rt|rp)\b[^<>]*>", '', text, flags=re.I)
    return html.unescape(text)


_DAY = r'(\d{1,2})月(?:\s*(\d{1,2})日)?'
_SOLD = re.compile(r'(?:((?:19|20)\d\d)年\s*)?' + _DAY + r'\s*(?:頃|ごろ)?\s*発売')
_DATE = re.compile(r'((?:19|20)\d\d)年(?:\s*' + _DAY + ')?')


def date_of(text):
    """発売日。「2004年4月7日第1刷発行（4月2日発売）」は、発売のほうにする。"""
    text = unicodedata.normalize('NFKC', text)
    first, sold = _DATE.search(text), _SOLD.search(text)
    if sold and (sold[1] or first):
        year, month = int(sold[1] or first[1]), int(sold[2])
        if not sold[1] and first[2] and month > int(first[2]):      # 1月の奥付で、12月に発売
            year -= 1
        return _join(year, sold[2], sold[3])
    return _join(*first.groups()) if first else ''


def _join(year, month, day):
    return '-'.join([str(year)] + ['%02d' % int(x) for x in (month, day) if x])


def _people(text):
    def helper(m):          # 「のん（イラスト）」「のん（キャラクター原案）」は作者に入れない
        return '' if re.search('イラスト|キャラクター|デザイン|表紙|挿絵', m[1]) and not re.search('著|作画|漫画|原作', m[1]) else m[0]
    text = re.sub(r'[^・、／/&＆,（）()]+[（(]([^（）()]*)[）)]', helper, text)
    text = re.sub(r'（[^（）]*）|\([^()]*\)', '', text)
    text = re.sub(r'・(?=[A-Za-zＡ-Ｚａ-ｚ][.．]?・)|(?<=・[A-Za-zＡ-Ｚａ-ｚ])・', '\0', text)       # 「藤子・F・不二雄」は1人
    names = [re.sub(r'^.*?[:：]', '', n).strip(' *#;:　') for n in re.split(r'[・、／/&＆,]|\s+\+\s+', text)]
    return [re.sub(r'\s', '', n).replace('\0', '・') for n in names if n and len(n) <= 20][:4]


def _heading(text):
    """「作者 『作品』 出版社〈レーベル〉、全10巻」→ 記録のもと。本の見出しでなければ None"""
    label = re.search(r'〈([^〈〉]+)〉', text)
    title = re.search(r'『([^『』]+)』', text)
    count = re.search(r'(?:全|既刊)\s*\d+\s*[巻集冊]', text)
    if not label and not (title and count):
        return None
    author = text[:title.start() if title else label.start()]
    maker = ''
    if not title and '、' in author:       # 「作者、出版社〈レーベル〉」。題名は各巻の行にある
        author, maker = author.rsplit('、', 1)
    after = text[title.end() if title and (not label or title.end() <= label.start()) else 0:label.start() if label else count.start()]
    publisher = re.split('→', re.sub(r'（[^（）]*）|\([^()]*\)', '', after if title else maker))[-1].strip(' 、,，　')
    return {'title': unicodedata.normalize('NFKC', title[1]).strip() if title else '', 'sub': '', 'label': label[1].strip() if label else '',
            'publisher': publisher if len(publisher) <= 30 else '', 'authors': _people(author)}


def _blank(title):
    return {'title': title, 'sub': '', 'label': '', 'publisher': '', 'authors': []}


def _entry(head, text, number):
    """1冊分の記録。text に『作品2』とあれば、その題名と巻数を使う。"""
    own = re.search(r'『([^『』]+)』', text)
    title, volume = head['title'], number
    if own and number is None:
        title, volume = unicodedata.normalize('NFKC', own[1]).strip(), ''
        tail = re.match(r'^(.*?[^\d.\s(第])\s*[(第]?(\d+(?:\.\d+)?)\s*[)巻集]?$', title)
        if tail and biblio.plain(tail[1]).startswith(biblio.plain(head['title'])):
            title, volume = tail[1].strip(), tail[2]
    return {**head, 'title': title, 'volume': biblio.volume_label(volume) if volume else '', 'date': date_of(text)}


def read(source, name=''):
    """記事の中の本の記録の一覧。source: 記事の書式つきの本文 / name: 記事の名前。題名の書かれていない表に使う"""
    result, head, marks, number, table, sections = [], None, '', 0, None, {}
    name = re.sub(r'\s*\([^()]*\)$', '', name)
    for line in plain_text(source).split('\n'):
        line = line.strip()
        if table is not None:
            table.append(line)
            if line.startswith('|}'):
                books = any(re.search('書誌|単行本|既刊|書籍|コミックス', s) for s in sections.values())
                result += _table(table, head or (_blank(name) if name and books else None))
                table = None
            continue
        if line.startswith('{|'):
            table = []
            continue
        found = re.match(r'([*#:;]+)\s*(.*)', line)
        if not found:
            section = re.fullmatch(r'(=+)\s*(.*?)\s*=+', line)
            if section:                     # 次の節
                sections = {**{k: v for k, v in sections.items() if k < len(section[1])}, len(section[1]): section[2]}
                head, marks = None, ''
            continue
        level, text = found.groups()
        if head and marks and len(level) == len(marks) + 1 and level.startswith(marks):
            if level.endswith('#'):
                value = re.match(r'<li\s+value\s*=\s*"?(\d+)', text)
                number = int(value[1]) if value else number + 1
                result.append(_entry(head, text, str(number)))
                continue
            if level.endswith('*') and '『' in text and date_of(text):
                result.append(_entry(head, text, None))
                continue
        if head and marks and len(level) > len(marks) + 1 and level.startswith(marks):
            continue                        # 限定版などの補足
        new = _heading(text)
        if new and not (new['title'] == '' and head):
            head, marks, number = new, level, 0
        elif len(level) <= len(marks):
            marks = ''                      # 見出しではない行。後ろの表のために head は残す
    return [r for r in result if r['title'] and (r['date'] or r['volume'])]


def _cells(row):
    """表の1行を、書式を除いた文字の一覧にする。"""
    result = []
    for line in row:
        if line[:1] in '|!' and line:
            for cell in re.split(r'\|\||!!', line[1:]):
                result.append(re.sub(r'^[^|『』〈〉]*=[^|]*\|(?!\|)', '', cell).strip())
        elif result:
            result[-1] += ' ' + line
    return result


def _table(lines, head):
    """表の記録。「巻数」「発売日」の欄がある表だけを読む。"""
    rows, now, caption = [], [], ''
    for line in lines:
        if line.startswith('|+'):
            caption = line[2:]
        elif line.startswith(('|-', '|}')):
            rows.append(_cells(now))
            now = []
        else:
            now.append(line)
    head = _heading(caption) or head
    if not head or not any(re.search('発売|発行|発刊|日付|刊行', c) for row in rows[:3] for c in row) or \
            any(re.search('収録話|規格品番|品番', c) for row in rows[:3] for c in row):      # DVD などの表
        return []
    result, seen = [], set()
    for row in rows:
        title = next((re.search(r'『([^『』]+)』', c) for c in row if '『' in c), None)
        if title and len(row) == 1:         # 途中で題名が変わる表の区切り
            head, seen = {**head, 'title': unicodedata.normalize('NFKC', title[1]).strip()}, set()
            continue
        volume = next((m[1] for c in row[:2] for m in [re.fullmatch(r'第?\s*(\d+(?:\.\d+)?|[上中下前後])\s*[巻集]?', unicodedata.normalize('NFKC', c))] if m), None)
        date = next((d for d in (date_of(c) for c in row if len(c) < 120) if d), '')
        if volume and date and volume not in seen:
            seen.add(volume)
            result.append({**head, 'volume': biblio.volume_label(volume), 'date': date})
    return result
