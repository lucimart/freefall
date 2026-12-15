"""Words local speech recognition should expect: app names.

Whisper turns "Stremio" into "extremio" and "Telegram" into "tele gram"
because it never saw those words. faster-whisper's hotwords bias decoding
toward a short list, so the tray gives it the apps that are running now
(their Start menu names) plus FREEFALL_STT_HOTWORDS, a comma-separated list
the user can set. Nothing here leaves the machine.
"""
from __future__ import annotations

import os
import re
import sys

MAX_TERMS = 24
MAX_CHARS = 240
# Processes whose Start menu match would only add noise.
_SKIP_EXES = {"explorer", "applicationframehost", "textinputhost", "searchhost", "shellexperiencehost",
              "startmenuexperiencehost", "systemsettings", "python", "pythonw", "conhost", "lockapp"}


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _display(name: str) -> str:
    return name.title() if name == name.lower() else name


def app_names_for(exes: set[str], apps: list[str]) -> list[str]:
    """The Start menu name of each running executable: an exact key match,
    else the shortest name whose key contains the exe's or is contained in it
    ("stremio-shell-ng" -> "Stremio", "chrome" -> "Google Chrome")."""
    short = [a for a in apps if 0 < len(a) <= 24 and len(a.split()) <= 3]
    out: list[str] = []
    for exe in sorted(exes):
        ek = _key(exe)
        if len(ek) < 4 or exe in _SKIP_EXES:
            continue
        exact = [a for a in short if _key(a) == ek]
        near = sorted((a for a in short if len(_key(a)) >= 4 and (ek in _key(a) or _key(a) in ek)), key=len)
        pick = (exact or near or [None])[0]
        if pick:
            out.append(_display(pick))
    return out


def build(extra: str, names: list[str]) -> str:
    """Comma-separated hotwords: the user's list first, then app names;
    no duplicates, bounded so the prompt stays short."""
    seen: set[str] = set()
    terms: list[str] = []
    for t in [*(s.strip() for s in extra.split(",")), *names]:
        k = _key(t)
        if not k or k in seen or not re.fullmatch(r"[\w .+&'\-]{1,40}", t):
            continue
        seen.add(k)
        terms.append(t)
    text = ""
    for t in terms[:MAX_TERMS]:
        nxt = f"{text}, {t}" if text else t
        if len(nxt) > MAX_CHARS:
            break
        text = nxt
    return text


def running_exes() -> set[str]:
    """Executable stems of processes with a visible, titled top-level window."""
    if sys.platform != "win32":
        return set()
    import ctypes
    from ctypes import wintypes

    from ..act.front_win import exe_stem

    user32 = ctypes.windll.user32
    out: set[str] = set()

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        if user32.IsWindowVisible(hwnd) and not user32.GetWindow(hwnd, 4) and user32.GetWindowTextLengthW(hwnd) > 0:
            stem = exe_stem(hwnd)
            if stem:
                out.add(stem)
        return True

    user32.EnumWindows(visit, 0)
    return out


def current() -> str:
    """Hotwords for the next utterance (may take a second the first time:
    the Start menu list is read once and cached)."""
    names: list[str] = []
    if sys.platform == "win32":
        from ..act.open_win import _start_apps

        try:
            names = app_names_for(running_exes(), [n for n, _ in _start_apps()])
        except OSError:
            names = []
    return build(os.environ.get("FREEFALL_STT_HOTWORDS", ""), names)
