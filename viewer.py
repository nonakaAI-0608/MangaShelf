"""本をビューワーに渡す。NeeView が開いていれば、その画面へ直接伝えて速く切り替える。

NeeView.exe を毎回起動しても同じ画面に本は渡るが、起動のたびに数秒かかる。
NeeView 自身が使っている受け口(名前付きパイプ)へ同じ命令を送れば、その時間が要らない。
"""
import ctypes
import json
import os
import struct
import subprocess
import winreg
from ctypes import wintypes

_user = ctypes.WinDLL('user32')
_kernel = ctypes.WinDLL('kernel32')
_version = ctypes.WinDLL('version')
_kernel.OpenProcess.restype = wintypes.HANDLE
_kernel.OpenProcess.argtypes = wintypes.DWORD, wintypes.BOOL, wintypes.DWORD
_kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
_kernel.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                               ctypes.POINTER(wintypes.DWORD))
_ENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_user.EnumWindows.argtypes = _ENUM, wintypes.LPARAM
for _f in (_user.IsWindowVisible, _user.IsIconic, _user.SetForegroundWindow):
    _f.argtypes = (wintypes.HWND,)
_user.AllowSetForegroundWindow.argtypes = (wintypes.DWORD,)
_user.ShowWindow.argtypes = wintypes.HWND, ctypes.c_int
_user.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
_user.GetWindow.argtypes = wintypes.HWND, wintypes.UINT
_user.GetWindow.restype = wintypes.HWND
_user.GetWindowThreadProcessId.argtypes = wintypes.HWND, ctypes.POINTER(wintypes.DWORD)


def _process_path(pid):
    handle = _kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return ''
    try:
        buf, size = ctypes.create_unicode_buffer(32768), wintypes.DWORD(32768)
        return buf.value if _kernel.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)) else ''
    finally:
        _kernel.CloseHandle(handle)


def find_neeview():
    """インストーラー版の NeeView.exe の場所。なければ空。インストーラーが残す登録情報を見るだけで、フォルダは探し回らない。"""
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):      # 45 以降はユーザーごと、44 以前は全員用
        try:
            with winreg.OpenKey(root, r'SOFTWARE\NeeLaboratory\NeeView', 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                folder = winreg.QueryValueEx(key, 'InstallDir')[0]
        except OSError:
            continue
        exe = os.path.normpath(os.path.join(folder, 'NeeView.exe')) if isinstance(folder, str) and folder else ''
        if os.path.isfile(exe):
            return exe
    return ''


def find_window(exe, hidden=False):
    """exe が開いている画面を探し、(ウィンドウ, プロセス番号) を返す。

    hidden: 見えている画面がなければ、タスクトレイに入っているもの (ウィンドウは None) も返す。
    """
    want, found, checked, tray = os.path.normcase(os.path.abspath(exe)), [], {}, []

    def visit(hwnd, _):
        # 持ち主のない、題名つきの見えている窓だけがメイン画面
        visible = _user.IsWindowVisible(hwnd)
        if (visible or hidden) and not _user.GetWindow(hwnd, 4) and _user.GetWindowTextLengthW(hwnd):
            pid = wintypes.DWORD()
            _user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value not in checked:
                checked[pid.value] = os.path.normcase(_process_path(pid.value)) == want
            if checked[pid.value]:
                (found if visible else tray).append((hwnd if visible else None, pid.value))
        return True
    _user.EnumWindows(_ENUM(visit), 0)
    return (found + tray)[0] if found or tray else None


def major_version(exe):
    size = _version.GetFileVersionInfoSizeW(exe, None)
    if not size:
        return 0
    data = ctypes.create_string_buffer(size)
    value, length = ctypes.c_void_p(), wintypes.UINT()
    if not _version.GetFileVersionInfoW(exe, 0, size, data) or \
            not _version.VerQueryValueW(data, '\\', ctypes.byref(value), ctypes.byref(length)):
        return 0
    return struct.unpack_from('<I', ctypes.string_at(value, length.value), 8)[0] >> 16


def build_message(major, path):
    """NeeView の版に合わせた「本を開く」命令。対応が分からない版は None。"""
    if major == 45:
        return json.dumps({'Id': 'LoadAs', 'Args': [path]}).encode('ascii')
    if major >= 46:
        name, body = b'Restart', json.dumps([path]).encode('ascii')
        return struct.pack('<i', len(name)) + name + struct.pack('<i', len(body)) + body
    return None


def send_to_neeview(exe, path):
    """開いている NeeView に本を渡せたら True。"""
    if os.path.basename(exe).lower() != 'neeview.exe':
        return False
    major = major_version(exe)
    message = build_message(major, path)
    window = find_window(exe, hidden=major >= 46) if message else None     # トレイに常駐できるのは 46 から
    if not window:
        return False
    hwnd, pid = window
    name = os.path.splitext(os.path.basename(exe))[0]
    _user.AllowSetForegroundWindow(pid)     # トレイから戻った画面が、本棚の後ろに隠れないように
    try:
        with open(r'\\.\pipe\%s.p%d' % (name, pid), 'r+b' if major >= 46 else 'wb', buffering=0) as pipe:
            pipe.write(message)
            if major >= 46 and pipe.read(1) != b'\x01':
                return False
    except OSError:
        return False
    if hwnd is None:        # トレイからは NeeView が自分で画面を出す
        return True
    if _user.IsIconic(hwnd):
        _user.ShowWindow(hwnd, 9)
    _user.SetForegroundWindow(hwnd)
    return True


def launch(exe, template, path, reuse=True):
    """ビューワーに本を渡す。exe が空なら Windows の関連付けで開く。"""
    if not exe:
        os.startfile(path)
        return
    template = template.strip() or '"{path}"'
    if reuse and template in ('"{path}"', '{path}') and send_to_neeview(exe, path):
        return
    if '{path}' not in template:
        template += ' "{path}"'
    elif '"{path}"' not in template:
        template = template.replace('{path}', '"{path}"')
    subprocess.Popen('"%s" %s' % (exe, template.replace('{path}', path)), cwd=os.path.dirname(exe) or None,
                     close_fds=True)
