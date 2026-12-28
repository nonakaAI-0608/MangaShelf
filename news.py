"""「これから出る巻」の発売日が来たことを知らせる (画面に依存しない)。

調べてある発売日と今日の日付を比べるだけで、問い合わせはしない。
"""
import datetime
from collections import namedtuple

import missing
from library import show_date, volume_name

DAYS = 31       # 発売からこの日数を過ぎた巻は、知らせない (設定の news_days の最初の値)

News = namedtuple('News', 'shelf label date')


def key_of(item):
    """「閉じる」を押したお知らせを覚える形。発売日が後ろへ変わったときだけ、もう一度開いて知らせる。"""
    return [item.shelf.work_key, item.label, item.date]


def released(shelves, editions, dates, today=None, days=DAYS):
    """発売日が来た、棚にない巻 [News, ...]。新しい順。shelves: 通常の本棚の棚 / days: 発売から出しておく日数"""
    today = today or datetime.date.today().isoformat()
    since = (datetime.date.fromisoformat(today) - datetime.timedelta(days)).isoformat()
    result, known = [], set()
    for s in shelves:
        edition = editions.get(s.work_key)
        if not edition or not s.books:
            continue
        volumes = missing.volumes_of(edition)
        if max(volumes.values(), default='') < since[:7]:
            continue
        for label in missing.lack_of(s, shelves, edition, dates, today).volumes:
            date = volumes[label]
            # 日まで分からない巻は、その月の間だけ知らせる
            if not (since <= date <= today if len(date) == 10 else date == today[:7]):
                continue
            item = News(s, label, date)
            if tuple(key_of(item)) not in known:        # 同じ作品が2つの本棚にあるとき
                known.add(tuple(key_of(item)))
                result.append(item)
    return sorted(result, key=lambda x: x.date, reverse=True)


def unseen(items, seen):
    """まだ「閉じる」を押していないお知らせ。seen: 閉じた key_of() の一覧"""
    known = {}
    for work, label, date in seen:
        known[work, label] = max(date, known.get((work, label), ''))
    return [x for x in items if x.date > known.get((x.shelf.work_key, x.label), '')]


def pruned(seen, today=None, days=DAYS):
    """古くなって、もう知らせることのない分を除く。"""
    today = today or datetime.date.today().isoformat()
    old = (datetime.date.fromisoformat(today) - datetime.timedelta(days + 31)).isoformat()[:7]
    return [k for k in seen if k[2][:7] >= old]


def when(date, today=None):
    today = datetime.date.fromisoformat(today) if today else datetime.date.today()
    if len(date) != 10:
        return '今月発売'
    days = (today - datetime.date.fromisoformat(date)).days
    return '今日発売' if days == 0 else '昨日発売' if days == 1 else show_date(date)[5:] + '発売'


def text(items, today=None, limit=3):
    """画面の上に出す1行。"""
    names = ['「%s」%s (%s)' % (x.shelf.name if not x.shelf.child else '%s %s' % (x.shelf.parent, x.shelf.name), volume_name(x.label), when(x.date, today)) for x in items[:limit]]
    return '新刊が出ています:  ' + '、'.join(names) + ('  ほか%d冊' % (len(items) - limit) if len(items) > limit else '')
