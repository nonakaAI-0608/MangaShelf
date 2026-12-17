"""起動口。本棚の画面と、表紙を作る裏方(--worker)の両方をここから始める。"""
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
FROZEN = getattr(sys, 'frozen', False)


def prepare_vendor():
    vendor = os.path.join(BASE, 'vendor')
    marker = os.path.join(vendor, 'installed_%d%d.txt' % sys.version_info[:2])
    if not os.path.exists(marker):
        import subprocess
        python = os.path.join(os.path.dirname(sys.executable), 'python.exe')
        code = subprocess.run([python, os.path.join(BASE, 'setup_libs.py')],
                              creationflags=subprocess.CREATE_NEW_CONSOLE).returncode
        if code:
            sys.exit(code)
    sys.path.insert(0, vendor)


def main():
    if not FROZEN:
        prepare_vendor()
    if '--worker' in sys.argv:
        import covers
        covers.worker_main()
    else:
        import shelf_app
        sys.exit(shelf_app.main())


if __name__ == '__main__':
    main()
