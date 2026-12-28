"""これから出る巻を、国立国会図書館サーチの出版社の登録 (JPRO) でまとめて調べる。版の記録のない作品に、まとめて記録を付ける。

今月より後に出る本だけに絞り、何作品かを1回の問い合わせにまとめる。前の問い合わせの返事が来てから、間をあけて次を送る。
"""
import datetime
import re
import threading
import time
import traceback
import unicodedata

from PySide6.QtCore import QObject, Signal

import biblio
import wikipedia
from biblio import plain
from library import COLOR

BATCH = 8                       # 1回にまとめる作品の数
RECENT, AGAIN = 3, 20 * 3600    # まとめて調べるのは、この年数のうちに新刊のあった作品 / 調べたばかりの作品は、この秒数だけ除く
REST = 60                       # 断られ続けたときに休む秒数


def clean(title):
    return ' '.join(re.sub(r'["\\*?^]', ' ', unicodedata.normalize('NFKC', title)).split())


def batches(titles):
    """1回ずつの問い合わせに分ける。空白のある題名は、まとめると語ごとに探されてしまうので1つだけにする。"""
    titles = list(dict.fromkeys(filter(None, map(clean, titles))))
    whole = [t for t in titles if ' ' not in t]
    return [whole[i:i + BATCH] for i in range(0, len(whole), BATCH)] + [[t] for t in titles if ' ' in t]


def ask(titles, since):
    """since 'YYYY-MM' より後に出る本の記録。"""
    query = 'title%s"%s" AND from="%s" AND dpid="jpro-book"' % (' any ' if len(titles) > 1 else '=', ' '.join(titles), since)
    total, records = biblio.read(biblio._get(query, 1))
    if total > len(records) and len(titles) > 1 and total > biblio.PAGE:     # 短い題名が混ざって多すぎるとき
        half = len(titles) // 2
        return ask(titles[:half], since) + ask(titles[half:], since)
    return records


def last_volume(edition):
    return max((int(v) for v in edition['volumes'] if re.fullmatch(r'[1-9]\d*', v)), default=0)


def plans(edition, author, records, since):
    """{巻名: 発売日}。records のうち、この版の続きの巻だけ。author: 棚の作者

    同じ題名の小説と漫画や、名前の似た別の本を混ぜないよう、レーベルも同じものにする。レーベルの書き方が違うときは、
    出版社と作者が同じで、ちょうど次の巻だけにする。
    """
    want, label, last, result = plain(edition['title'] + edition['sub']), plain(edition['label']), last_volume(edition), {}
    people = {plain(a) for a in re.split('[、,]', author) if plain(a)}
    for r in records:
        name, volume = unicodedata.normalize('NFKC', r['title'] + r['sub']).strip(), r['volume']
        glued = re.fullmatch(r'(.*\D)(\d+)', name) if not volume else None      # 「小説 メダリスト5」
        if glued:
            name, volume = glued.groups()
        if plain(name) != want or not re.fullmatch(r'0*[1-9]\d*', volume) or not r['date'] or not last:
            continue
        n, known = int(volume), edition['volumes'].get(str(int(volume)), '')
        if n > last + 5 or n <= last and known and known[:7] < since:       # 番号の違う版か、もう出た巻の特装版など
            continue
        other = plain(r['label'])
        if not (label and other and (label in other or other in label)):
            if n != last + 1 or plain(r['publisher']) != plain(edition['publisher']) or not people or \
                    people != {plain(a) for a in r['authors']}:
                continue
        if biblio._better(r['date'], result.get(str(n), '')):
            result[str(n)] = r['date']
    return result


def merged(edition, found, since, now):
    """調べた結果を入れた、版の記録。前に見つけた予定は、発売された巻だけ残す。"""
    kept = {v: d for v, d in edition.get('plans', {}).items() if d[:7] < since}
    return {**edition, 'plans': {**kept, **found}, 'checked': int(now)}


