"""作者・発売日などの書誌を、国立国会図書館サーチの API で調べる (画面に依存しない)。

紙の本と電子書籍に分けて検索する。
送るのは題名と作者名だけ。同時に何度も呼ばない決まりなので、必ず1つずつ、間をあけて問い合わせる。
"""
import os
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter

from library import parse_volume

URL = 'https://ndlsearch.ndl.go.jp/api/sru?'
CREDIT = ('書誌は国立国会図書館サーチの API から取得しています。国立国会図書館蔵書 (国立国会図書館、CC BY 4.0) と'
          '出版情報登録センター (JPRO) のデータを含みます。')
# 紙の本は、国会図書館の蔵書 (昔の本もある) と、出版社が登録した情報 (出たばかりの本もある) の両方
BOOKS, ONLINE = 'dpid any "iss-ndl-opac jpro-book"', 'dpid="jpro-online"'
PAGE, LIMIT = 500, 1000         # 1回に受け取る件数と、全部で受け取る件数
INTERVAL, RETRY = 2.0, (4.0, 8.0, 15.0)     # 問い合わせの間隔と、混み合っていたときに待つ時間 (秒)。この回数だけ頼み直す
KEEP = 20                       # 覚えておく検索結果の数。アプリを閉じるまで
_lock, _last, _kept = threading.Lock(), [0.0], {}


class BiblioError(Exception):
    """調べられなかった理由。"""


class _Busy(BiblioError):
    pass


# ---- 問い合わせ -------------------------------------------------------

def _get(query, start):
    for wait in RETRY:
        try:
            return _ask(query, start)
        except _Busy:               # すぐに断られるので、間を延ばしながら頼み直す
            time.sleep(wait)
    return _ask(query, start)


def _ask(query, start):
    with _lock:
        time.sleep(max(0, _last[0] + INTERVAL - time.monotonic()))
        try:
            request = urllib.request.Request(URL + urllib.parse.urlencode({
                'operation': 'searchRetrieve', 'version': '1.2', 'recordSchema': 'dcndl', 'recordPacking': 'xml',
                'maximumRecords': PAGE, 'startRecord': start, 'query': query}), headers={'User-Agent': 'MangaShelf'})
            with urllib.request.urlopen(request, timeout=60) as reply:
                return reply.read(40 * 2 ** 20)
        except urllib.error.HTTPError as e:
            if e.code in (429, 503):
                raise _Busy('国立国会図書館サーチが混み合っています。しばらく待ってから、もう一度お試しください。')
            raise BiblioError('国立国会図書館サーチがエラーを返しました。(%d)' % e.code)
        except OSError as e:        # つながらない・時間切れ
            raise BiblioError('国立国会図書館サーチにつながりませんでした。しばらく待ってから、もう一度お試しください。(%s)' % e)
        finally:
            _last[0] = time.monotonic()


def search(title, author='', digital=False, progress=lambda done, total, records: None, stopped=lambda: False):
    """(記録の一覧, 全部の件数)。多すぎるときは LIMIT 件まで。同じ検索は、アプリを閉じるまで結果を使い回す。"""
    def quoted(text):
        return '"%s"' % re.sub(r'["\\]', ' ', text).strip()
    query = 'title=%s' % quoted(title) + (' AND creator=%s' % quoted(author) if author.strip() else '') + \
        ' AND ' + (ONLINE if digital else BOOKS)
    if query in _kept:
        records, total = _kept[query]
        progress(total, total, list(records))
        return list(records), total
    records, total, start = [], 1, 1
    while start <= min(total, LIMIT) and not stopped():
        total, found = read(_get(query, start))
        records += found
        start += PAGE
        progress(min(start - 1, total), total, list(records))
    if start > min(total, LIMIT):
        while len(_kept) >= KEEP:
            _kept.pop(next(iter(_kept)))
        _kept[query] = list(records), total
    return records, total


