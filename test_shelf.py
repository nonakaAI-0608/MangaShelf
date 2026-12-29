"""自動テスト: py -3 test_shelf.py"""
import hashlib
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from unittest import mock

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [BASE, os.path.join(BASE, 'vendor')]
from PIL import Image  # noqa: E402

import biblio  # noqa: E402
import covers  # noqa: E402
import library as L  # noqa: E402
import novel  # noqa: E402
import viewer  # noqa: E402


def picture(color, size=(300, 450), fmt='JPEG'):
    out = io.BytesIO()
    Image.new('RGB', size, color).save(out, fmt)
    return out.getvalue()


def write_zip(path, files):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with zipfile.ZipFile(path, 'w') as z:
        for name, data in files.items():
            z.writestr(name, data)


def write_folder(path, files):
    os.makedirs(path, exist_ok=True)
    for name, data in files.items():
        with open(os.path.join(path, name), 'wb') as f:
            f.write(data)


def page(*roots, **more):
    return L.new_page(1, '漫画', roots, **more)


RED, BLUE = picture('red'), picture('blue')
CONTAINER = '<container><rootfiles><rootfile full-path="OEBPS/a.opf"/></rootfiles></container>'


def digest(path):
    with open(path, 'rb') as f:
        return hashlib.sha1(f.read()).hexdigest()


class Names(unittest.TestCase):
    def test_tag(self):
        self.assertEqual(L.split_tag('[さ]さよなら絶望先生'), ('さ', 'さよなら絶望先生'))
        self.assertEqual(L.split_tag('［サ］ 作品'), ('さ', '作品'))
        self.assertEqual(L.split_tag('[久米田康治] さよなら絶望先生'), ('', '[久米田康治] さよなら絶望先生'))
        self.assertEqual(L.split_folder_name('[ぎ]銀魂 第01-77巻'), ('ぎ', '銀魂', True))
        self.assertEqual(L.split_folder_name('[ほ]北斗の拳 全27巻')[1], '北斗の拳')
        self.assertEqual(L.split_folder_name('100万の命'), ('', '100万の命', False))

    def test_group(self):
        for kana, name, want in (('ぎ', '銀魂', 'か'), ('', 'ガヴリール', 'か'), ('', 'DEATH NOTE', 'A-Z'),
                                 ('', '銀魂', '他'), ('ん', 'x', 'わ'), ('ぱ', 'x', 'は')):
            self.assertEqual(L.GROUPS[L.group_of(kana, name)], want)

    def test_volume(self):
        for title, series, want in (
                ('さよなら絶望先生 3', 'さよなら絶望先生', '3'), ('[作者] 作品 第07巻', '作品', '7'),
                ('20世紀少年 01', '20世紀少年', '1'), ('作品（１４） - 作者', '作品', '14'),
                ('Yurukyan v12', 'ゆるキャン△', '12'), ('作品 下', '作品', '下'), ('作品 10.5巻', '作品', '10.5'),
                ('作品 25 - 中村 & 野澤', '作品', '25'), ('外伝', '作品', '外伝'),
                ('私の推しは悪役令嬢。_ 10【イラスト特典付】 - 青乃 下 & いのり。 & 花ヶ田', '私の推しは悪役令嬢。', '10'),
                ('[青乃 下] 作品 03', '作品', '3'), ('[青乃 下] 作品 03 下', '作品', '3下'), ('作品 1 - 上', '作品', '1上'),
                ('作品 1 下 - 青乃 上', '作品', '1下'), ('作品 1 - 完全版 下', '作品', '1下'), ('作品 2 (上)', '作品', '2上'),
                ('作品 - 下', '作品', '下'), ('作品 第2巻 後編', '作品', '2後')):
            self.assertEqual(L.parse_volume(title, series)[1], want, title)

    def test_order_and_guess(self):
        titles = ['作品 10', '作品 2', '作品 外伝', '作品 1']
        self.assertEqual(sorted(titles, key=lambda t: L.parse_volume(t, '作品')[0]),
                         ['作品 1', '作品 2', '作品 10', '作品 外伝'])
        for title in ('作品名 01', '作品名 第1巻', '作品名(3)', '作品名 上', '作品名 v02'):
            self.assertEqual(L.guess_series(title), '作品名', title)


class Viewer(unittest.TestCase):
    def test_neeview_message(self):
        path = r'D:\漫画\a & b.zip'
        self.assertEqual(json.loads(viewer.build_message(45, path)), {'Id': 'LoadAs', 'Args': [path]})
        new = viewer.build_message(46, path)
        self.assertEqual(new[:11], b'\x07\0\0\0Restart')
        self.assertEqual(json.loads(new[15:]), [path])
        self.assertIsNone(viewer.build_message(44, path))       # 確認していない版には送らない
        self.assertFalse(viewer.send_to_neeview(r'C:\other\viewer.exe', path))

    def test_follow(self):
        """NeeView の題名から、次のブックへ進んだことを知る。"""
        name = '[人] 作品 (1) 第01巻.zip'
        self.assertEqual([viewer.book_in_title(t) for t in (
            name + ' (1 / 214) - cover.jpeg', name + ' (2-3 / 214) - a (1 / 2)', name + ' (3 / 9)', 'NeeView', 'NeeView 46.3', '', '読み込み中... - a')],
            [name] * 3 + [''] * 4)
        f = viewer.Follower()
        seen = ['a', 'a', 'a', 'a', 'b', 'c', 'c', '', 'c', 'c', 'c', 'c', 'b', 'b', 'c', 'c', 'c', 'c', 'a', 'a', 'a']
        self.assertEqual([i for i, n in enumerate(seen) if f.see(n)], [10, 20])     # 見始めたときの a、通り過ぎた b、出したままの c は数えない
        books = [L.Book(p, 'archive', 'x', '', '', '', 0, 0) for p in (r'D:\甲\第01巻.zip', r'D:\乙\第01巻.zip', r'D:\乙\Extra.zip')]
        self.assertIs(viewer.find_shown(books, '第01巻.zip', r'D:\乙\第00巻.zip'), books[1])
        self.assertIs(viewer.find_shown(books, 'extra.ZIP'), books[2])
        self.assertIsNone(viewer.find_shown(books, '第01巻.zip', r'D:\丙\a.zip'))
        self.assertIsNone(viewer.find_shown(books, 'ない.zip'))

    def test_find_neeview(self):
        """インストーラー版の NeeView の場所を、登録情報から読む。"""
        import winreg
        user, machine = winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE
        with tempfile.TemporaryDirectory() as tmp:
            exe = os.path.join(tmp, 'NeeView.exe')
            with open(exe, 'wb'):
                pass
            for values, want in (({}, ''), ({user: tmp + os.sep}, exe), ({machine: tmp}, exe),
                                 ({user: os.path.join(tmp, 'なし'), machine: tmp}, exe),    # 消した後に残った登録
                                 ({user: ''}, ''), ({user: 5}, '')):
                def open_key(root, *_):
                    if root not in values:
                        raise FileNotFoundError
                    return mock.MagicMock(__enter__=lambda s: root)
                with mock.patch.object(viewer.winreg, 'OpenKey', open_key), \
                        mock.patch.object(viewer.winreg, 'QueryValueEx', lambda key, name: (values[key], 1)):
                    self.assertEqual(viewer.find_neeview(), want)