def carried(old, new):
    """版を選び直したときに、見つけてある予定を引き継ぐ。old: 前の記録か None"""
    if not old or 'checked' not in old or plain(old['title'] + old['sub']) != plain(new['title'] + new['sub']) or \
            plain(old['label']) != plain(new['label']):
        return new
    return {**new, 'plans': {v: d for v, d in old.get('plans', {}).items() if not new['volumes'].get(v)}, 'checked': old['checked']}


def running(edition, now=None):
    """まとめて調べる作品か。最近3年に新刊があるもの。"""
    since = str(datetime.date.fromtimestamp(now or time.time()).year - RECENT)
    return max({**edition['volumes'], **edition.get('plans', {})}.values(), default='') >= since


def just_checked(edition, now=None):
    return (now or time.time()) - edition.get('checked', 0) <= AGAIN


def recognize(title, labels, names, dates):
    """今の発売日とほぼ同じ版を Wikipedia で探し、版の記録 (Store.editions) を返す。1つに決まらなければ None"""
    records, _ = wikipedia.search(title)
    e = biblio.recognized(biblio.editions(records, title, labels, names), dict(zip(labels, dates)))
    if e and COLOR.search(title) and not COLOR.search(' '.join((e['title'], e['sub'], e['label']))):    # カラー版に、元の版の記録を付けない
        return None
    return e and {**{k: e[k] for k in biblio.EDITION}, 'volumes': e['volumes'], 'words': [title, ''], 'digital': False,
                  'source': 'wikipedia', 'when': int(time.time())}


class Checker(QObject):
    """裏で順に調べる。画面を閉じても続く。"""
    progress = Signal(int, int)         # 調べた作品の数, 全部の数
    # Checker は {棚の work_key: (調べ始めたときの版の記録, {巻名: 発売日}, 'YYYY-MM')}、Recorder は {棚の work_key: 版の記録か None}
    found = Signal(object)
    done = Signal(str)                  # 途中でやめた理由。最後まで調べたら ''

    def __init__(self, parent=None):
        super().__init__(parent)
        self.stopping, self.active, self.state = threading.Event(), False, (0, 0)
        self.progress.connect(lambda *x: setattr(self, 'state', x))
        self.done.connect(lambda _: setattr(self, 'active', False))

    def start(self, targets):
        """targets: [(棚の work_key, 版の記録, 作者), ...]"""
        if self.active or not targets:
            return
        self.stopping, self.active, self.state = threading.Event(), True, (0, len(targets))
        threading.Thread(target=self._run, args=(targets, self.stopping), daemon=True).start()

    def stop(self):
        self.stopping.set()

    def _run(self, targets, stopping):
        error = ''
        try:
            self._work(targets, stopping)
        except biblio.BiblioError as e:
            error = str(e)
        except RuntimeError:
            return                      # アプリが閉じられた
        except Exception as e:
            traceback.print_exc()
            error = '調べられませんでした。(%s)' % e
        try:
            self.done.emit(error)
        except RuntimeError:
            pass

    def _work(self, targets, stopping):
        count, since = 0, datetime.date.today().isoformat()[:7]
        for titles in batches([e['title'] for _, e, _ in targets]):
            records = self._ask(titles, since, stopping)
            if stopping.is_set():
                break
            part = [t for t in targets if clean(t[1]['title']) in titles]
            count += len(part)
            self.found.emit({key: (e, plans(e, author, records, since), since) for key, e, author in part})
            self.progress.emit(count, len(targets))
            if stopping.wait(1):    # 「作者・発売日を調べる」が待っていれば、先に通す
                break

    @staticmethod
    def _ask(titles, since, stopping):
        for last in (False, False, True):
            try:
                return ask(titles, since)
            except biblio._Busy:
                if last or stopping.wait(REST):
                    if stopping.is_set():
                        return []
                    raise


class Recorder(Checker):
    """発売日はあるのに版の記録がない作品を、Wikipedia で1作品ずつ調べる。"""

    def _work(self, targets, stopping):
        """targets: [(棚の work_key, 題名, 巻名の一覧, 本の名前の一覧, 今の発売日の一覧), ...]"""
        for i, (key, *about) in enumerate(targets):
            self.found.emit({key: recognize(*about)})
            self.progress.emit(i + 1, len(targets))
            if stopping.wait(1):
                break
