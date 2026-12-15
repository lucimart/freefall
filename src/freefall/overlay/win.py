"""The companion on Windows: one layered, click-through, topmost window.

ctypes only. The window has per-pixel alpha (UpdateLayeredWindow), never takes
focus or clicks (WS_EX_TRANSPARENT | WS_EX_NOACTIVATE), stays out of the
taskbar and Alt+Tab (WS_EX_TOOLWINDOW), and is excluded from screen capture
(WDA_EXCLUDEFROMCAPTURE) so the model never sees it. It runs on its own thread
with its own message loop; the public methods are safe to call from any thread.
"""
from __future__ import annotations

import ctypes
import math
import os
import queue
import threading
import time
from ctypes import wintypes as wt

from .model import Companion, flight_duration
from .render import render

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

WS_POPUP = 0x80000000
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WDA_EXCLUDEFROMCAPTURE = 0x11
ULW_ALPHA = 0x2
AC_SRC_OVER, AC_SRC_ALPHA = 0x0, 0x1
SW_SHOWNOACTIVATE = 4
HWND_TOPMOST = wt.HWND(-1)
SWP_FLAGS = 0x0001 | 0x0002 | 0x0010 | 0x0200  # NOSIZE | NOMOVE | NOACTIVATE | NOOWNERZORDER
PM_REMOVE = 0x1
QS_ALLINPUT = 0x04FF
MONITOR_DEFAULTTONEAREST = 2
ANIMATED = {"listening", "thinking", "working", "error", "done"}


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]


def _api():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shcore = ctypes.WinDLL("shcore", use_last_error=True)
    user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wt.ATOM
    user32.UnregisterClassW.argtypes = [wt.LPCWSTR, wt.HINSTANCE]
    user32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
                                       ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
    user32.CreateWindowExW.restype = wt.HWND
    user32.DestroyWindow.argtypes = [wt.HWND]
    user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    user32.SetWindowDisplayAffinity.argtypes = [wt.HWND, wt.DWORD]
    user32.SetWindowDisplayAffinity.restype = wt.BOOL
    user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
    user32.UpdateLayeredWindow.argtypes = [wt.HWND, wt.HDC, ctypes.POINTER(wt.POINT), ctypes.POINTER(wt.SIZE), wt.HDC,
                                           ctypes.POINTER(wt.POINT), wt.COLORREF, ctypes.POINTER(BLENDFUNCTION),
                                           wt.DWORD]
    user32.UpdateLayeredWindow.restype = wt.BOOL
    user32.GetDC.argtypes = [wt.HWND]
    user32.GetDC.restype = wt.HDC
    user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
    user32.MonitorFromPoint.argtypes = [wt.POINT, wt.DWORD]
    user32.MonitorFromPoint.restype = wt.HMONITOR
    user32.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.POINTER(MONITORINFO)]
    user32.PeekMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT]
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
    user32.MsgWaitForMultipleObjects.argtypes = [wt.DWORD, ctypes.c_void_p, wt.BOOL, wt.DWORD, wt.DWORD]
    gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
    gdi32.CreateCompatibleDC.restype = wt.HDC
    gdi32.CreateDIBSection.argtypes = [wt.HDC, ctypes.POINTER(BITMAPINFO), wt.UINT, ctypes.POINTER(ctypes.c_void_p),
                                       wt.HANDLE, wt.DWORD]
    gdi32.CreateDIBSection.restype = wt.HBITMAP
    gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
    gdi32.SelectObject.restype = wt.HGDIOBJ
    gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wt.HDC]
    kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wt.HMODULE
    shcore.GetDpiForMonitor.argtypes = [wt.HMONITOR, ctypes.c_int, ctypes.POINTER(wt.UINT), ctypes.POINTER(wt.UINT)]
    return user32, gdi32, kernel32, shcore


