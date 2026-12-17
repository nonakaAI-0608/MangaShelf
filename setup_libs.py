"""初回だけ実行される準備。必要なライブラリをこのフォルダの vendor に入れる。"""
import os
import subprocess
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
VENDOR = os.path.join(BASE, 'vendor')
# Pillow は Python のバージョンごとに中身が違うので、印もバージョンごとに分ける
MARKER = os.path.join(VENDOR, 'installed_%d%d.txt' % sys.version_info[:2])
# Qt 6.9～6.12.1 は、最初に最大化したときに全書体を調べ直して数秒止まる(6.12.2 で直る見込み)。
# その前の長期サポート版を使う。Python 3.14 以降には 6.8 が無いので、新しい版を入れる
QT = 'PySide6-Essentials==6.8.3' if sys.version_info < (3, 14) else 'PySide6-Essentials>=6.10'


def main():
    print('漫画本棚: 初回の準備をしています (PySide6 / Pillow)。')
    print('インターネット接続が必要です。終わると自動で起動します。\n', flush=True)
    result = subprocess.run([
        sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check',
        '--upgrade', '--target', VENDOR, QT, 'Pillow>=11.3'])
    if result.returncode:
        input('\n準備に失敗しました。接続を確認して、もう一度起動してください。Enterで閉じます。')
        return 1
    with open(MARKER, 'w', encoding='utf-8') as f:
        f.write('ok')
    return 0


if __name__ == '__main__':
    sys.exit(main())
