"""Windows notification-area icon, its menu, and the push-to-talk hotkey.

ctypes only. Runs its own thread with a hidden window that receives the icon's
messages and WM_HOTKEY. Push to talk: Ctrl+Space is registered with
RegisterHotKey (so the focused app never receives it); on press the
on_ptt_down callback runs, and a small poller calls on_ptt_up when Space is
released. If another app already owns Ctrl+Space, Ctrl+Alt+Space is used.
"""
from __future__ import annotations

import ctypes
import os
import queue
import threading
import time
from ctypes import wintypes as wt
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PIL import Image, ImageDraw

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

WM_DESTROY = 0x0002
WM_COMMAND = 0x0111
WM_HOTKEY = 0x0312
WM_NULL = 0x0000
WM_APP = 0x8000
WM_TRAY = WM_APP + 1
WM_WAKE = WM_APP + 2
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x1, 0x2, 0x4, 0x10
NIIF_INFO, NIIF_WARNING = 0x1, 0x2
MOD_ALT, MOD_CONTROL, MOD_NOREPEAT = 0x1, 0x2, 0x4000
VK_SPACE = 0x20
MF_STRING, MF_SEPARATOR, MF_CHECKED, MF_GRAYED = 0x0, 0x800, 0x8, 0x1
TPM_RETURNCMD, TPM_RIGHTBUTTON, TPM_BOTTOMALIGN = 0x100, 0x2, 0x20
IMAGE_ICON, LR_LOADFROMFILE = 1, 0x10
HOTKEY_ID = 1

COLORS = {"idle": (255, 90, 31), "listening": (255, 90, 31), "working": (255, 90, 31),
          "live": (229, 72, 77), "error": (229, 72, 77), "paused": (245, 165, 36)}


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT), ("uFlags", wt.UINT),
                ("uCallbackMessage", wt.UINT), ("hIcon", wt.HICON), ("szTip", wt.WCHAR * 128),
                ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD), ("szInfo", wt.WCHAR * 256),
                ("uVersion", wt.UINT), ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD),
                ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", wt.HICON)]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON)]


@dataclass
class MenuItem:
    label: str
    action: Callable[[], None] | None = None  # None = separator
    checked: Callable[[], bool] | None = None
    enabled: Callable[[], bool] | None = None


def _api():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wt.ATOM
    user32.UnregisterClassW.argtypes = [wt.LPCWSTR, wt.HINSTANCE]
    user32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
                                       ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
    user32.CreateWindowExW.restype = wt.HWND
    user32.DestroyWindow.argtypes = [wt.HWND]
    user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
    user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.CreatePopupMenu.restype = wt.HMENU
    user32.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
    user32.TrackPopupMenu.argtypes = [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.LPVOID]
    user32.TrackPopupMenu.restype = ctypes.c_int
    user32.DestroyMenu.argtypes = [wt.HMENU]
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
    user32.SetForegroundWindow.argtypes = [wt.HWND]
    user32.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
    user32.LoadImageW.restype = wt.HANDLE
    user32.DestroyIcon.argtypes = [wt.HICON]
    shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = wt.BOOL
    kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wt.HMODULE
    return user32, shell32, kernel32