def head_of(title):
    """題名のはじめの部分。ふつうの文字が続くところまで。題名が全部そうなら、その半分。"""
    text = unicodedata.normalize('NFKC', title).strip()
    head = re.match(r'[0-9A-Za-zぁ-ゖァ-ヺー一-鿿々〆]*', text)[0]
    return head if 2 <= len(head) < len(text) else text[:max(2, (len(text) + 1) // 2)]


def search_more(records, title, labels, digital=False, stopped=lambda: False, names=None):
    """見つからない巻があれば、題名のはじめの部分と作者名でもう一度探し、増えた記録を返す。

    「斉木楠雄のΨ(サイ)難」のように題名の途中に読みが入っている巻は、題名の検索では出ないことがある。
    「ドラゴンボール : 完全版」は、「完全版」と書かれていない巻もあるので、その前の題名で探す。
    """
    found = editions(records, title, labels, names)
    best = next((e for e in found if e['exact']), None)
    known = {v for e in found if e is best or e['part'] for v in e['found']}       # 「SS」などの別の題名で見つかった本は探さない
    if best is None or not best['author'] or not best['found'] or known >= set(labels):
        return []
    head = best['title'] if plain(best['title']) != plain(bare(title)) else head_of(title)
    found, _ = search(head, best['author'].split('、')[0], digital, stopped=stopped)
    return [r for r in found if r not in records]


# ---- 記録を読む -------------------------------------------------------

def _name(element):
    return element.tag.rsplit('}', 1)[-1]


def _texts(parent, name, inner):
    """parent のすぐ下の name の中にある、inner の文字。inner が '' なら、その要素にじかに書かれた文字。"""
    result = []
    for e in parent:
        if _name(e) == name and bool(len(e)) == bool(inner):
            found = [x.text for x in e.iter() if _name(x) == inner] if inner else [e.text]
            result += [t.strip() for t in found if t and t.strip()]
    return result


def plain(text):
    """見比べるための形。記号と空白、全角半角、大小の違いをなくす。"""
    return re.sub(r'[\W_]', '', unicodedata.normalize('NFKC', text or '').lower())


_READING = re.compile(r'(?<=[^ぁ-ヿ\s])\s*[(（](?!(?:アニメ|コミック|カラー|フルカラー|ワイド|デラックス|ノベル|ドラマ|リメイク|セット|スペシャル)[)）])'
                      r'[ぁ-ヿ\s]+[)）]\s*')


def bare(title):
    """題名に入っている読みを除く。「斉木楠雄のΨ (サイ) 難」→「斉木楠雄のΨ難」"""
    return _READING.sub('', title)


def person(name):
    """「岩明, 均, 1960-」→「岩明均」"""
    parts = [p.strip() for p in re.split('[,，/]', name) if p.strip() and not re.match(r'\s*\d{3,4}', p)]
    if all(p.isascii() for p in parts):
        return ' '.join(reversed(parts))
    return re.sub(r'\s', '', ''.join(p for p in parts if not re.fullmatch('(漫画|作家|画家|小説|脚本)家?', p)))


def _is_reprint(text):
    """「2018.11 (第20刷)」のような、増刷の日付か。発売日ではない。"""
    return '刷' in text and not re.search(r'(?<!\d)(?:0*1|初|一)\s*刷', unicodedata.normalize('NFKC', text))


def _issued(printed, others):
    """発売日。printed: 本に書かれた日付 / others: 図書館が付けた日付。分からなければ ''

    増刷しかない本には、図書館の日付にも増刷の年が入っているので、使わない。
    """
    years = [y for t in printed if _is_reprint(t) for y in re.findall(r'(?:19|20)\d\d', unicodedata.normalize('NFKC', t))]
    date = date_of(printed + others)
    return '' if years and date[:4] == max(years) and not date_of(printed) else date


def date_of(texts):
    """'2013.08.09'・'2014.8'・'[2013]' などから、いちばん細かい日付 'YYYY-MM-DD' / 'YYYY-MM' / 'YYYY'。分からなければ ''。"""
    best = ''
    for text in texts:
        if _is_reprint(text):
            continue
        m = re.search(r'((?:19|20)\d\d)(?:\s*[.\-/年]\s*(\d{1,2})(?:\s*[.\-/月]\s*(\d{1,2}))?)?', unicodedata.normalize('NFKC', text))
        if m:
            date = m[1]
            if m[2] and 1 <= int(m[2]) <= 12:
                date += '-%02d' % int(m[2])
                if m[3] and 1 <= int(m[3]) <= 31:
                    date += '-%02d' % int(m[3])
            if len(date) > len(best):
                best = date
    return best


_TAIL = re.compile(r'^(.+?)\s*(?:\(\s*(\d+|上|中|下|前|後)\s*\)|第?\s*(\d+)\s*巻|(?:\s|(?<!\d)\.|\.\s)\s*(\d+))$')      # 「99.9」は1つの数


def volume_label(text):
    """棚の巻名 (Book.label) と同じ形の巻。巻数でなければ、書かれたまま。"""
    order, label = parse_volume(text)
    return label if order[0] < 1 else text.strip()


def _record(e):
    title = next(iter(_texts(e, 'title', 'value') + _texts(e, 'title', '')), '')
    title = re.split(r'\s=\s', title)[0]
    volume = next(iter(_texts(e, 'volume', 'value')), '')
    main, _, sub = map(str.strip, re.sub(r'\s+[:：]\s+', '\0', title, count=1).partition('\0'))
    text = unicodedata.normalize('NFKC', main)
    tail = _TAIL.match(text)
    if tail and (not volume or volume_label(volume) == volume_label(tail[2] or tail[3] or tail[4])) and \
            not (tail[4] and not volume and not _texts(e, 'seriesTitle', 'value')):
        main, volume = tail[1].strip(' .'), volume or tail[2] or tail[3] or tail[4]
    if sub and volume:      # 「完全版. 1」の巻
        head, dot, last = sub.rpartition('.')
        if plain(last) == plain(volume):
            sub = head.strip() if dot else ''
    main, sub = bare(main), bare(sub)
    label = next(iter(_texts(e, 'seriesTitle', 'value')), '')
    label = re.split(r'\s*[;；]|\s=\s|\.\s', label)[0].strip()
    names = [n for n in _texts(e, 'creator', 'name') if n != '表記典拠なし']
    if not names:
        names = [re.sub(r'\s*\[?(原作|著|作|漫画|画|編|まんが|キャラクター)\]?.*$', '', n) for n in _texts(e, 'creator', '')]
    return {'title': main, 'sub': sub, 'volume': volume_label(volume) if volume else '',
            'label': '' if plain(label) and plain(label) in plain(title) else label,
            'publisher': next(iter(_texts(e, 'publisher', 'name') + _texts(e, 'digitizedPublisher', 'name')), ''),
            'authors': list(dict.fromkeys(filter(None, map(person, names)))),
            'date': _issued(_texts(e, 'date', ''), _texts(e, 'issued', '')) or date_of(_texts(e, 'dateDigitized', ''))}


def read(data):
    """(全部の件数, 記録の一覧)"""
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise BiblioError('国立国会図書館サーチの返事を読めませんでした。しばらく待ってから、もう一度お試しください。')
    total = next((int(e.text) for e in root.iter() if _name(e) == 'numberOfRecords'), None)
    if total is None:
        if any(e.text and 'Record does not exist' in e.text for e in root.iter()):      # 1件もないとき
            return 0, []
        raise BiblioError('国立国会図書館サーチで検索できませんでした。題名を変えてお試しください。')
    # 作者などの部品にも同じ名前の要素があるので、本の情報の要素の中だけを読む
    return total, [_record(e) for e in root.iter()
                   if _name(e) == 'BibResource' and any(_name(x) == 'title' for x in e) and _is_book(e)]


def _is_book(e):
    """図書か。アニメの Blu-ray や CD、楽譜も、同じ題名で見つかる。"""
    kinds = [v for x in e if _name(x) == 'materialType' for k, v in x.attrib.items() if k.endswith('label')]
    return not kinds or '図書' in kinds


# ---- 版ごとに分ける ---------------------------------------------------

def _better(new, old):
    """同じ巻が2つあるとき、new を使うか。早いほう。同じ月なら細かいほう。"""
    if not old or not new:
        return bool(new)
    size = min(len(new), len(old))
    return new[:size] < old[:size] or new[:size] == old[:size] and len(new) > len(old)


def match(labels, volumes):
    """{棚の巻名: 発売日}。labels: 棚の巻名 / volumes: {版の巻名: 発売日}"""
    found = {n: volumes[n] for n in labels if n in volumes}
    if not found and len(set(labels)) == 1 and len(volumes) == 1:       # 1冊だけの作品。どちらかに巻数がないことがある
        only = next(iter(volumes))
        if only == '' or not re.match(r'\d', labels[0]):
            found = {labels[0]: volumes[only]}
    return found


def search_title(name):
    """棚の名前から、検索に使う題名。「(原作)」などの補足は、登録の題名にはない。"""
    return re.sub(r'\s*[(（](?:原作|漫画|小説|ラノベ|ライトノベル|コミックス?)[)）]$', '', name)


def main_title(title):
    """「作品〜副題〜」とひと続きになっている題名の、副題を除いた部分。"""
    m = re.fullmatch(r'(.*[^\s〜～~])\s*[〜～~][^〜～~]+[〜～~]\s*', title)
    return m[1] if m else title


def shelf_names(e):
    """版の題名から、棚の作品名にする候補。[題名, 副題も付けた題名]"""
    title, sub = e['title'], e['sub']
    if not sub and main_title(title) != title:
        return [main_title(title), title]
    return [title] + ([title + (' ' + sub if sub.endswith('版') else '～%s～' % sub)] if sub else [])


def file_title(path):
    """本の名前。拡張子を除く。"""
    return re.sub(r'\.(?:[A-Za-z][A-Za-z0-9]{1,3}|7z)$', '', os.path.basename(path))


def after_title(name, title):
    """本の名前の、題名より後ろ。題名が入っていなければ None。記号や全角半角の違いは気にしない。"""
    text, want = unicodedata.normalize('NFKC', name).lower(), plain(title)
    places = [i for i, c in enumerate(text) if re.match(r'[^\W_]', c)]
    start = ''.join(text[i] for i in places).find(want)
    if start < 0 or not want:
        return None
    rest = text[places[start + len(want) - 1] + 1:]
    return None if want[-1].isdigit() and re.match(r'\.?\d', rest) else rest       # 「99」は「99.9」ではない


def assign(e, others, labels, names):
    """(本ごとの発売日か None の一覧, 題名の合う本だけに絞ったか)。labels, names: 棚の本の巻名と名前

    1つの棚に「安達としまむら」と「安達としまむらSS」があるとき、SS の2巻を本編の2巻に付けない。
    others: ほかの版。同じ巻名の本が2冊あるときに、別の題名の本を除くのに使う
    """
    volumes, title = e['volumes'], e['title'] + e['sub']
    rests = [after_title(n, title) for n in names]
    part = not e['exact'] and any(r is not None for r in rests) and None in rests
    longer = [t for t in (o['title'] + o['sub'] for o in others) if plain(title) in plain(t) and plain(t) != plain(title)]
    result = [None] * len(labels)
    for i, (label, name, rest) in enumerate(zip(labels, names, rests)):
        if part:
            if rest is None:
                continue
            order, own = parse_volume(rest)
            label = own if order[0] < 1 else ''
        elif labels.count(label) > 1 and any(after_title(name, t) is not None for t in longer):
            continue
        result[i] = volumes.get(label) if label else None
    first = '1' if '1' in volumes else ''
    numbered = {label for label, date in zip(labels, result) if date is not None} if not part else set()
    for i, rest in enumerate(rests):        # 巻数のない「作品」「作品 - 作者」は1巻
        if rest is not None and result[i] is None and first in volumes and '1' not in numbered and \
                re.match(r'\s*$|\s*[\[(【]|\s+[-_]', rest) and parse_volume(rest)[0][0] == 1:
            result[i] = volumes[first]
    if all(d is None for d in result):
        only = match(labels, volumes)
        result = [only.get(label) for label in labels]
    return result, part


def _first_volume(items):
    """巻数のない記録を1巻にする。1巻だけ、題名に巻数を書かずに出ることが多い。2巻より後の日付なら別の本。"""
    volumes = _volumes(items)
    if '' not in volumes or '1' in volumes or '2' not in volumes:
        return items
    size = min(len(volumes['2']), len(volumes['']))
    if not size or volumes[''][:size] > volumes['2'][:size]:
        return items
    return [{**r, 'volume': '1'} if not r['volume'] and r['date'] == volumes[''] else r for r in items]


def continues(main, other):
    """other が、題名かレーベルの書き方だけが違う、main の続きか抜けている巻か。

    「SKET DANCE」は29巻から「スケット・ダンス」で、「グラップラー刃牙」の1巻と20巻はレーベルがローマ字で登録されている。
    別の作品や別の版と間違えないよう、巻が重ならず、発売日も巻の順に並ぶものだけにする。
    """
    same_title, same_label = (plain(main[k]) == plain(other[k]) for k in ('title', 'label'))
    if any(plain(main[k]) != plain(other[k]) for k in ('publisher', 'sub')) or not (same_title or same_label) or \
            not plain(main['label']) or not plain(other['label']) or \
            main['author'].split('、')[0] != other['author'].split('、')[0] or not main['author']:
        return False
    numbers = [int(v) for v in main['volumes'] if re.fullmatch(r'[1-9]\d*', v)]
    if not all(re.fullmatch(r'[1-9]\d*', v) for v in other['volumes']) or any(main['volumes'].get(v) for v in other['volumes']):
        return False
    if not same_title and 1 not in numbers:     # 別の作品なら、ふつうは1巻がある
        return False
    if not same_label and (len(numbers) < 2 or max(map(int, other['volumes'])) > max(numbers) + 1):   # 間が空く巻は別の版
        return False
    unknown = [v for v, d in main['volumes'].items() if not d]      # 日付の分からない巻が少しだけなら、残りで見比べる
    if len(unknown) * 4 > len(main['volumes']):
        return False
    both = {**{v: d for v, d in main['volumes'].items() if d}, **other['volumes']}
    return _in_order({int(v): d for v, d in both.items() if re.fullmatch(r'\d+', v) and v != '0'})


def _in_order(volumes):
    """{巻数: 発売日} が、巻の順に並んでいるか。"""
    dates = [volumes[v] for v in sorted(volumes)]
    return all(dates) and all(a[:min(len(a), len(b))] <= b[:min(len(a), len(b))] for a, b in zip(dates, dates[1:]))


def filled(main, other):
    """main の抜けている巻を、レーベルだけが違う other で補った {巻名: 発売日}。同じ版と言い切れなければ None

    「ゆるゆり」は1巻が前のレーベルにしかなく、4巻と11巻は今のレーベルだと後から出し直した日付になっている。
    重なる巻の日付を直すのは、main の日付だと後の巻より遅くなってしまうときだけ。出し直しの版は、全巻が順に並ぶので混ざらない。
    """
    if any(plain(main[k]) != plain(other[k]) for k in ('title', 'sub', 'publisher')) or \
            not main['author'] or main['author'].split('、')[0] != other['author'].split('、')[0] or \
            not plain(main['label']) or not plain(other['label']):
        return None
    if not all(re.fullmatch(r'[1-9]\d*', v) for v in other['volumes']):
        return None
    mine = {int(v): d for v, d in main['volumes'].items() if d and re.fullmatch(r'[1-9]\d*', v)}
    others = {int(v): d for v, d in other['volumes'].items()}
    if len(others) >= len(mine) or not others.keys() - mine.keys() or max(others) > max(mine):      # 補う巻がないか、別の版
        return None
    changed = {v for v in others.keys() & mine.keys() if _better(others[v], mine[v]) and not mine[v].startswith(others[v])}
    kept = {v: d for v, d in mine.items() if v not in changed}
    if len(kept) <= len(changed) or not all(any(v < k and mine[v] > d for k, d in kept.items()) for v in changed):
        return None
    both = {**others, **kept, **{v: others[v] for v in changed}}
    return {**main['volumes'], **{str(v): d for v, d in both.items()}} if _in_order(both) else None


def unmarked(edition, records):
    """「完全版」などの版の名前を書き忘れて登録された巻 {巻名: 発売日}。

    元の版にも同じ巻があるので、版の抜けている巻で、発売日が前後の巻の間に入るものだけにする。
    """
    result, volumes = {}, edition['volumes']
    if not edition['sub'] or not edition['author']:
        return result
    dates = {}
    for r in records:
        if not r['sub'] and r['date'] and re.fullmatch(r'[1-9]\d*', r['volume']) and not volumes.get(r['volume']) and \
                r['authors'] and r['authors'][0] == edition['author'].split('、')[0] and \
                all(plain(r[k]) == plain(edition[k]) for k in ('title', 'label', 'publisher')):
            dates.setdefault(int(r['volume']), set()).add(r['date'])
    for v, found in dates.items():
        before, after = volumes.get(str(v - 1)), volumes.get(str(v + 1))
        fit = {d for d in found if before and after and _in_order({1: before, 2: d, 3: after})}
        if len(fit) == 1:
            result[str(v)] = fit.pop()
    return result


def _volumes(records):
    """{巻名: 発売日}"""
    volumes = {}
    for r in records:
        if r['volume'] not in volumes or _better(r['date'], volumes[r['volume']]):
            volumes[r['volume']] = r['date']
    return volumes


def _whole(volumes):
    """巻数だけの巻 {巻数: 発売日}。発売日の分からない巻は除く。"""
    return {int(v): d for v, d in volumes.items() if d and re.fullmatch(r'[1-9]\d*', v)}


def scattered(edition, records):
    """作者の書き方が巻ごとに違うために分かれた、この版の記録。edition: {'title', …, 'records': その版の記録}

    「北斗の拳」は、作者が「武論尊、原哲夫」「武論尊」「原哲夫」と巻ごとに違い、一部の巻はレーベルも作者も空。
    別の版と間違えないよう、発売日が巻の順に並ぶところにだけ入れる。
    """
    volumes = _whole(edition['volumes'])
    people = {a for r in edition['records'] for a in r['authors']}
    if not edition['label'] and not edition['publisher'] or not people or len(volumes) < 2 or not _in_order(volumes):
        return []
    mine, others = {id(r) for r in edition['records']}, {}
    for r in records:
        if id(r) not in mine and r['date'] and re.fullmatch(r'[1-9]\d*', r['volume']) and int(r['volume']) not in volumes and \
                all(plain(r[k]) == plain(edition[k]) for k in ('title', 'sub', 'publisher')) and \
                plain(r['label']) in ('', plain(edition['label'])) and (not r['authors'] or people & set(r['authors'])):
            others.setdefault(int(r['volume']), []).append(r)
    result = []

    def add(v, found):
        dates = {r['date'] for r in found}
        if len(dates) == 1:
            volumes[v] = dates.pop()
            result.extend(found)
    # 同じレーベルの巻がそのまま続いているなら、後ろも足す。版の巻と重なる記録があれば、別に全巻を出し直した版
    same = {v: [r for r in found if r['label']] for v, found in others.items()}
    after = {v: found for v, found in same.items() if found and v > max(volumes) and len({r['date'] for r in found}) == 1}
    if after and _in_order({**volumes, **{v: found[0]['date'] for v, found in after.items()}}):
        for v, found in after.items():
            add(v, found)
    for v in sorted(others):
        before, later = max((n for n in volumes if n < v), default=None), min((n for n in volumes if n > v), default=None)
        if v not in volumes and before is not None and later is not None:
            add(v, [r for r in others[v] if _in_order({1: volumes[before], 2: r['date'], 3: volumes[later]})])
    return result


def undated(volumes, labels):
    """発売日の登録がない巻 [(巻名, 前の巻の発売日, 次の巻の発売日)]。labels: 棚にある巻名"""
    known = {int(v): d for v, d in volumes.items() if d and re.fullmatch(r'\d+', v)}
    result = []
    for v in dict.fromkeys(labels):
        if volumes.get(v) == '':
            n = int(v) if re.fullmatch(r'\d+', v) else None
            result.append((v, known.get(n - 1, '') if n else '', known.get(n + 1, '') if n else ''))
    return result


EDITION = 'title', 'sub', 'label', 'publisher'


def chosen(found, record, known):
    """前に選んだ版の番号。言い切れなければ None

    record: 前に選んだ版の記録か None / known: {棚の巻名: 今の発売日}。記録がないときは、発売日がほとんど同じ版を探す
    """
    if record:
        same = [i for i, e in enumerate(found) if all(plain(e[k]) == plain(record.get(k)) for k in EDITION)]
    else:
        known = {v: d for v, d in known.items() if d}
        def same_day(a, b):         # 「2013-03」と「2013-03-10」は同じ
            return bool(a and b) and (a.startswith(b) or b.startswith(a))
        equal = [sum(same_day(e['volumes'].get(v), d) for v, d in known.items()) for e in found]
        same = [i for i, n in enumerate(equal) if n > 1 and n >= len(known) * 0.8]
    return same[0] if len(same) == 1 else None


def _near(a, b):
    """同じ巻の発売日とみなせるか。調べた先によって、発売日と発行日の違いで1か月ずれることがある。"""
    if len(a) < 7 or len(b) < 7:
        return a[:4] == b[:4]
    return abs((int(a[:4]) - int(b[:4])) * 12 + int(a[5:7]) - int(b[5:7])) <= 1


def recognized(found, known):
    """今の発売日とほぼ同じ版。1つに決まらなければ None。known: {棚の巻名: 今の発売日}"""
    known = {v: d for v, d in known.items() if d}
    same = [e for e in found if not e['part'] and known and (len(known) > 1 or e['exact']) and
            sum(_near(e['volumes'].get(v) or '', d) for v, d in known.items()) >= len(known) * 0.8]
    return same[0] if len(same) == 1 else None


def editions(records, title, labels, names=None):
    """版の候補を、合いそうな順に返す。labels: 棚にある巻名 / names: それぞれの本の名前

    1つの版: {'title', 'sub', 'label', 'publisher', 'author', 'volumes': {巻名: 発売日}, 'found': {棚の巻名: 発売日}, 'exact': 題名が同じか,
             'dates': 本ごとの発売日か None の一覧, 'part': 棚の本のうち、題名の合う一部の本だけの版か}
    """
    names, groups = list(names or labels), {}
    for i, r in enumerate(records):         # 「安達としまむら99.9」のような番外の巻
        rest = after_title(r['title'], bare(title)) if not r['volume'] and not r['sub'] else None
        if rest and plain(r['title']).startswith(plain(bare(title))) and re.fullmatch(r'\s*\d+\.\d+', rest):
            records = records[:i] + [{**r, 'title': bare(title), 'volume': volume_label(rest.strip())}] + records[i + 1:]
    for r in records:
        key = plain(r['title']), plain(r['sub']), plain(r['authors'][0]) if r['authors'] else ''
        by_label = groups.setdefault(key, {})
        # 出版社の名前が変わっても (エニックス → スクウェア・エニックス)、同じレーベルなら同じ版
        by_label.setdefault((plain(r['label']), '' if r['label'] else plain(r['publisher'])), []).append(r)
    result = []
    for by_label in groups.values():
        parts = sorted(by_label.items(), key=lambda x: -len(x[1]))
        merged = []
        for (name, _), items in parts:      # 途中でレーベル名の書き方が変わった版をまとめる。同じ巻があれば別の版
            mine = {r['volume'] for r in items}
            makers = {plain(r['publisher']) for r in items}
            home = next((m for m in merged if (m[0].startswith(name) or name.startswith(m[0]))
                         and makers & {plain(r['publisher']) for r in m[1]} and not mine & {r['volume'] for r in m[1]}), None)
            if home:
                home[1].extend(items)
            else:
                merged.append([name, list(items)])
        for _, items in merged:
            items = _first_volume(items)
            volumes = _volumes(items)

            def common(name):
                return Counter(r[name] for r in items).most_common(1)[0][0]
            if '0' in labels and '0' not in volumes and plain(common('title')) == plain(bare(title)):
                # 0巻は「○○短編集」のように、題名が少し違うことが多い
                zero = {r['date'] for r in records if r['volume'] == '0' and plain(bare(title)) in plain(r['title'])
                        and r['authors'][:1] == items[0]['authors'][:1] and plain(r['label']) == plain(common('label'))}
                if len(zero) == 1:
                    volumes['0'] = zero.pop()
            authors = Counter(tuple(r['authors']) for r in items).most_common(1)[0][0]
            result.append({'title': common('title'), 'sub': common('sub'), 'label': common('label'),
                           'publisher': common('publisher'), 'author': '、'.join(authors[:3]), 'volumes': volumes, 'records': items,
                           # 副題は、国会図書館では sub に、Wikipedia では題名に続けて入っている
                           'exact': plain(bare(title)) in (plain(common('title')), plain(common('title') + common('sub')), plain(main_title(common('title'))))})
            more = unmarked(result[-1], records)
            if more:
                volumes.update(more)
    # ほかの版に入っていた巻を取り戻すと、その版も巻の順に並ぶことがあるので、2回見る
    for main in sorted((e for e in result if e['exact'] and e['label']), key=lambda e: -len(e['volumes'])) + \
            sorted((e for e in result if e['exact']), key=lambda e: -len(e['volumes'])):
        found = scattered(main, records) if any(e is main for e in result) else ()
        if found:
            taken = {id(r) for r in found}
            for e in result:
                rest = [r for r in e['records'] if id(r) not in taken]
                if e is main or len(rest) < len(e['records']):
                    e['records'] = rest + (found if e is main else [])
                    e['volumes'] = {**e['volumes'], **_volumes(found)} if e is main else _volumes(rest)
                    if rest and e is not main:
                        e.update({k: Counter(r[k] for r in rest).most_common(1)[0][0] for k in ('label', 'publisher')})
            result = [e for e in result if e['records']]
    for main in sorted((e for e in result if e['exact']), key=lambda e: -len(e['volumes'])):
        for other in list(result) if any(e is main for e in result) else ():
            if other is main:
                continue
            both = {**main['volumes'], **other['volumes']} if continues(main, other) else filled(main, other)
            if both:        # 1つ足すごとに、次も合うかを見る
                main['volumes'] = both
                result = [e for e in result if e is not other]
    for e in result:
        e['dates'], e['part'] = assign(e, [o for o in result if o is not e], list(labels), names)
        e['found'] = {label: d for label, d in zip(labels, e['dates']) if d is not None}
    # 巻の合う数が同じなら、余りの少ない版 (全8巻の棚には、全10巻より全8巻) を先にする
    result.sort(key=lambda e: (not e['exact'], -len(e['found']), abs(len(e['volumes']) - len(set(labels))), e['label']))
    return result
