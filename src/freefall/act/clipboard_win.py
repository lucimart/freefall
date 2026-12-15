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


def snapshot() -> tuple[bool, str | None]:
    """(restorable, text). restorable is False when the clipboard holds
    something besides plain text, or cannot be opened."""
    if not _open():
        return False, None
    try:
        fmt, formats = 0, set()
        while True:
            fmt = _user32.EnumClipboardFormats(fmt)
            if not fmt:
                break
            formats.add(fmt)
        if formats - _TEXT_FORMATS:
            return False, None
        if CF_UNICODETEXT not in formats:
            return True, None
        h = _user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return True, None
        p = _kernel32.GlobalLock(h)
        try:
            return True, ctypes.wstring_at(p)
        finally:
            _kernel32.GlobalUnlock(h)
    finally:
        _user32.CloseClipboard()


def set_text(text: str | None) -> bool:
    """Put `text` on the clipboard (None empties it)."""
    if not _open():
        return False
    try:
        _user32.EmptyClipboard()
        if text is None:
            return True
        data = ctypes.create_unicode_buffer(text)
        size = ctypes.sizeof(data)
        h = _kernel32.GlobalAlloc(GMEM_MOVEABLE, size)
        if not h:
            return False
        p = _kernel32.GlobalLock(h)
        ctypes.memmove(p, data, size)
        _kernel32.GlobalUnlock(h)
        if not _user32.SetClipboardData(CF_UNICODETEXT, h):
            _kernel32.GlobalFree(h)
            return False
        return True  # the system owns h now
    finally:
        _user32.CloseClipboard()