class Files(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, '漫画')
        self.data = os.path.join(self.tmp.name, 'data')
        os.makedirs(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def p(self, *names):
        return os.path.join(self.root, *names)

    def color(self, path, kind='archive'):
        out = os.path.join(self.data, 't.jpg')
        covers.create_cover(path, kind, out)
        with Image.open(out) as im:
            r, g, b = im.getpixel((5, 5))
            return 'red' if r > 200 and b < 60 else 'blue' if b > 200 else (r, g, b)

    def test_scan(self):
        pages = {'%03d.jpg' % i: RED for i in range(3)}
        for v in (1, 2, 10):
            write_zip(self.p('[さ]作品', '作品 %d.zip' % v), pages)
        write_folder(self.p('[さ]作品', '作品 2'), pages)                   # 展開済み
        write_folder(self.p('[さ]作品', 'まとめ', '作品 3'), pages)          # 入れ子
        write_folder(self.p('小説', '別作品', '第1巻'), pages)
        write_zip(self.p('直置き 01.cbz'), pages)
        write_zip(self.p('直置き 02.cbz'), pages)
        r = L.scan([page(self.root, self.p('[さ]作品'))])
        got = {s.name: [b.label for b in s.books] for s in L.build_shelves(r.books)}
        self.assertEqual(got, {'作品': ['1', '2', '3', '10'], '別作品': ['1'], '直置き': ['1', '2']})
        self.assertEqual([os.path.basename(p[0]) for p in r.pairs], ['作品 2.zip'])
        self.assertEqual(len(L.scan([page(self.root)], hide_extracted=False).books), 8)

    def test_store_keeps_unplugged_drive(self):
        write_zip(self.p('作品', '1.zip'), {'a.jpg': RED})
        store = L.Store(self.data)
        books = store.apply_scan(L.scan([page(self.root)]), [page(self.root)])
        books[0].state = L.READY
        store.save_cover(books[0])
        os.rename(self.root, self.root + 'x')       # ドライブが外れた状態
        books = store.apply_scan(L.scan([page(self.root)]), [page(self.root)])
        self.assertEqual([b.state for b in books], [L.READY])
        os.rename(self.root + 'x', self.root)
        os.remove(self.p('作品', '1.zip'))           # 本当に消えた場合
        self.assertEqual(store.apply_scan(L.scan([page(self.root)]), [page(self.root)]), [])
        store.close()

    def test_broken_database(self):
        os.makedirs(self.data)
        with open(os.path.join(self.data, 'library.db'), 'wb') as f:
            f.write(b'broken' * 1000)
        store = L.Store(self.data)
        self.assertEqual(store.load(), [])
        store.close()

    def test_formats(self):
        files = {'p10.jpg': BLUE, 'p2.jpg': RED, 'readme.txt': b'x', '__MACOSX/a.jpg': b'x'}
        write_zip(self.p('a.zip'), files)
        self.assertEqual(self.color(self.p('a.zip')), 'red')
        write_zip(self.p('b.zip'), {'001.jpg': BLUE, 'cover.jpg': RED})
        self.assertEqual(self.color(self.p('b.zip')), 'red')
        write_folder(self.p('日本語 フォルダ'), {'表紙.webp': picture('red', fmt='WEBP'), '1.jpg': BLUE})
        self.assertEqual(self.color(self.p('日本語 フォルダ'), 'folder'), 'red')
        write_folder(self.p('src'), {'ページ2.jpg': RED, 'ページ10.jpg': BLUE})
        target = self.p('日本語♪.7z')
        subprocess.run([r'C:\Windows\System32\tar.exe', '-a', '-cf', self.p('x.7z'), '-C', self.p('src'), '.'],
                       check=True)
        os.rename(self.p('x.7z'), target)
        self.assertEqual(self.color(target), 'red')

    def test_epub(self):
        opf = ('<package xmlns="http://www.idpf.org/2007/opf"><metadata><publisher>株式会社ＫＡＤＯＫＡＷＡ</publisher><creator>中村 力斗</creator><creator>野澤ゆき子</creator><meta name="cover" content="c"/></metadata>'
               '<manifest><item id="c" href="img/z%20z.jpg"/><item id="p" href="p.xhtml"/></manifest>'
               '<spine><itemref idref="p"/></spine></package>')
        base = {'META-INF/container.xml': CONTAINER, 'OEBPS/a.opf': opf, 'OEBPS/img/a.jpg': BLUE,
                'OEBPS/img/z z.jpg': RED, 'OEBPS/p.xhtml': '<svg><image xlink:href="img/z%20z.jpg"/></svg>'}
        write_zip(self.p('a.epub'), base)
        self.assertEqual(self.color(self.p('a.epub')), 'red')
        info = covers.create_cover(self.p('a.epub'), 'archive', os.path.join(self.data, 't.jpg'))
        self.assertEqual(L.clean_publisher(info['publisher']), 'KADOKAWA')
        self.assertEqual(L.clean_author(info['authors']), '中村力斗、野澤ゆき子')
        base['OEBPS/a.opf'] = opf.replace('<meta name="cover" content="c"/>', '')
        write_zip(self.p('b.epub'), base)
        self.assertEqual(self.color(self.p('b.epub')), 'red')
        write_zip(self.p('drm.epub'), {'META-INF/container.xml': CONTAINER, 'META-INF/encryption.xml': '<e/>',
                                       'OEBPS/a.opf': opf, 'OEBPS/img/z z.jpg': os.urandom(5000)})
        with self.assertRaisesRegex(covers.CoverError, 'DRM'):
            self.color(self.p('drm.epub'))

    def test_novel(self):
        opf = ('<package xmlns="http://www.idpf.org/2007/opf"><manifest><item id="s" href="s.css"/>'
               '<item id="i" href="i.xhtml"/><item id="t" href="t.xhtml"/></manifest>'
               '<spine page-progression-direction="rtl"><itemref idref="i"/><itemref idref="t"/></spine></package>')
        body = ('<html><head><title>消える</title><style>p{}</style></head><body onload="x()"><script>alert("消える")</script>'
                '<p class="dots big"><ruby>山田<rp>(</rp><rt>やまだ</rt></ruby>&amp;はなこ<span class="tcy">12</span></p><p/>'
                '<a href="http://example.com/">リンク</a><img src="http://example.com/a.jpg"/>%s</body></html>' % ('本文です。' * 800))
        files = {'META-INF/container.xml': CONTAINER, 'OEBPS/a.opf': opf, 'OEBPS/t.xhtml': body, 'OEBPS/a.jpg': RED,
                 'OEBPS/i.xhtml': '<html><body><svg><image xlink:href="a.jpg"/></svg></body></html>',
                 'OEBPS/s.css': '/* .no{} */ .vrtl .dots{-epub-text-emphasis-style:filled sesame;background:url(http://example.com/)}'
                                '.hltr .big{font-size:2em} .tcy{-webkit-text-combine:horizontal}'}
        path, out = self.p('novel.epub'), self.p('out')
        write_zip(path, files)
        before = digest(path)
        self.assertTrue(novel.is_novel(path))
        os.makedirs(out)
        with open(novel.build_html(path, out, 115), encoding='utf-8') as f:
            made = f.read()
        self.assertNotRegex(made, r'消える|script|example|onload|<rp>|font-size:2em')
        self.assertIn('<section class="picture"><img src="1.jpg"></section>', made)
        self.assertIn('<p style="text-emphasis-style:filled sesame"><ruby>山田<rt>やまだ</rt></ruby>&amp;はなこ'
                      '<span style="text-combine-upright:all">12</span></p><p></p>', made)
        self.assertIn('writing-mode: vertical-rl', made)
        self.assertEqual(digest(path), before)
        self.assertNotEqual(novel.pdf_path(out, path, 115), novel.pdf_path(out, path, 130))
        self.assertIsNone(novel.cached(out, path, 115))
        # 漫画、本文が保護された本、壊れた本は変換しない
        write_zip(self.p('comic.epub'), {**files, 'OEBPS/t.xhtml': '<html><body><img src="a.jpg"/>奥付</body></html>'})
        write_zip(self.p('drm.epub'), {**files, 'META-INF/encryption.xml': '<e><CipherReference URI="OEBPS/t.xhtml"/></e>'})
        with open(self.p('bad.epub'), 'wb') as f:
            f.write(b'PK broken')
        for name in ('comic.epub', 'drm.epub', 'bad.epub', 'none.epub'):
            self.assertFalse(novel.is_novel(self.p(name)), name)
        write_zip(self.p('font.epub'), {**files, 'META-INF/encryption.xml': '<e><CipherReference URI="OEBPS/f.otf"/></e>'})
        self.assertTrue(novel.is_novel(self.p('font.epub')))

    def test_jacket_scan(self):
        self.assertEqual(covers.split_jacket(Image.new('RGB', (700, 1000))), (None, None))
        # 左から 折り返し・表(赤)・背・裏・折り返し
        jacket = Image.new('RGB', (2060, 1000), 'blue')
        jacket.paste('red', (300, 0, 985, 1000))
        jacket.paste('green', (985, 0, 1075, 1000))
        out = io.BytesIO()
        jacket.save(out, 'JPEG')
        write_zip(self.p('j.zip'), {'a.jpg': out.getvalue()})
        self.assertEqual(self.color(self.p('j.zip')), 'red')
        front, spine = covers.split_jacket(jacket)
        self.assertLess(abs(front[2] - 985), 12)        # 折り目の位置を見つけて切る
        self.assertEqual(covers.split_jacket(jacket, 1.0)[0][2], 2060)
        self.assertEqual(covers.split_jacket(jacket, -1), (None, None))
        # 白い余白つきの表紙と、帯だけの画像
        page = Image.new('RGB', (1800, 1000), 'white')
        page.paste('red', (600, 30, 1250, 970))
        out = io.BytesIO()
        page.save(out, 'JPEG')
        write_zip(self.p('m.zip'), {'0.jpg': picture('blue', (2000, 200)), 'a.jpg': out.getvalue()})
        self.assertEqual(self.color(self.p('m.zip')), 'red')

    def test_cover_choice(self):
        full = Image.new('RGB', (300, 450), 'red')
        full.paste('blue', (0, 100, 300, 250))
        full.paste('yellow', (0, 250, 300, 350))
        out = io.BytesIO()
        full.save(out, 'JPEG')
        # カバーを外した本体(単色)より、カラーのカバーを選ぶ
        for names in (('14_#表紙.jpg', '14_#カバー1.jpg'), ('#_000a.jpg', '#_000b.jpg')):
            write_zip(self.p('c.zip'), {names[0]: BLUE, names[1]: out.getvalue(), '01_001 (1).jpg': BLUE})
            self.assertEqual(self.color(self.p('c.zip')), 'red', names)
        pages = {'%03d.jpg' % i: BLUE for i in range(20)}
        write_zip(self.p('d.zip'), {**pages, '000.jpg': RED, '015_cover.jpg': BLUE})    # 途中のページ名は無視
        self.assertEqual(self.color(self.p('d.zip')), 'red')

    def test_pages_and_excludes(self):
        pages = {'%d.jpg' % i: RED for i in range(3)}
        write_zip(self.p('[ど]ドラえもん', '1.zip'), pages)
        write_zip(self.p('[ど]ドラえもん', '[ど]ドラえもんプラス', '1.zip'), pages)
        write_zip(self.p('小説', '物語', '1.zip'), pages)
        write_zip(self.p('画集', '1.zip'), pages)
        write_folder(self.p('単巻'), pages)
        write_zip(self.p('単巻.zip'), pages)
        first = page(self.root, excludes=[self.p('画集')])
        second = L.new_page(2, '小説', [self.p('小説')], [self.p('単巻')])
        books = L.scan([first, second]).books
        got = {i: sorted(s.name for s in L.build_shelves([b for b in books if b.page == i])) for i in (1, 2)}
        self.assertEqual(got, {1: ['ドラえもん', 'ドラえもんプラス'], 2: ['単巻', '物語']})

    def test_duplicates(self):
        import duplicates as D
        small = {'%02d.jpg' % i: RED for i in range(20)}
        large = {'%02d.jpg' % i: picture('red', (800, 1200)) for i in range(20)}
        for v in (1, 2, 3):
            write_zip(self.p('[さ]作品', 'v01-03', '作品 %d.zip' % v), small)
        for v in range(1, 7):
            write_zip(self.p('[さ]作品', 'v01-06', '作品 %d.zip' % v), large)
        write_zip(self.p('[さ]作品', '作品 01-06.zip'), small)      # まとめた本は1巻の重複とみなさない
        shelf, = L.build_shelves(L.scan([page(self.root)]).books)
        groups = D.find_groups([shelf])
        self.assertEqual([b[0].label for _, b in groups], ['1', '2', '3'])
        self.assertEqual(D.covered_folders(shelf, groups), {self.p('[さ]作品', 'v01-03'): (3, [('「v01-06」', '1～3巻')])})
        self.assertEqual(len(D.find_groups([shelf], [D.group_key(groups[0][1])])), 2)
        measures = [{'error': '', **covers.measure(b.path, b.kind)} for b in groups[0][1]]
        self.assertEqual([m['height'] for m in measures], [450, 1200])
        self.assertEqual([v[0][0] for v in D.judge(measures)], ['画像が小さい', '画像が大きい'])
        half = {'pages': 10, 'width': 2400, 'height': 1200, 'bytes': 1, 'error': ''}        # 見開き10枚 = 20ページ
        self.assertEqual(D.judge([measures[1], half]), [[('ほぼ同じ', 0)]] * 2)
        self.assertIsNone(D.judge([measures[0], None]))

    def test_magazine_issues(self):
        for title, want in (('[雑誌] 月刊作品 2024年7月号 [DL版]', '2024年7月号'), ('月刊作品 ２０２４年 １０月号', '2024年10月号'),
                            ('週刊作品 2025年10号', '2025年10号'), ('作品 2024年4・5月合併号', '2024年4・5月合併号'),
                            ('作品 2024年12月25日号', '2024年12月25日号'), ('作品 2024年春号', '2024年春号'),
                            ('作品 2024年7月号増刊', '2024年7月号増刊'), ('作品 第3巻 (2024年5月)', '3')):
            self.assertEqual(L.parse_volume(title, '作品')[1], want, title)
        self.assertEqual(L.parse_volume('作品 2024年7月号', '作品 2024')[1], '2024年7月号')
        self.assertEqual(L.guess_series('(一般) [雑誌] 月刊作品 2024年7月号 [DL版]'), '月刊作品')
        for title, want in (('作品 2024年10月号', ('24年', '10月')), ('作品 2025年10号', ('25年', '10号')),
                            ('作品 2024年4・5月合併号', ('24年', '4月')), ('作品 2024年春号', ('24年', '春'))):
            self.assertEqual(L.issue_lines(L.Book('x', 'archive', title, 'k', '作品', '', 0, 0)), want)
        self.assertIsNone(L.issue_lines(L.Book('x', 'archive', '作品 3巻', 'k', '作品', '', 0, 0)))
        import duplicates as D
        for name in ('甲 2023年12月号', '甲 2024年10月号', '甲 2024年2月号', '乙 2024年2月号', '甲 2024年2月号 [DL版]'):
            write_zip(self.p('[ざ]雑誌', name + '.zip'), {'1.jpg': RED})
        shelf, = L.build_shelves(L.scan([page(self.root)]).books)
        self.assertEqual([b.label for b in shelf.books], ['2023年12月号'] + ['2024年2月号'] * 3 + ['2024年10月号'])
        (_, same), = D.find_groups([shelf])
        self.assertEqual(sorted(b.title for b in same), ['甲 2024年2月号', '甲 2024年2月号 [DL版]'])

    def test_covered_by_two_folders(self):
        import duplicates as D
        for folder, volumes in (('A', (1, 2, 3)), ('B', (3, 4, 5)), ('C', (4, 5, 6))):
            for v in volumes:
                write_zip(self.p('[さ]作品', folder, '作品 %d.zip' % v), {'1.jpg': RED})
        shelf, = L.build_shelves(L.scan([page(self.root)]).books)
        self.assertEqual(D.covered_folders(shelf, D.find_groups([shelf])),
                         {self.p('[さ]作品', 'B'): (3, [('「A」', '3巻'), ('「C」', '4～5巻')])})

    def test_add_destination(self):
        """落とした本の移動先。実際のフォルダと、アプリの中だけで作った棚の両方。"""
        import add_books as A
        root, new = self.p('comic'), self.p('dl')
        for n in ('甲 01', '甲 02'):
            write_zip(os.path.join(root, '[こ]甲', n + '.zip'), {'1.jpg': RED})
        write_zip(os.path.join(root, '[お]乙', '乙 01.zip'), {'1.jpg': RED})
        for n in ('甲 03', '[作者] 丙 第01巻', '甲 02'):
            write_zip(os.path.join(new, n + '.zip'), {'1.jpg': RED})
        p = page(root)
        books = L.scan([p]).books
        kou = next(b for b in books if b.series_name == '甲')
        src = os.path.join(new, '甲 03.zip')
        kinds = {src: A.kind_of(src)}
        folder = os.path.join(root, '[こ]甲')
        got = A.choices([p], p, [(kou.series_key, '甲')], '甲', books, kinds)
        self.assertEqual([(c.folder, c.new) for c in got], [(folder, False), (root, True), (root, False)])
        self.assertEqual([(o.src, o.dst) for o in A.targets([src], kinds, got[0], p)], [(src, os.path.join(folder, '甲 03.zip'))])
        # 棚のないところ: 同じ名前の作品があればそこ、なければ新しい作品フォルダ
        self.assertEqual([(c.folder, c.new) for c in A.choices([p], p, None, '', books, kinds)],
                         [(folder, False), (root, True), (root, False)])
        other = os.path.join(new, '[作者] 丙 第01巻.zip')
        got2 = A.choices([p], p, None, '', books, {other: 'file'})
        self.assertEqual((got2[0].folder, got2[0].new), (root, True))
        self.assertEqual(A.targets([other], {other: 'file'}, got2[0], p, name='[へ]丙')[0].dst,
                         os.path.join(root, '[へ]丙', '[作者] 丙 第01巻.zip'))
        self.assertEqual(A.twins([src, os.path.join(new, '甲 02.zip')], got[0], books), ['甲 02.zip'])
        # アプリの中で作った子棚は、作品のフォルダに入れて、その棚に出す
        got = A.choices([p], p, [(kou.series_key, '甲'), ('9', '番外')], '番外', books, kinds)
        self.assertEqual((got[0].folder, got[0].names), (folder, [[kou.series_key, '甲'], ['9', '番外']]))
        # 入れるときの名前を変える
        box = os.path.join(new, '箱')
        write_folder(box, {'%d.jpg' % i: RED for i in range(3)})
        self.assertEqual(A.targets([box], {box: 'images'}, got[0], p, names={box: '甲 05: 特装'})[0].dst, os.path.join(folder, '甲 05： 特装'))
        # 解凍: 作品フォルダには巻のフォルダを直接並べ、登録フォルダの直下では1つにまとめる
        info = {'tops': ['v1', 'v2'], 'many': True, 'size': 1}
        op = A.targets([src], kinds, got[0], p, infos={src: info})[0]
        self.assertEqual((op.how, op.spread, op.dst), ('extract', True, folder))
        self.assertEqual(A.problem([op], [p], books), '')
        self.assertIn('同じ名前', A.problem([op._replace(tops=('甲 01.zip',))], [p], books))
        op = A.targets([src], kinds, A.Choice('', root), p, names={src: '丁'}, infos={src: info})[0]
        self.assertEqual((op.spread, op.dst), (False, os.path.join(root, '丁')))
        op = A.targets([src], kinds, got[0], p, infos={src: {**info, 'many': False}})[0]
        self.assertEqual((op.spread, op.dst), (False, os.path.join(folder, '甲 03')))
        # 中に子棚を作って入れる
        self.assertEqual(got[0].shelf, [[kou.series_key, '甲']])
        op = A.targets([src], kinds, got[0], p, child='外伝?')[0]
        self.assertEqual(op.dst, os.path.join(folder, '外伝？', '甲 03.zip'))
        # 動かせないもの
        self.assertEqual(A.problem([A.Op(src, os.path.join(folder, '甲 03.zip'), 'move', 'file')], [p], books), '')
        self.assertIn('同じ名前', A.problem([A.Op(os.path.join(new, '甲 02.zip'), os.path.join(folder, '甲 02.zip'), 'move', 'file')], [p], books))
        self.assertIn('すでに本棚', A.problem([A.Op(kou.path, os.path.join(root, 'x.zip'), 'move', 'file')], [p], books))
        self.assertIn('すでに本棚', A.problem([A.Op(root, os.path.join(new, 'x', 'comic'), 'move', 'file')], [p], []))
        self.assertEqual((A.owner([p], folder), A.owner([p], new)), (p['id'], None))
        self.assertIsNone(A.owner([{**p, 'excludes': [folder]}], folder))

    def test_add_destination_single(self):
        """同人誌モード。孫棚・改名した棚・作っただけの棚に落としたとき。"""
        import add_books as A
        pages = {'%d.jpg' % i: RED for i in range(3)}
        for names in (('甲', 'A', '直'), ('甲', 'A', '続', '本1'), ('乙', 'B', '本2')):
            write_folder(self.p(*names), pages)
        p = page(self.root, single=True)
        books = L.scan([p]).books

        def first(names, renames={}):
            c = A.choices([p], p, names, 'x', books, {'x.zip': 'file'}, renames)[0]
            return os.path.relpath(c.folder, self.root), c.names
        self.assertEqual(first([('', '甲'), ('', 'A'), ('', '続')]), (os.path.join('甲', 'A', '続'), None))
        self.assertEqual(first([('', '甲')]), ('甲', None))
        self.assertEqual(first([('', '甲'), ('', 'A'), ('', '新')]), (os.path.join('甲', 'A'), [['', '甲'], ['', 'A'], ['', '新']]))
        self.assertEqual(first([('', '丙'), ('', 'C')]), ('.', [['', '丙'], ['', 'C']]))      # 作っただけの親棚
        key = L.level_keys(p['id'], [('', '甲'), ('', 'A')])[1]
        self.assertEqual(first([('', '甲'), ('', 'Z')], {key: ['', 'Z']}), (os.path.join('甲', 'A'), None))

    def test_add_transfer(self):
        """移動とコピー。別のドライブへは写してから元を消し、失敗したら元が残る。"""
        import add_books as A
        from unittest import mock
        os.makedirs(self.p('to'))

        def make(name):
            write_folder(self.p('from', name), {'1.jpg': RED})
            write_folder(self.p('from', name, 'sub'), {'2.jpg': RED})
            os.makedirs(self.p('from', name, '空'))
            return self.p('from', name), self.p('to', name)

        def tree(path):
            return sorted(A.contents(path)[0]), sorted(A.contents(path)[1])
        a, to = make('a')
        want = tree(a)
        A.transfer(a, to, False)
        self.assertEqual((tree(a), tree(to)), (want, want))
        with self.assertRaises(FileExistsError):
            A.transfer(a, to, True)
        self.assertEqual(tree(a), want)
        b, to = make('b')
        A.transfer(b, to, True)
        self.assertEqual((os.path.exists(b), tree(to)), (False, want))
        with mock.patch.object(A, 'same_drive', lambda a, b: False):
            c, to = make('c')
            A.transfer(c, to, True)
            self.assertEqual((os.path.exists(c), tree(to)), (False, want))
            d, to = make('d')
            for change in ({'stopped': lambda: True}, {'progress': mock.Mock(side_effect=OSError('抜けた'))}):
                with self.assertRaises((A.Stopped, OSError)):
                    A.transfer(d, to, True, **change)
                self.assertEqual((tree(d), sorted(os.listdir(self.p('to')))), (want, ['a', 'b', 'c']))
            f = self.p('from', 'x.zip')
            write_zip(f, {'1.jpg': RED})
            stamp = int(os.stat(f).st_mtime)
            A.transfer(f, self.p('to', 'x.zip'), True)
            self.assertEqual((os.path.exists(f), int(os.stat(self.p('to', 'x.zip')).st_mtime)), (False, stamp))
        made = A.make_folder(self.p('to', '新', '中'))
        self.assertEqual(made, [self.p('to', '新', '中'), self.p('to', '新')])
        A.remove_empty(made + [self.p('to', 'a')])
        self.assertEqual(sorted(os.listdir(self.p('to'))), ['a', 'b', 'c', 'x.zip'])

    def test_extract(self):
        """書庫の解凍。巻は1段目にそろえ、危ない名前は直し、失敗したら何も残さない。"""
        import add_books as A
        import extract as E
        names = ['作品 01-02/v01-02/第01巻/%d.jpg' % i for i in range(3)] + ['作品 01-02/v01-02/第02巻/%d.jpg' % i for i in range(3)] + \
            ['作品 01-02/v03/%d.jpg' % i for i in range(3)] + ['作品 01-02/v03/おまけ/%d.jpg' % i for i in range(3)] + \
            ['作品 01-02/読んで.txt', '__MACOSX/作品 01-02/x.jpg', '作品 01-02/v03/Thumbs.db']
        files, many = E.layout(names)
        self.assertTrue(many)
        self.assertEqual({p.split('/')[0] for p in files.values()}, {'第01巻', '第02巻', 'v03', '読んで.txt'})
        self.assertIn('v03/おまけ/0.jpg', files.values())
        self.assertEqual(E.layout(['a/b/%d.jpg' % i for i in range(3)]), ({'a/b/%d.jpg' % i: '%d.jpg' % i for i in range(3)}, False))
        same = E.layout(['%s/1/%d.jpg' % (a, i) for a in 'ab' for i in range(3)])[0]
        self.assertEqual({p.split('/')[0] for p in same.values()}, {'a - 1', 'b - 1'})
        self.assertTrue(E.layout(['01.zip', '02.zip'])[1])
        bad = E.layout(['../../x.jpg', 'C:/y.jpg', 'con.txt', 'a?.jpg', 'a*.jpg'])[0]
        self.assertFalse(any('..' in p.split('/') or ':' in p or '?' in p for p in bad.values()))
        self.assertEqual(len({p.lower() for p in bad.values()}), 5)
        self.assertTrue(E.can_extract('a.RAR') and not E.can_extract('a.epub') and not E.can_extract('a.pdf'))
        path, out = self.p('作品.zip'), self.p('棚')
        os.makedirs(out)
        write_zip(path, {n: RED for n in names})
        info = E.inspect(path)
        self.assertEqual((sorted(info['tops']), info['many']), (sorted(['第01巻', '第02巻', 'v03', '読んで.txt']), True))
        op = A.Op(path, out, 'extract', 'folder', True, tuple(info['tops']), info['size'])
        size = []
        self.assertEqual(sorted(map(os.path.basename, A.unpack(op, size.append))), sorted(info['tops']))
        with open(os.path.join(out, '第02巻', '1.jpg'), 'rb') as f:
            self.assertEqual(f.read(), RED)
        with self.assertRaises(OSError):            # 同じ名前があれば、何も残さず上書きもしない
            A.unpack(op)
        self.assertEqual(sorted(os.listdir(out)), sorted(info['tops']))
        # 前からある案内などのファイルは、確かめて上書きする
        self.assertEqual(info['loose'], ['読んで.txt'])
        op2 = op._replace(loose=tuple(info['loose']))
        for top in ('第01巻', '第02巻', 'v03'):
            self.assertIn(top, A.problem([op2], [page(self.root)], []) or top)
            shutil.rmtree(os.path.join(out, top))
        self.assertEqual(A.problem([op2], [page(self.root)], []), '')
        self.assertEqual(A.problem([op2, op2._replace(tops=('読んで.txt',))], [page(self.root)], []), '')
        self.assertIn('同じ名前', A.problem([op], [page(self.root)], []))
        with mock.patch.object(A.trash, 'move') as move:
            made = A.unpack(op2)
        self.assertEqual((sorted(map(os.path.basename, made)), move.called), (['v03', '第01巻', '第02巻'], False))    # 中身は同じ
        for top in ('第01巻', '第02巻', 'v03'):
            shutil.rmtree(os.path.join(out, top))
        with open(os.path.join(out, '読んで.txt'), 'wb') as f:
            f.write(b'old')
        with mock.patch.object(A.trash, 'move', return_value=False), self.assertRaises(OSError):
            A.unpack(op2)
        self.assertEqual(os.listdir(out), ['読んで.txt'])           # ごみ箱へ移せなければ、元のまま
        with mock.patch.object(A.trash, 'move', lambda p: not os.remove(p)):
            A.unpack(op2)
        with open(os.path.join(out, '読んで.txt'), 'rb') as f:
            self.assertEqual(f.read(), RED)
        for old, ok in ((RED, True), (BLUE, False)):        # 中身の違う画像は上書きしない
            for name, data in (('a.jpg', old), ('b.jpg', RED)):
                with open(self.p(name), 'wb') as f:
                    f.write(data)
            if ok:
                self.assertEqual(A.clashes(self.p('.'), {'a.jpg': self.p('b.jpg'), 'c.jpg': self.p('b.jpg')}), {'a.jpg': True})
            else:
                self.assertRaises(OSError, A.clashes, self.p('.'), {'a.jpg': self.p('b.jpg')})
        os.remove(self.p('a.jpg'))
        os.remove(self.p('b.jpg'))
        broken = self.p('壊れ.zip')
        with open(path, 'rb') as f:
            data = bytearray(f.read())
        at = data.index(RED)
        data[at + 20:at + 40] = b'x' * 20
        with open(broken, 'wb') as f:
            f.write(data)
        with self.assertRaises(E.ExtractError):
            A.unpack(op._replace(src=broken, dst=self.p('新'), spread=False))
        with self.assertRaises(A.Stopped):
            A.unpack(op._replace(dst=self.p('新'), spread=False), stopped=lambda: True)
        self.assertEqual(sorted(os.listdir(self.p('.'))), ['作品.zip', '壊れ.zip', '棚'])

    def test_extract_many(self):
        """まとめて解凍: ぶつかる書庫だけを外し、残りは続ける。"""
        import add_books as A
        import extract as E
        work = os.path.join(self.root, '作品')
        os.makedirs(work)

        def pack(name, volumes, ad=RED):
            path = os.path.join(work, name)
            write_zip(path, dict([('外/第%02d巻/%d.jpg' % (v, i), RED) for v in volumes for i in range(3)] + [('外/案内.url', ad)]))
            return path
        one, two, again = pack('01-02.zip', (1, 2)), pack('03-04.zip', (3, 4)), pack('別の04-05.zip', (4, 5))
        shelf = page(self.root)
        ops = [A.extract_op(shelf, p, E.inspect(p), True) for p in (one, two, again)]
        self.assertEqual([(op.spread, op.dst) for op in ops], [(True, work)] * 3)
        self.assertEqual(A.extract_clash(ops[1], A.made_by(ops[0])), ('', []))      # 案内のファイルは重なってもよい
        self.assertIn('第04巻', A.extract_clash(ops[2], A.made_by(ops[1]))[0])
        single = A.extract_op(shelf, one, E.inspect(one), False)
        self.assertEqual((single.spread, single.dst), (False, os.path.join(work, '01-02')))
        self.assertEqual(A.extract_op(page(work), one, E.inspect(one), True).spread, False)     # 登録したフォルダの直下
        self.assertEqual(A.extract_op(page(self.root, single=True), one, E.inspect(one), True).spread, False)
        worker = A.Worker([ops[0], ops[2], ops[1]])     # 確かめた後で名前がぶつかっても、残りは解凍する
        worker._run()
        self.assertEqual((worker.extracted, len(worker.errors)), ([one, again], 1))
        self.assertEqual(sorted(os.listdir(work)), sorted(
            ['01-02.zip', '03-04.zip', '別の04-05.zip', '案内.url', '第01巻', '第02巻', '第04巻', '第05巻']))
        self.assertEqual(A.extract_clash(ops[0])[0], '同じ名前のものがすでにあります: 第01巻')

    def test_readings(self):
        """入力した読みは、並び順と検索にだけ使う。"""
        for name in ('[か]甲', '乙', '丙'):
            write_zip(self.p('漫画', name, '01.zip'), {'1.jpg': RED})
        p = page(self.p('漫画'))
        books = L.scan([p]).books
        shelves = L.build_shelves(books)
        self.assertEqual(shelves[0].name, '甲')
        readings = {next(s for s in shelves if s.name == n).reading_key: r for n, r in (('甲', 'わ'), ('丙', 'アア'), ('乙', 'あい'))}
        got = L.build_shelves(books, readings=readings)
        self.assertEqual([(s.name, s.reading) for s in got], [('丙', 'ああ'), ('乙', 'あい'), ('甲', 'わ')])
        self.assertEqual((L.GROUPS[got[0].group], 'ああ' in got[0].search), ('あ', True))
        p = page(self.p('同人'), single=True)
        for names in (('甲', '本1'), ('乙', 'A', '本2'), ('乙', 'B', '本3')):
            write_folder(self.p('同人', *names), {'%d.jpg' % i: RED for i in range(3)})
        books = L.scan([p]).books
        head = L.with_headings(L.build_single_shelves(books, p))
        keys = {s.name: s.reading_key for s in head}
        got = L.with_headings(L.build_single_shelves(books, p, readings={keys['甲']: 'い', keys['乙']: 'う', keys['B']: 'あ'}))
        self.assertEqual([s.name for s in got], ['甲', '乙', 'B', 'A'])
        self.assertEqual((got[0].reading, got[1].reading), ('い', 'う'))
        got = L.with_headings(L.build_single_shelves(books, p, readings={keys['甲']: 'う', keys['乙']: 'い'}))
        self.assertEqual([s.name for s in got], ['乙', 'A', 'B', '甲'])

    def test_nest_work(self):
        """作品の棚を、別の作品の子棚にする。後から増えた巻も付いて行き、戻せば元どおりになる。"""
        for path in (('[か]甲', '01.zip'), ('[お]乙', '01.zip'), ('[お]乙', '外伝', 'a.zip'), ('[ち]丙', '01.zip')):
            write_zip(self.p(*path), {'1.jpg': RED})
        p = page(self.root)
        books = L.scan([p]).books
        key = {s.name: s.key for s in L.build_shelves(books)}
        by = {os.path.relpath(b.path, self.root).replace(os.sep, '/'): b for b in books}
        children = {key['乙']: {'name': '乙', 'kana': 'お', 'shelves': [{'id': '1', 'name': '外伝', 'folders': [self.p('[お]乙', '外伝')]}]},
                    key['甲']: {'name': '甲', 'kana': 'か', 'shelves': [{'id': '2', 'name': '外伝', 'folders': []}]}}
        places = {by['[ち]丙/01.zip'].path: [key['乙'], '']}

        def shown(c, pl):
            return [(s.name, s.parent, [os.path.relpath(b.path, self.root) for b in s.books]) for s in L.build_shelves(books, children=c, places=pl)]
        before = shown(children, places)
        c, pl, child_id = L.nest_work(children, places, key['乙'], '乙', (key['甲'], '甲', 'か'))
        got = L.build_shelves(books, children=c, places=pl)
        self.assertEqual([(s.name, s.parent, len(s.books), s.nested) for s in got],
                         [('甲', '', 1, False), ('外伝', '甲', 0, False), ('乙', '甲', 2, True), ('外伝 (2)', '甲', 1, False)])
        self.assertEqual([(s.name, len(s.books)) for s in L.whole_works(got)], [('甲', 2), ('乙', 2)])   # 甲と乙の1巻は重複ではない
        write_zip(self.p('[お]乙', '02.zip'), {'1.jpg': RED})
        new = next(b for b in L.scan([p]).books if b.path.endswith('02.zip'))
        self.assertEqual(L.folder_place(new, c), [key['甲'], child_id])
        # さらに別の作品の中へ入れても、一緒に付いて行く
        c2, pl2, _ = L.nest_work(c, pl, key['甲'], '甲', (key['丙'], '丙', 'ち'))
        self.assertEqual(L.folder_place(new, c2), [key['丙'], child_id])
        c, pl = L.unnest_work(c, pl, key['甲'], child_id, '乙', 'お')
        got = shown(c, pl)
        self.assertEqual([(n, a, b) for n, a, b in got if n != '外伝 (2)'], [x for x in before if x[2] != ['[お]乙\\外伝\\a.zip']])
        self.assertIn(('外伝 (2)', '乙', ['[お]乙\\外伝\\a.zip']), got)

    def test_change_parent(self):
        """同人誌モードの棚を、ほかの棚の中へ入れる・出す・名前を変える。"""
        for path in (('甲', 'x', '本1'), ('甲', '本2'), ('乙', 'y', '本3'), ('乙', 'y', 'z', '本4'), ('丙', '本5')):
            write_folder(self.p(*path), {'%d.jpg' % i: RED for i in range(3)})
        p = page(self.root, single=True)
        books = L.scan([p]).books
        names = lambda *n: [['', x] for x in n]
        state = [{}, {}, []]        # renames, moves, made

        def shown():
            return {'/'.join(n[1] for n in s.names): sorted(b.title for b in s.books)
                    for s in L.build_single_shelves(books, p, renames=state[0], moves=state[1], made=[n for _, n in state[2]])}

        def change(old, new):
            renames, moved, made = L.rename_shelf(books, p, names(*old), names(*new), state[1], state[0], state[2])
            state[0], state[2] = renames, made
            for b, to in moved.items():
                state[1].pop(b.path, None)
                if to is not None:
                    state[1][b.path] = to
        first = shown()
        self.assertEqual(first, {'甲': ['本2'], '甲/x': ['本1'], '乙': [], '乙/y': ['本3'], '乙/y/z': ['本4'], '丙': ['本5']} if '乙' in first else
                         {'甲': ['本2'], '甲/x': ['本1'], '乙/y': ['本3'], '乙/y/z': ['本4'], '丙': ['本5']})
        change(['甲'], ['丙', '甲'])
        self.assertEqual({k: v for k, v in shown().items() if v},
                         {'丙': ['本5'], '丙/甲': ['本2'], '丙/甲/x': ['本1'], '乙/y': ['本3'], '乙/y/z': ['本4']})
        change(['丙'], ['丁'])         # 入れた先の名前を変えても、離れない
        change(['丁', '甲'], ['丁', '己'])
        self.assertEqual({k: v for k, v in shown().items() if '丁' in k}, {'丁': ['本5'], '丁/己': ['本2'], '丁/己/x': ['本1']})
        change(['乙', 'y'], ['丁', '己', 'y'])      # 3段より深い棚は、1つ上にまとまる
        self.assertEqual({k: v for k, v in shown().items() if v},
                         {'丁': ['本5'], '丁/己': ['本2'], '丁/己/x': ['本1'], '丁/己/y': ['本3', '本4']})
        change(['丁', '己', 'y'], ['y'])
        self.assertEqual({k: v for k, v in shown().items() if v},
                         {'丁': ['本5'], '丁/己': ['本2'], '丁/己/x': ['本1'], 'y': ['本3'], 'y/z': ['本4']})
        change(['y'], ['乙', 'y'])
        change(['丁', '己'], ['甲'])
        change(['丁'], ['丙'])
        self.assertEqual((shown(), state[0]), (first, {}))     # 元どおりなら、何も覚えていない
        # 棚の key の付け替え
        a, b = L.shelf_key(1, names('甲')), L.shelf_key(1, names('丙', '甲'))
        go, back = L.moved_key(1, names('甲'), names('丙', '甲')), L.moved_key(1, names('丙', '甲'), names('甲'))
        for old, new, order in ((a[0], b[0], True), (a[1], L.subs_key(b[0]), True), (a[0] + 'x', b[0] + '//x', True), (a[0], b[0], False)):
            self.assertEqual((go(old, order), back(new, order)), (new, old))
        self.assertEqual(go(a[1]), b[0])
        self.assertEqual(go(a[1] + '違う', True), a[1] + '違う')

    def test_titles_and_guess(self):
        """棚の名前の変更と、推測した読み。推測が頭文字の印と違えば使わない。"""
        for name in ('なに', '[こ]古見', '[か]漢字', 'ABC'):
            write_zip(self.p(name, '01.zip'), {'1.jpg': RED})
        p = page(self.root)
        books = L.scan([p]).books
        keys = {s.name: s.work_key for s in L.build_shelves(books)}
        guess = {'なに？': 'なに', '古見': 'ふるみ', '漢字': 'かんじ'}.get
        got = L.build_shelves(books, titles={keys['なに']: 'なに？'}, guess=lambda n: guess(n, ''))
        self.assertEqual([(s.name, s.reading) for s in got], [('漢字', 'かんじ'), ('古見', ''), ('なに？', 'なに'), ('ABC', '')])
        self.assertEqual((got[2].original, got[2].books[0].label, 'なに' in got[2].search), ('なに', '1', True))
        got = L.build_shelves(books, readings={keys['古見']: 'こみ'}, guess=lambda n: guess(n, ''))
        self.assertEqual({s.name: s.reading for s in got}['古見'], 'こみ')
        import yomi
        if yomi.available():
            self.assertEqual([yomi.guess(n) for n in ('銀魂', '君に届け！', 'BLEACH', '')], ['ぎんたま', 'きみにとどけ', '', ''])

    def test_trash_check(self):
        """ごみ箱へ移す前の確認。最後の1冊、書庫の中の1巻、別の本が入ったフォルダは移せない。"""
        import trash as T
        from types import SimpleNamespace as N
        for name in ('a.zip', 'b.zip'):
            write_zip(self.p(name), {'1.jpg': RED})
        write_folder(self.p('本'), {'1.jpg': RED})
        with open(self.p('本', 'メモ.txt'), 'w') as f:
            f.write('x')
        a, b, folder = (N(path=self.p(n), kind=k) for n, k in (('a.zip', 'archive'), ('b.zip', 'archive'), ('本', 'folder')))
        everything = [a, b, folder]
        real, T.bin_problem = T.bin_problem, lambda path, size: ''
        try:
            self.assertEqual(T.check(a, [b], everything), ('', []))
            self.assertIn('最後の1冊', T.check(a, [], everything)[0])
            self.assertIn('最後の1冊', T.check(a, [N(path=self.p('ない.zip'), kind='archive')], everything)[0])
            self.assertIn('何巻も', T.check(N(path=self.p('a.zip', '01'), kind='part'), [b], everything)[0])
            self.assertIn('展開した', T.check(N(path=self.p('本') + os.sep, kind='tree'), [a], everything)[0])
            self.assertIn('見つかりません', T.check(N(path=self.p('ない.zip'), kind='archive'), [b], everything)[0])
            problem, notes = T.check(folder, [a], everything)
            self.assertEqual((problem, 'メモ.txt' in notes[0]), ('', True))
            inner = N(path=self.p('本', '別.zip'), kind='archive')
            write_zip(inner.path, {'1.jpg': RED})
            self.assertIn('別の本', T.check(folder, [a], everything + [inner])[0])
            self.assertIn('最後の1冊', T.check(folder, [inner], everything)[0])      # 残る本がそのフォルダの中
        finally:
            T.bin_problem = real
        self.assertEqual(T.bin_problem(self.p('a.zip'), 100), '')
        self.assertIn('上限', T.bin_problem(self.p('a.zip'), 2 ** 60))
        self.assertIn('ごみ箱がありません', T.bin_problem(r'\\server\share\a.zip', 1))

    def test_find_missing(self):
        import duplicates as D
        write_zip(self.p('a.zip'), {'1.jpg': RED})
        seen, paths = set(), [self.p('a.zip'), self.p('b.zip'), 'Q:' + os.sep + 'x.zip']
        self.assertEqual(D.find_missing(paths, seen), {self.p('b.zip')})     # 外れているドライブは削除とみなさない
        os.remove(self.p('a.zip'))
        self.assertEqual(D.find_missing(paths, seen), set(paths[:2]))

    def test_quick_scan(self):
        for v in (1, 2):
            write_folder(self.p('[さ]作品', '作品 %d' % v), {'%d.jpg' % i: RED for i in range(3)})
        write_zip(self.p('[さ]作品', '作品 1.zip'), {'1.jpg': RED})
        first = L.scan([page(self.root)])
        known = {b.path: b.mtime for b in first.books if b.kind == 'folder'}
        self.assertEqual(len(known), 2)
        again = L.scan([page(self.root)], known=known)
        self.assertEqual([b.row() for b in again.books], [b.row() for b in first.books])
        self.assertEqual(again.pairs, first.pairs)
        for i in range(3):
            os.remove(self.p('[さ]作品', '作品 2', '%d.jpg' % i))
        os.utime(self.p('[さ]作品', '作品 2'), (1, 1))
        self.assertEqual(len(L.scan([page(self.root)], known=known).books), 1)

    def test_author(self):
        self.assertEqual(L.clean_author(['入間 人間', 'のん', '入間人間', 'Mary Sue', '']), '入間人間、のん、Mary Sue')
        store = L.Store(self.data)
        store.db.execute('ALTER TABLE books DROP COLUMN author')       # v0.3.1 の一覧
        for name in ('a.epub', 'b.zip'):
            store.db.execute('INSERT INTO books (path, kind, title, series_name, series_key, kana, mtime, size, state) '
                             "VALUES (?, 'archive', 't', 's', 'k', '', 1, 1, 1)", (name,))
        store.close()
        store = L.Store(self.data)
        self.assertEqual({b.path: (b.state, b.author) for b in store.load()}, {'a.epub': (0, ''), 'b.zip': (1, '')})
        store.close()

    def test_chosen_cover(self):
        write_folder(self.p('b'), {'1.jpg': RED, '2.jpg': BLUE, '3.jpg': RED})
        out = os.path.join(self.data, 't.jpg')
        from PIL import Image
        for image, want in (('2.jpg', 'blue'), ('消えた.jpg', 'red'), (None, 'red')):
            covers.create_cover(self.p('b'), 'folder', out, image=image)
            r, _, b = Image.open(out).convert('RGB').resize((1, 1)).getpixel((0, 0))
            self.assertEqual('blue' if b > r else 'red', want)
        self.assertTrue(covers.preview_cover(self.p('b'), 'folder', '2.jpg', None)['data'])
        book, = L.scan([page(self.root)]).books
        store = L.Store(self.data)
        store.set_cover_image(book, '2.jpg')
        store.close()
        store = L.Store(self.data)
        self.assertEqual(store.covers, {book.path: '2.jpg'})
        store.set_cover_image(book, None)
        self.assertEqual(store.covers, {})
        store.close()

    def test_single_shelves(self):
        for title, want in (('(C95) [サークル (作者)] 題名 (元の作品) [DL版]', '題名 (元の作品)'), ('C95 題名', '題名'),
                            ('【C101】［作者］題名 2', '題名 2'), ('[作者]', '[作者]'), ('C95', 'C95'), ('恋(上)', '恋(上)')):
            self.assertEqual(L.work_title(title), want)
        pages = {'%d.jpg' % i: RED for i in range(3)}
        for names in (('作品甲', '作者A', 'C95 い'), ('作品甲', '作者A', 'C96 あ'), ('作品甲', '作者B', '本', '前半'),
                      ('作品甲', '直下'), ('[あ]作品乙', '本1'), ('単独',)):
            write_folder(self.p(*names), pages)
        p = page(self.root, single=True)
        books = L.scan([p]).books

        def show(orders={}):
            return [(s.parent, s.name, [s.label(b) for b in s.books]) for s in
                    L.build_single_shelves(books, p, orders=orders)]
        base = [('', '作品乙', ['本1']), ('作品甲', '作者A', ['い', 'あ']), ('作品甲', '作者B', []), ('作品甲', '本', ['前半']),
                ('作品甲', '分類なし', ['直下']), ('', '分類なし', ['単独'])]
        self.assertEqual(show(), base)
        shelves = L.build_single_shelves(books, p)
        heads = [(s.name, s.heading, s.total) for s in L.with_headings(shelves) if s.heading]
        self.assertEqual(heads, [('作品甲', 3, 4)])
        self.assertEqual(shelves[1].places, [self.p('作品甲', '作者A')])
        self.assertEqual(shelves[4].places, [self.p('作品甲', '直下')])
        a, b = shelves[1], shelves[2]
        orders = {a.key: ['c96 あ'], a.parent_key: [b.key, a.key], L.top_key(1): [a.parent_key]}
        self.assertEqual(show(orders), [('作品甲', '作者B', []), ('作品甲', '本', ['前半']), ('作品甲', '作者A', ['あ', 'い']),
                                        ('作品甲', '分類なし', ['直下']), base[0], base[5]])
        # 作品フォルダを1つだけ登録しても、親棚になる
        q = page(works=[self.p('作品甲')], single=True)
        got = L.build_single_shelves(L.scan([q]).books, q)
        self.assertEqual([(s.parent, s.name) for s in got], [(x[0], x[1]) for x in base[1:5]])
        import duplicates as D
        self.assertEqual(D.find_groups(shelves), [])

    def test_grandchild_shelves(self):
        """作品＞キャラ名＞シリーズ名。孫棚は子棚のすぐ後に並び、移動・改名・並び替えが効く。"""
        pages = {'%d.jpg' % i: RED for i in range(3)}
        for names in (('甲', 'A', '直'), ('甲', 'A', '続', '本1'), ('甲', 'A', '続', '深い', '本2'), ('甲', 'A', '前', '本3'),
                      ('甲', 'B', '続', '本4'), ('甲', 'C', '本5')):
            write_folder(self.p(*names), pages)
        p = page(self.root, single=True)
        books = L.scan([p]).books
        by, moves, renames, made = {b.title: b for b in books}, {}, {}, []

        def build(orders={}):
            return L.build_single_shelves(books, p, orders=orders, moves=moves, made=made, renames=renames)

        def show(shelves):
            return [(s.above, s.name, sorted(b.title for b in s.books)) for s in shelves]
        base = [('', 'A', ['直']), ('A', '前', ['本3']), ('A', '続', ['本1', '本2']), ('', 'B', []), ('B', '続', ['本4']), ('', 'C', ['本5'])]
        got = build()
        self.assertEqual(show(got), base)
        a, first, second = got[:3]
        self.assertEqual(second.places, [self.p('甲', 'A', '続')])
        self.assertIn('a', second.search)               # 子棚の名前でも見つかる
        self.assertEqual({s.parent for s in got}, {'甲'})
        head = L.with_headings(got)
        self.assertEqual([(s.name, s.heading, s.subs, s.total) for s in head if s.heading or s.subs],
                         [('甲', 3, 0, 6), ('A', 0, 2, 4), ('B', 0, 1, 1)])
        only = L.with_headings([second])                # 絞り込みで孫棚だけが残っても、上の見出しが出る
        self.assertEqual([(s.name, s.heading, s.subs, s.total) for s in only[:2]], [('甲', 1, 0, 2), ('A', 0, 1, 2)])
        self.assertEqual((only[1].key, only[1].names, len(only)), (a.key, a.names, 3))
        # 孫棚の並びは、子棚の本の並びとは別に覚える
        self.assertEqual([s.name for s in build({L.subs_key(a.key): [second.key, first.key], a.key: ['直']})[:3]], ['A', '続', '前'])
        moves[by['本1'].path] = [['', '甲'], ['', 'C'], ['', '新']]
        got = build()
        self.assertEqual(show(got)[-2:], [('', 'C', ['本5']), ('C', '新', ['本1'])])
        self.assertEqual((got[0].places, got[2].places), ([by['直'].path], [by['本2'].path]))   # 移した本を巻き込まない
        moves.clear()
        # 同じ名前の孫棚が別の子棚にあっても、変わるのは1つだけ
        renames, change, made = L.rename_shelf(books, p, [('', '甲'), ('', 'A'), ('', '続')], [('', '甲'), ('', 'A'), ('', '後')],
                                               moves, renames, [[1, [['', '甲'], ['', 'A'], ['', '空']]]])
        made = [n for _, n in made]
        self.assertEqual([x[:2] for x in show(build())], [('', 'A'), ('A', '前'), ('A', '後'), ('A', '空'), ('', 'B'), ('B', '続'), ('', 'C')])
        renames, change, made = L.rename_shelf(books, p, [('', '甲'), ('', 'A')], [('', '甲'), ('', 'Z')], moves, renames, [[1, n] for n in made])
        made = [n for _, n in made]
        self.assertEqual([x[:2] for x in show(build())][-4:], [('', 'Z'), ('Z', '前'), ('Z', '後'), ('Z', '空')])
        self.assertEqual([s.name for s in L.by_added(build())], [s.name for s in build()])

    def test_details(self):
        for title, want in (('(C95) [サークル (作者)] 題名 (元)', ('作者', 'サークル')), ('C95 [サークル] 題名', ('', 'サークル')),
                            ('[DL版] [丸（角）] 題名', ('角', '丸')), ('題名 [丸]', ('', '')), ('[丸]', ('', ''))):
            self.assertEqual(L.name_credits(title), want, title)
        write_folder(self.p('作品', 'C95 [丸 (角)] 題名'), {'%d.jpg' % i: RED for i in range(3)})
        p = page(self.root, single=True)
        book, = L.scan([p]).books
        store = L.Store(self.data)
        store.set_details(book, {'title': '新しい題', 'author': ''})
        store.close()
        store = L.Store(self.data)
        shelf, = L.build_single_shelves([book], p, details=store.details)
        self.assertEqual(shelf.info(book), {'title': '新しい題', 'author': '', 'circle': '丸'})
        self.assertEqual(shelf.label(book), '新しい題')
        self.assertTrue(all(w in shelf.search_text(book) for w in ('新しい題', '丸', 'c95', '作品')))
        store.set_details(book, {})
        self.assertEqual(shelf.info(book), {'title': '題名', 'author': '角', 'circle': '丸'})
        self.assertNotIn('新しい題', shelf.search_text(book))
        store.close()

    def test_moves_and_made(self):
        pages = {'%d.jpg' % i: RED for i in range(3)}
        for names in (('甲', 'A', '本1'), ('甲', 'A', '本2'), ('甲', 'B', '本1'), ('乙', '直下')):
            write_folder(self.p(*names), pages)
        p = page(self.root, single=True)
        books = {os.path.relpath(b.path, self.root): b for b in L.scan([p]).books}
        one, two, other = (books[os.path.join('甲', *x)] for x in (('A', '本1'), ('A', '本2'), ('B', '本1')))
        store = L.Store(self.data)

        def show(made=(), orders={}):
            shelves = L.build_single_shelves(books.values(), p, orders=orders, moves=store.moves, made=made)
            return {(s.parent, s.name): s for s in shelves}
        store.set_move(one, [('', '甲'), ('', 'B')])
        got = show()
        b = got['甲', 'B']
        self.assertEqual(b.books, [one, other])
        self.assertEqual(set(b.places), {one.path, os.path.dirname(other.path)})
        self.assertEqual(got['甲', 'A'].places, [two.path])     # フォルダごとだと移した本を巻き込む
        # 同じ名前の本が並んでも、順番を決められる
        for order in ([one, other], [other, one]):
            self.assertEqual(show(orders={b.key: L.order_ids(order)})['甲', 'B'].books, order)
        made = [[['', '新'], ['', '子']], [['', '新']], [['', '空']]]
        got = show(made)
        self.assertEqual({k for k in got if k[0] == '新' or k[1] == '空'}, {('', '空'), ('新', '子')})
        self.assertTrue(got['新', '子'].made and not got['新', '子'].books and not got['甲', 'A'].made)
        store.close()
        store = L.Store(self.data)
        self.assertEqual(show()['甲', 'B'].books, [one, other])
        store.set_move(one, None)
        self.assertEqual(show()['甲', 'A'].books, [one, two])
        store.close()

    def test_inner_volumes(self):
        def look(**folders):
            return L.inner_volumes([('%s/%03d.jpg' % (f, i)).lstrip('/') for f, n in folders.items() for i in range(n)])
        self.assertEqual(look(**{'作品 全2巻/作品 第2巻': 9, '作品 全2巻/作品 第1巻': 9, '作品 全2巻/外伝': 5}),
                         ['作品 全2巻/' + x for x in ('作品 第1巻', '作品 第2巻', '外伝')])
        self.assertEqual(look(**{'v01/a': 9, 'v01/b': 9, 'v02': 9, 'おまけ': 1}), ['v01', 'v02'])
        self.assertEqual(look(**{'作品 01': 60, '作品 02': 60}), ['作品 01', '作品 02'])
        for folders in ({'画集/絵 1': 12, '画集/絵 2': 12}, {'第1話': 60, '第2話': 60}, {'ch 1': 60, 'ch 2': 60}, {'作品/第01巻': 90},
                        {'第1巻 第1話': 20, '第1巻 第2話': 20}, {'': 50, '第1巻': 9, '第2巻': 9}, {'甲': 9, '乙': 9, '第1巻': 9, '第2巻': 9}):
            self.assertEqual(look(**folders), [], folders)
        self.assertEqual(L.guess_series('作品 全11巻'), '作品')

    def test_spans_in_one_file(self):
        """「作品/01-05巻/第01巻」のように、何巻分かをまとめたフォルダの中の巻に分ける。"""
        def look(folders, n=9):
            return L.inner_volumes(['%s/%03d.jpg' % (f, i) for f in folders for i in range(n)])

        def span(name, a, b, form='第%02d巻'):
            return ['作品/%s/%s' % (name, form % i) for i in range(a, b + 1)]
        both = span('01-05巻', 1, 5) + span('06-10巻', 6, 10)
        self.assertEqual(look(both), both)
        self.assertEqual(look(both[:5]), both[:5])
        for names in (span('第01巻～第05巻', 1, 5) + span('第06巻～第10巻', 6, 10), span('v01-05', 1, 5, '%02d') + span('v06-10', 6, 10, '%02d'),
                      both[:5] + ['作品/06巻', '作品/07巻'], both + ['作品/おまけ']):
            self.assertEqual(sorted(look(names)), sorted(names))
        self.assertEqual(look(['作品/01-05巻', '作品/06-10巻']), ['作品/01-05巻', '作品/06-10巻'])     # 合本はそのまま
        self.assertEqual(look(span('01-05巻', 1, 5, '第%d話')), [])
        self.assertEqual(look(both + ['作品/11-12巻/第10巻', '作品/11-12巻/第11巻']), [])       # 同じ巻が2つある
        self.assertEqual([L.volume_span(x) for x in ('作品 01-05巻', '第05巻', '2024-05', '05-01巻', '作品 1~10', '全5巻')],
                         [(1, 5), None, None, None, (1, 10), None])

    def test_inside_rule_change(self):
        """分け方が変わったら、影響のある書庫だけ調べ直す。"""
        store = L.Store(self.data)
        for path, names in (('a', []), ('b', ['作品/01-05巻', '作品/06-10巻']), ('c', ['作品/01-05巻/第01巻', '作品/01-05巻/第02巻'])):
            store.db.execute('INSERT INTO insides VALUES (?,1,1,?)', (path, json.dumps(names)))
        store.db.execute('DELETE FROM meta')
        store.close()
        for _ in range(2):
            store = L.Store(self.data)
            self.assertEqual(set(store.insides), {'c'})
            store.close()
        self.assertEqual(L.real_file('D:\\a\\作品.zip\\中\\第01巻'), 'D:\\a\\作品.zip')

    def test_many_volumes_in_one_file(self):
        path, colors = self.p('[作者] 作品 全3巻.zip'), {1: RED, 2: BLUE, 3: RED}
        with zipfile.ZipFile(path, 'w') as z:
            for v, color in colors.items():
                for i in range(v + 2):
                    z.writestr('作品 全3巻/作品 第%d巻/%d.jpg' % (v, i), color)
        self.assertEqual(covers.look_inside(path), ['作品 全3巻/作品 第%d巻' % v for v in colors])
        pages = [page(self.root)]
        store = L.Store(self.data)
        whole, = store.apply_scan(L.scan(pages), pages)
        self.assertTrue(store.needs_look(whole))
        store.set_tags(whole, ['印'])
        store.set_inside(whole, covers.look_inside(path))
        store.close()
        store = L.Store(self.data)
        self.assertFalse(store.needs_look(whole))
        books = store.apply_scan(L.scan(pages, insides=store.insides), pages)
        shelf, = L.build_shelves(books)
        self.assertEqual((shelf.name, [b.label for b in shelf.books], {b.kind for b in books}), ('[作者] 作品', ['1', '2', '3'], {'part'}))
        self.assertEqual([store.tags.get(b.path) for b in shelf.books], [['印']] * 3)
        self.assertEqual({b.file for b in books}, {path})
        second = shelf.books[1]
        out = os.path.join(self.data, 'x.jpg')
        covers.create_cover(second.path, 'part', out)
        with Image.open(out) as im:
            self.assertGreater(im.getpixel((5, 5))[2], 150)         # 2巻だけが青い
        self.assertEqual(covers.measure(second.path, 'part')['pages'], 4)
        self.assertEqual(covers.list_pages(second.path, 'part')['names'], ['%d.jpg' % i for i in range(4)])
        import duplicates as D
        self.assertEqual(D.find_missing([second.path], set()), set())
        # 1冊に戻す。中の巻の記録は残し、解凍したら引き継ぐ
        for i, b in enumerate(shelf.books):
            store.set_date(b.path, '200%d' % (5 - i))
            store.set_read(b, True, 10 + i)
        joined = store.apply_scan(L.scan(pages), pages)
        store.mark_volumes(joined)
        b, = joined
        self.assertEqual((b.kind, b.volumes, b.label, L.volume_name(b.label), b.order), ('archive', 3, '1～3', '第1～3巻', (0, 1.0, 0)))
        self.assertEqual((store.dates[path], store.reads[path], store.dates[second.path]), ('2003', 12, '2004'))
        import lift
        self.assertEqual(lift.by_title([b], '作品')[path], os.path.splitext(os.path.basename(path))[0])
        out_folder = os.path.join(self.root, 'x', '作品 第2巻')
        store.carry_parts(path, [os.path.dirname(out_folder), out_folder])
        self.assertEqual((store.dates[out_folder], store.reads[out_folder], store.tags[out_folder]), ('2004', 11, ['印']))
        self.assertNotIn(os.path.dirname(out_folder), store.dates)
        books = store.apply_scan(L.scan(pages, insides=store.insides), pages)       # 設定で分けることもできる
        self.assertEqual([x.kind for x in books], ['part'] * 3)
        # 1巻だけを隠す・別の本棚へ移す
        hide, move = page(self.root, excludes=[second.path]), L.new_page(2, '別', works=[second.path])
        self.assertEqual(sorted(b.title for b in L.scan([hide], insides=store.insides).books), ['作品 第1巻', '作品 第3巻'])
        got = {b.title: b.page for b in L.scan([pages[0], move], insides=store.insides).books}
        self.assertEqual(got, {'作品 第1巻': 1, '作品 第2巻': 2, '作品 第3巻': 1})
        # 同人誌モードでも、書庫をフォルダとは数えない
        self.assertEqual([len(s.names) for s in L.build_single_shelves(books, page(self.root, single=True))], [0])
        os.utime(path, (1, 1))      # 書庫が変わったら、調べ直すまで1冊に戻す
        self.assertEqual([b.kind for b in L.scan(pages, insides=store.insides).books], ['archive'])
        os.remove(path)
        self.assertEqual(D.find_missing([second.path], set()), {second.path})
        store.close()

    def test_old_japanese_zip(self):
        path = self.p('古い.zip')
        with zipfile.ZipFile(path, 'w') as z:
            for v in (1, 2):
                for i in range(3):
                    z.writestr('XXXXXX%d/%d.jpg' % (v, i), RED)
        with open(path, 'rb') as f:
            raw = f.read()
        with open(path, 'wb') as f:
            f.write(raw.replace(b'XXXXXX1', b'v1\xff\xfd\xfe__'))
        covers.look_inside(path)                                    # Shift_JIS として読めない名前でも落ちない
        name = '表第1巻'.encode('cp932')
        with open(path, 'wb') as f:
            f.write(raw.replace(b'XXXXXX1', name[:7]).replace(b'XXXXXX2', name[:4] + b'2' + name[5:7]))
        self.assertEqual(covers.look_inside(path), ['表第1巻', '表第2巻'])
        self.assertEqual(len(covers.list_pages(path + '\\表第2巻', 'part')['names']), 3)

    def test_children(self):
        pages = {'%d.jpg' % i: RED for i in range(3)}
        for names in (('[さ]作品', '第01巻'), ('[さ]作品', '第02巻'), ('[さ]作品', 'ファンブック', '公式ガイド'),
                      ('[さ]作品', '画集', '画集 第01巻'), ('[ほ]別', '第01巻'), ('[ほ]別', '作品 設定集')):
            write_folder(self.p(*names), pages)
        books = L.scan([page(self.root)]).books
        by = {b.title: b for b in books}
        key = by['第02巻'].series_key
        base = L.build_shelves(books)
        self.assertEqual([(s.name, len(s.books)) for s in base], [('作品', 4), ('別', 2)])
        children = {key: {'name': '作品', 'kana': 'さ', 'shelves': [
            {'id': '1', 'name': '本', 'folders': [self.p('[さ]作品', 'ファンブック')]}, {'id': '2', 'name': '絵', 'folders': []}]}}
        places = {}

        def show(orders={}, books=books):
            got = L.build_shelves(books, orders=orders, children=children, places=places)
            return [(s.parent, s.name, [s.label(b) for b in s.books]) for s in got]
        self.assertEqual(show()[1:], [('作品', '本', ['公式ガイド']), ('作品', '絵', []), ('', '別', show()[3][2])])
        write_folder(self.p('[さ]作品', 'ファンブック', '後から'), pages)       # 後から増えた本も子棚に入る
        self.assertEqual(show(books=L.scan([page(self.root)]).books)[1][2], ['公式ガイド', '後から'])
        places[by['画集 第01巻'].path] = [key, '2']
        places[by['作品 設定集'].path] = [key, '2']                # 別の作品からも移せる
        self.assertEqual(show()[2:], [('作品', '絵', ['作品 設定集', '画集 第01巻']), ('', '別', ['1'])])
        pair = [by['画集 第01巻'], by['作品 設定集']]
        self.assertEqual(show({key + '//2': L.order_ids(pair), key: [key + '//2']})[1], ('作品', '絵', ['画集 第01巻', '作品 設定集']))
        got = L.build_shelves(books, children=children, places=places)
        self.assertEqual([(s.name, len(s.books)) for s in L.whole_works(got)], [('作品', 5), ('別', 1)])
        self.assertEqual(len(got[0].books), 2)                  # 合わせても、元の棚は変わらない
        self.assertEqual([s.heading for s in L.with_headings(got)], [0] * 4)
        self.assertEqual([(s.name, s.heading, s.total) for s in L.with_headings(got[1:])][0], ('作品', 2, 3))
        places[by['公式ガイド'].path] = [key, '']                  # 子棚のフォルダから、本編の棚へ
        self.assertEqual(show()[1][2], [])
        places[by['第01巻' if by['第01巻'].series_key == key else '第02巻'].path] = ['1/name:ない', '']     # 移した先がなければ元の棚
        self.assertEqual(len(show()[0][2]), 3)
        gone = [b for b in books if b.series_key != key and b.title != '作品 設定集']
        self.assertEqual([x[1] for x in show(books=gone)], ['別'])       # 本のなくなった作品は、子棚ごと出さない

    def test_rename_shelf(self):
        pages = {'%d.jpg' % i: RED for i in range(3)}
        for names in (('甲', 'A', '本1'), ('甲', 'A', '本2'), ('甲', 'B', '本3'), ('乙', 'A', '本4'), ('乙', '直下')):
            write_folder(self.p(*names), pages)
        p = page(self.root, single=True)
        books = L.scan([p]).books
        by = {b.title: b for b in books}
        moves, renames, made = {by['本3'].path: [['', '甲'], ['', 'A']]}, {}, [[1, [['', '甲'], ['', '空']]], [2, [['', '甲']]]]

        def rename(old, new):
            nonlocal renames, made
            renames, change, made = L.rename_shelf(books, p, old, new, moves, renames, made)
            for b, names in change.items():
                moves.pop(b.path) if names is None else moves.update({b.path: names})

        def show():
            got = L.build_single_shelves(books, p, moves=moves, made=[n for i, n in made if i == 1], renames=renames)
            return {(s.parent, s.name): [b.title for b in s.books] for s in got}
        base = show()
        rename([('', '甲'), ('', 'A')], [('', '甲'), ('', '新')])     # 移した本も付いてくる。別の親棚の A は変わらない
        self.assertEqual(show(), {('甲', '新'): ['本1', '本2', '本3'], ('甲', '空'): [], ('乙', 'A'): ['本4'], ('乙', '分類なし'): ['直下']})
        rename([('', '甲')], [('こ', '親')])
        self.assertEqual(show(), {('親', '新'): ['本1', '本2', '本3'], ('親', '空'): [], ('乙', 'A'): ['本4'], ('乙', '分類なし'): ['直下']})
        self.assertIn([2, [['', '甲']]], made)      # 別の本棚の棚は変えない
        write_folder(self.p('甲', 'A', '本5'), pages)       # 後から増えた本も、変えた名前の棚に入る
        books = L.scan([p]).books
        self.assertIn('本5', show()['親', '新'])
        books = [b for b in books if b.title != '本5']
        rename([('こ', '親'), ('', '新')], [('こ', '親'), ('', 'A')])
        rename([('こ', '親')], [('', '甲')])
        self.assertEqual((show(), renames), (base, {}))
        rename([('', '甲')], [('', '乙')])          # ある棚と同じ名前にすると、まとまる
        self.assertEqual(show()['乙', 'A'], ['本1', '本2', '本3', '本4'])

    def test_tags(self):
        write_zip(self.p('甲', 'a.zip'), {'a.jpg': RED})
        write_zip(self.p('甲', 'b.zip'), {'a.jpg': BLUE})
        a, b = sorted(L.scan([page(self.root)]).books, key=lambda x: x.path)
        store = L.Store(self.data)
        many = ['タグ%d' % i for i in range(500)]
        store.set_tags(a, many)
        store.set_tags(b, ['タグ10', '別'])
        store.close()
        store = L.Store(self.data)
        self.assertEqual(store.tags[a.path], many)
        counts = store.tag_counts()
        self.assertEqual((len(counts), counts['タグ10'], list(counts)[2]), (501, 2, 'タグ2'))
        self.assertEqual(store.tag_counts([b]), {'タグ10': 1, '別': 1})
        store.set_tags(b, [])
        self.assertNotIn(b.path, store.tags)
        store.close()

    def test_marks_and_memo(self):
        """評価・お気に入り・メモが残り、場所を変えた本にも付いていく。"""
        write_zip(self.p('甲', 'a.zip'), {'a.jpg': RED})
        p = page(self.root)
        store = L.Store(self.data)
        (a,) = store.apply_scan(L.scan([p]), [p])
        store.set_rating(a, 4)
        store.set_favorite(a, True)
        store.set_memo(a, '  ここが好き\n2行目 ')
        store.close()
        store = L.Store(self.data)
        self.assertEqual((store.ratings[a.path], store.favorites[a.path], store.memos[a.path]),
                         (4, True, 'ここが好き\n2行目'))
        os.rename(self.p('甲', 'a.zip'), self.p('甲', 'b.zip'))
        (b,) = store.apply_scan(L.scan([p]), [p])
        self.assertEqual((store.ratings.get(b.path), b.path in store.favorites, store.memos.get(b.path)),
                         (4, True, 'ここが好き\n2行目'))
        store.set_rating(b, 0)
        store.set_favorite(b, False)
        store.set_memo(b, '  ')
        self.assertEqual((store.ratings, store.favorites, store.memos), ({}, {}, {}))
        store.close()

    def test_volume_name(self):
        self.assertEqual([L.volume_name(x) for x in ('12', '1.5', '3上', '下', '2024年7月号', '番外編')],
                         ['第12巻', '第1.5巻', '第3巻 上', '下巻', '2024年7月号', '番外編'])

    def test_follow_moved_books(self):
        """エクスプローラーで動かした本に、入力した情報が付いていく。"""
        write_zip(self.p('甲', 'A', 'x.zip'), {'a.jpg': RED})
        write_folder(self.p('甲', 'A', 'y'), {'%d.jpg' % i: RED for i in range(3)})
        write_folder(self.p('甲', 'A', 'z'), {'%d.jpg' % i: RED for i in range(3)})
        for n, name in enumerate(('x.zip', 'y', 'z')):
            os.utime(self.p('甲', 'A', name), (10 ** 9 + n * 100,) * 2)
        p = page(self.root, single=True)
        store = L.Store(self.data)

        def books():
            return {os.path.basename(b.path): b for b in store.apply_scan(L.scan([p]), [p])}
        for b in books().values():
            store.set_tags(b, [b.title])
            store.set_details(b, {'circle': '丸' + b.title})
            store.set_move(b, [['', '移した先']])
        os.makedirs(self.p('乙', 'B'))
        os.rename(self.p('甲', 'A', 'x.zip'), self.p('乙', 'B', 'x2.zip'))
        os.rename(self.p('甲', 'A', 'y'), self.p('乙', 'B', 'y'))
        os.rename(self.p('甲'), self.p('丙'))       # z は上のフォルダの名前だけが変わる
        got = books()
        for name, title in (('x2.zip', 'x'), ('y', 'y'), ('z', 'z')):
            path = got[name].path
            self.assertEqual((store.tags.get(path), store.details.get(path)), ([title], {'circle': '丸' + title}))
            self.assertEqual(path in store.moves, name == 'z')
        store.close()
        store = L.Store(self.data)
        self.assertEqual(len(store.tags), 3)
        # 片方が残っている(コピーした)だけなら、元の本の情報は動かさない
        import shutil
        shutil.copy2(self.p('乙', 'B', 'x2.zip'), self.p('丙', 'copy.zip'))
        got = books()
        self.assertTrue(got['x2.zip'].path in store.tags and got['copy.zip'].path not in store.tags)
        store.close()

    def test_find_shift(self):
        import random
        from PIL import Image

        def art(seed, size):        # ページごとに違う絵
            r = random.Random(seed)
            im = Image.new('L', (6, 8))
            im.putdata([r.randrange(256) for _ in range(48)])
            b = io.BytesIO()
            im.resize(size, Image.Resampling.BICUBIC).convert('RGB').save(b, 'JPEG')
            return b.getvalue()
        write_folder(self.p('a'), {'%02d.jpg' % i: art(i, (600, 800)) for i in range(20)})
        extra = {'0%d_ad.jpg' % i: art(100 + i, (300, 400)) for i in range(3)}
        write_zip(self.p('b.zip'), {**extra, **{'1%02d.jpg' % i: art(i, (300, 400)) for i in range(20)}})
        write_folder(self.p('c'), {'%02d.jpg' % i: art(500 + i, (300, 400)) for i in range(20)})
        a, b, c = ({'path': self.p(n), 'kind': k} for n, k in (('a', 'folder'), ('b.zip', 'archive'), ('c', 'tree')))
        self.assertEqual(covers.find_shift(a, b, [10, 6, 14]), 3)
        self.assertEqual(covers.find_shift(b, a, [10]), -3)
        self.assertIsNone(covers.find_shift(a, c, [10, 6, 14]))
        self.assertEqual(len(covers.list_pages(**b)['names']), 23)
        self.assertEqual(covers.read_page(**c, name='05.jpg')['width'], 300)

    def test_rar4_index(self):
        def block(kind, flags, body=b'', data=b''):
            return struct.pack('<HBHH', 0, kind, flags, 7 + len(body)) + body + data

        def entry(name, flags=0x8000, data=b'abc'):
            return block(0x74, flags, struct.pack('<IIBIIBBHI', len(data), 9, 2, 0, 0, 29, 0x33, len(name), 32) + name,
                         data)
        path = self.p('a.rar')
        with open(path, 'wb') as f:
            f.write(b'Rar!\x1a\x07\x00' + block(0x73, 8, bytes(6)) + entry(b'd\\1.jpg') + entry(b'\x83a.jpg\0xx')
                    + entry(b'readme.txt') + entry(b'd.jpg', 0x80E0, b'') + entry(b'3.PNG') + block(0x7b, 0x4000))
        self.assertEqual(covers.count_rar4_images(path), 3)

    def test_bad_books(self):
        write_zip(self.p('none.zip'), {'a.txt': b'x'})
        write_zip(self.p('bad_image.zip'), {'a.jpg': b'x' * 100, 'b.jpg': RED})
        with open(self.p('garbage.rar'), 'wb') as f:
            f.write(os.urandom(20000))
        open(self.p('empty.zip'), 'wb').close()
        for name in ('none.zip', 'garbage.rar', 'empty.zip'):
            with self.assertRaises(covers.CoverError):
                self.color(self.p(name))
        self.assertEqual(self.color(self.p('bad_image.zip')), 'red')    # 次の画像で代用

    def test_reads_and_new(self):
        """開いた(既読にした)本と、走査で新しく見つかった本(新着)。"""
        import time
        write_zip(self.p('甲', 'a.zip'), {'a.jpg': RED})
        os.utime(self.p('甲', 'a.zip'), (10 ** 9,) * 2)
        p = page(self.root)
        store = L.Store(self.data)
        (a,) = store.apply_scan(L.scan([p]), [p])
        # 初めて並べる本棚の本は、全部が新着にならないよう更新日時を追加日にする
        self.assertEqual(a.added, 10 ** 9)
        self.assertFalse(store.is_new(a))
        write_zip(self.p('乙', 'x.zip'), {'a.jpg': RED})       # 作ったばかりのファイルでも、初回の走査では新着にしない
        q = L.new_page(2, '別', [self.p('乙')])
        p = L.new_page(1, '漫画', [self.p('甲')])
        books = {b.title: b for b in store.apply_scan(L.scan([p, q]), [p, q])}
        self.assertEqual((store.is_new(books['a']), store.is_new(books['x'])), (False, False))
        write_zip(self.p('甲', 'b.zip'), {'a.jpg': RED})
        books = {b.title: b for b in store.apply_scan(L.scan([p, q]), [p, q])}
        del books['x']
        a, b = books['a'], books['b']
        self.assertEqual(a.added, 10 ** 9)                      # 前からある本の追加日は変わらない
        self.assertLess(abs(b.added - time.time()), 60)
        self.assertEqual((store.is_new(a), store.is_new(b)), (False, True))
        self.assertFalse(store.is_new(b, days=0))                # 0 日なら印を付けない
        self.assertFalse(store.is_new(b, now=time.time() + L.NEW_DAYS * 86400 + 1))     # 期間が過ぎた
        self.assertEqual([s.name for s in L.by_added(L.build_shelves(list(books.values())))], ['b', 'a'])
        store.set_read(b, True)                                  # 開くと新着ではなくなる
        self.assertEqual((store.is_read(b), store.is_new(b)), (True, False))
        store.close()
        store = L.Store(self.data)
        loaded = {x.title: x for x in store.load()}
        self.assertEqual((loaded['b'].added, store.is_read(loaded['b']), store.is_read(loaded['a'])),
                         (b.added, True, False))
        os.rename(self.p('甲', 'b.zip'), self.p('甲', 'c.zip'))   # 名前を変えても、既読と追加日は付いていく
        (c,) = [x for x in store.apply_scan(L.scan([p, q]), [p, q]) if x.title == 'c']
        self.assertEqual((c.added, store.is_read(c), store.is_new(c)), (b.added, True, False))
        store.set_read(c, False)
        self.assertEqual((store.reads, store.is_new(c)), ({}, True))
        store.close()

    def test_added_column_migration(self):
        """v0.12.0 までの一覧(追加日の列がない)を、表紙を作り直さずに引き継ぐ。"""
        import sqlite3
        os.makedirs(self.data)
        db = sqlite3.connect(os.path.join(self.data, 'library.db'))
        db.execute('PRAGMA user_version=%d' % L.DB_VERSION)
        db.execute('CREATE TABLE books (path TEXT PRIMARY KEY, kind TEXT, title TEXT, series_key TEXT, '
                   'series_name TEXT, kana TEXT, mtime INTEGER, size INTEGER, state INTEGER, error TEXT, '
                   "page INTEGER, folder TEXT, spine INTEGER, color TEXT, publisher TEXT, author TEXT DEFAULT '')")
        db.execute("INSERT INTO books VALUES ('x.zip', 'archive', 'x', '1/name:|x', 'x', '', 12345, 9, 1, '', 1, '', "
                   "1, '#fff', '出版社', '作者')")
        db.commit()
        db.close()
        store = L.Store(self.data)
        (x,) = store.load()
        self.assertEqual((x.state, x.spine, x.publisher, x.added, x.fresh), (L.READY, 1, '出版社', 12345, 0))
        self.assertFalse(store.is_new(x))
        store.close()

    def test_by_added(self):
        """追加日順: 子棚は元の作品と、同人誌モードでは同じ親棚の棚とまとめて動く。"""
        pages = {'%d.jpg' % i: RED for i in range(3)}
        for names in (('[あ]古い', '第01巻'), ('[い]新しい', '第01巻'), ('[い]新しい', '外伝', '外伝1'),
                      ('[う]中', '第01巻')):
            write_folder(self.p(*names), pages)
        books = L.scan([page(self.root)]).books
        added = {'古い': 100, '新しい': 300, '外伝1': 50, '中': 200}
        for b in books:
            b.added = added.get(b.title, added.get(b.series_name))
        key = next(b.series_key for b in books if b.series_name == '新しい')
        children = {key: {'name': '新しい', 'kana': 'い', 'shelves': [
            {'id': '1', 'name': '外伝', 'folders': [self.p('[い]新しい', '外伝')]}]}}
        got = L.by_added(L.build_shelves(books, children=children))
        self.assertEqual([s.name for s in got], ['新しい', '外伝', '中', '古い'])
        for b in books:
            b.added = 999 if b.title == '外伝1' else added.get(b.series_name)
        got = L.by_added(L.build_shelves(books, children=children))
        self.assertEqual([s.name for s in got], ['新しい', '外伝', '中', '古い'])
        # 同人誌モード
        single = L.build_single_shelves(books, page(self.root, single=True))
        order = [s.parent or s.name for s in L.by_added(single)]
        self.assertEqual(order[0], '新しい')
        self.assertEqual(order.index('中') < order.index('古い'), True)

    def test_originals_untouched(self):
        write_zip(self.p('作品', '1.zip'), {'a.jpg': RED})
        write_folder(self.p('作品', '2'), {'%d.jpg' % i: RED for i in range(3)})

        def snapshot():
            return {os.path.join(d, f): (digest(os.path.join(d, f)),
                                         os.stat(os.path.join(d, f)).st_mtime_ns)
                    for d, _, fs in os.walk(self.root) for f in fs}
        before = snapshot()
        for b in L.scan([page(self.root)]).books:
            self.color(b.path, b.kind)
        self.assertEqual(snapshot(), before)



def ndl(*books, total=None):
    """国立国会図書館サーチの返事。books: (題名, 巻, レーベル, 発売, 作者, 出版社)"""
    def one(title, volume, label, date, author='岩明, 均, 1960-', publisher='講談社'):
        def named(tag, text):
            return '<d:%s><r:Description><r:value>%s</r:value></r:Description></d:%s>' % (tag, text, tag) if text else ''
        return ('<record><recordData><r:RDF xmlns:r="r" xmlns:d="d" xmlns:t="t" xmlns:f="f"><d:BibResource><t:title>x</t:title>%s%s%s'
                '<t:creator><f:Agent><f:name>%s</f:name></f:Agent></t:creator><d:creator>岩明均 著</d:creator>'
                '<t:publisher><f:Agent><f:name>%s</f:name></f:Agent></t:publisher><t:date>%s</t:date><t:issued>%s</t:issued>'
                '</d:BibResource></r:RDF></recordData></record>') % (named('title', title), named('volume', volume),
                                                                   named('seriesTitle', label), author, publisher, date, date[:4])
    return ('<searchRetrieveResponse xmlns="z"><numberOfRecords>%d</numberOfRecords><records>%s</records></searchRetrieveResponse>'
            % (len(books) if total is None else total, ''.join(one(*b) for b in books))).encode()


class Sections(unittest.TestCase):
    def test_parse(self):
        """「第6部 … 1」は6巻ではなく、第6部の1巻。"""
        s = 'ジョジョの奇妙な冒険'
        for title, order, label in ((s + ' 第6部 ストーンオーシャン 1', (0.5, 6, 1.0, 0), '第6部 1'),
                                    (s + ' 第六部 第17巻', (0.5, 6, 17.0, 0), '第6部 17'), (s + ' Part 7 SBR v03', (0.5, 7, 3.0, 0), '第7部 3'),
                                    (s + ' 第十二期 2', (0.5, 12, 2.0, 0), '第12期 2'),
                                    (s + ' 第3部', (0, 3.0, 0), '3'), (s + ' 第3部 (2002)', (0, 3.0, 0), '3'), (s + ' 第3部 完', (0, 3.0, 0), '3'),
                                    (s + ' 63', (0, 63.0, 0), '63'), (s + ' 第3話', (0, 3.0, 0), '3')):
            self.assertEqual(L.parse_volume(title, s), (order, label), title)
        self.assertEqual([L.volume_name(x) for x in ('第6部 1', '第6部 3上', '12')], ['第6部 第1巻', '第6部 第3巻 上', '第12巻'])
        self.assertEqual([L.without_section(x) for x in ('第6部 ストーンオーシャン', '第6部', '作品 第6部')], ['ストーンオーシャン', '', '作品 第6部'])

    def test_duplicates(self):
        import duplicates
        with tempfile.TemporaryDirectory() as root:
            for name in ['作品 1', '作品 2', '作品 6', '別 6'] + ['作品 第6部 石 %d' % i for i in (1, 2, 6)] + ['作品 球 1', '作品 球 2']:
                write_folder(os.path.join(root, '作品', name), {'%d.jpg' % k: RED for k in range(3)})
            books = L.scan([page(root)]).books
            by = {b.title: b for b in books}

            def groups(children={}, places={}):
                return [sorted(b.title for b in v) for _, v in duplicates.find_groups(L.whole_works(L.build_shelves(books, children=children, places=places)))]
            self.assertEqual(sorted(groups()), [['作品 1', '作品 球 1'], ['作品 2', '作品 球 2'], ['作品 6', '別 6']])
            main = L.build_shelves(books)[0]
            self.assertEqual([b.label for b in main.books][-3:], ['第6部 1', '第6部 2', '第6部 6'])       # 本編の後ろに並ぶ
            self.assertEqual(L.volume_labels(main.books[-3:]), ['1', '2', '6'])
            self.assertEqual(L.volume_labels(main.books)[-1], '第6部 6')
            children = {main.key: {'name': '作品', 'kana': '', 'shelves': [{'id': '1', 'name': '第7部 球', 'folders': []}]}}
            places = {by['作品 球 %d' % i].path: [main.key, '1'] for i in (1, 2)}
            child = L.build_shelves(books, children=children, places=places)[1]
            self.assertEqual((child.numbered, [child.label(b) for b in child.books]), (True, ['1', '2']))
            stone = {by['作品 第6部 石 %d' % i].path: [main.key, '1'] for i in (1, 2, 6)}
            child = L.build_shelves(books, children=children, places=stone)[1]
            self.assertEqual([child.label(b) for b in child.books], ['1', '2', '6'])        # 部の名前は出さない
            child = L.build_shelves(books, children=children, places={**places, by['作品 1'].path: [main.key, '1']})[1]
            self.assertEqual((child.numbered, child.label(by['作品 1'])), (False, '作品 1'))       # 同じ巻があれば題名を出す
            self.assertEqual(groups(children, places), [['作品 6', '別 6']])      # 題名に部がなくても、棚の名前で見分ける


class Worker(unittest.TestCase):
    def test_shelf_gone(self):
        """本棚が強制終了されて結果を返せなくなった裏方は、エラーを出さずに終わる。"""
        proc = subprocess.Popen([sys.executable, os.path.join(BASE, 'launcher.py'), '--worker'],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        ask = (json.dumps({'do': 'inside', 'path': 'C:/ない.zip'}) + '\n').encode()
        proc.stdin.write(ask)
        proc.stdin.flush()
        self.assertIn(b'"ok"', proc.stdout.readline())      # ふだんは返事をする
        proc.stdout.close()
        proc.stdin.write(ask)
        proc.stdin.close()
        error = proc.stderr.read()
        proc.stderr.close()
        self.assertEqual((proc.wait(20), error), (0, b''))


class Biblio(unittest.TestCase):
    def test_dates(self):
        for texts, date in ((['2013.08.09', '2013'], '2013-08-09'), (['2014.8', '2014'], '2014-08'), (['[2013]'], '2013'),
                            (['2013年8月9日'], '2013-08-09'), (['２０１３／８'], '2013-08'), (['2013.13'], '2013'),
                            (['2022.4 (96刷)'], ''), (['不明'], ''), ([], '')):
            self.assertEqual(biblio.date_of(texts), date, texts)
        self.assertEqual([L.show_date(d) for d in ('2013-08-09', '2014-08', '2013', '')], ['2013年8月9日', '2014年8月', '2013年', ''])
        for d in ('2013-08-09', '2014-08', '2013'):
            self.assertEqual(biblio.date_of([L.show_date(d)]), d)

    def test_names(self):
        self.assertEqual([biblio.person(n) for n in ('岩明, 均, 1960-', '岩明　均', 'Isayama, Hajime')], ['岩明均', '岩明均', 'Hajime Isayama'])

    def test_editions(self):
        """通常版・完全版・別の作品を分ける。"""
        total, records = biblio.read(ndl(
            *[('寄生獣', str(i), 'KCDX', '2014.%d' % i) for i in range(1, 4)],
            *[('寄生獣 : 完全版. %d' % i, str(i), 'アフタヌーンKCDX ; %d' % i, '2003.%d' % i) for i in range(1, 3)],
            ('寄生獣リバーシ', '1', 'アフタヌーンKC', '2018.8', '太田, モアレ'),
            ('寄生獣 フルカラー版(001)', '', '寄生獣 フルカラー版', '2014-02-21'),
            ('寄生獣', '1', 'KCDX', '2015.4')))
        self.assertEqual((total, len(records)), (8, 8))
        found = biblio.editions(records, '寄生獣', ['1', '2'])
        self.assertEqual([(e['title'], e['sub'], e['label'], e['author'], e['exact']) for e in found[:2]],
                         [('寄生獣', '完全版', 'アフタヌーンKCDX', '岩明均', True), ('寄生獣', '', 'KCDX', '岩明均', True)])
        self.assertEqual(found[0]['found'], {'1': '2003-01', '2': '2003-02'})
        self.assertEqual(found[1]['found'], {'1': '2014-01', '2': '2014-02'})     # 重版ではなく、早いほう
        color = next(e for e in found if e['title'] == '寄生獣 フルカラー版')
        self.assertEqual((color['label'], color['volumes']), ('', {'1': '2014-02-21'}))
        self.assertIn('寄生獣リバーシ', [e['title'] for e in found if not e['exact']])

    def test_reading_in_title(self):
        """巻によって題名に読みが入っていても、1つの版にまとめる。0巻は題名が違っても入れる。"""
        records = biblio.read(ndl(('斉木楠雄のΨ (サイ) 難', '1', 'ジャンプ・コミックス', '2012.9'), ('斉木楠雄のΨ(サイ)難', '2', 'ジャンプ・コミックス', '2013.5'),
                                  ('斉木楠雄のΨ難', '3', 'ジャンプコミックス', '2015.2'),
                                  ('超能力者斉木楠雄のΨ (サイ) 難 : 短編集. 0', '0', 'ジャンプ・コミックス', '2012.5'),
                                  ('斉木楠雄のΨ (サイ) 難', '1', 'ジャンプremix', '2020.6')))[1]
        best = biblio.editions(records, '斉木楠雄のΨ難', list('0123'))[0]
        self.assertEqual((best['title'], best['found']), ('斉木楠雄のΨ難', {'0': '2012-05', '1': '2012-09', '2': '2013-05', '3': '2015-02'}))
        self.assertEqual([biblio.bare(t) for t in ('鬼滅の刃(ヤイバ)', '甲(アニメ)', 'かな(カナ)', '乙(上)')], ['鬼滅の刃', '甲(アニメ)', 'かな(カナ)', '乙(上)'])

    def test_title_changed(self):
        """途中の巻から題名の書き方が変わった続きは、まとめる。別の作品は、まとめない。"""
        first = [('Sket dance', str(i), 'ジャンプ・コミックス', '2012.%d' % i) for i in range(1, 4)]

        def found(*more):
            return [(e['title'], len(e['volumes'])) for e in biblio.editions(
                biblio.read(ndl(*first, *more))[1], 'SKET DANCE', [str(i) for i in range(1, 6)])]
        go = [('スケット・ダンス', '4', 'ジャンプ・コミックス', '2013.2'), ('スケット・ダンス', '5', 'ジャンプ・コミックス', '2013.4')]
        self.assertEqual(found(*go), [('Sket dance', 5)])
        for more in ([('別の話', '1', 'ジャンプ・コミックス', '2013.2'), ('別の話', '4', 'ジャンプ・コミックス', '2013.5')],    # 1巻からある
                     [('別の話', '4', 'ジャンプ・コミックス', '2010.2')],                    # 発売日が巻の順でない
                     [('別の話', '4', '別のレーベル', '2013.2')], [('別の話', '4', 'ジャンプ・コミックス', '2013.2', '別人')]):
            self.assertEqual(found(*more)[0], ('Sket dance', 3), more)
            self.assertEqual(len(found(*more)), 2)

    def test_label_romanized(self):
        """レーベルの書き方が違う巻が、抜けた所にちょうど入るならまとめる。別の版は、まとめない。"""
        main = [('刃牙', str(i), '少年チャンピオン・コミックス', '1992.%d' % (i * 2)) for i in (2, 3, 5)]

        def found(*more):
            return [len(e['volumes']) for e in biblio.editions(
                biblio.read(ndl(*main, *more))[1], '刃牙', [str(i) for i in range(1, 6)])]
        self.assertEqual(found(('刃牙', '1', 'Shōnen champion comics', '1992.3'), ('刃牙', '4', 'Shōnen champion comics', '1992.9')), [5])
        for more in ([('刃牙', '1', 'ワイド版', '2003.9')], [('刃牙', '1', 'ワイド版', '2003.9'), ('刃牙', '2', 'ワイド版', '2003.10')],
                     [('刃牙', '9', 'ワイド版', '2003.9')], [('刃牙 : 完全版', '1', 'Shōnen champion comics', '1992.3')]):
            self.assertEqual(found(*more), [3, len(more)], more)

    def test_search_more(self):
        """足りない巻があるときだけ、題名のはじめと作者名で探し直す。"""
        first = biblio.read(ndl(('斉木楠雄のΨ難', '1', 'J', '2012.9'), ('斉木楠雄のΨ難', '3', 'J', '2013.9')))[1]
        with mock.patch.object(biblio, '_get', side_effect=lambda q, start: asked.append(q) or ndl(
                ('斉木楠雄のΨ難', '1', 'J', '2012.9'), ('斉木楠雄のΨ(サイ)難', '2', 'J', '2013.1'))):
            asked = []
            self.assertEqual([r['volume'] for r in biblio.search_more(first, '斉木楠雄のΨ難', list('123'))], ['2'])
            self.assertIn('title="斉木楠雄の" AND creator="岩明均"', asked[0])
            asked = []
            self.assertEqual((biblio.search_more(first, '斉木楠雄のΨ難', ['1', '3']), biblio.search_more(first, '別の本', ['1', '2']), asked), ([], [], []))
        self.assertEqual([biblio.head_of(t) for t in ('進撃の巨人', '甲乙', 'ワン☆ツー')], ['進撃の', '甲乙', 'ワン'])

    def test_only_books(self):
        data = ndl(('甲', '1', '', '2013'), ('甲', '2', '', '2013')).replace(
            b'<t:title>x', '<d:materialType xmlns:s="s" s:label="映像資料"/><t:title>x'.encode(), 1)
        self.assertEqual([r['volume'] for r in biblio.read(data)[1]], ['2'])

    def test_label_changed(self):
        """途中でレーベル名の書き方が変わった版は、1つにまとめる。同じ巻のある別の版とは分ける。"""
        records = biblio.read(ndl(*[('進撃', str(i), '講談社コミックス', '2010.%d' % i) for i in range(1, 3)],
                                  ('進撃', '3', '講談社コミックスマガジン', '2010.12'),
                                  *[('進撃', str(i), 'BILINGUAL', '2013.%d' % i) for i in range(1, 3)]))[1]
        self.assertEqual([len(e['volumes']) for e in biblio.editions(records, '進撃', ['1', '2', '3'])], [3, 2])

    def test_publisher_renamed(self):
        """出版社の名前が変わって出し直された巻は、最初の発売日にする。"""
        records = biblio.read(ndl(*[('鋼', str(i), 'ガンガンコミックス', '2003.%d' % i, '荒川弘', 'スクウェア・エニックス') for i in range(1, 6)],
                                  *[('鋼', str(i), 'ガンガンコミックス', '2002.%d' % i, '荒川弘', 'エニックス') for i in range(1, 3)]))[1]
        found = biblio.editions(records, '鋼', ['1', '2', '3'])
        self.assertEqual([(e['publisher'], e['found']) for e in found],
                         [('スクウェア・エニックス', {'1': '2002-01', '2': '2002-02', '3': '2003-03'})])

    def test_match(self):
        self.assertEqual(biblio.match(['1', '上', '9'], {'1': 'a', '上': 'b', '2': 'c'}), {'1': 'a', '上': 'b'})
        self.assertEqual(biblio.match(['読切の本'], {'1': 'a'}), {'読切の本': 'a'})     # 1冊だけの作品
        self.assertEqual(biblio.match(['1'], {'': 'a'}), {'1': 'a'})
        self.assertEqual(biblio.match(['2'], {'1': 'a'}), {})

    def test_search(self):
        """決まった件数ずつ、順番に取る。途中でやめたら、そこまでを返す。"""
        with mock.patch.object(biblio, 'PAGE', 200), mock.patch.dict(biblio._kept, clear=True), mock.patch.object(biblio, '_get', side_effect=lambda q, start: asked.append((q, start)) or ndl(('甲', '1', '', '2013'), total=450)):
            asked = []
            records, total = biblio.search('甲"乙', '丙')
            self.assertEqual((len(records), total, [s for _, s in asked]), (3, 450, [1, 201, 401]))
            self.assertEqual(asked[0][0], 'title="甲 乙" AND creator="丙" AND ' + biblio.BOOKS)
            asked = []
            biblio.search('甲', digital=True, stopped=lambda: len(asked) == 1)
            self.assertEqual(asked, [('title="甲" AND dpid="jpro-online"', 1)])

    def test_errors(self):
        self.assertEqual(biblio.read(b'<a><diagnostic><message>Record does not exist</message></diagnostic></a>'), (0, []))
        for data in (b'<html', b'<searchRetrieveResponse><diagnostics/></searchRetrieveResponse>'):
            self.assertRaises(biblio.BiblioError, biblio.read, data)
        with mock.patch.object(biblio, 'INTERVAL', 0), mock.patch.object(biblio, 'RETRY', (0, 0)):
            for error in (biblio.urllib.error.HTTPError('u', 429, '', {}, None), biblio.urllib.error.URLError('x'), TimeoutError()):
                with mock.patch.object(biblio.urllib.request, 'urlopen', side_effect=error):
                    self.assertRaises(biblio.BiblioError, biblio.search, '甲')
            with mock.patch.object(biblio, '_ask', side_effect=[biblio._Busy('x'), biblio._Busy('x'), b'ok']) as ask:       # 混雑は頼み直す
                self.assertEqual((biblio._get('q', 1), ask.call_count), (b'ok', 3))

    def test_store_and_order(self):
        """発売日を覚え、場所が変わっても引き継ぐ。発売日の順に並べる。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, 'c')
            for name, n in (('甲', 2), ('乙', 1), ('丙', 1)):
                for i in range(n):
                    write_folder(os.path.join(root, name, '%s %02d' % (name, i + 1)), {'%d.jpg' % k: RED for k in range(3)})
            store = L.Store(os.path.join(tmp, 'data'))
            books = {b.title: b for b in store.apply_scan(L.scan([page(root)]), [page(root)])}
            store.set_date(books['甲 01'].path, '2001-05')
            store.set_date(books['甲 02'].path, '2020')
            store.set_date(books['乙 01'].path, '2010-01-02')
            shelves = L.build_shelves(list(books.values()))
            self.assertEqual([s.name for s in L.by_date(shelves, store.dates)], ['甲', '乙', '丙'])
            self.assertEqual({s.name: s.released for s in L.set_released(shelves, store.dates)},
                             {'甲': '2001-05', '乙': '2010-01-02', '丙': ''})
            store.set_date(books['乙 01'].path, '2000-01-02')
            self.assertEqual([s.name for s in L.by_date(shelves, store.dates, True)], ['乙', '甲', '丙'])
            store.set_date(books['乙 01'].path, '')
            os.rename(os.path.join(root, '甲', '甲 01'), os.path.join(root, '甲', '別 01'))
            store.close()
            store = L.Store(os.path.join(tmp, 'data'))
            self.assertEqual(len(store.dates), 2)
            old = store.load()
            moved = L.Book(old[0].path + 'x', *old[0].row()[1:])
            store.set_date(old[0].path, '1999')
            store.set_skip(old[0].path, True)
            store._carry(old[0], moved)
            self.assertEqual((moved.path in store.skips, old[0].path in store.skips), (True, False))
            self.assertEqual((store.dates.get(moved.path), old[0].path in store.dates), ('1999', False))
            store.close()


class Titles(unittest.TestCase):
    """本の題名も見る照合と、ウィキペディアの書誌情報。"""

    @staticmethod
    def record(title, volume, date, label='文庫'):
        return {'title': title, 'sub': '', 'volume': volume, 'label': label, 'publisher': '社', 'authors': ['作者'], 'date': date}

    def test_side_story(self):
        """1つの棚に本編と「SS」がある。巻数のない本は1巻、「99.9」は番外の巻。"""
        import biblio as B
        r = self.record
        records = [r('甲作品', '', '2013-03'), r('甲作品', '2', '2013-09'), r('甲作品', '3', '2014-08'), r('甲作品99.9', '', '2023-11'),
                   r('甲作品SS', '', '2023-11'), r('甲作品SS', '2', '2024-11'), r('甲作品SS', '3', '2026-09')]
        labels = ['1', '2', '3', '99.9', '甲作品SS', '2']
        names = ['甲作品1', '甲作品2', '甲作品3', '甲作品99.9', '甲作品SS', '甲作品ＳＳ２']
        main, side = B.editions(records, '甲作品', labels, names)
        self.assertEqual(main['dates'], ['2013-03', '2013-09', '2014-08', '2023-11', None, None])
        self.assertEqual((side['dates'], side['part']), ([None] * 4 + ['2023-11', '2024-11'], True))
        self.assertFalse(main['part'])

    def test_first_volume(self):
        import biblio as B
        r = self.record
        found, = B.editions([r('甲公式ファンブック', '', '2025-01'), r('甲公式ファンブック', '2', '2026-01')], '甲 ファンブック',
                            ['公式ファンブック - 社 & 作者', '2'], ['甲公式ファンブック - 社 & 作者', '甲公式ファンブック（２） - 社 & 作者'])
        self.assertEqual((found['dates'], found['part']), (['2025-01', '2026-01'], False))
        # 2巻より後の日付なら、1巻ではない
        found, = B.editions([r('甲', '', '2027-01'), r('甲', '2', '2026-01')], '甲', ['1', '2'])
        self.assertEqual(found['found'], {'2': '2026-01'})
        # 題名が本の名前にない棚は、これまでどおり巻数だけで合わせる
        found, = B.editions([r('甲完全版', '1', '2002-01'), r('甲完全版', '2', '2002-02')], '甲', ['1', '2'], ['甲 1', '甲 2'])
        self.assertEqual(len(found['found']), 2)
        self.assertIsNone(B.after_title('甲99.9', '甲99'))

    def test_wikipedia(self):
        import biblio as B
        import wikipedia as W
        source = """
== 書誌情報 ==
=== 小説 ===
* 作者（著）・絵師（イラスト{{Efn2|8巻まで}}）、旧社→社〈甲文庫〉、既刊4巻
** 『甲作品』2013年3月10日初版発行（同日発売<ref>{{Cite web|title=『乙』2000年1月1日発売}}</ref>）、{{ISBN|1}}
** 『甲作品2』2014年1月10日初版発行（12月28日発売）
** 『甲作品SS』2023年11月10日発売
=== 漫画 ===
* [[人物|画家]] 『甲作品』 [[社]]〈[[雑誌#欄|コミックス]]〉、全2巻
*# 「副題」2004年4月7日第1刷発行（4月2日発売<ref name="a" />）
*#* 限定版 同日発売
*# 2004年7月2日発売
=== 新装版 ===
{| class="wikitable"
|+ 画家『甲作品 新装版』社〈新コミックス〉、全2巻
! 巻数 !! 発売日 !! ISBN
|-
! 1
| 2018年6月27日<ref>x</ref> || {{ISBNT|1}}
|-
! 2
| style="color:red" | 2019年1月26日 || {{ISBNT|2}}
|}
== 映像 ==
{| class="wikitable"
! 巻 !! 発売日 !! 規格品番
|-
| 1 || 2020年1月1日 || A-1
|}
"""
        records = W.read(source, '甲作品 (漫画)')
        self.assertEqual([(r['title'], r['label'], r['volume'], r['date']) for r in records], [
            ('甲作品', '甲文庫', '', '2013-03-10'), ('甲作品', '甲文庫', '2', '2013-12-28'), ('甲作品SS', '甲文庫', '', '2023-11-10'),
            ('甲作品', 'コミックス', '1', '2004-04-02'), ('甲作品', 'コミックス', '2', '2004-07-02'),
            ('甲作品 新装版', '新コミックス', '1', '2018-06-27'), ('甲作品 新装版', '新コミックス', '2', '2019-01-26')])
        self.assertEqual((records[0]['publisher'], records[0]['authors'], records[3]['authors']), ('社', ['作者'], ['画家']))
        self.assertEqual(B.editions(records, '甲作品', ['1', '2'])[0]['found'].keys(), {'1', '2'})
        # 見出しのない表は、記事の名前を題名にする。映像の表は読まない
        table = '{|\n!巻!!初版発刊日付\n|-\n!1\n|第一集||2005年9月16日\n|}\n'
        self.assertEqual([(r['title'], r['date']) for r in W.read('== 単行本 ==\n' + table, '乙 (漫画)')], [('乙', '2005-09-16')])
        self.assertEqual(W.read('== 放送 ==\n' + table, '乙'), [])
        page = {'query': {'pages': [{'title': '甲作品', 'revisions': [{'slots': {'main': {'content': source}}}]}, {'title': '甲作品 (漫画)', 'missing': True}]}}
        W._kept.clear()
        with mock.patch.object(W, '_ask', return_value=page) as ask:
            self.assertEqual((len(W.search('甲作品')[0]), W.search('甲作品')[1], ask.call_count), (7, ['甲作品'], 1))
        with mock.patch.object(W, '_ask', return_value={'batchcomplete': True}) as ask:
            self.assertEqual((W.search('ない作品'), ask.call_count), (([], []), 2))
        W._kept.clear()


class Upcoming(unittest.TestCase):
    """これから出る巻。"""

    @staticmethod
    def record(title, volume, date, label='甲コミックス', authors=('作者',), sub=''):
        return {'title': title, 'sub': sub, 'volume': volume, 'label': label, 'publisher': '社', 'authors': list(authors), 'date': date}

    def test_plans(self):
        import upcoming as U
        r = self.record
        edition = {'title': '甲', 'sub': '', 'label': '甲・コミックス', 'publisher': '社', 'volumes': {'1': '2025-01', '2': '2026-06-10', '3': ''}}

        def plans(*records, author='作者', **k):
            return U.plans({**edition, **k}, author, records, '2026-12')
        self.assertEqual(plans(r('甲', '4', '2027-02'), r('甲', '4', '2027-02-09'), r('甲', '3', '2026-12-20'), r('甲', '5', '2027-05')),
                         {'3': '2026-12-20', '4': '2027-02-09', '5': '2027-05'})
        # 別の題名、もう出た巻の特装版、番号の離れた版、番号のない本
        self.assertEqual(plans(r('続・甲', '4', '2027-02'), r('甲', '2', '2027-01'), r('甲', '14', '2027-02'), r('甲', '', '2027-02'), r('甲', '4', '')), {})
        # レーベルが違うときは、作者も同じで、ちょうど次の巻だけ
        self.assertEqual(plans(r('甲', '4', '2027-02', 'KC')), {'4': '2027-02'})
        self.assertEqual(plans(r('甲', '5', '2027-02', 'KC'), r('甲', '4', '2027-02', '文庫', ['作者', '別の人'])), {})
        self.assertEqual(plans(r('甲', '4', '2027-02', 'KC'), author=''), {})
        self.assertEqual(plans(r('小説　甲5', '', '2027-02-12'), title='小説 甲', volumes={'4': '2026-01'}), {'5': '2027-02-12'})
        self.assertEqual(plans(r('甲', '1', '2027-02'), volumes={'': '2020'}), {})

    def test_recognize(self):
        """今の発売日とほぼ同じ版だけに、記録を付ける。"""
        import upcoming as U
        r = self.record
        records = [r('甲', str(v), '201%d-03-10' % v) for v in (1, 2, 3, 4, 5, 6)] + [r('甲', str(v), '202%d-03-10' % v, '文庫') for v in (1, 2, 3)]

        def found(*dates, records=records):
            with mock.patch.object(U.wikipedia, 'search', return_value=(records, ['甲'])):
                labels = [str(i + 1) for i in range(len(dates))]
                e = U.recognize('甲', labels, ['甲 ' + v for v in labels], dates)
                return e and (e['label'], len(e['volumes']), e['source'])
        self.assertEqual(found('2011-03', '2012-04', '2013'), ('甲コミックス', 6, 'wikipedia'))      # 1か月の違いは同じ
        self.assertEqual(found('2021-03', '', '2023-03-10'), ('文庫', 3, 'wikipedia'))
        self.assertIsNone(found('2011-03', '2015-04', '2019'))
        self.assertIsNone(found('', ''))
        self.assertEqual(found('2011-03'), ('甲コミックス', 6, 'wikipedia'))
        self.assertIsNone(found('2011-03', '2012-03', records=records + [r('甲', str(v), '201%d-04' % v, '別') for v in (1, 2)]))      # 決まらない
        self.assertIsNone(found('2011-03', records=[]))

    def test_batches(self):
        import upcoming as U
        titles = ['題%d' % i for i in range(10)] + ['A B', '題1', '甲"?']
        self.assertEqual([len(b) for b in U.batches(titles)], [8, 3, 1])
        self.assertEqual(U.batches(titles)[-1], ['A B'])
        with mock.patch.object(biblio, '_get', return_value=b''), mock.patch.object(biblio, 'read', return_value=(0, [])):
            U.ask(['甲', '乙'], '2026-12')
            U.ask(['A B'], '2026-12')
            self.assertEqual([c.args[0] for c in biblio._get.call_args_list], [
                'title any "甲 乙" AND from="2026-12" AND dpid="jpro-book"', 'title="A B" AND from="2026-12" AND dpid="jpro-book"'])

    def test_record(self):
        """見つけた予定は、版の全巻と合わせて使い、版を選び直しても残る。"""
        import missing as M
        import upcoming as U
        old = {'title': '甲', 'sub': '', 'label': 'L', 'volumes': {'1': '2025-01', '2': '2026-06'}, 'plans': {'3': '2026-11', '4': '2027-01'}}
        new = U.merged(old, {'5': '2027-03'}, '2026-12', 1000)
        self.assertEqual((new['plans'], new['checked']), ({'3': '2026-11', '5': '2027-03'}, 1000))      # 出た巻は残し、なくなった予定は消す
        self.assertEqual(M.volumes_of(new), {'1': '2025-01', '2': '2026-06', '3': '2026-11', '5': '2027-03'})
        again = U.carried(new, {**old, 'plans': {}, 'volumes': {'1': '2025-01', '2': '2026-06', '3': '2026-11-20'}})
        self.assertEqual(M.volumes_of(again)['3'], '2026-11-20')
        self.assertEqual(again['plans'], {'5': '2027-03'})
        other = {**old, 'label': '文庫'}
        self.assertIs(U.carried(new, other), other)
        import time
        now = time.mktime((2026, 12, 25, 0, 0, 0, 0, 0, 0))
        self.assertTrue(U.running(old, now))
        self.assertEqual([U.just_checked({**old, 'checked': now - ago}, now) for ago in (60, 86400)], [True, False])
        self.assertFalse(U.running({'volumes': {'1': '2019-01', '2': ''}}, now))


class Labels(unittest.TestCase):
    def test_filled(self):
        """レーベルが途中で変わった作品。抜けた巻と、出し直しの日付になった巻だけを補う。"""
        import biblio as B

        def found(new, old, **other):
            base = {'title': '甲', 'sub': '', 'publisher': '社', 'authors': ['作者']}
            records = [{**base, 'label': '新', 'volume': str(v), 'date': d} for v, d in new.items()] + [
                {**base, 'label': '旧', 'volume': str(v), 'date': d, **other} for v, d in old.items()]
            return [e['volumes'] for e in B.editions(records, '甲', ['1', '2', '3', '4', '5'])]
        new = {2: '2010-02', 3: '2015-08', 4: '2011-02', 5: '2012-02'}
        both, = found(new, {1: '2009-08', 3: '2010-07', 4: '2011-02'})
        self.assertEqual(both, {'1': '2009-08', '2': '2010-02', '3': '2010-07', '4': '2011-02', '5': '2012-02'})
        for old, other in (({1: '2009-08', 3: '2010-07'}, {'authors': ['別の人']}), ({1: '2009-08', 3: '2010-07'}, {'publisher': '別の社'}),
                           ({3: '2010-07'}, {}),                                # 補う巻がない
                           ({1: '2009-08', 6: '2013-01'}, {}),                  # 先の巻がある
                           ({1: '2016-08', 3: '2010-07'}, {})):                 # 順に並ばない
            self.assertEqual(len(found(new, old, **other)), 2, (old, other))
        # 1巻の抜けた文庫版と、元の版は混ぜない
        reissue = {v: '20%02d-01' % (10 + v) for v in (2, 3, 4, 5)}
        self.assertEqual(len(found(reissue, {v: '199%d-01' % v for v in (1, 2, 3, 4)})), 2)


    def test_reprint(self):
        """増刷の本しか登録されていない巻。増刷の年を発売日にせず、ほかの巻はまとめる。"""
        import biblio as B
        for printed, issued, date in (('2018.11 (第20刷)', '2018', ''), ('2018.11 (第1刷)', '2018', '2018-11'), ('2018.11 (初刷)', '2018', '2018-11'),
                                      ('1990.8 (2018.11第20刷)', '1990', '1990'), ('2018.11 (第21刷)', '2018', ''), ('1990.8', '1990', '1990-08')):
            self.assertEqual(B._issued([printed], [issued]), date, printed)
        self.assertEqual(B._issued([], ['1990']), '1990')
        self.assertEqual(B._issued(['2018.11 (第20刷)', '1990.8'], ['2018']), '1990-08')

        def found(main, other):
            base = {'title': '甲', 'sub': '', 'publisher': '社', 'authors': ['作者']}
            records = [{**base, 'label': name, 'volume': str(v), 'date': d} for name, items in (('新', main), ('旧', other)) for v, d in items.items()]
            return B.editions(records, '甲', list('123456'))
        main = {1: '2010-01', 2: '2010-03', 3: '', 4: '2010-07', 6: '2010-11'}
        best, = found(main, {5: '2010-09'})
        self.assertEqual((len(best['volumes']), best['volumes']['3'], best['volumes']['5']), (6, '', '2010-09'))
        self.assertEqual(B.undated(best['volumes'], list('1234567')), [('3', '2010-03', '2010-07')])
        best, = found(main, {3: '2010-05', 5: '2010-09'})       # 分からない巻も補う
        self.assertEqual(best['volumes']['3'], '2010-05')
        self.assertEqual(len(found(main, {5: ''})), 2)
        self.assertEqual(len(found(main, {5: '2015-09'})), 2)
        one = {'title': '甲', 'label': '新', 'publisher': '社', 'sub': '', 'author': '作者', 'volumes': {str(v): d for v, d in main.items()}}
        two = {**one, 'title': 'こう', 'volumes': {'5': '2010-09'}}
        self.assertTrue(B.continues(one, two))
        self.assertFalse(B.continues({**one, 'volumes': {**one['volumes'], '2': ''}}, two))     # 分からない巻が多い

    def test_scattered(self):
        """作者の書き方が巻ごとに違う作品。発売日が巻の順に並ぶところだけを集める。"""
        import biblio as B

        def r(volume, date, *authors, label='社コミックス'):
            return {'title': '甲', 'sub': '', 'label': label, 'publisher': '社', 'authors': list(authors), 'volume': str(volume), 'date': date}
        main = [r(1, '1985', '原', '画'), r(2, '1985', '原', '画'), r(4, '1985-08', '原', '画')]
        reissue = [r(v, '199%d-01' % v, '原', '画', label='') for v in (1, 2, 3, 4, 5, 6)]
        rest = [r(3, '1985-06', '画'), r(5, '1986-01', '原', label=''), r(6, '1986'), r(7, '1987')]
        labels = list('1234567')

        def volumes(records):
            return sorted((e['volumes'] for e in B.editions(records, '甲', labels)), key=lambda v: v.get('1', '9'))
        first, second = volumes(main + reissue + rest)
        self.assertEqual(first, {'1': '1985', '2': '1985', '3': '1985-06', '4': '1985-08', '5': '1986-01', '6': '1986', '7': '1987'})
        self.assertEqual(second, {str(v): '199%d-01' % v for v in (1, 2, 3, 4, 5, 6)})      # 早い日付に置き換わらない
        for wrong in (r(3, '1985-06', '別人'), r(3, '1990', '画'), r(3, '1985-06', '画', label='別'), r(5, '1980')):
            self.assertIn({'1': '1985', '2': '1985', '4': '1985-08'}, volumes(main + [wrong]), wrong)

    def test_search_kept(self):
        """同じ検索は、2回目から問い合わせない。途中でやめた結果は覚えない。"""
        asked = []

        def reply(query, start):
            asked.append(start)
            return ndl(*[('甲', str(i), '社', '2020') for i in range(3)])
        with mock.patch.object(biblio, '_get', reply), mock.patch.dict(biblio._kept, clear=True):
            self.assertEqual(biblio.search('甲', stopped=lambda: True)[0], [])
            first = biblio.search('甲')
            first[0].clear()
            self.assertEqual(len(biblio.search('甲')[0]), 3)
            biblio.search('甲', digital=True)
        self.assertEqual(asked, [1, 1])

    def test_unmarked(self):
        """1冊だけ「完全版」と書かれずに登録された作品。"""
        import biblio as B

        def record(volume, date, sub='完全版', label='社コミックス'):
            return {'title': '甲', 'sub': sub, 'label': label, 'publisher': '社', 'authors': ['作者'], 'volume': str(volume), 'date': date}
        first = [record(1, '2002-12'), record(2, '2003-01'), record(4, '2003-02')]
        old = [record(v, '198%d-01' % v, '') for v in (1, 2, 3, 4, 5)]
        labels, asked = list('1234'), []

        def search(title, author='', digital=False, **more):
            asked.append((title, author))
            return first + old + [record(3, '2003-01', '')], 9
        with mock.patch.object(B, 'search', search):
            found = B.search_more(first, '甲完全版', labels)
        self.assertEqual((asked, len(found)), ([('甲', '作者')], 6))
        best = B.editions(first + found, '甲完全版', labels)[0]
        self.assertEqual((best['sub'], best['exact'], best['found']), ('完全版', True, {'1': '2002-12', '2': '2003-01', '3': '2003-01', '4': '2003-02'}))
        for wrong in (old, [record(3, '2003-01', '', '別のレーベル')], [record(3, '2003-01', ''), record(3, '2003-02', '')],
                      [record(5, '2003-03', '')]):        # 元の版・別のレーベル・決められない・最後の巻の先
            self.assertEqual(set(next(e for e in B.editions(first + wrong, '甲完全版', labels) if e['sub'])['volumes']), set('124'))


class Index(unittest.TestCase):
    """「あ か さ …」と年代のボタン。"""

    def test_letters(self):
        def shelf(key, name, kana='', reading='', parent=''):
            s = L.Series(key, name, kana).read_as({key.split('/', 1)[1]: reading})
            s.parent_key, s.child = parent, bool(parent)
            return s
        shelves = [shelf('1/a', 'ガヴリール'), shelf('1/a//1', 'いの話', parent='1/a'), shelf('1/b', '銀魂', reading='ぎんたま'),
                   shelf('1/c', '銀河', kana='ぎ'), shelf('1/d', 'BLEACH'), shelf('1/e', '「っぽい」'), shelf('1/f', '銀'), shelf('1/g', '20世紀少年')]
        self.assertEqual(L.index_letters(shelves, shelves), ['か', '', 'き', 'き', 'b', 'つ', '', '2'])
        heading = L.Series('1/b', '銀魂', '')
        heading.heading, heading.group = 1, shelves[2].group
        self.assertEqual(L.index_letters([heading], shelves), ['き'])       # 本がすべて子棚にある作品。読みは元の棚にある
        self.assertEqual((L.index_row(0), L.index_row(10)), ('あいうえお', ''))

    def test_dates(self):
        def shelf(key, *paths, parent=''):
            s = L.Series(key, key, '')
            s.parent_key, s.child = parent, bool(parent)
            s.books = [L.Book(p, 'archive', p, key, key, '', 0, 0) for p in paths]
            return s
        shelves = [shelf('1/a', 'a1', 'a2'), shelf('1/a//1', 'a3', parent='1/a'), shelf('1/b', 'b1')]
        dates = {'a1': '1985', 'a2': '1986-05', 'a3': '1991-01'}
        self.assertEqual(L.index_dates(shelves, dates), ['1991-01', None, ''])
        self.assertEqual(L.index_dates(shelves, dates, True), ['1985', None, ''])


class Missing(unittest.TestCase):
    """足りない巻と、発売日を取得していない本。"""

    @staticmethod
    def shelf(key, *labels, parent=''):
        s = L.Series(key, key, '')
        s.parent_key, s.child = parent, bool(parent)
        for v in labels:
            order, label = L.parse_volume('甲 ' + v, '甲')
            s.books.append(L.Book('%s/%s' % (key, v), 'archive', v, '1/甲', '甲', '', 0, 0))
            s.books[-1].order, s.books[-1].label = order, label
        return s

    def test_lacking(self):
        import missing as M
        volumes = {'1': '2020-01', '2': '2020-05', '3上': '2020-09', '3下': '2020-10', '4': '', '5': '2027-02', '6': '2027', '': '2020', '外伝': '2020', '0': '2019'}
        self.assertEqual(M.lacking(volumes, M.owned(['1', '3前']), '2026-12-25'), (['2', '3下', '4'], [('5', '2027-02'), ('6', '2027')]))
        self.assertEqual(M.lacking(volumes, M.owned(['1～3']), '2027-02-10'), (['4', '5', '6'], []))        # 発売月になったら足りない巻
        self.assertEqual(M.lacking({'3': '2020'}, M.owned(['3上']), '2026-12-25'), ([], []))
        self.assertEqual(M.gaps(M.owned(['3', '4', '7', '9上', '外伝'])), ['5', '6', '8'])
        self.assertEqual(M.gaps(M.owned(['外伝'])), [])
        self.assertEqual(M.ranges(['1', '2', '4', '5', '6', '8上', '9']), '1、2、4～6、8上、9')

    def test_heads(self):
        """棚の名前の横に出す項目。"""
        from PySide6.QtWidgets import QApplication
        import shelf_view as V
        from settings_dialog import HEADS, Settings, SettingsDialog
        app = QApplication.instance() or QApplication([])
        self.assertEqual(tuple(k for k, _ in HEADS), V.ALL_HEADS)
        with tempfile.TemporaryDirectory() as tmp:
            store = L.Store(tmp)
            view = V.ShelfView(store)
            view.resize(1200, 600)
            view.show()
            app.processEvents()
            shelf = self.shelf('1/甲', '1', '2')
            shelf.author, shelf.publisher, shelf.released = '作者', '出版社', '2020-01'
            view.set_shelves([shelf])

            def note():
                return view._header(0)[1].split('   ')
            self.assertEqual(note(), ['2冊', '作者', '出版社', '2020年1月'])
            view.lacks = {'1/甲': ('3～5', 3)}
            self.assertEqual(note()[-1], '足りない巻: 3～5')
            view.heads = {'author', 'lack'}
            self.assertEqual(note(), ['作者', '足りない巻: 3～5'])
            view.heads = {'author', 'count'}
            self.assertEqual(note(), ['2冊', '作者'])
            view.heads = set()
            self.assertEqual(note(), [''])
            view.heads = set(V.ALL_HEADS)
            view.lacks = {'1/甲': ('、'.join(str(i) for i in range(3, 99, 2)), 48)}        # 長すぎるときは冊数だけ
            self.assertEqual(note()[-1], '足りない巻: 48冊')
            shelf.name, view.lacks = '長い名前' * 30, {'1/甲': ('3～5', 3)}
            self.assertEqual(note()[-1], '足りない巻: 3冊')
            view.close_loader()
            view.close()
            store.close()
            settings = Settings(os.path.join(tmp, 's.json'))
            dialog = SettingsDialog(settings, 1, None)
            self.assertEqual(dialog.values()['heads'], list(V.ALL_HEADS))
            dialog.heads['lack'].setChecked(False)
            settings.update(heads=dialog.values()['heads'])
            self.assertNotIn('lack', Settings(settings.path)['heads'])
            dialog.deleteLater()

    def test_children(self):
        """子棚に分けた巻は、足りないと数えない。部ごとに1巻から始まる子棚は、別に数える。"""
        import missing as M
        main, part = self.shelf('1/甲', '1', '2', '5'), self.shelf('1/甲//1', '3', parent='1/甲')
        again = self.shelf('1/甲//2', '1', '4', parent='1/甲')
        shelves, dates = [main, part, again], {}
        edition = {'volumes': {str(i): '2020-0%d' % i for i in range(1, 7)}}
        self.assertEqual(M.lack_of(main, shelves, edition, dates).volumes, ['4', '6'])
        self.assertEqual(M.lack_of(part, shelves, edition, dates).volumes, ['6'])
        self.assertEqual(M.lack_of(main, shelves, None, dates)[1:], (['4'], [], False))
        dates['1/甲//2/4'] = '2020-04'
        self.assertEqual(M.lack_of(main, shelves, edition, dates).volumes, ['6'])       # 発売日が同じなら同じ巻
        dates['1/甲//1/3'] = '1999-01'
        self.assertEqual(M.lack_of(main, shelves, edition, dates).volumes, ['3', '6'])

    def test_undated_and_fill(self):
        import missing as M
        one, two = self.shelf('1/甲', '1', '2', '3'), self.shelf('1/乙', '1')
        editions = {'甲': {'volumes': {'1': '2020-01', '2': '2020-02', '3': ''}}}
        dates = {'1/甲/1': '2020-01'}
        self.assertEqual([(x.shelf.key, x.labels) for x in M.undated([one, two], editions, dates)], [('1/甲', ['2', '3']), ('1/乙', ['1'])])
        def left(**k):
            return [(x.shelf.key, x.labels, x.state) for x in M.undated([one, two], editions, dates, **k)]
        # 無視する棚と本
        self.assertEqual(left(skip_works={'乙': True}, skips={'1/甲/2': True}), [('1/甲', ['3'], '調べた版に、発売日の登録がない巻')])
        self.assertEqual(left(skip_works={'乙': True}, skips={'1/甲/2': True}, skipped=True), [('1/甲', ['2'], '本を無視'), ('1/乙', ['1'], '棚ごと無視')])
        everything = {b.path for s in (one, two) for b in s.books}
        self.assertEqual(M.fill([one, two], editions, dates, everything), {'1/甲/2': '2020-02'})
        self.assertEqual(M.fill([one, two], editions, dates, {'1/甲/3'}), {})

    def test_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = L.Store(tmp)
            store.set_edition('甲', {'volumes': {'1': '2020'}})
            store.close()
            store = L.Store(tmp)
            self.assertEqual(store.editions, {'甲': {'volumes': {'1': '2020'}}})
            store.set_edition('甲', None)
            store.close()
            store = L.Store(tmp)
            self.assertEqual(store.editions, {})
            store.close()

    def test_chosen(self):
        def e(label, **volumes):
            return {'title': '甲', 'sub': '', 'label': label, 'publisher': '社', 'volumes': {k[1:]: v for k, v in volumes.items()}}
        found = [e('通常', _1='2020', _2='2021'), e('文庫', _1='2022', _2='2023')]
        self.assertEqual(biblio.chosen(found, {**found[1], 'volumes': {}}, {}), 1)
        self.assertIsNone(biblio.chosen(found, {**found[1], 'label': '別'}, {}))
        self.assertEqual(biblio.chosen(found, None, {'1': '2022', '2': '2023', '3': ''}), 1)
        self.assertIsNone(biblio.chosen(found, None, {'1': '2022'}))
        self.assertEqual(biblio.chosen(found, None, {'1': '2022-05-01', '2': '2023-01'}), 1)        # 細かさだけの違い
        self.assertIsNone(biblio.chosen(found, None, {'1': '2022', '2': '2021'}))
        self.assertIsNone(biblio.chosen([found[0], found[0]], None, {'1': '2020', '2': '2021'}))

    def test_root_choice(self):
        import add_books as A
        p = page('X:/a', 'X:/b')
        root = A.Choice('登録', 'X:/a')
        found = [A.Choice('棚', 'X:/a/甲', [['k', '甲']]), A.Choice('新規', 'X:/a', new=True), root, A.Choice('登録', 'X:/b')]
        self.assertEqual([A.root_choice(found, p), A.root_choice(found, p, 'X:/b/乙')], [2, 3])
        found = [A.Choice('棚に表示', 'X:/a', [['k', '甲']])]
        self.assertEqual((A.root_choice(found, p), found[1].names, len(found)), (1, None, 2))
        self.assertIsNone(A.root_choice([], p))


class Pack(unittest.TestCase):
    """フォルダの本を zip にまとめる。"""

    def setUp(self):
        import pack
        self.pack = pack
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = temp.name
        self.root = os.path.join(self.tmp, 'c')
        for work, n in (('[さ]作品', 3), ('別作', 2)):
            for i in range(n):
                write_folder(os.path.join(self.root, work, '%s 第%d巻' % (work[-2:], i + 1)), {'%d 頁.jpg' % k: RED + bytes([i, k]) for k in range(3)})

    def folder(self, *names):
        return os.path.join(self.root, *names)

    def test_make_and_check(self):
        folder = self.folder('別作', '別作 第1巻')
        write_folder(os.path.join(folder, 'おまけ', '空'), {})
        write_folder(os.path.join(folder, 'おまけ'), {'読んで.txt': b'x'})
        write_folder(folder, {'Thumbs.db': b'x'})
        os.utime(os.path.join(folder, '0 頁.jpg'), (0, 0))      # zip で表せない古い日時
        size = []
        files, empty = self.pack.make_zip(folder, size.append)
        self.assertEqual((sorted(files), empty), (['0 頁.jpg', '1 頁.jpg', '2 頁.jpg', 'おまけ/読んで.txt'], ['おまけ/空/']))
        self.assertEqual(sum(size), 2 * sum(s for s, _ in files.values()))
        with zipfile.ZipFile(folder + '.zip') as z:
            self.assertEqual({i.compress_type for i in z.infolist()}, {zipfile.ZIP_STORED})
            self.assertEqual(z.read('1 頁.jpg'), RED + bytes([0, 1]))
        self.assertTrue(os.path.isdir(folder))
        self.assertEqual(sorted(covers.open_named(folder + '.zip').names), sorted(files))
        with self.assertRaises(self.pack.PackError):        # 上書きしない
            self.pack.make_zip(folder)

    def test_failures_keep_the_folder(self):
        folder, pack = self.folder('別作', '別作 第1巻'), self.pack
        before = sorted(os.listdir(os.path.dirname(folder)))

        def untouched():
            self.assertEqual(sorted(os.listdir(os.path.dirname(folder))), before)
            self.assertEqual(len(os.listdir(folder)), 3)
        with self.assertRaises(pack.Stopped):
            pack.make_zip(folder, stopped=lambda: True)
        untouched()
        real = pack.zipfile.ZipFile.open

        def broken(z, name, mode='r', **more):      # 書いたものと違う内容が読める
            return io.BytesIO(b'bad') if mode == 'r' else real(z, name, mode, **more)
        with mock.patch.object(pack.zipfile.ZipFile, 'open', broken), self.assertRaises(pack.PackError):
            pack.make_zip(folder)
        untouched()
        with mock.patch.object(pack.shutil, 'disk_usage', return_value=mock.Mock(free=10)), self.assertRaises(pack.PackError):
            pack.make_zip(folder)
        untouched()
        result = pack.make_zip(folder)
        with mock.patch.object(pack.trash, 'move', return_value=False), self.assertRaises(pack.PackError):
            pack.replace(folder, result)        # ごみ箱へ移せない
        untouched()
        result = pack.make_zip(folder)
        write_folder(folder, {'9.jpg': RED})
        with mock.patch.object(pack.trash, 'move') as move, self.assertRaises(pack.PackError):
            pack.replace(folder, result)        # 作った後に増えた
        self.assertFalse(move.called)
        self.assertFalse(os.path.exists(folder + '.zip'))
        result = pack.make_zip(folder)

        def half(path):
            os.remove(os.path.join(path, '9.jpg'))
            return False
        with mock.patch.object(pack.trash, 'move', half), self.assertRaises(pack.PackError):
            pack.replace(folder, result)
        self.assertTrue(os.path.exists(folder + '.zip'))    # 一部だけ消えたときは、そろっている zip を残す

    def test_problem_and_plan(self):
        write_folder(self.folder('並び', '甲 第1巻'), {'%d.jpg' % k: RED for k in range(3)})
        write_folder(self.folder('並び', '乙作', '乙 第1巻'), {'%d.jpg' % k: RED for k in range(3)})
        with open(self.folder('別作', '別作 第2巻.epub'), 'wb') as f:
            f.write(b'x')
        books = {b.title: b for b in L.scan([page(self.root)], hide_extracted=True).books}
        problem = self.pack.problem
        self.assertEqual(problem(next(b for b in books.values() if b.series_name == '作品'), books.values()), '')
        self.assertIn('epub', problem(books['別作 第2巻'], books.values()))
        self.assertIn('別の作品', problem(books['甲 第1巻'], books.values()))
        self.assertEqual(problem(books['甲 第1巻'], books.values(), {1}), '')      # 同人誌モードの本棚
        some = [b for b in books.values() if b.series_name == '作品']
        with mock.patch.object(self.pack, 'bin_used', return_value=0):
            with mock.patch.object(self.pack.trash, 'bin_problem', side_effect=lambda p, size: '' if size < 2500 else 'x'), \
                    mock.patch.object(self.pack, 'listing', return_value=({'a': (1000, 0)}, [])):
                ready, refused = self.pack.plan(some, some)
        self.assertEqual((len(ready), len(refused)), (2, 1))        # ごみ箱に入りきる分だけ
        self.assertIsNone(self.pack.plan(some, some, lambda i: False))

    def test_records_follow(self):
        pages = [page(self.root)]
        store = L.Store(os.path.join(self.tmp, 'data'))
        self.addCleanup(store.close)
        books = store.apply_scan(L.scan(pages), pages)
        by = {b.title: b for b in books}
        old = by['別作 第1巻']
        path = old.path + '.zip'
        store.set_place(path, ['x', '9'])       # 前にあった同じ名前の zip の記録
        store.set_date(old.path, '2001-05')
        store.set_read(old, True, 5)
        store.set_cover_image(old, '1 頁.jpg')
        store.set_plain_spine(old, True)
        old.state, old.added, old.author = L.READY, 77, '人'
        store.save_cover(old)
        os.makedirs(os.path.dirname(store.thumb_path(old)), exist_ok=True)
        with open(store.thumb_path(old), 'wb') as f:
            f.write(b'thumb')
        shelves = [(s.key, [s.label(b) for b in s.books]) for s in L.build_shelves(books)]

        def check(b, thumb=True):
            self.assertEqual((store.dates[path], store.reads[path], path in store.places, path in store.plain_spines),
                             ('2001-05', 5, False, True))
            self.assertEqual((store.covers[path], b.added, old.path in store.dates), ('1 頁.jpg', 77, False))
            if thumb:
                self.assertEqual((b.state, b.author, os.path.exists(store.thumb_path(b)), store.needs_look(b)),
                                 (L.READY, '人', True, False))
        with mock.patch.object(self.pack.trash, 'move', lambda p: os.path.exists(p) and not shutil.rmtree(p)):
            self.pack.replace(old.path, self.pack.make_zip(old.path))
        check(store.replaced(old, path, 'archive'))
        after = store.apply_scan(L.scan(pages, insides=store.insides), pages)
        check(next(b for b in after if b.path == path))
        self.assertEqual([(s.key, [s.label(b) for b in s.books]) for s in L.build_shelves(after)], shelves)

    def test_zipped_by_hand(self):
        """自分で同じ名前の zip にして、フォルダを消したとき。"""
        pages = [page(self.root)]
        store = L.Store(os.path.join(self.tmp, 'data'))
        self.addCleanup(store.close)
        by = {b.title: b for b in store.apply_scan(L.scan(pages), pages)}
        for name in ('別作 第1巻', '別作 第2巻'):
            store.set_date(by[name].path, '200' + name[-2])
            self.pack.make_zip(by[name].path)
        store.apply_scan(L.scan(pages), pages)      # まだフォルダもある
        self.assertEqual(len(store.dates), 2)
        for name in ('別作 第1巻', '別作 第2巻'):
            shutil.rmtree(by[name].path)
        store.apply_scan(L.scan(pages), pages)
        self.assertEqual(store.dates, {by[n].path + '.zip': '200' + n[-2] for n in ('別作 第1巻', '別作 第2巻')})

    def test_twin_archive(self):
        """解凍した後に残っている、同じ名前の書庫を使う。"""
        pack, folder = self.pack, self.folder('別作', '別作 第1巻')
        names = sorted(os.listdir(folder))

        def use(path=folder):
            return pack.use_twin(path, lambda n: None, lambda: False)
        self.assertIsNone(use())
        with zipfile.ZipFile(folder + '.zip', 'w', zipfile.ZIP_DEFLATED) as z:      # 外側のフォルダごと入っている
            for n in names:
                z.write(os.path.join(folder, n), '別作 第1巻/' + n)
        path, before = use()
        self.assertEqual(path, folder + '.zip')
        with mock.patch.object(pack.trash, 'move', return_value=False), self.assertRaises(pack.PackError):
            pack.replace(folder, before, path)
        self.assertTrue(os.path.exists(path))       # 前からあった書庫は、失敗しても消さない
        with mock.patch.object(pack.trash, 'move', lambda p: not shutil.rmtree(p)):
            pack.replace(folder, before, path)
        self.assertEqual((os.path.exists(folder), os.path.exists(path)), (False, True))
        other = self.folder('別作', '別作 第2巻')
        subprocess.run([os.path.join(os.environ['SystemRoot'], 'System32', 'tar.exe'), '-a', '-cf', other + '.7z',
                        '-C', other, '.'], check=True)
        self.assertEqual(use(other)[0], other + '.7z')
        with open(os.path.join(other, '0 頁.jpg'), 'r+b') as f:        # 大きさは同じで中身が違う
            f.write(b'zz')
        with self.assertRaisesRegex(pack.PackError, '中身が違います'):
            use(other)
        write_folder(other, {'9.jpg': RED})
        with self.assertRaisesRegex(pack.PackError, 'フォルダは4枚、書庫は3枚'):
            use(other)
        with open(other + '.7z', 'wb') as f:
            f.write(b'broken')
        with self.assertRaises(pack.ExtractError):
            use(other)
        self.assertTrue(os.path.isdir(other))

    def test_settings_follow(self):
        a, b = os.path.join('D:', os.sep, 'C', '甲 1'), os.path.join('D:', os.sep, 'C', '乙')
        low = os.path.normcase
        values = {'orders': {'k': [low('甲 1'), 'x', low(a)], 'other': ['甲 1']}, 'not_duplicates': [low(b) + '|' + low(a), 'z'],
                  'pages': [{'works': [a, b], 'excludes': [b]}]}
        new = self.pack.renamed_settings(values, 'k', a, a + '.zip')
        self.assertEqual(new['orders'], {'k': ['甲 1.zip', 'x', low(a) + '.zip'], 'other': ['甲 1']})
        self.assertEqual(new['not_duplicates'], ['|'.join(sorted([low(b), low(a) + '.zip'])), 'z'])
        self.assertEqual(new['pages'], [{'works': [a + '.zip', b], 'excludes': [b]}])
        self.assertEqual(self.pack.renamed_settings(values, 'none', r'D:\q', r'D:\q.zip'), {})


class Lift(unittest.TestCase):
    """深いフォルダの本を取り出す。"""

    def setUp(self):
        import lift
        self.lift = lift
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp, self.root = temp.name, os.path.join(temp.name, 'c')

    def book(self, *names):
        write_folder(os.path.join(self.root, *names), {'%d.jpg' % k: RED + names[-1].encode() + bytes([k]) for k in range(3)})

    def shelf(self, name='作品'):
        self.pages = [page(self.root)]
        return next(s for s in L.build_shelves(L.scan(self.pages).books) if s.name == name)

    def test_names(self):
        for n in (1, 2, 12):
            self.book('[さ]作品', 'v01-15', 'Saku v%02d' % n)
        for n in ('[人] 作品(9)', '[人] 作品(10)', '[人] 作品 2.5', '[人] 作品(12)', 'おまけ'):
            self.book('[さ]作品', 'v01-15', 'v08-11b', n)
        (home, deep, beside), = self.lift.groups(self.shelf().books)
        self.assertEqual((os.path.basename(home), len(deep), len(beside)), ('v01-15', 5, 3))
        names = {b.title: n for b, n in ((b, self.lift.suggest(deep, beside, '作品')[b.path]) for b in deep)}
        self.assertEqual(names, {'[人] 作品(9)': 'Saku v09', '[人] 作品(10)': 'Saku v10', '[人] 作品 2.5': '[人] 作品 2.5',
                                 '[人] 作品(12)': '[人] 作品(12)', 'おまけ': 'おまけ'})      # 12巻はもうある
        self.assertEqual(self.lift.suggest(deep[1:2], beside[2:], '作品')[deep[1].path], 'Saku v09')      # 12巻しかなくても2桁
        self.assertEqual(self.lift.suggest(deep[:2], [], '作?品')[deep[1].path], '作_品 第09巻')
        problems = self.lift.name_problems
        self.assertEqual(list(problems(home, [(deep[0], 'Saku v01'), (deep[1], 'a:b'), (deep[2], 'x'), (deep[3], 'X')]).values()),
                         ['同じ名前がすでにあります', '使えない名前です', '同じ名前が2つあります'])
        self.assertEqual(problems(home, [(deep[0], 'v08-11b')]), {})

    def test_nothing_deep(self):
        self.book('[さ]作品', '作品 1')
        self.book('[さ]作品', '作品 1', '中')          # 1冊の中のフォルダは対象にしない
        self.book('[さ]作品', '作品 2')
        self.assertEqual(self.lift.groups(self.shelf().books), [])

    def test_lift(self):
        self.book('[さ]作品', '作品 1')
        self.book('[さ]作品', '作品 2', '作品 2', '作品 2')      # 外側と同じ名前
        self.book('[さ]作品', 'まとめ', '3')
        self.book('[さ]作品', 'まとめ', '4')
        self.book('[さ]作品', '作品 5', '作品 5')
        work = os.path.join(self.root, '[さ]作品')
        for path in (('まとめ', '3.zip'), ('作品 5', 'メモ.txt')):
            with open(os.path.join(work, *path), 'wb') as f:
                f.write(b'x')
        store = L.Store(os.path.join(self.tmp, 'data'))
        self.addCleanup(store.close)
        shelf = self.shelf()
        books = store.apply_scan(L.scan(self.pages), self.pages)
        by = {b.title: b for b in books}
        store.set_date(by['3'].path, '2003')
        store.set_place(by['3'].path, [by['3'].series_key, ''])
        (home, deep, beside), = self.lift.groups(shelf.books)
        names = self.lift.suggest(deep, beside, '作品')
        self.assertEqual([names[b.path] for b in deep], ['作品 2', '作品 3', '作品 4', '作品 5'])
        items = self.lift.in_order([(b, names[b.path]) for b in deep], home)
        self.assertEqual([n for _, n in items], ['作品 3', '作品 4', '作品 2', '作品 5'])
        new, failed = {}, []
        for b, name in items:
            try:
                path = self.lift.lift(by[b.title] if b.title in '34' else b, home, name)
                new[name] = store.replaced(by[b.title], path, title=name)
            except self.lift.LiftError as e:
                failed.append((name, str(e)))
        self.assertEqual([n for n, _ in failed], ['作品 5'])        # メモが残っているので、元のまま
        self.assertEqual(sorted(os.listdir(work)), ['作品 1', '作品 2', '作品 3', '作品 3.zip', '作品 4', '作品 5'])
        self.assertEqual(sorted(os.listdir(os.path.join(work, '作品 5'))), ['メモ.txt', '作品 5'])
        self.assertEqual(len(os.listdir(os.path.join(work, '作品 2'))), 3)
        path = os.path.join(work, '作品 3')
        self.assertEqual((store.dates, list(store.places)), ({path: '2003'}, [path]))
        after = {b.path: b for b in store.apply_scan(L.scan(self.pages), self.pages)}
        self.assertEqual(len(after), 5)
        self.assertEqual((after[path].added, after[path].order), (by['3'].added, by['3'].order))
        self.assertEqual(store.dates, {path: '2003'})

    def test_titles(self):
        def names(work, books, base=None):
            result = [L.Book(os.path.join('D:', os.sep, 'c', n), 'archive', L.split_tag(os.path.splitext(n)[0])[1], '1/name:x', work, '',
                             0, 0) for n in books]
            found = self.lift.by_title(result, base or work)
            return [found[b.path] for b in result]
        self.assertEqual(names('てーきゅう', ['Tekyuu v01.zip', '[ルーツ] てーきゅう(10).zip', 'v10.5.zip', 'v12 特装版.zip', 'おまけ.zip']),
                         ['てーきゅう 第01巻', 'てーきゅう 第10巻', 'てーきゅう 第10.5巻', 'てーきゅう 第12巻 特装版', 'おまけ'])
        # 同じ巻が2冊あれば片方だけ。すでにその名前の本を優先する
        self.assertEqual(names('甲', ['甲 1.zip', '甲 第01巻.cbz', 'x 2.zip', 'y 2.zip']), ['甲 1', '甲 第01巻', '甲 第02巻', 'y 2'])
        self.assertEqual(names('甲', ['甲 1上.zip', '甲 下巻.zip', '甲 01-05巻.zip', '甲 第3話.zip']), ['甲 第01巻 上', '甲 下巻', '甲 01-05巻', '甲 第3話'])
        self.assertEqual(names('甲', ['甲 7.zip', '甲 100.zip']), ['甲 第007巻', '甲 第100巻'])
        # 部ごとに1巻へ戻る作品
        jojo = ['J 63.cbz', 'J 第6部 石の海 1.cbz', 'J 第7部 球 12.cbz']
        self.assertEqual(names('J', jojo), ['J 第63巻', 'J 第6部 石の海 第01巻', 'J 第7部 球 第12巻'])
        self.assertEqual(names('J', jojo[1:2] + ['2.cbz'], 'J 第6部 石の海'), ['J 第6部 石の海 第01巻', 'J 第6部 石の海 第02巻'])
        shelf = L.Series('1/name:x//1', '第6部 石？', '')
        shelf.child, shelf.parent = True, 'J: a'
        self.assertEqual(self.lift.work_title(shelf), 'J： a 第6部 石？')
        shelf.nested = True         # 元は別の作品だった子棚
        self.assertEqual(self.lift.work_title(shelf), '第6部 石？')
        self.assertEqual(self.lift.work_title(shelf, True), 'J： a 第6部 石？')
        shelf.with_parent = True    # 利用者が選んだほうを使う
        self.assertEqual(self.lift.work_title(shelf), 'J： a 第6部 石？')
        shelf.nested, shelf.with_parent = False, False
        self.assertEqual(self.lift.work_title(shelf), '第6部 石？')
        shelf.with_parent, shelf.parent, shelf.name = None, '甲〜副題〜', '甲同人版'       # 子棚の名前に作品名が入っている
        self.assertEqual(self.lift.work_title(shelf), '甲同人版')
        shelf.name = 'カラー版'
        self.assertEqual(self.lift.work_title(shelf), '甲〜副題〜 カラー版')

    def test_formats(self):
        import naming as N
        who = {'作者': '荒/木', '出版社': ''}

        def name(form, title='甲 1', digits=2, series='甲', base='甲', credits=who):
            b = L.Book(os.path.join('D:', os.sep, 'c', title + '.zip'), 'archive', title, '1/x', series, '', 0, 0)
            return self.lift.by_title([b], base, form, digits, credits)[b.path]
        self.assertEqual(name('[{作者}]{作品名} 第{巻}巻'), '[荒／木]甲 第01巻')
        self.assertEqual(name('[{作者}] {作品名} 第{巻}巻', credits={}), '甲 第01巻')
        self.assertEqual(name('({出版社}) [{作者}] {作品名} v{巻}'), '[荒／木] 甲 v01')
        self.assertEqual(name('{作品名} {巻} - {作者}', credits={}), '甲 01')
        self.assertEqual(name('{作品名} {巻}', digits=1), '甲 1')
        self.assertEqual(name('{作品名} {巻}', '甲 120', 1), '甲 120')
        self.assertEqual(name('{作品名} 第{巻}巻', '甲 1下 完全版'), '甲 第01巻 下 完全版')
        self.assertEqual(name('{作品名} {版} 第{巻}巻{上下}', '甲 1下 完全版'), '甲 完全版 第01巻下')
        self.assertEqual(name('[{作者}] {作品名} 第{巻}巻', '甲 下巻'), '[荒／木] 甲 下巻')
        self.assertEqual(name('[{作者}] {作品名} 第{巻}巻', '20世紀少年 3', series='20世紀少年', base='20世紀少年'), '[荒／木] 20世紀少年 第03巻')
        self.assertEqual(name('[{作者}]{作品名} 第{巻}巻', 'J 第6部 石 1', series='J', base='J 第6部 石'), '[荒／木]J 第6部 石 第01巻')
        for form in N.PRESETS:
            self.assertEqual(N.problem(form), '')
            self.assertIn('07', name(form, '甲 7'))
        self.assertIn('{巻}', N.problem('{作品名}'))
        self.assertIn('題', N.problem('{題} {巻}'))
        self.assertIn('組', N.problem('{作品名 {巻}'))
        self.assertEqual([N.width_for(d, t) for d, t in ((2, 99), (2, 100), (1, 100), (3, 5))], [2, 3, 1, 3])

    def test_rename_in_place(self):
        self.book('[さ]作品', 'SAKU V1')
        b, = self.shelf().books
        self.assertEqual(self.lift.groups([b]), [])
        (home, deep, beside), = self.lift.groups([b], True)
        self.assertEqual((deep, beside), ([], [b]))
        self.assertEqual(self.lift.name_problems(home, [(b, 'saku v1')]), {})        # 大文字と小文字だけ
        path = self.lift.lift(b, home, 'saku v1')
        self.assertEqual(os.listdir(home), ['saku v1'])
        log = os.path.join(self.tmp, 'log.txt')
        self.lift.record(log, b.path, path)
        with open(log, encoding='utf-8') as f:
            self.assertIn(b.path, f.read())

    def test_keep_registered_folder(self):
        self.book('[さ]作品', '作品 1')
        self.book('[さ]作品', '登録', '作品 2')
        (home, (b,), _), = self.lift.groups(self.shelf().books)
        folder = os.path.dirname(b.path)
        self.lift.lift(b, home, '作品 2', {os.path.normcase(folder)})
        self.assertEqual(os.listdir(folder), [])


class Many(unittest.TestCase):
    """v0.17.0: 発売のお知らせ、解凍した巻の zip 化、まとめて名前をそろえる。"""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp, self.root = temp.name, os.path.join(temp.name, 'c')

    def test_news(self):
        import news
        shelf = Missing.shelf('1/甲', '1', '2')
        edition = {'volumes': {'1': '2020-01-01', '2': '2020-06-01', '3': '2026-12-20', '4': '2027-02-05'}, 'plans': {'5': '2027-02', '6': '2027-05'}}

        def found(today, seen=(), shelves=(shelf,), e=edition, days=31):
            return [(x.label, x.date) for x in news.unseen(news.released(list(shelves), {'甲': e}, {}, today, days), seen)]
        self.assertEqual(found('2026-12-19'), [])
        self.assertEqual(found('2026-12-20'), [('3', '2026-12-20')])        # その日から
        self.assertEqual(found('2027-02-04'), [('5', '2027-02')])           # 日の分からない巻は、その月の間
        self.assertEqual(found('2027-02-05'), [('4', '2027-02-05'), ('5', '2027-02')])
        self.assertEqual(found('2027-03-09'), [])                           # 1か月を過ぎたら出さない
        self.assertEqual(found('2027-03-09', days=32), [('4', '2027-02-05')])       # 期間は変えられる
        self.assertEqual((found('2026-12-27', days=7), found('2026-12-28', days=7)), ([('3', '2026-12-20')], []))
        self.assertEqual(found('2026-12-25', [['甲', '3', '2026-12-20']]), [])     # 閉じたもの
        self.assertEqual(found('2026-12-25', [['甲', '3', '2026-11-20']]), [('3', '2026-12-20')])     # 延期されていたら、もう一度
        self.assertEqual(found('2026-12-25', shelves=[Missing.shelf('1/甲', '1', '2', '3')]), [])      # 棚に加えたもの
        self.assertEqual(found('2026-12-25', e=None), [])
        items = news.released([shelf], {'甲': edition}, {}, '2027-02-06')
        self.assertEqual(news.text(items, '2027-02-06'), '新刊が出ています:  「1/甲」第4巻 (昨日発売)、「1/甲」第5巻 (今月発売)')
        self.assertEqual([news.when('2027-02-05', d) for d in ('2027-02-05', '2027-02-10')], ['今日発売', '2月5日発売'])
        self.assertIn('ほか1冊', news.text(items, '2027-02-06', 1))
        old = [['甲', '3', '2026-12-20']]
        self.assertEqual((news.pruned(old, '2027-06-01'), news.pruned(old, '2027-06-01', 180)), ([], old))        # 期間が長ければ、長く覚えておく
        self.assertEqual(news.pruned([news.key_of(items[0]), ['乙', '1', '2020-01-01']], '2027-02-06'), [['甲', '4', '2027-02-05']])

    def test_extract_failure_log(self):
        """解凍できなかった書庫の形式と理由を残す。"""
        import time
        import add_books
        import extract as X
        from PySide6.QtWidgets import QApplication
        self.app = QApplication.instance() or QApplication([])
        os.makedirs(self.root, exist_ok=True)

        def put(name, data):
            with open(os.path.join(self.root, name), 'wb') as f:
                f.write(data)
            return os.path.join(self.root, name)
        old, new = b'Rar!\x1a\x07\x00\x00\x00\x73', b'Rar!\x1a\x07\x01\x00\0\0\0\0'
        for data, want in ((old + b'\x08\x00', 'rar (古い形式・ソリッド圧縮)'), (old + b'\x01\x00', 'rar (古い形式・分割)'), (old, 'rar (途中で切れています)'),
                           (new + b'\x0a\x01\x05\x06\x05', 'rar (新しい形式・ソリッド圧縮・分割)'), (new + b'\x0a\x04\x00\x00', 'rar (新しい形式・目次も暗号化)'),
                           (b"7z\xbc\xaf'\x1c", '7z'), (b'PK\x03\x04', 'zip'), (b'<html>', '不明 (先頭: 3c 68 74 6d 6c 3e)')):
            self.assertEqual(X.describe(put('a.rar', data)), want)
        bad, log = put('甲 01-02巻.rar', old + b'\x08\x00' + b'x' * 50), os.path.join(self.root, 'extract_failed.txt')
        with mock.patch.object(X, 'log', log):
            looker = add_books.Looker([bad])
            for _ in range(100):
                self.app.processEvents()
                if os.path.exists(log):
                    break
                time.sleep(0.1)
            looker.stop = True
            op = add_books.Op(bad, os.path.join(self.root, '出力', '甲'), 'extract', 'images')
            worker = add_books.Worker([op])
            worker._run()
            self.assertEqual((len(worker.errors), os.path.exists(os.path.join(self.root, '出力'))), (1, False))
            with open(log, encoding='utf-8') as f:
                text = f.read()
            self.assertEqual((text.count('書庫: ' + bad), text.count('形式: rar (古い形式・ソリッド圧縮)'), text.count('解凍先: '), text.count('理由: ')), (2, 2, 1, 2))
            with mock.patch.object(X, 'LOG_MAX', 10):       # 大きくなりすぎたら、古いほうを消す
                X.record_failure(bad, '最後')
            with open(log, encoding='utf-8') as f:
                text = f.read()
            self.assertEqual((text.count('書庫: '), '理由: 最後' in text), (1, True))
        with mock.patch.object(X, 'log', None):
            X.record_failure(bad, '場所が決まっていない')

    def test_packed_duplicates(self):
        """中の巻をすべて1冊ずつ持っている書庫を見つける。場所を変えても、何巻も入っている記録は残る。"""
        import duplicates as D
        import trash
        folder = os.path.join(self.root, '[さ]作品')
        deep = os.path.join(folder, '深い')
        os.makedirs(deep)
        rar = os.path.join(deep, 'Work_v02-03.zip')
        write_zip(rar, {'x/%d/%03d.jpg' % (v, i): RED for v in (2, 3) for i in range(60)})
        for v in (1, 2):
            write_zip(os.path.join(folder, '作品 第%02d巻.zip' % v), {'%d.jpg' % i: RED for i in range(3)})
        for n in ('甲 第08.5巻 - 13AB.xx_a', '甲 v07-09 - 13AB.xx_甲 第08.5巻 - 13AB.xx_b', '甲 v08.5 - 13AB.xx_c', '甲 v07-09', '甲 01-02vol'):
            os.makedirs(os.path.join(self.root, '[か]甲'), exist_ok=True)
            write_zip(os.path.join(self.root, '[か]甲', n + '.zip'), {'0.jpg': RED})
        store = L.Store(os.path.join(self.root, 'data'))
        self.addCleanup(lambda: store.close())
        pages = [page(self.root)]

        def shelves():
            books = store.apply_scan(L.scan(pages), pages)
            store.mark_volumes(books)
            return {s.name: s for s in L.build_shelves(books)}
        book = next(b for b in shelves()['作品'].books if b.path == rar)
        store.set_inside(book, ['x/2', 'x/3'])
        moved = os.path.join(folder, 'Work_v02-03.zip')
        os.rename(rar, moved)
        store.replaced(book, moved)
        found = shelves()
        (_, group), = D.find_groups([found['甲']])
        self.assertEqual(len(group), 3)         # 「08.5 - 13AB」は巻の範囲ではない
        work = found['作品']
        book = next(b for b in work.books if b.path == moved)
        self.assertEqual((book.volumes, D.find_groups([work]), D.find_packed([work], store.inner_orders)), (2, [], []))      # 3巻がない
        write_zip(os.path.join(folder, '作品 第03巻.zip'), {'0.jpg': RED})
        work = shelves()['作品']
        (_, book, books), = D.find_packed([work], store.inner_orders)
        self.assertEqual((book.path, [b.label for b in books]), (moved, ['2', '3']))
        self.assertEqual(D.find_packed([work], store.inner_orders, [D.group_key([book])]), [])
        self.assertEqual(trash._measure(book, books, work.books)[0], '')
        store._set_names('dates', book.path, '2020')
        store._set_names('reads', book.path, 5)
        store.inherit(book, [b.path for b in books])
        self.assertEqual((books[0].path in store.reads, books[0].path in store.dates, trash.records(store, book)), (True, False, ['既読']))
        os.remove(books[0].path)
        self.assertIn('見つからない', trash._measure(book, books, work.books)[0])

        def m(pages, size, error=''):
            return {'pages': pages, 'bytes': size, 'error': error}
        self.assertEqual(D.packed_warning(m(6, 100), [m(3, 50), m(3, 49)]), '')
        for whole, parts in ((m(6, 100), [m(3, 50), m(2, 50)]), (m(6, 100), [m(3, 50), m(3, 30)]), (m(6, 100), [m(3, 50), None]), (m(0, 0, 'x'), [m(3, 5)])):
            self.assertTrue(D.packed_warning(whole, parts))
        # 前の版で消えた記録を、同じファイルの前の記録から戻す
        store.db.execute("UPDATE insides SET names='[]' WHERE path=?", (os.path.normcase(moved),))
        store.close()
        store = L.Store(os.path.join(self.root, 'data'))
        self.assertEqual(store.insides[os.path.normcase(moved)][2], ['x/2', 'x/3'])

    def test_not_duplicate_book(self):
        """「重複ではない」は1冊単位でも決められ、選んだものだけを取り消せる。"""
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication
        import duplicates as D
        import pack
        self.app = QApplication.instance() or QApplication([])

        def book(name):
            return L.Book('D:\\Comic\\' + name + '.zip', 'archive', name, '1/name:x', '作品', '', 0, 0)
        a, b, fan, two = book('作品 第01巻'), book('作品 第02巻'), book('作品ファンブック (2)'), book('x 作品 v02')
        shelf = L.Series('1/name:x', '作品', '')

        def found(books, ignored):
            shelf.books = books
            return [[x.title for x in v] for _, v in D.find_groups([shelf], ignored)]
        pair, one = D.group_key([b, fan]), D.group_key([fan])
        self.assertEqual(found([a, b, fan], []), [[b.title, fan.title]])
        self.assertEqual(found([a, b, fan], [pair]), [])
        self.assertEqual(found([a, b, fan, two], [pair]), [[b.title, fan.title, two.title]])       # 組だけなら、本が増えるとまた出る
        self.assertEqual(found([a, b, fan, two], [pair, one]), [[b.title, two.title]])
        self.assertEqual(found([a, b, fan], [one]), [])
        values = {'orders': {}, 'not_duplicates': [pair, one], 'pages': []}         # 名前を変えても引き継ぐ
        after = fan.path.replace('ファンブック', 'FB')
        self.assertEqual(pack.renamed_settings(values, 'k', fan.path, after)['not_duplicates'][1], os.path.normcase(after))
        d = D.RestoreDialog(None, [pair, one], [a, b])
        self.assertEqual([d.tree.topLevelItem(i).text(0) for i in range(2)], ['1冊: 作品ファンブック (2).zip  (今は本棚にありません)', '2冊の組'])
        self.assertEqual((d.ok.isEnabled(), d.chosen()), (False, set()))
        d.tree.topLevelItem(0).setCheckState(0, Qt.Checked)
        self.assertEqual((d.ok.isEnabled(), d.chosen()), (True, {one}))

    def test_duplicates_named_with_range(self):
        """「v01-10」とある書庫から1冊ずつに分けた本も、重複として見つける。カラー版は分ける。"""
        import duplicates as D
        names = ['K v01-10 - 作品 第01巻', 'K v01-04 - 作品 第01巻', 'K v01b', 'K color v01-06 - 作品 カラー版 第01巻', 'K_color_v01-03 - 作品 カラー版 第01巻',
                 'K v01-10 - 作品 第02巻', 'K v11-23b - 作品 第11巻', 'K v11-15 - 作品 第11巻', '作品 v01-10', '作品 01-05巻', '作品 第01巻～第05巻', '作品 v01-10 全10巻',
                 'K v01-10 - 作品 v03']
        folder = os.path.join(self.root, '[さ]作品')
        os.makedirs(folder)
        images = {'0.jpg': RED, '1.jpg': BLUE}
        for i, n in enumerate(names):
            write_zip(os.path.join(folder, n + '.zip'), {'%d/%s' % (i, k): v for k, v in images.items()} if i != 2 else {'0.jpg': RED})
        shelf, = L.build_shelves(L.scan([page(self.root)]).books)
        groups = D.find_groups([shelf])
        found = [sorted(b.title for b in v) for _, v in groups]
        self.assertEqual(sorted(found), sorted([sorted(names[:3]), sorted(names[3:5]), sorted(names[6:8])]))
        chosen, skipped = D.pick(groups, 'same', None)      # 画像の名前が違っても、中身が同じなら選ぶ
        self.assertEqual((len(chosen), skipped), (3, 0))
        self.assertNotIn(os.path.join(folder, 'K v01b.zip'), chosen)
        sizes = {names[0]: (1200, 200, 50), names[1]: (1200, 200, 60), names[2]: (900, 200, 90)}

        def measure(b):
            h, p, n = sizes.get(b.title, (0, 5, 5))
            return {'pages': p, 'width': 5, 'height': h, 'bytes': n, 'error': ''}
        chosen, skipped = D.pick(groups, 'best', measure)       # 大きさの分からない組は選ばない
        self.assertEqual(({os.path.basename(p)[:-4] for p in chosen}, skipped), ({names[0], names[2]}, 2))
        self.assertEqual(D.pick(groups, 'best', lambda b: None), (set(), 3))
        # 2冊分の画像が混ざった本を、ページが多い良い本と間違えない
        ms = [{'pages': p, 'width': 5, 'height': 9, 'bytes': p, 'error': ''} for p in (212, 210, 422)]
        self.assertEqual([v[0][1] for v in D.judge(ms)], [0, 0, -1])
        three = [(shelf, next(v for _, v in groups if len(v) == 3))]
        table = dict(zip((b.path for b in three[0][1]), ms))
        for how, count in (('worse', 1), ('best', 2)):
            chosen, _ = D.pick(three, how, lambda b: table[b.path])
            self.assertEqual(len(chosen), count)
            self.assertIn(three[0][1][2].path, chosen)
        two = [(shelf, three[0][1][1:])]        # 2冊だけなら、どちらが正しいか決めない
        self.assertEqual([D.pick(two, how, lambda b: table[b.path]) for how in ('worse', 'best')], [(set(), 1)] * 2)
        sub = L.Book(os.path.join(folder, 'カラー版', '第01巻.zip'), 'archive', '第01巻', '', '作品', 'さ', 0, 0)
        sub.folder = folder
        self.assertTrue(D.is_color(sub))

    def test_color_edition(self):
        """カラー版: 検索の題名、名前の書式、棚の作品名の候補。"""
        import biblio
        import lift
        self.assertEqual([L.without_color(t) for t in ('作品 カラー版', '作品 フルカラー版', '作品（カラー版）', 'Works color', 'カラー版', 'カラーズ', 'Colorful')],
                         ['作品', '作品', '作品', 'Works', 'カラー版', 'カラーズ', 'Colorful'])
        folder = os.path.join(self.root, '[さ]作品')
        os.makedirs(folder)
        for n in ('K color v01-06 - [人] 作品 カラー版 第01巻', 'K_color_v02', 'K v01-05 - [人] 作品 第01巻'):
            write_zip(os.path.join(folder, n + '.zip'), {'0.jpg': RED})
        books = {b.title: b for b in L.build_shelves(L.scan([page(self.root)]).books)[0].books}

        def names(base):
            return [lift.by_title([b], base, '[{作者}] {作品名} 第{巻}巻', 2, {'作者': '人'})[b.path] for _, b in sorted(books.items())]
        self.assertEqual(names('作品'), ['[人] 作品 第01巻 カラー版', '[人] 作品 第01巻', '[人] 作品 第02巻 カラー版'])
        self.assertEqual(names('作品 カラー版')[::2], ['[人] 作品 カラー版 第01巻', '[人] 作品 カラー版 第02巻'])       # 二重に付けない
        self.assertEqual(biblio.shelf_names({'title': '作品', 'sub': ''}), ['作品'])
        import biblio_dialog as BD
        mono, color = ({'title': t, 'sub': '', 'label': '', 'volume': '1', 'date': '2016-03', 'authors': [], 'publisher': ''} for t in ('作品', '作品 カラー版'))
        for found, borrowed in (([], '作品'), ([mono], '作品'), ([mono, color], '')):       # カラー版の記録がなければ、元の版で調べたと分かるようにする
            with mock.patch.object(BD.wikipedia, 'search', lambda t, found=found: (found, [])):
                job = BD._Search('作品 カラー版', '', BD.WIKI, ['1'], ['作品 カラー版 第01巻'])
                job._run('作品 カラー版', '', BD.WIKI, ['1'], [])
                self.assertEqual(job.borrowed, borrowed)
        self.assertEqual(biblio.shelf_names({'title': '作品〜副題〜', 'sub': ''}), ['作品', '作品〜副題〜'])
        self.assertEqual(biblio.shelf_names({'title': '作品', 'sub': '副題'}), ['作品', '作品～副題～'])
        self.assertEqual(biblio.shelf_names({'title': '作品', 'sub': '完全版'})[1], '作品 完全版')

    def test_subtitle_in_title(self):
        """記事の題名に副題が続いていても、作品名のないファイルの巻まで発売日を付ける。"""
        import biblio
        records = [{'title': t, 'sub': '', 'label': 'L', 'volume': v, 'date': '2016-0' + v, 'authors': ['人'], 'publisher': '社'}
                   for t in ('作品〜副題〜', '作品を語る') for v in '123']
        found = biblio.editions(records, '作品', ['1', '2', '3'], ['作品 ~副題~ 第01巻', 'Work_v02', 'Work v03'])
        self.assertEqual([(e['title'], e['exact'], e['part'], e['dates']) for e in found][0], ('作品〜副題〜', True, False, ['2016-01', '2016-02', '2016-03']))
        self.assertFalse(found[1]['exact'])

    def test_color_shelf_is_apart(self):
        """カラー版の子棚の巻を、元の版の巻として数えない。版の記録も付けない。"""
        import missing
        import upcoming
        main, volumes = Missing.shelf('1/甲', '1'), {'1': '2020-01-01', '2': '2020-06-01'}
        for name, lack in (('カラー版', ['2']), ('後半', [])):
            child = Missing.shelf('1/甲//1', '1', '2', parent='1/甲')
            child.name = name
            dates = {b.path: volumes[b.label] for s in (main, child) for b in s.books}
            self.assertEqual(missing.lack_of(main, [main, child], {'volumes': volumes}, dates).volumes, lack)
        records = [{'title': '甲', 'sub': '', 'label': 'L', 'volume': v, 'date': d, 'authors': ['人'], 'publisher': '社'} for v, d in volumes.items()]
        with mock.patch.object(upcoming.wikipedia, 'search', lambda t: (records, ['甲'])):
            self.assertIsNone(upcoming.recognize('甲 カラー版', ['1', '2'], ['甲 カラー版 1', '甲 カラー版 2'], list(volumes.values())))
            self.assertEqual(upcoming.recognize('甲', ['1', '2'], ['甲 1', '甲 2'], list(volumes.values()))['volumes'], volumes)

    def test_biblio_columns(self):
        """候補の表の列の幅と窓の大きさを変えられ、次も同じになる。"""
        from PySide6.QtWidgets import QApplication
        import biblio_dialog as BD
        self.app = QApplication.instance() or QApplication([])

        def dialog(view):
            d = BD.BiblioDialog(None, '作品', [(r'D:\作品 第01巻.zip', '1')], {}, '', '', name='作品', view=view)
            d.show()
            self.app.processEvents()
            return d
        d = dialog({})
        self.assertEqual((d.view()['columns'], d.list.horizontalScrollBar().maximum()), (None, 0))
        before = d.list.columnWidth(0)
        d.resize(1100, 700)
        self.app.processEvents()
        self.assertGreater(d.list.columnWidth(0), before)       # 変えるまでは窓に合わせる
        d.list.setColumnWidth(0, 555)
        d.resize(780, 650)       # 次に開くとき、画面より大きくはしない
        self.app.processEvents()
        view = d.view()
        self.assertEqual((view['size'], view['columns'][0]), ([780, 650], 555))
        d.close()
        d = dialog(json.loads(json.dumps(view)))
        self.assertEqual(d.view(), view)
        d.list.reset()
        self.assertIsNone(d.view()['columns'])
        d.close()
        for bad in (None, [], {'size': 'x', 'columns': [1]}, {'size': [1, 2], 'columns': ['a'] * 6}):       # 壊れた設定
            d = dialog(bad)
            self.assertIsNone(d.view()['columns'])
            d.close()

    def test_shelf_name_from_edition(self):
        """選んだ版から、棚の作品名を上書きする。"""
        from PySide6.QtWidgets import QApplication
        import biblio_dialog as BD
        self.app = QApplication.instance() or QApplication([])
        record = {'title': '作品〜副題〜', 'sub': '', 'label': 'L', 'volume': '1', 'date': '2016-03-18', 'authors': ['人'], 'publisher': '社'}
        for name, borrowed in (('作品', ''), ('作品', '作品'), (None, '')):
            saved = []
            d = BD.BiblioDialog(None, '作品', [(r'D:\作品 第01巻.zip', '1')], {}, '', '', on_save=lambda d: saved.append((d.name, d.author, d.dates, bool(d.edition))), name=name)
            self.assertEqual((d.name_edit.text(), d.name), (name or '', name))
            d.words, d.borrowed = ['作品', ''], borrowed
            d.words = d.words, BD.WIKI
            d._show([record], 1, True, ['作品'])
            d.list.selectRow(0)
            self.assertEqual([not b.isHidden() for b in d.name_offers], [False, name is not None])     # 今と同じ名前は出さない
            if name:
                d.name_offers[1].click()
                self.assertEqual([not b.isHidden() for b in d.name_offers], [True, False])
            d._save()
            self.assertEqual(saved, [('作品〜副題〜' if name else None, '人', {r'D:\作品 第01巻.zip': '2016-03-18'}, not borrowed)])
            d.deleteLater()

    def test_nearer_date(self):
        """出版社の登録が数日遅いだけなら、版の記録の発売日を使う。"""
        import missing
        import news

        def date(own, plan):
            return missing.volumes_of({'volumes': {'1': own} if own is not None else {}, 'plans': {'1': plan}})['1']
        self.assertEqual(date('2026-12-24', '2026-12-27'), '2026-12-24')
        self.assertEqual(date('2026-12-24', '2027-02-24'), '2027-02-24')        # 延期
        self.assertEqual(date('2026-12', '2026-12-27'), '2026-12-27')           # 予定のほうが詳しい
        self.assertEqual(date('2026-12-24', '2026-12'), '2026-12-24')
        self.assertEqual([date(x, '2027-01-17') for x in (None, '', '2026-12')], ['2027-01-17'] * 3)
        shelf = Missing.shelf('1/甲', '1')
        editions = {'甲': {'volumes': {'1': '2020-01-01', '2': '2026-12-24'}, 'plans': {'2': '2026-12-27'}}}
        self.assertEqual([x.date for x in news.released([shelf], editions, {}, '2026-12-24')], ['2026-12-24'])
        self.assertEqual(news.unseen(news.released([shelf], editions, {}, '2026-12-27'), [['甲', '2', '2026-12-27']]), [])     # 直す前に閉じたもの

    def test_zip_after_extract(self):
        """解凍してできた画像フォルダの巻だけを、棚に出る前に zip にする。"""
        import add_books as A
        import extract as E
        import pack
        path, work = os.path.join(self.tmp, '作品.zip'), os.path.join(self.root, '[さ]作品')
        os.makedirs(work)
        inner = os.path.join(self.tmp, 'x.cbz')
        write_zip(inner, {'%d.jpg' % i: BLUE for i in range(3)})
        with open(inner, 'rb') as f:
            cbz = f.read()
        write_zip(path, {**{'外/第%02d巻/%d.jpg' % (v, i): RED for v in (1, 2) for i in range(3)}, '外/第01巻/おまけ/a.jpg': BLUE,
                         '外/第03巻.cbz': cbz, '外/案内.txt': b'x'})
        info, shelf = E.inspect(path), page(self.root)
        self.assertTrue(info['many'])
        choice = A.Choice('', work)
        ops = [A.targets([path], {path: 'file'}, choice, shelf, infos={path: info}, zipped=z)[0] for z in (False, True)]
        self.assertEqual([op.zipped for op in ops], [False, True])
        worker = A.Worker([ops[1]])
        worker._run()
        self.assertEqual((worker.errors, sorted(os.listdir(work))), ([], ['案内.txt', '第01巻.zip', '第02巻.zip', '第03巻.cbz']))
        with zipfile.ZipFile(os.path.join(work, '第01巻.zip')) as z:
            self.assertEqual((sorted(z.namelist()), z.read('0.jpg')), (['0.jpg', '1.jpg', '2.jpg', 'おまけ/a.jpg'], RED))
        self.assertEqual({os.path.basename(op.dst) for op in worker.done}, {'案内.txt', '第01巻.zip', '第02巻.zip', '第03巻.cbz'})
        self.assertEqual([(b.kind, b.label) for b in L.build_shelves(L.scan([shelf]).books)[0].books], [('archive', '1'), ('archive', '2'), ('archive', '3')])
        self.assertIn('第01巻.zip', A.problem([ops[1]], [shelf], []))       # 同じ名前の zip があれば、始める前に止める
        self.assertNotIn('第01巻.zip', A.problem([ops[0]], [shelf], []))
        write_zip(os.path.join(work, '第02巻.zip'), {'別.jpg': BLUE})
        with self.assertRaises(OSError):                # 上書きせずに止める
            A.unpack(ops[1])
        with zipfile.ZipFile(os.path.join(work, '第02巻.zip')) as z:
            self.assertEqual(z.namelist(), ['別.jpg'])
        self.assertEqual(len(os.listdir(work)), 4)
        # まとめられない巻は、フォルダのまま入れて知らせる
        whole = os.path.join(self.root, '新')
        op = ops[1]._replace(dst=whole, spread=False)
        with mock.patch.object(pack, 'make_zip', side_effect=pack.PackError('だめ')):
            worker = A.Worker([op])
            worker._run()
        self.assertEqual((sorted(os.listdir(whole)), len(worker.errors), len(worker.done)), (['案内.txt', '第01巻', '第02巻', '第03巻.cbz'], 2, 1))
        shutil.rmtree(whole)
        stop = []       # zip にしている途中でやめたら、何も残さない
        with self.assertRaises(A.Stopped):
            A.unpack(op, stopped=lambda: bool(stop), note=stop.append)
        self.assertEqual(os.listdir(self.root), ['[さ]作品'])

    def test_work_folder_name(self):
        """zip だけを登録したフォルダへ落としても、作品フォルダの名前を付けられる。"""
        import add_books as A
        os.makedirs(self.root)
        p, paths = page(self.root), [os.path.join(self.tmp, n) for n in ('甲 01.zip', '甲 02.zip', '乙 1.zip')]
        for x in paths:
            write_zip(x, {'1.jpg': RED})
        kinds = dict.fromkeys(paths, 'file')
        found = A.choices([p], p, None, '', [], kinds)
        self.assertEqual([found[A.root_choice(found, p, files=f)].new for f in (True, False)], [True, False])
        fresh = found[A.root_choice(found, p, files=True)]

        def places(**more):
            return [os.path.relpath(o.dst, self.root) for o in A.targets(paths, kinds, fresh, p, **more)]
        self.assertEqual(places(works={'甲': '[こ]甲', '乙': ''}), [os.path.join(*x) for x in (('[こ]甲', '甲 01.zip'), ('[こ]甲', '甲 02.zip'), ('乙', '乙 1.zip'))])
        self.assertEqual({os.path.dirname(x) for x in places(works={'甲': '丙', '乙': '丙'})}, {'丙'})

    def test_chapter_folders(self):
        """話ごとのフォルダに分かれた巻は1冊にまとめ、二重に入っている巻は1つだけ入れる。"""
        import add_books as A
        import extract as E

        def chapters(v, *names):
            return {'%s/%s/%03d.jpg' % (v, c, k): RED + bytes([len(v), i]) * (10 * i + k) for i, c in enumerate(names, 1) for k in range(1, 5)}
        five, six = ('Raw Chapter 055', 'Raw Chapter 056', 'Raw Chapter 100', 'cover'), ('第69話', '第70話', 'おまけ')
        files = {**chapters('作品 01-06/作品 v05s', *five), **chapters('作品 01-06/作品 v06', *six),
                 **{'作品 01-06/作品 v02-06s/' + n[len('作品 01-06/'):]: d for n, d in chapters('作品 01-06/作品 v05s', *five).items()}}
        plain = {'作品 01-06/作品 v%02d/%d.jpg' % (v, k): RED * v + bytes(k) for v in (1, 2) for k in range(3)}
        path, work = os.path.join(self.tmp, '作品 01-06.zip'), os.path.join(self.root, '[さ]作品')
        os.makedirs(work)
        write_zip(path, {**files, **plain})
        info = E.inspect(path)
        self.assertEqual((info['tops'], info['many'], info['doubled']), (['作品 v05s', '作品 v06', '作品 v01', '作品 v02'], True, ['作品 v02-06s - 作品 v05s']))
        op = A.targets([path], {path: 'file'}, A.Choice('', work), page(self.root), infos={path: info}, zipped=True)[0]
        worker = A.Worker([op])
        worker._run()
        self.assertEqual((worker.errors, sorted(os.listdir(work))), ([], ['作品 v01.zip', '作品 v02.zip', '作品 v05s.zip', '作品 v06.zip']))
        with zipfile.ZipFile(os.path.join(work, '作品 v05s.zip')) as z:
            names = sorted(z.namelist())
            self.assertEqual((len(names), names[0], names[4], names[-1]), (
                16, '000 - cover - 001.jpg', '001 - Raw Chapter 055 - 001.jpg', '003 - Raw Chapter 100 - 004.jpg'))
            self.assertEqual(z.read(names[4]), files['作品 01-06/作品 v05s/Raw Chapter 055/001.jpg'])
        # 番号が同じでも、中身が違えば両方入れる
        write_zip(path, {**files, **plain, '作品 01-06/作品 v02-06s/作品 v05s/cover/004.jpg': b'x'})
        self.assertEqual(E.inspect(path)['doubled'], [])
        one = E.layout(['第%d話/%d.jpg' % (c, k) for c in (1, 2) for k in range(3)])      # 話だけの書庫は、全体で1冊
        self.assertEqual((one[1], one[0]['第2話/0.jpg']), (False, '001 - 第2話 - 0.jpg'))
        mixed = E.layout(['%s/%d.jpg' % (v, k) for v in ('第1巻', '第2巻', '第3話') for k in range(3)])
        self.assertEqual((mixed[1], mixed[0]['第3話/0.jpg']), (True, '第3話/0.jpg'))
        for title, label in (('作品 v02-06s - 作品 jp v03s', '3'), ('作品 v01-02s - それでも2', '2'), ('作品 01-10 - 作品 第03巻', '3'), ('作品 v01-05 - おまけ', '1'),
                             ('作品 v07-09 - 13AB.xx', '7'), ('作品 v07-09 - 13AB.xx_作品 第08.5巻 - 13AB.xx', '8.5')):
            self.assertEqual(L.parse_volume(title, '作品')[1], label)

    def test_chapter_archives(self):
        """巻の中が話ごとの書庫に分かれていても、1冊にまとめる。"""
        import io
        import add_books as A
        import extract as E

        def packed(n, inner=''):
            data = io.BytesIO()
            with zipfile.ZipFile(data, 'w') as z:
                for k in range(1, 4):
                    z.writestr('%s%03d.jpg' % (inner, k), RED + bytes([n, k]) * n)
            return data.getvalue()

        def add(name, files):
            path, work = os.path.join(self.tmp, name), os.path.join(self.root, '[さ]' + name[:-4])
            os.makedirs(work)
            write_zip(path, files)
            info = E.inspect(path)
            op = A.targets([path], {path: 'file'}, A.Choice('', work), page(self.root), infos={path: info}, zipped=True)[0]
            worker = A.Worker([op])
            worker._run()
            self.assertEqual(worker.errors, [])
            result = {}
            for n in sorted(os.listdir(work)):
                with zipfile.ZipFile(os.path.join(work, n)) as z:
                    result[n] = sorted(z.namelist())
            return result
        chapters = {'Chapter 100.zip': packed(3), 'Chapter 055.zip': packed(1, 'x/'), 'Chapter 056.zip': packed(2), 'cover.zip': packed(4)}
        found = add('作品 v05.zip', chapters)
        self.assertEqual(list(found), ['作品 v05.zip'])
        self.assertEqual((len(found['作品 v05.zip']), found['作品 v05.zip'][0], found['作品 v05.zip'][3], found['作品 v05.zip'][-1]), (
            12, '000 - cover - 001.jpg', '001 - Chapter 055 - 001.jpg', '003 - Chapter 100 - 003.jpg'))
        # 何巻も入った書庫。数字だけの名前は、外側が1巻分の名前なら話とみなす
        found = add('作品 01-03.zip', {**{'作品 v01/' + n: d for n, d in chapters.items()}, **{'作品 v02/%03d.zip' % i: packed(i) for i in (1, 2)},
                                     **{'作品 v03/%d.jpg' % i: RED for i in range(3)}})
        self.assertEqual({n: len(x) for n, x in found.items()}, {'作品 v01.zip': 12, '作品 v02.zip': 6, '作品 v03.zip': 3})
        found = add('甲 第01巻.zip', {'%03d.zip' % i: packed(i) for i in (1, 2, 10)})
        self.assertEqual((list(found), found['甲 第01巻.zip'][-1]), (['甲 第01巻.zip'], '002 - 010 - 003.jpg'))
        # 巻ごとの書庫は、これまでどおり1冊ずつ
        for title, names in (('乙', ['01.zip', '02.zip']), ('丙 01-02巻', ['丙 01.zip', '丙 02.zip']), ('丁 第01巻', ['丁 第01巻.zip', '丁 第02巻.zip'])):
            self.assertEqual(E.layout(names, title=title), ({n: n for n in names}, True))
        # 中の1つが壊れていたら、何も残さず失敗にする
        path, out = os.path.join(self.tmp, '戊 v01.zip'), os.path.join(self.root, '出力')
        os.makedirs(out)
        write_zip(path, {**chapters, 'Chapter 057.zip': b'PK broken'})
        info = E.inspect(path)
        with self.assertRaises(E.ExtractError):
            A.unpack(A.Op(path, out, 'extract', 'folder', True, tuple(info['tops']), info['size']))
        self.assertEqual(os.listdir(out), [])

    def test_same_volume_names(self):
        """棚と同じ名前の巻が入った書庫は、上書きせず、書庫の名前のフォルダに入れる。"""
        import add_books as A
        work = os.path.join(self.root, '[こ]甲')
        write_zip(os.path.join(work, '第01巻.zip'), {'%d.jpg' % i: RED for i in range(3)})
        path = os.path.join(self.tmp, '甲 01-02.zip')
        write_zip(path, {'1.jpg': RED})
        p = page(self.root)
        books = L.scan([p]).books
        info = {'tops': ['第01巻', '第02巻', '案内.txt'], 'loose': ['案内.txt'], 'many': True, 'size': 1}
        there = A.Choice('', work, [[books[0].series_key, '甲']])

        def op(tops=info['tops'], choice=there, zipped=True):
            return A.targets([path], {path: 'file'}, choice, p, infos={path: {**info, 'tops': tops}}, zipped=zipped)[0]
        self.assertEqual((op().spread, op().dst), (False, os.path.join(work, '甲 01-02')))
        self.assertTrue(op(zipped=False).spread)                        # フォルダのままなら、名前は重ならない
        self.assertTrue(op(['第02巻', '案内.txt']).spread)
        self.assertTrue(op(choice=A.Choice('', work)).spread)           # 同じ棚に出せないときは、今までどおり止める
        self.assertEqual(A.twins([path], there, books, {path: info}), ['第01巻'])

    def test_pick(self):
        """重複から、いらないほうをまとめて選ぶ。どの組でも1冊は残す。"""
        import duplicates as D
        from types import SimpleNamespace as N

        def book(name, added, height=1000, pages=100, kind='archive'):
            return N(path=name, added=added, kind=kind, m=height and {'error': '', 'width': 700, 'height': height, 'pages': pages})
        groups = [(None, x) for x in (
            [book('1旧', 5, 800), book('1新', 9)], [book('2旧', 5), book('2新', 9, 800)], [book('3旧', 5), book('3新', 9)],
            [book('4旧', 5, 800), book('4新', 9, pages=50)], [book('5旧', 5, None), book('5新', 9)], [book('6a', 5, 800, kind='part'), book('6b', 5)])]

        def picked(how):
            chosen, skipped = D.pick(groups, how, lambda b: b.m)
            return sorted(chosen), skipped
        self.assertEqual(picked('worse'), (['1旧', '2新'], 4))
        self.assertEqual(picked('old'), (['1旧', '2旧', '3旧', '4旧', '5旧'], 1))
        self.assertEqual(picked('new'), (['1新', '2新', '3新', '4新', '5新'], 1))

    def test_inherit(self):
        store = L.Store(os.path.join(self.tmp, 'data'))
        self.addCleanup(store.close)
        from types import SimpleNamespace as N
        old, new = N(path='old'), N(path='new')
        store.set_read(old, True, 5)
        store.set_rating(old, 2)
        store.set_rating(new, 4)
        store.inherit(old, ['new'])
        self.assertEqual((store.reads, store.ratings), ({'old': 5, 'new': 5}, {'old': 2, 'new': 4}))       # 残す本の記録が優先

    def test_mixes(self):
        """zip を直接入れると、中の別の作品と1つの棚になってしまう場所。"""
        import add_books as A
        group = os.path.join(self.root, 'まとめ')
        for names in (('甲', '甲 1.zip'), ('乙', '乙 1.zip')):
            write_zip(os.path.join(group, *names), {'%d.jpg' % i: RED for i in range(3)})
        shelf = page(self.root)
        books = L.scan([shelf]).books
        self.assertEqual([A.mixes(f, shelf, books) for f in (group, os.path.join(group, '甲'), self.root)], [True, False, False])
        self.assertFalse(A.mixes(group, page(self.root, single=True), books))

    def shelves(self, *names, **credits):
        for n in names:
            write_zip(os.path.join(self.root, *n), {'%d.jpg' % i: RED for i in range(3)})
        books = L.scan([page(self.root)]).books
        for b in books:
            b.author = credits.get(b.series_name, '')
        return {s.name: s for s in L.build_shelves(books)}

    def test_rename_rows(self):
        import rename_many as R
        shelves = self.shelves(('[あ]甲', '甲(1) - 作者.epub'), ('[あ]甲', '[作者] 甲 第02巻.zip'), ('[あ]甲', '甲 画集.zip'), ('[あ]甲', '甲 v02.zip'),
                               ('乙', '乙 1.zip'), ('丙', '(一般コミック) [丁×戊] 丙 1.zip'), ('丙', '[丁×戊] 丙 2.zip'), 甲='作者')
        form = '[{作者}] {作品名} 第{巻}巻'

        def rows(name, form=form, author=None, only=None):
            s = shelves[name]
            author = s.author if author is None else author
            return [(os.path.basename(r.book.path), r.name, r.reason) for r in R.rows_of(R.Work(s, {'作者': author, '出版社': ''}, '', only), form, 2)]
        self.assertEqual(rows('甲'), [
            ('甲(1) - 作者.epub', '[作者] 甲 第01巻', ''), ('[作者] 甲 第02巻.zip', '[作者] 甲 第02巻', 'すでにこの名前です'),
            ('甲 v02.zip', '甲 v02', '同じ巻がほかにもあります'), ('甲 画集.zip', '甲 画集', '巻数がはっきりしません')])
        self.assertEqual(rows('乙'), [('乙 1.zip', '乙 1', '作者が分かりません')])         # 項目が分からなければ変えない
        self.assertEqual(rows('甲', '{出版社} ' + form)[0][2], '出版社が分かりません')
        self.assertEqual(rows('乙', '{作品名} 第{巻}巻'), [('乙 1.zip', '乙 第01巻', '')])
        path = shelves['甲'].books[0].path
        self.assertEqual([r[0] for r in rows('甲', only={path})], [os.path.basename(path)])
        self.assertEqual([R.named_author(shelves[n].books) for n in ('丙', '乙', '甲')], ['丁、戊', '', ''])       # 半分以下なら使わない
        side = shelves['乙'].with_books(shelves['乙'].books)        # 題名を出している子棚
        side.child, side.parent = True, '親'
        self.assertEqual(R.rows_of(R.Work(side, {'作者': 'あ', '出版社': ''}, ''), form, 2)[0].reason, '題名を出している子棚です')
        side.numbered = True
        self.assertEqual(R.rows_of(R.Work(side, {'作者': 'あ', '出版社': ''}, ''), form, 2)[0].name, '[あ] 親 乙 第01巻')

    def test_parent_name(self):
        """親棚の作品名を入れるかを、まとめて、または子棚ごとに選ぶ。"""
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication
        import lift
        import rename_many as R
        self.app = QApplication.instance() or QApplication([])
        shelves = self.shelves(('子', '子 1.zip'), ('丑', '丑 1.zip'), ('寅', '寅 1.zip'))
        for name, nested in (('子', False), ('丑', True)):
            s = shelves[name]
            s.child, s.parent, s.numbered, s.nested = True, '親', True, nested
        form = '{作品名} 第{巻}巻'
        d = R.RenameManyDialog(None, 'x', [R.Work(shelves[n], {'作者': '', '出版社': ''}, '') for n in ('子', '丑', '寅')], form, 2)

        def names():
            return [d.table.item(i, 2).text() for i in range(d.table.rowCount())]
        self.assertEqual((names(), d.parent_name.checkState()), (['親 子 第01巻', '丑 第01巻', '寅 第01巻'], Qt.PartiallyChecked))
        d.table.item(2, 2).setText('寅 直した')
        d.table.item(2, 0).setCheckState(Qt.Unchecked)
        d._set_parent({shelves['丑'].key}, True)
        self.assertEqual((names(), d.parent_name.checkState()), (['親 子 第01巻', '親 丑 第01巻', '寅 直した'], Qt.Checked))
        self.assertEqual(d.table.item(2, 0).checkState(), Qt.Unchecked)
        d.parent_name.click()
        self.assertEqual((names()[:2], [on for _, on in d.parents()]), (['子 第01巻', '丑 第01巻'], [False, False]))
        d.parent_name.click()
        self.assertEqual(names()[:2], ['親 子 第01巻', '親 丑 第01巻'])
        d = lift.LiftDialog(None, 'x', shelves['丑'], 'title', form, 2)
        self.assertEqual((d.parent_name.isChecked(), d.base.text()), (False, '丑'))
        d.parent_name.setChecked(True)
        self.assertEqual((d.base.text(), d.table.item(0, 1).text()), ('親 丑', '親 丑 第01巻'))
        self.assertTrue(lift.LiftDialog(None, 'x', shelves['寅'], 'title', form, 2).parent_name.isHidden())

    def test_folders_and_problems(self):
        import lift
        import rename_many as R
        shelf = self.shelves(('甲', '甲 1.zip'), ('甲', '甲 2.zip'))['甲']
        folder = os.path.join(self.root, '甲')
        look = R.Folders()
        with mock.patch.object(R.os, 'listdir', wraps=os.listdir) as listing:
            self.assertEqual([look.exists(os.path.join(folder, n)) for n in ('甲 1.ZIP', '甲 3.zip')], [True, False])
            self.assertEqual(listing.call_count, 1)
        one, two = shelf.books
        self.assertEqual(lift.name_problems(folder, [(one, '甲 2'), (two, '甲 第2巻')], look.exists), {one.path: '同じ名前がすでにあります'})

    def test_epub_records(self):
        """epub の名前を変えても、読んだ作者・出版社と、付けた記録を引き継ぐ。"""
        import lift
        path = os.path.join(self.root, '甲', '甲(1) - 作者.epub')
        write_zip(path, {'a.jpg': RED})
        store = L.Store(os.path.join(self.tmp, 'data'))
        self.addCleanup(store.close)
        pages = [page(self.root)]
        b, = store.apply_scan(L.scan(pages), pages)
        b.author, b.publisher, b.state = '作者', '社', L.READY
        store.save_cover(b)
        store.set_date(b.path, '2020-01')
        store.set_read(b, True, 5)
        new = lift.lift(b, os.path.dirname(path), '甲 第01巻')
        store.replaced(b, new, title='甲 第01巻')
        again, = store.apply_scan(L.scan(pages), pages)
        self.assertEqual((os.path.basename(again.path), again.author, again.publisher, again.label), ('甲 第01巻.epub', '作者', '社', '1'))
        self.assertEqual((store.dates, store.reads), ({new: '2020-01'}, {new: 5}))

    def test_initial_in_name(self):
        import wikipedia
        self.assertEqual(wikipedia._people('藤子・F・不二雄'), ['藤子・F・不二雄'])
        self.assertEqual(wikipedia._people('中村力斗・野澤ゆき子'), ['中村力斗', '野澤ゆき子'])


class Works(unittest.TestCase):
    """圧縮・解凍・追加を、本棚を止めずに動かす。"""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        import shelf_app
        import trash
        from PySide6.QtWidgets import QMessageBox
        self.A = shelf_app
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.tmp, self.root, self.bin = temp.name, os.path.join(temp.name, '漫画'), os.path.join(temp.name, 'bin')
        os.makedirs(self.bin)
        for i in range(1, 4):
            write_folder(self.p('[さ]作品', '作品 第%02d巻' % i), {'%d.jpg' % k: RED + bytes([i, k]) for k in range(4)})
        self.told = []

        def move(path):
            for _ in range(30):         # 表紙を読んでいる途中なら、少し待つと移せる
                try:
                    os.rename(path, os.path.join(self.bin, os.path.basename(path)))
                    return True
                except PermissionError:
                    time.sleep(0.05)
            return False
        for target, name, new in ((trash, 'move', move), (trash, 'bin_problem', lambda path, size: ''),
                                  (QMessageBox, 'information', lambda *a: self.told.append(a[2])),
                                  (QMessageBox, 'warning', lambda *a: self.told.append(a[2]))):
            patch = mock.patch.object(target, name, new)
            patch.start()
            self.addCleanup(patch.stop)
        data = os.path.join(temp.name, 'data')
        os.makedirs(data)
        self.w = w = shelf_app.MainWindow(data)
        self.addCleanup(self.close)
        w.settings.update(pages=[page(self.root)], show_news=False)
        w.show()
        w.rescan()
        self.until(lambda: w.scanned and not w.scanner.untold)

    def close(self):
        self.w.tasks.cancel(True)
        self.until(lambda: not self.w.tasks.busy())
        self.w.close()

    def p(self, *names):
        return os.path.join(self.root, *names)

    def until(self, done, seconds=20):
        end = time.time() + seconds
        while not done():
            self.assertLess(time.time(), end, 'いつまでも終わらない')
            self.app.processEvents()
            time.sleep(0.005)

    def names(self):
        return sorted(os.path.relpath(b.path, self.root) for b in self.w.books)

    def idle(self):
        self.until(lambda: not self.w.tasks.busy() and not self.w.scanner.untold and not self.w.rescan_wanted)

    def test_pack(self):
        import pack
        w, real, hold = self.w, pack.make_zip, threading.Event()

        def slow(*args):
            hold.wait(20)
            return real(*args)
        books = sorted(w.books, key=lambda b: b.path)
        with mock.patch.object(pack, 'ask', lambda *a: True), mock.patch.object(pack, 'make_zip', slow):
            w._pack(books)
            self.assertTrue(w.tasks.running() and w.tasks.work_row.isVisible())
            w._set_read([books[2]], True)       # 作業中に付けた記録も、zip に引き継ぐ
            w._exclude([books[0].path], '')     # 棚を変える操作は待ってもらう
            w.undo_add()
            w.show_settings()
            self.assertEqual((len(self.told), w.settings['pages'][0]['excludes']), (3, []))
            w.rescan()                          # 読み直しは、終わってから
            self.assertEqual((w.scanner.running(), w.rescan_wanted), (False, True))
            menu = self.A.QMenu(w)
            menu.addAction('x')
            menu.popup(w.pos())
            hold.set()
            for _ in range(60):
                self.app.processEvents()
                time.sleep(0.01)
            # メニューが出ている間は、元のフォルダにも一覧にも触らない
            self.assertEqual((os.listdir(self.bin), [b.kind for b in w.books]), ([], ['folder'] * 3))
            menu.close()
            w.view.selected = [books[1].path]
            self.idle()
        self.assertEqual(self.names(), [os.path.join('[さ]作品', '作品 第%02d巻.zip' % i) for i in (1, 2, 3)])
        self.assertEqual([w.store.is_read(b) for b in sorted(w.books, key=lambda b: b.path)], [False, False, True])
        self.assertEqual(w.view.selected, [books[1].path + '.zip'])
        self.assertEqual(len(os.listdir(self.bin)), 3)
        self.assertTrue(w.tasks.result.text().startswith('3冊を zip にまとめました。') and w.tasks.result_row.isVisible())
        self.assertFalse(w.tasks.work_row.isVisible() or w.hold_back())

    def test_queue(self):
        import add_books as adding
        import pack
        w = self.w
        bundle = self.p('[た]束', '束 01-02巻.zip')
        write_zip(bundle, {'第%02d巻/%d.jpg' % (v, k): BLUE + bytes([v, k]) for v in (1, 2) for k in range(4)})
        w.rescan()
        self.idle()
        new = os.path.join(self.tmp, '作品 第04巻.zip')
        write_zip(new, {'%d.jpg' % k: RED for k in range(4)})
        books = {b.file: b for b in w.books if b.file == bundle}
        op = adding.extract_op(w._page(), bundle, adding.unzip.inspect(bundle), True)
        order = []
        real = adding.Worker._run
        with mock.patch.object(pack, 'ask', lambda *a: True), \
                mock.patch.object(adding.Worker, '_run', lambda s: (order.append(s.ops[0].how), real(s))):
            w._unpack(books, [op], True)
            w._unpack(books, [op], True)        # 同じ書庫をもう一度頼んでも、2度目は何もしない
            w._pack([b for b in w.books if b.kind == 'folder'])
            add = adding.Op(new, self.p('[さ]作品', os.path.basename(new)), 'move', 'file')
            w.tasks.add(adding.AddTask([add], lambda ops: (ops, []), lambda worker: w._finish_add(worker, w._page(), w._spot())))
            self.assertEqual(len(w.tasks.waiting), 3)
            self.idle()
        self.assertEqual(order, ['extract', 'move'])
        self.assertEqual(self.names(), [os.path.join('[さ]作品', '作品 第%02d巻.zip' % i) for i in (1, 2, 3, 4)] +
                         [os.path.join('[た]束', '第%02d巻' % i) for i in (1, 2)])
        self.assertIn(os.path.basename(bundle), os.listdir(self.bin))
        self.assertEqual(['書庫が見つかりません' in x for x in w.tasks.details], [True])

    def test_cancel_and_close(self):
        import pack
        w, real = self.w, pack.make_zip

        def slow(folder, progress, stopped):
            while not stopped():
                time.sleep(0.01)
            return real(folder, progress, stopped)
        before = self.names()
        with mock.patch.object(pack, 'ask', lambda *a: True), mock.patch.object(pack, 'make_zip', slow):
            w._pack(list(w.books))
            w._pack(list(w.books))
            w.tasks.cancel()                    # 今の作業だけ
            self.until(lambda: not w.tasks.waiting and w.tasks.running())
            self.assertIn('残りの3冊はそのままです', w.tasks.result.text())
            with mock.patch.object(self.A, 'confirm', lambda *a: False):
                w.close()
            self.assertTrue(w.isVisible() and w.tasks.running() and not w.tasks.current.stop)
            with mock.patch.object(self.A, 'confirm', lambda *a: True):
                w.close()
            self.assertTrue(w.isVisible())      # 片付けてから閉じる
            self.until(lambda: not w.isVisible())
        self.assertEqual((sorted(os.path.join('[さ]作品', n) for n in os.listdir(self.p('[さ]作品'))), os.listdir(self.bin)), (before, []))

    def test_only_lacks(self):
        """何巻も入った書庫から、棚にない巻だけを入れる。"""
        w = self.w
        write_folder(self.p('[さ]作品', '作品 カラー版 第05巻'), {'%d.jpg' % k: RED for k in range(4)})
        w.rescan()
        self.idle()
        bundle = os.path.join(self.tmp, '作品 01-06巻.zip')

        def bundled(*names):
            write_zip(bundle, {**{'作品/%s/%d.jpg' % (n, k): BLUE for n in names for k in range(4)}, '作品/案内.txt': b'x'})
        bundled('作品 第02巻', '作品 第03巻', '作品 第04巻', '作品 第05巻', '作品 第01巻', '作品 第01巻 小冊子')
        shown = []

        def press(button):
            def go():
                d = self.app.activeModalWidget()
                self.until(lambda: not d.looking)
                shown.append((d.lack_button.isVisible(), d.lack_button.text(), d.note.text(), d.lack_button.isEnabled(), d.ok.isEnabled()))
                getattr(d, button).click() if button else d.reject()
            return go
        from PySide6.QtCore import QTimer
        shelf = w.shelves[0]
        QTimer.singleShot(0, press('lack_button'))
        w.add_books([bundle], shelf)
        self.idle()
        visible, text, note = shown[-1][:3]
        # カラー版しかない5巻と、1巻の小冊子は、入れるほうに回す
        self.assertEqual((visible, text), (True, '足りない3冊だけ入れる'))
        self.assertIn('入れない巻 (棚にあるもの): 作品 第02巻、作品 第03巻、作品 第01巻', note)
        self.assertEqual(w.tasks.details, [])
        folder = self.p('[さ]作品', '作品 01-06巻')         # 1巻のフォルダが棚と同じ名前なので、別のフォルダに入る
        where = folder if os.path.isdir(folder) else self.p('[さ]作品')
        self.assertEqual({'作品 第04巻.zip', '作品 第05巻.zip'} <= set(os.listdir(where)), True)
        self.assertFalse(any(os.path.exists(os.path.join(folder, '作品 第0%d巻%s' % (n, e))) for n in (2, 3) for e in ('', '.zip')))
        self.assertEqual((os.path.exists(bundle), os.listdir(self.bin)), (False, [os.path.basename(bundle)]))
        self.assertTrue(all(b.kind == 'folder' for b in w.books if b.path.endswith(('第02巻', '第03巻'))))
        bundled('作品 第02巻', '作品 第03巻')               # 全部ある
        QTimer.singleShot(0, press(''))
        w.add_books([bundle], w.shelves[0])
        self.assertEqual((*shown[-1][:2], *shown[-1][3:]), (True, 'すべて棚にあります', False, True))      # 押せないボタンで知らせる
        self.assertIn('足りない巻はない', shown[-1][2])
        self.assertTrue(os.path.exists(bundle))
        bundled('作品 第02巻', '作品 第07巻')               # 名前が重ならなければ、作品のフォルダへ直接入る。コピーなら書庫は残す
        other = os.path.join(self.tmp, '作品 第03巻.zip')   # 1冊だけのファイルも、棚にあれば動かさない
        write_zip(other, {'%d.jpg' % k: RED for k in range(4)})
        w.settings.update(add_mode='copy')
        QTimer.singleShot(0, press('lack_button'))
        w.add_books([bundle, other], w.shelves[0])
        self.idle()
        self.assertTrue(os.path.exists(self.p('[さ]作品', '作品 第07巻.zip')) and os.path.exists(bundle) and os.path.exists(other))
        self.assertFalse(os.path.exists(self.p('[さ]作品', '作品 第03巻.zip')) or os.path.exists(self.p('[さ]作品', '作品 第02巻.zip')))
        self.assertIn('動かさずに残します: 作品 第03巻.zip', shown[-1][2])

    def test_surplus(self):
        """ほかの子棚の同じ番号と、何巻かをまとめた本は、棚にあるものとして数えない。"""
        import add_books as adding
        books = self.w.books
        key = books[0].series_key
        names = ['作品 第01巻', '作品 第02巻', '作品 第02-03巻', '作品 おまけ']
        info = {'tops': names + ['案内.txt'], 'loose': ['案内.txt'], 'many': True, 'sizes': {n: 10 for n in names + ['案内.txt']}, 'size': 50}
        path = os.path.join(self.tmp, '作品.zip')
        write_zip(path, {'a.jpg': RED})

        def find(homes, choice=adding.Choice('', self.root, [[key, '作品']])):
            return adding.surplus([path], choice, books, homes, {path: info})
        homes = {b.path: key for b in books}
        self.assertEqual(find(homes), {path: {'作品 第01巻', '作品 第02巻'}})     # 「02-03巻」は入れるほうに回す
        first = min(b.path for b in books)
        self.assertNotIn('作品 第01巻', find({**homes, first: key + '//1'}).get(path, ()))
        self.assertEqual(find(homes, adding.Choice('', self.root)), {})
        # 同じ巻が違う名前で何冊も入っていても、棚にあれば入れない
        tops = ['作品 第01巻', '作品 v01', '作品 01b', '作品 第01巻 小冊子', '作品 v09', '作品 第09巻']
        many = {'tops': tops, 'loose': [], 'many': True, 'sizes': dict.fromkeys(tops, 10), 'size': 60}
        self.assertEqual(adding.surplus([path], adding.Choice('', self.root, [[key, '作品']]), books, homes, {path: many}), {path: set(tops[:3])})
        self.assertEqual(adding.without(info, {'作品 第01巻'})['size'], 40)
        E, out = adding.unzip, os.path.join(self.tmp, 'out')
        write_zip(path, {'%s/%d.jpg' % (n, k): RED for n in names[:2] for k in range(3)})
        os.makedirs(out)
        E.unpack(path, out, lambda n: None, ['作品 第02巻'])
        self.assertEqual(os.listdir(out), ['作品 第02巻'])

    def test_press_early(self):
        """中を調べ終わる前に押しても、問題がなければ終わりしだい始める。"""
        import add_books as adding
        paths = [os.path.join(self.tmp, '新作 第%02d巻.zip' % i) for i in (1, 2, 3)]
        for p in paths:
            write_zip(p, {'%d.jpg' % k: RED for k in range(4)})
        w, real, started = self.w, subprocess.Popen, []

        def dialog(paths, shelf=None):
            kinds = {p: adding.kind_of(p) for p in paths}
            found = adding.choices(w.settings['pages'], w._page(), shelf.names if shelf else None, shelf.name if shelf else '', w.books, kinds,
                                   w.settings['renames'], w.settings['children'], w.store.places)
            d = adding.AddDialog(w, w.settings['pages'], w._page(), paths, kinds, found, w.books, 'move')
            d.show()
            self.assertTrue(d.looking and d.ok.isEnabled())
            d.accept()
            self.assertTrue(d.isVisible() and not d.ok.isEnabled())
            return d

        def popen(*args, **more):
            started.append(args)
            return real(*args, **more)
        with mock.patch.object(adding.unzip.subprocess, 'Popen', popen):
            d = dialog(paths)
            self.until(lambda: not d.isVisible())
        self.assertEqual((d.result(), len(started), len(d.infos)), (1, 1, 3))      # 3冊とも、1つの裏方で調べる
        again = os.path.join(self.tmp, '作品 第01巻.zip')       # 同じ巻がある。始めずに、注意を見せる
        write_zip(again, {'%d.jpg' % k: RED for k in range(4)})
        d = dialog([again], w.shelves[0])
        self.until(lambda: not d.looking)
        self.app.processEvents()
        self.assertTrue(d.isVisible() and d.ok.isEnabled() and not d.going and '同じ巻がすでに棚にあります' in d.note.text())
        d.reject()
        many = adding.ExtractManyDialog(w, [(w._page(), p, p) for p in paths], False)
        many.show()
        many.accept()
        self.assertTrue(many.isVisible())
        self.until(lambda: not many.isVisible())
        self.assertEqual((many.result(), len(many.ops)), (1, 3))


if __name__ == '__main__':
    unittest.main()
