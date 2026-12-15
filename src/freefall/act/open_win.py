"""`open "Name"` on Windows: launch an app or a known folder by name.

Names only, never paths, URLs or arguments. A name resolves, in order, to:
a known folder (Downloads, Documents, ...), a Start menu shortcut, an app from
`Get-StartApps` (Store apps such as Notepad or Calculator on Windows 11), or
an executable on PATH. Anything else is refused with a plain error.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

KNOWN_FOLDERS = {
    "downloads": "Downloads",
    "documents": "Documents",
    "desktop": "Desktop",
    "pictures": "Pictures",
    "music": "Music",
    "videos": "Videos",
    "home": "",
}
# Spanish names, so a spoken "abre Descargas" works too.
KNOWN_FOLDERS |= {
    "descargas": "Downloads",
    "documentos": "Documents",
    "escritorio": "Desktop",
    "imágenes": "Pictures",
    "imagenes": "Pictures",
    "música": "Music",
    "musica": "Music",
    "vídeos": "Videos",
    "videos": "Videos",
}

_BAD = re.compile(r'[\\/:*?"<>|%]')
_apps_cache: list[tuple[str, str]] | None = None


def _norm(name: str) -> str:
    n = name.strip().lower()
    for suffix in (" folder", " app", ".exe", ".lnk"):
        n = n.removesuffix(suffix)
    for prefix in ("the ", "carpeta ", "la carpeta ", "el "):
        n = n.removeprefix(prefix)
    return n.strip()


def _start_menu_shortcuts() -> list[tuple[str, Path]]:
    roots = [
        Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs",
        Path(os.environ.get("PROGRAMDATA", "")) / "Microsoft/Windows/Start Menu/Programs",
    ]
    out = []
    for root in roots:
        if root.is_dir():
            out += [(p.stem.lower(), p) for p in root.rglob("*.lnk")]
    return out


def _start_apps() -> list[tuple[str, str]]:
    """(lowercase name, AppUserModelID) from Get-StartApps, cached per process."""
    global _apps_cache
    if _apps_cache is None:
        try:
            raw = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                 "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
                 "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress"],
                capture_output=True, text=True, timeout=15, encoding="utf-8",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).stdout
            rows = json.loads(raw or "[]")
            rows = [rows] if isinstance(rows, dict) else rows
            _apps_cache = [(r["Name"].lower(), r["AppID"]) for r in rows if r.get("Name") and r.get("AppID")]
        except (OSError, ValueError, subprocess.SubprocessError):
            _apps_cache = []
    return _apps_cache


def _pick(name: str, entries):
    """Exact match first, then a unique prefix, then a unique word match."""
    exact = [e for e in entries if e[0] == name]
    if exact:
        return exact[0]
    prefix = [e for e in entries if e[0].startswith(name)]
    if len(prefix) == 1:
        return prefix[0]
    words = [e for e in entries if name in e[0].split()]
    if len(words) == 1:
        return words[0]
    return None


def resolve(name: str) -> tuple[str, str] | None:
    """('folder'|'shortcut'|'appid'|'exe', target) or None. Never launches."""
    n = _norm(name)
    if not n or _BAD.search(n):
        return None
    if n in KNOWN_FOLDERS:
        return "folder", str(Path.home() / KNOWN_FOLDERS[n])
    hit = _pick(n, _start_menu_shortcuts())
    if hit:
        return "shortcut", str(hit[1])
    hit = _pick(n, _start_apps())
    if hit:
        return "appid", hit[1]
    exe = _which_on_path(n) if " " not in n else None
    if exe:
        return "exe", exe
    return None


def _which_on_path(name: str) -> str | None:
    """An .exe on PATH, never from the current directory: shutil.which on
    Windows looks in the working directory first, which would let a planted
    notepad.exe there run instead of the real one."""
    cwd = os.path.normcase(os.path.abspath(os.getcwd()))
    dirs = [
        d for d in os.environ.get("PATH", "").split(os.pathsep)
        if d.strip() not in ("", ".") and os.path.isabs(d)
        and os.path.normcase(os.path.abspath(d)) != cwd
    ]
    exe = shutil.which(name + ".exe", path=os.pathsep.join(dirs)) if dirs else None
    if not exe or not os.path.isabs(exe):
        return None
    if os.path.normcase(os.path.dirname(os.path.abspath(exe))) == cwd:
        return None
    return exe


def open_name(name: str) -> str | None:
    """Launch `name`. Returns None on success, else an error for the model."""
    if sys.platform != "win32":
        return "open on this OS needs the Freefall app client"
    target = resolve(name)
    if target is None:
        return f'no app or folder called "{name}" was found; try the Start menu (press win, type the name, press return)'
    kind, value = target
    before = _foreground()
    try:
        if kind == "appid":
            # shell:AppsFolder launches Store and desktop apps by their AppUserModelID.
            subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{value}"])
        else:
            os.startfile(value)  # folder, .lnk or .exe: no arguments, no shell parsing
    except OSError as exc:
        return f"could not open {name}: {exc}"
    # The model often types right after `open`: hold the next command until the
    # new window has the focus, or keys land in whatever window was in front.
    _wait_new_foreground(before)
    return None


def _foreground() -> int:
    import ctypes

    return ctypes.windll.user32.GetForegroundWindow() or 0


def _wait_new_foreground(before: int, timeout_s: float = 2.0, settle_s: float = 0.15) -> bool:
    """Wait until another window takes the foreground. False on timeout, e.g.
    when the app was already in front."""
    import ctypes
    import time

    user32 = ctypes.windll.user32
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        hwnd = user32.GetForegroundWindow()
        if hwnd and hwnd != before and user32.GetWindowTextLengthW(hwnd) > 0:
            time.sleep(settle_s)  # let the window finish drawing and take keyboard focus
            return True
        time.sleep(0.05)
    return False
