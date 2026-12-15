"""Minimal Windows clipboard access (ctypes, Unicode text only).

Used by the Windows backend to type text by pasting it: WinUI apps such as
the new Notepad garble fast KEYEVENTF_UNICODE input (characters after a word
break turn into copies of later ones), and pacing the keys enough to avoid it
costs ~20 ms per character.
"""
from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_user32.OpenClipboard.argtypes = [wintypes.HWND]
_user32.OpenClipboard.restype = wintypes.BOOL
_user32.CloseClipboard.restype = wintypes.BOOL
_user32.EmptyClipboard.restype = wintypes.BOOL
_user32.GetClipboardData.argtypes = [wintypes.UINT]
_user32.GetClipboardData.restype = wintypes.HANDLE
_user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
_user32.SetClipboardData.restype = wintypes.HANDLE
_user32.EnumClipboardFormats.argtypes = [wintypes.UINT]
_user32.EnumClipboardFormats.restype = wintypes.UINT
_user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
_kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
_kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
_kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalLock.restype = wintypes.LPVOID
_kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]

# Formats Windows adds by itself next to text; anything else (an image, files,
# rich text) is content we could not put back, so we leave the clipboard alone.
_TEXT_FORMATS = {1, 7, 13, 16}  # CF_TEXT, CF_OEMTEXT, CF_UNICODETEXT, CF_LOCALE


def _open(retries: int = 10) -> bool:
    for _ in range(retries):
        if _user32.OpenClipboard(None):
            return True
        time.sleep(0.01)  # another app holds it for a moment
    return False


def sequence() -> int:
    return int(_user32.GetClipboardSequenceNumber())


def snapshot() -> tuple[bool, str | None, bool]:
    """(restorable, text, private). restorable is False when the clipboard
    holds something besides plain text, or cannot be opened. private is True
    when it carried any opt-out marker (a password manager sets them): the
    restore must carry them again so the text stays out of history."""
    if not _open():
        return False, None, False
    try:
        fmt, formats = 0, set()
        while True:
            fmt = _user32.EnumClipboardFormats(fmt)
            if not fmt:
                break
            formats.add(fmt)
        markers = {_user32.RegisterClipboardFormatW(name) for name, _ in _PRIVATE_FORMATS}
        private = bool(formats & markers)
        if formats - _TEXT_FORMATS - markers:
            return False, None, private
        if CF_UNICODETEXT not in formats:
            return True, None, private
        h = _user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return True, None, private
        p = _kernel32.GlobalLock(h)
        try:
            return True, ctypes.wstring_at(p), private
        finally:
            _kernel32.GlobalUnlock(h)
    finally:
        _user32.CloseClipboard()


def _put(fmt: int, data: bytes) -> bool:
    h = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not h:
        return False
    p = _kernel32.GlobalLock(h)
    ctypes.memmove(p, data, len(data))
    _kernel32.GlobalUnlock(h)
    if not _user32.SetClipboardData(fmt, h):
        _kernel32.GlobalFree(h)
        return False
    return True  # the system owns h now


def set_text(text: str | None, private: bool = True) -> bool:
    """Put `text` on the clipboard (None empties it). `private` keeps it out of
    clipboard history (Win+V), cloud clipboard sync and clipboard monitors."""
    if not _open():
        return False
    try:
        _user32.EmptyClipboard()
        if text is None:
            return True
        if not _put(CF_UNICODETEXT, (text + "\0").encode("utf-16-le")):
            return False
        if private:
            zero = (0).to_bytes(4, "little")
            for name, value in _PRIVATE_FORMATS:
                fmt = _user32.RegisterClipboardFormatW(name)
                if fmt:
                    _put(fmt, value if value is not None else zero)
        return True
    finally:
        _user32.CloseClipboard()


# Documented opt-outs honoured by Windows clipboard history, cloud clipboard
# and well-behaved clipboard managers.
_PRIVATE_FORMATS = (
    ("ExcludeClipboardContentFromMonitorProcessing", b"\0"),
    ("CanIncludeInClipboardHistory", None),  # DWORD 0
    ("CanUploadToCloudClipboard", None),  # DWORD 0
)
_user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
_user32.RegisterClipboardFormatW.restype = wintypes.UINT
