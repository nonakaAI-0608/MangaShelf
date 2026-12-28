"""足りない巻と、発売日を取得していない本を調べる (画面に依存しない)。

調べたときに選んだ版の全巻 (Store.editions) と、棚にある巻を見比べる。版の記録がない作品は、巻の番号の抜けだけを見る。
"""
import datetime
import re
from collections import namedtuple

from library import COLOR, show_date, volume_labels

PARTS = {'前': '上', '後': '下'}       # 「前・後」と「上・下」は同じものとして見る

# volumes: 足りない巻名 / coming: これから出る巻 [(巻名, 発売日)] / known: 版の記録があるか
Lack = namedtuple('Lack', 'shelf volumes coming known')
Undated = namedtuple('Undated', 'shelf books labels state')


def split(label):
    """巻名 → (巻数, '上' など)。巻数だけで表せない巻なら None"""
    m = re.fullmatch(r'([1-9]\d*)([上中下前後]?)', label)
    return (int(m[1]), PARTS.get(m[2], m[2])) if m else None


def owned(labels):
    """棚にある巻 {(巻数, '上' など)}。「1～11」とまとめた書庫は、中の巻が全部あるものとする。"""
    result = set()
    for label in labels:
        span = re.fullmatch(r'(\d+)～(\d+)', label)
        if span:
            result |= {(n, '') for n in range(max(1, int(span[1])), int(span[2]) + 1)}
        elif split(label):
            result.add(split(label))
    return result


def lacking(volumes, have, today=None):
    """(足りない巻名, これから出る巻 [(巻名, 発売日)])。volumes: {版の巻名: 発売日} / have: owned() の結果"""
    today = today or datetime.date.today().isoformat()
    numbers = {n for n, _ in have}
    lack, coming = [], []
    for label, date in volumes.items():
        v = split(label)
        # 分冊でない巻は、上・下のどれかを持っていれば、あるものとする
        if not v or v in have or (v[0], '') in have or not v[1] and v[0] in numbers:
            continue
        (coming if date and date > today[:len(date)] else lack).append((v, label, date))
    return [label for _, label, _ in sorted(lack)], [(label, date) for _, label, date in sorted(coming)]


def gaps(have):
    """巻の番号の抜け。最初と最後の巻の間だけを見る。"""
    numbers = {n for n, _ in have}
    return [str(n) for n in range(min(numbers), max(numbers)) if n not in numbers] if numbers else []


POSTPONED = 14      # 予定の日付が、版の記録とこの日数より離れていれば、延期などで変わったとみなす


def volumes_of(edition):
    """版の全巻と、後から見つけた、これから出る巻 {巻名: 発売日}

    出版社の登録 (plans) は、店頭に並ぶ日より数日遅い、奥付などの日付のことがある。版の記録に近い日付があれば、そちらを使う。
    """
    result = dict(edition['volumes'])
    for label, date in edition.get('plans', {}).items():
        own = result.get(label) or ''
        if len(own) == len(date) == 10:
            changed = abs((datetime.date.fromisoformat(own) - datetime.date.fromisoformat(date)).days) > POSTPONED
        else:
            changed = not own.startswith(date)      # 予定のほうが詳しいか、月が違う
        if changed:
            result[label] = date
    return result


def elsewhere(shelf, shelves, volumes, dates):
    """同じ作品のほかの棚 (親棚と子棚) にある、この版の巻。子棚に分けた巻を、足りないと数えないため。

    部ごとに1巻から始まる作品もあるので、発売日が違えば別の巻とみなす。発売日が分からなければ、どちらにも1巻があるときだけ別とみなす。
    """
    top, result = shelf.parent_key or shelf.key, set()

    def first(s):
        return any(n == 1 for n, _ in owned(volume_labels(s.books)))
    for s in shelves:
        if s.key == shelf.key or (s.parent_key or s.key) != top:
            continue
        if bool(COLOR.search(s.name)) != bool(COLOR.search(shelf.name)):        # カラー版には、元の版と同じ発売日を付けてあることがある
            continue
        for book, label in zip(s.books, volume_labels(s.books)):
            date, own = volumes.get(label), dates.get(book.path)
            if date == own if date and own else not (first(shelf) and first(s)):
                result |= owned([label])
    return result


def lack_of(shelf, shelves, edition, dates, today=None):
    """棚の足りない巻 (Lack)。edition: 調べた版の記録か None"""
    have = owned(volume_labels(shelf.books))
    if edition:
        volumes = volumes_of(edition)
        return Lack(shelf, *lacking(volumes, have | elsewhere(shelf, shelves, volumes, dates), today), True)
    others = elsewhere(shelf, shelves, {}, dates)
    return Lack(shelf, [v for v in gaps(have) if (int(v), '') not in others], [], False)


def lacks(shelves, editions, dates, today=None):
    """[Lack, ...]。足りない巻のない作品も入る。shelves: 通常の本棚の棚 / editions: Store.editions"""
    return [lack_of(s, shelves, editions.get(s.work_key), dates, today) for s in shelves if s.books]


def undated(shelves, editions, dates, skips=(), skip_works=(), skipped=False):
    """発売日を取得していない本 [Undated, ...]。skips, skip_works: 無視する本の path と棚の work_key / skipped: 無視しているほうを返す"""
    result = []
    for s in shelves:
        pairs = [(b, v) for b, v in zip(s.books, volume_labels(s.books)) if b.path not in dates]
        whole, some = s.work_key in skip_works, len(pairs) == len(s.books)
        pairs = [(b, v) for b, v in pairs if (whole or b.path in skips) == skipped]
        if not pairs:
            continue
        edition, books = editions.get(s.work_key), [b for b, _ in pairs]
        state = ('棚ごと無視' if whole else '本を無視') if skipped else '解凍すると調べられる書庫' if all(b.volumes for b in books) else '調べた版に、発売日の登録がない巻' if edition else 'まだ調べていない' if some else '一部の巻だけ取得'
        result.append(Undated(s, books, [v for _, v in pairs], state))
    return result


def fill(shelves, editions, dates, paths):
    """新しく加わった本に付ける発売日 {path: 発売日}。前に調べた版に載っている巻だけ。"""
    found = {}
    for s in shelves:
        edition = editions.get(s.work_key)
        volumes = volumes_of(edition) if edition else {}
        for book, label in zip(s.books, volume_labels(s.books)) if edition else ():
            if book.path in paths and book.path not in dates and volumes.get(label):
                found[book.path] = volumes[label]
    return found


def ranges(labels):
    """['1', '2', '3', '7'] → 「1～3、7」"""
    runs = []
    for label in labels:
        if runs and label.isdigit() and runs[-1][-1].isdigit() and int(label) == int(runs[-1][-1]) + 1:
            runs[-1].append(label)
        else:
            runs.append([label])
    return '、'.join('～'.join((r[0], r[-1])) if len(r) > 2 else '、'.join(r) for r in runs)


def describe(volumes, coming):
    """画面に出す1行。なければ ''"""
    text = ['棚にない巻: ' + ranges(volumes)] if volumes else []
    if coming:
        text.append('これから出る巻: ' + '、'.join('%s (%s)' % (v, show_date(d)) for v, d in coming))
    return ' / '.join(text)
