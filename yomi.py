"""漢字まじりの名前の読みを推測する。Windows に入っている日本語の読み仮名の機能 (JapanesePhoneticAnalyzer) を使う。

使えない Windows では、何も推測しない (空文字を返す)。
"""
import ctypes
import re
import threading
import uuid

from library import fold

LIMIT = 90          # この機能が一度に扱えるのは100文字まで
_local = threading.local()      # この機能は、用意したスレッドの中で使う

HRESULT, P = ctypes.HRESULT, ctypes.c_void_p


def _method(obj, index, *types):
    table = ctypes.cast(ctypes.cast(obj, ctypes.POINTER(P))[0], ctypes.POINTER(P))
    return ctypes.WINFUNCTYPE(HRESULT, P, *types)(table[index])


class _WinRT:
    def __init__(self):
        self.base = ctypes.WinDLL('combase')
        self.base.WindowsCreateString.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.POINTER(P)]
        self.base.WindowsDeleteString.argtypes = [P]
        self.base.WindowsGetStringRawBuffer.argtypes = [P, ctypes.POINTER(ctypes.c_uint32)]
        self.base.WindowsGetStringRawBuffer.restype = P
        self.base.RoGetActivationFactory.argtypes = [P, P, ctypes.POINTER(P)]
        self.base.RoInitialize(0)           # 画面のスレッドではすでに済んでいる。失敗しても続けられる
        name = self.text('Windows.Globalization.JapanesePhoneticAnalyzer')
        iid = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID('88ab9e90-93de-41b2-b4d5-8edb227fd1c2').bytes_le)
        self.factory = P()
        try:
            if self.base.RoGetActivationFactory(name, iid, ctypes.byref(self.factory)) < 0:
                raise OSError('使えません')
        finally:
            self.base.WindowsDeleteString(name)

    def text(self, value):
        result = P()
        self.base.WindowsCreateString(value, len(value.encode('utf-16-le')) // 2, ctypes.byref(result))
        return result

    def take(self, obj, index):
        value, size = P(), ctypes.c_uint32()
        _method(obj, index, ctypes.POINTER(P))(obj, ctypes.byref(value))
        raw = self.base.WindowsGetStringRawBuffer(value, ctypes.byref(size))
        result = ctypes.wstring_at(raw, size.value) if raw and size.value else ''
        self.base.WindowsDeleteString(value)
        return result

    def words(self, value):
        """[(元の表記, 読み)]"""
        text, items, count = self.text(value), P(), ctypes.c_uint32()
        try:
            _method(self.factory, 6, P, ctypes.POINTER(P))(self.factory, text, ctypes.byref(items))
        finally:
            self.base.WindowsDeleteString(text)
        result = []
        try:
            _method(items, 7, ctypes.POINTER(ctypes.c_uint32))(items, ctypes.byref(count))
            for i in range(count.value):
                item = P()
                _method(items, 6, ctypes.c_uint32, ctypes.POINTER(P))(items, i, ctypes.byref(item))
                result.append((self.take(item, 6), self.take(item, 7)))
                _release(item)
        finally:
            _release(items)
        return result


def _release(obj):
    table = ctypes.cast(ctypes.cast(obj, ctypes.POINTER(P))[0], ctypes.POINTER(P))
    ctypes.WINFUNCTYPE(ctypes.c_ulong, P)(table[2])(obj)


def available():
    if not hasattr(_local, 'winrt'):
        try:
            _local.winrt = _WinRT()
        except (OSError, AttributeError):
            _local.winrt = None
    return _local.winrt is not None


def guess(name):
    """読み (ひらがな。英数字はそのまま)。英数字で始まる名前や、分からないときは ''。"""
    if not name or not available():
        return ''
    try:
        text = fold(''.join(yomi or word for word, yomi in _local.winrt.words(name[:LIMIT])))
    except OSError:
        return ''
    text = re.sub(r'[^ぁ-ゖー\w]', '', text)
    return text if re.match('[ぁ-ゖ]', text) else ''
