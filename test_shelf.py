"""自動テスト: py -3 test_shelf.py"""
import hashlib
import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [BASE, os.path.join(BASE, 'vendor')]
from PIL import Image  # noqa: E402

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
                ('作品 25 - 中村 & 野澤', '作品', '25'), ('外伝', '作品', '外伝')):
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


if __name__ == '__main__':
    unittest.main()