class WinOverlay:
    name = "windows"

    def __init__(self, fps: int = 60):
        self.fps = fps
        self.error: str | None = None
        self.excluded_from_capture = False
        self.confirming = False  # a confirmation is on screen: input answers it
        self._q: queue.SimpleQueue = queue.SimpleQueue()
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._model = Companion(time.monotonic())

    # ------------------------------------------------------------ public, any thread
    def start(self) -> "WinOverlay":
        self._thread = threading.Thread(target=self._run, name="freefall-overlay", daemon=True)
        self._thread.start()
        self._ready.wait(3.0)
        return self

    def state(self, state: str, text: str | None = None) -> None:
        self._q.put(lambda m, now: m.set_state(state, now, text))

    def fly_to(self, x: float, y: float, label: str | None = None, fast: bool = False) -> float:
        px, py = self._model.pos
        duration = flight_duration(math.hypot(x - px, y - py), fast)
        self._q.put(lambda m, now: m.fly_to(x, y, now, label, fast))
        return duration

    def say(self, text: str) -> None:
        self._q.put(lambda m, now: m.say(text, now))

    def show_pill(self, text: str) -> None:
        self._q.put(lambda m, now: m.show_pill(text))

    def clear_pill(self) -> None:
        self._q.put(lambda m, now: m.clear_pill())

    def close(self, linger_s: float = 0.0) -> None:
        if linger_s > 0 and self._thread and self._thread.is_alive():
            time.sleep(linger_s)
        self._stop.set()
        if self._thread:
            self._thread.join(2.0)

    # ------------------------------------------------------------ overlay thread
    def _run(self) -> None:
        try:
            self._loop()
        except Exception as exc:  # the overlay must never take the agent down
            self.error = f"{type(exc).__name__}: {exc}"
        finally:
            self._ready.set()

    def _loop(self) -> None:
        from .._win32 import ensure_dpi_aware

        ensure_dpi_aware()
        user32, gdi32, kernel32, shcore = _api()
        hinst = kernel32.GetModuleHandleW(None)
        wndproc = WNDPROC(lambda h, m, w, l: user32.DefWindowProcW(h, m, w, l))
        cls_name = f"FreefallOverlay{id(self)}"
        wc = WNDCLASSEXW(cbSize=ctypes.sizeof(WNDCLASSEXW), lpfnWndProc=wndproc, hInstance=hinst,
                         lpszClassName=cls_name)
        if not user32.RegisterClassExW(ctypes.byref(wc)):
            raise ctypes.WinError(ctypes.get_last_error())
        ex = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        hwnd = user32.CreateWindowExW(ex, cls_name, "Freefall", WS_POPUP, 0, 0, 1, 1, None, None, hinst, None)
        if not hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        # FREEFALL_OVERLAY_IN_CAPTURE=1 keeps it in screenshots and recordings
        # (demos, tests). The model then sees the companion too.
        if os.environ.get("FREEFALL_OVERLAY_IN_CAPTURE") != "1":
            self.excluded_from_capture = bool(user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE))
        screen_dc = user32.GetDC(None)
        mem_dc = gdi32.CreateCompatibleDC(screen_dc)
        dib, bits, dib_size, old_obj = None, ctypes.c_void_p(), (0, 0), None
        blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
        shown = False
        last_sig = None
        last_topmost = 0.0
        last = time.monotonic()
        monitors: dict[int, tuple[float, tuple[int, int, int, int]]] = {}
        self._ready.set()
        try:
            while not self._stop.is_set():
                now = time.monotonic()
                dt, last = now - last, now
                while True:
                    try:
                        cmd = self._q.get_nowait()
                    except queue.Empty:
                        break
                    cmd(self._model, now)
                pt = wt.POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                pose = self._model.step(now, (pt.x, pt.y), dt)

                mon = user32.MonitorFromPoint(wt.POINT(int(pose.x), int(pose.y)), MONITOR_DEFAULTTONEAREST)
                key = int(mon or 0)
                if key not in monitors:
                    mi = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
                    user32.GetMonitorInfoW(mon, ctypes.byref(mi))
                    dx, dy = wt.UINT(96), wt.UINT(96)
                    shcore.GetDpiForMonitor(mon, 0, ctypes.byref(dx), ctypes.byref(dy))
                    r = mi.rcMonitor
                    monitors[key] = (dx.value / 96.0, (r.left, r.top, r.right, r.bottom))
                scale, bounds = monitors[key]

                frame_no = int(pose.t * self.fps) if pose.state in ANIMATED or pose.trail else 0
                sig = (round(pose.x), round(pose.y), pose.state, frame_no, len(pose.trail),
                       pose.bubble.text if pose.bubble else None, pose.target, scale)
                if sig != last_sig:
                    last_sig = sig
                    image, left, top = render(pose, scale, bounds)
                    w, h = image.size
                    if w > dib_size[0] or h > dib_size[1]:
                        if dib:
                            gdi32.SelectObject(mem_dc, old_obj)
                            gdi32.DeleteObject(dib)
                        dib_size = (max(w, dib_size[0], 256) + 63 & ~63, max(h, dib_size[1], 256) + 63 & ~63)
                        bmi = BITMAPINFO()
                        bmi.bmiHeader = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), dib_size[0], -dib_size[1],
                                                         1, 32, 0, 0, 0, 0, 0, 0)
                        dib = gdi32.CreateDIBSection(mem_dc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
                        if not dib:
                            raise ctypes.WinError(ctypes.get_last_error())
                        old_obj = gdi32.SelectObject(mem_dc, dib)
                    data = image.convert("RGBa").tobytes("raw", "BGRa")
                    stride = dib_size[0] * 4
                    for row in range(h):
                        ctypes.memmove(bits.value + row * stride, data[row * w * 4:(row + 1) * w * 4], w * 4)
                    ok = user32.UpdateLayeredWindow(hwnd, screen_dc, ctypes.byref(wt.POINT(left, top)),
                                                    ctypes.byref(wt.SIZE(w, h)), mem_dc, ctypes.byref(wt.POINT(0, 0)),
                                                    0, ctypes.byref(blend), ULW_ALPHA)
                    if ok and not shown:
                        user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                        shown = True
                if now - last_topmost > 0.5:
                    user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_FLAGS)
                    last_topmost = now
                msg = wt.MSG()
                while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
                wait_ms = max(int((1 / self.fps - (time.monotonic() - now)) * 1000), 1)
                user32.MsgWaitForMultipleObjects(0, None, False, wait_ms, QS_ALLINPUT)
        finally:
            if dib:
                gdi32.SelectObject(mem_dc, old_obj)
                gdi32.DeleteObject(dib)
            gdi32.DeleteDC(mem_dc)
            user32.ReleaseDC(None, screen_dc)
            user32.DestroyWindow(hwnd)
            user32.UnregisterClassW(cls_name, hinst)
            del wndproc
