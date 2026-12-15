"""Give the foreground back to a window (Windows).

A confirmation dialog takes the foreground; when it closes Windows hands it to
whatever window is next in z-order, often not the one the agent was typing
into. Callers record the target with foreground() before the dialog and call
restore() after it, so the confirmed keystrokes land where they were planned.
"""
from __future__ import annotations

import ctypes
import time


def foreground() -> int:
    return ctypes.windll.user32.GetForegroundWindow() or 0


def restore(hwnd: int, timeout_s: float = 0.5, settle_s: float = 0.1) -> bool:
    """Bring hwnd back to the foreground. True when it is in front afterwards."""
    user32 = ctypes.windll.user32
    if not hwnd or not user32.IsWindow(hwnd):
        return False
    if user32.GetForegroundWindow() == hwnd:
        return True
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    if not user32.SetForegroundWindow(hwnd):
        # The foreground lock can refuse us: share input state with the thread
        # that owns the foreground for the call, then detach.
        kernel32 = ctypes.windll.kernel32
        fg_thread = user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), None)
        me = kernel32.GetCurrentThreadId()
        attached = fg_thread and fg_thread != me and user32.AttachThreadInput(me, fg_thread, True)
        try:
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        finally:
            if attached:
                user32.AttachThreadInput(me, fg_thread, False)
    if _wait_front(hwnd, timeout_s, settle_s):
        return True
    # Last resort, as AutoHotkey and pywinauto do: a tap of Alt lifts the
    # foreground lock for the next SetForegroundWindow.
    # Tagged like all Freefall input, so the input monitor does not take it
    # for the user taking over.
    from .._win32 import OUR_TAG

    VK_MENU, KEYEVENTF_KEYUP = 0x12, 0x2
    user32.keybd_event(VK_MENU, 0, 0, OUR_TAG)
    user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, OUR_TAG)
    user32.SetForegroundWindow(hwnd)
    return _wait_front(hwnd, timeout_s, settle_s)


def _wait_front(hwnd: int, timeout_s: float, settle_s: float) -> bool:
    user32 = ctypes.windll.user32
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if user32.GetForegroundWindow() == hwnd:
            time.sleep(settle_s)  # let it take keyboard focus before input arrives
            return True
        time.sleep(0.02)
    return False