def icon_file(state: str, folder: Path) -> Path:
    """A small orange (or state-coloured) dot as a multi-size .ico."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"freefall-{state}.ico"
    if not path.exists():
        color = COLORS.get(state, COLORS["idle"])
        big = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
        d = ImageDraw.Draw(big)
        d.ellipse((28, 28, 228, 228), fill=(255, 255, 255, 255))
        d.ellipse((48, 48, 208, 208), fill=color + (255,))
        if state == "listening":
            d.ellipse((104, 104, 152, 152), fill=(255, 255, 255, 255))
        big.save(path, sizes=[(16, 16), (20, 20), (24, 24), (32, 32), (48, 48), (64, 64)])
    return path


class TrayIcon:
    def __init__(self, tooltip: str, menu: Callable[[], list[MenuItem]], *, on_click: Callable[[], None] | None,
                 on_ptt_down: Callable[[], None], on_ptt_up: Callable[[], None], icon_dir: Path):
        self.tooltip = tooltip
        self.menu = menu
        self.on_click = on_click
        self.on_ptt_down = on_ptt_down
        self.on_ptt_up = on_ptt_up
        self.icon_dir = icon_dir
        self.hotkey_label = ""
        self.hotkey_error: str | None = None
        self.error: str | None = None
        self._hwnd = None
        self._q: queue.SimpleQueue = queue.SimpleQueue()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._ptt_held = False
        self._released_t = 0.0

    # ------------------------------------------------------------ any thread
    def start(self) -> "TrayIcon":
        self._thread = threading.Thread(target=self._run, name="freefall-tray", daemon=True)
        self._thread.start()
        self._ready.wait(5.0)
        return self

    def set_state(self, state: str, tooltip: str | None = None) -> None:
        self._post(lambda: self._update(state, tooltip))

    def notify(self, title: str, text: str, warning: bool = False) -> None:
        self._post(lambda: self._balloon(title, text, warning))

    def stop(self) -> None:
        self._post(lambda: self._user32.DestroyWindow(self._hwnd))
        if self._thread:
            self._thread.join(3.0)

    def _post(self, fn) -> None:
        self._q.put(fn)
        if self._hwnd:
            self._user32.PostMessageW(self._hwnd, WM_WAKE, 0, 0)

    # ------------------------------------------------------------ tray thread
    def _run(self) -> None:
        try:
            self._loop()
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"
        finally:
            self._ready.set()

    def _nid(self) -> NOTIFYICONDATAW:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = 1
        return nid

    def _icon(self, state: str):
        if state not in self._icons:
            self._icons[state] = self._user32.LoadImageW(None, str(icon_file(state, self.icon_dir)), IMAGE_ICON,
                                                         0, 0, LR_LOADFROMFILE)
        return self._icons[state]

    def _update(self, state: str, tooltip: str | None) -> None:
        nid = self._nid()
        nid.uFlags = NIF_ICON | NIF_TIP
        nid.hIcon = self._icon(state)
        nid.szTip = (tooltip or self.tooltip)[:127]
        self._shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def _balloon(self, title: str, text: str, warning: bool) -> None:
        nid = self._nid()
        nid.uFlags = NIF_INFO
        nid.szInfoTitle = title[:63]
        nid.szInfo = text[:255]
        nid.dwInfoFlags = NIIF_WARNING if warning else NIIF_INFO
        self._shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def _show_menu(self) -> None:
        items = self.menu()
        hmenu = self._user32.CreatePopupMenu()
        for i, item in enumerate(items, start=1):
            if item.action is None:
                self._user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
                continue
            flags = MF_STRING
            if item.checked and item.checked():
                flags |= MF_CHECKED
            if item.enabled and not item.enabled():
                flags |= MF_GRAYED
            self._user32.AppendMenuW(hmenu, flags, i, item.label)
        pt = wt.POINT()
        self._user32.GetCursorPos(ctypes.byref(pt))
        self._user32.SetForegroundWindow(self._hwnd)  # or the menu never closes on outside clicks
        chosen = self._user32.TrackPopupMenu(hmenu, TPM_RETURNCMD | TPM_RIGHTBUTTON | TPM_BOTTOMALIGN,
                                             pt.x, pt.y, 0, self._hwnd, None)
        self._user32.PostMessageW(self._hwnd, WM_NULL, 0, 0)
        self._user32.DestroyMenu(hmenu)
        if chosen and items[chosen - 1].action:
            threading.Thread(target=items[chosen - 1].action, daemon=True).start()

    def _watch_release(self) -> None:
        # GetAsyncKeyState reads the physical key, which RegisterHotKey does not swallow.
        while self._user32.GetAsyncKeyState(VK_SPACE) & 0x8000:
            time.sleep(0.015)
        self._released_t = time.monotonic()
        self._ptt_held = False
        self.on_ptt_up()

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_WAKE:
            while True:
                try:
                    fn = self._q.get_nowait()
                except queue.Empty:
                    break
                fn()
            return 0
        if msg == WM_HOTKEY and wparam == HOTKEY_ID:
            # Debounce: only a hotkey whose Space is physically down, and not a
            # stray one right after a release, starts push to talk.
            space_down = self._user32.GetAsyncKeyState(VK_SPACE) & 0x8000
            if not self._ptt_held and space_down and time.monotonic() - self._released_t > 0.3:
                self._ptt_held = True
                threading.Thread(target=self.on_ptt_down, daemon=True).start()
                threading.Thread(target=self._watch_release, daemon=True).start()
            return 0
        if msg == WM_TRAY:
            if lparam == WM_RBUTTONUP:
                self._show_menu()
            elif lparam == WM_LBUTTONUP and self.on_click:
                threading.Thread(target=self.on_click, daemon=True).start()
            return 0
        if msg == WM_DESTROY:
            self._user32.PostQuitMessage(0)
            return 0
        return self._user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _loop(self) -> None:
        user32, shell32, kernel32 = _api()
        self._user32, self._shell32 = user32, shell32
        self._icons: dict[str, int] = {}
        hinst = kernel32.GetModuleHandleW(None)
        proc = WNDPROC(self._wndproc)
        cls_name = f"FreefallTray{os.getpid()}"
        wc = WNDCLASSEXW(cbSize=ctypes.sizeof(WNDCLASSEXW), lpfnWndProc=proc, hInstance=hinst, lpszClassName=cls_name)
        if not user32.RegisterClassExW(ctypes.byref(wc)):
            raise ctypes.WinError(ctypes.get_last_error())
        self._hwnd = user32.CreateWindowExW(0, cls_name, "Freefall", 0, 0, 0, 0, 0, None, None, hinst, None)
        if not self._hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        nid = self._nid()
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self._icon("idle")
        nid.szTip = self.tooltip[:127]
        if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
            raise ctypes.WinError(ctypes.get_last_error())
        for mods, label in ((MOD_CONTROL, "Ctrl+Space"), (MOD_CONTROL | MOD_ALT, "Ctrl+Alt+Space")):
            if user32.RegisterHotKey(self._hwnd, HOTKEY_ID, mods | MOD_NOREPEAT, VK_SPACE):
                self.hotkey_label = label
                break
        else:
            self.hotkey_error = "push to talk: Ctrl+Space and Ctrl+Alt+Space are both taken by other apps"
        self._ready.set()
        msg = wt.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            user32.UnregisterHotKey(self._hwnd, HOTKEY_ID)
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid()))
            for h in self._icons.values():
                user32.DestroyIcon(h)
            user32.UnregisterClassW(cls_name, hinst)
            del proc
