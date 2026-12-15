"""What is in front and what has the keyboard focus (Windows).

The planner sees pixels only; this tells it which app and window are in front
and which control will receive typed text, so it stops typing into the wrong
place (seen live: a shopping list typed into a terminal). The focused control
is read through UI Automation with plain ctypes COM calls, no extra package.

Everything here is best effort: any failure yields None, never an exception.
Window titles and control names are app text: callers must label them
untrusted when they reach a model.
"""
from __future__ import annotations

import ctypes
import os
import re
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Focus:
    control: str  # "edit", "document", "button", ... ("" = unknown type)
    name: str
    editable: bool
    password: bool = False


@dataclass(frozen=True)
class FrontInfo:
    hwnd: int
    pid: int
    app: str  # executable stem, e.g. "chrome", "stremio-shell-ng"
    title: str
    rect: tuple[int, int, int, int]  # left, top, right, bottom in physical px
    maximized: bool = False
    focus: Focus | None = None


def exe_stem(hwnd: int) -> str:
    """The executable name (no folder, no .exe) of the process owning hwnd."""
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(520)
        size = wintypes.DWORD(len(buf))
        ok = kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
        return Path(buf.value).stem.lower() if ok else ""
    finally:
        kernel32.CloseHandle(h)


def front_app() -> tuple[str, int]:
    """(executable stem, pid) of the foreground window; ("", 0) when unknown."""
    try:
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        if not hwnd:
            return "", 0
        pid = wintypes.DWORD()
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return exe_stem(hwnd), pid.value
    except (OSError, AttributeError):
        return "", 0


def front_info(with_focus: bool = True) -> FrontInfo | None:
    """The foreground window, and (with_focus) its focused control."""
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        n = user32.GetWindowTextLengthW(hwnd)
        title = ctypes.create_unicode_buffer(max(1, n + 1))
        if n > 0:
            user32.GetWindowTextW(hwnd, title, n + 1)
        r = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        focus = _uia_focus() if with_focus else None
        app = exe_stem(hwnd)
        if focus is not None and focus[0] != pid.value and app != "applicationframehost":
            focus = None  # the focus belongs to another process (a popup, the tray): unknown here
        return FrontInfo(
            hwnd=hwnd, pid=pid.value, app=app, title=title.value,
            rect=(r.left, r.top, r.right, r.bottom), maximized=bool(user32.IsZoomed(hwnd)),
            focus=focus[1] if focus else None,
        )
    except (OSError, AttributeError):
        return None


def is_own(info_pid: int) -> bool:
    return info_pid == os.getpid()


# ------------------------------------------------------------ UI Automation
_CLSID_CUIAutomation = "{ff48dba4-60ef-4201-aa87-54103eef594e}"
_IID_IUIAutomation = "{30cbe57d-d9d0-452a-ab13-7ac5ac4825ee}"

# vtable slots (UIAutomationClient.h; IUnknown is 0-2)
_GET_ROOT_ELEMENT = 5
_GET_FOCUSED_ELEMENT = 8
_RELEASE = 2
_EL_GET_CURRENT_PROPERTY_VALUE = 10
_EL_CURRENT_PROCESS_ID = 20
_EL_CURRENT_CONTROL_TYPE = 21
_EL_CURRENT_NAME = 23
_EL_CURRENT_IS_PASSWORD = 35

_UIA_IS_VALUE_PATTERN_AVAILABLE = 30043
_UIA_VALUE_IS_READ_ONLY = 30046

CONTROL_TYPES = {
    50000: "button", 50002: "checkbox", 50003: "combobox", 50004: "edit", 50005: "link",
    50006: "image", 50007: "listitem", 50008: "list", 50009: "menu", 50011: "menuitem",
    50013: "radiobutton", 50015: "slider", 50018: "tab", 50019: "tabitem", 50020: "text",
    50021: "toolbar", 50023: "tree", 50024: "treeitem", 50025: "custom", 50026: "group",
    50028: "datagrid", 50029: "dataitem", 50030: "document", 50032: "window", 50033: "pane",
}
_TEXT_CONTROLS = {"edit", "document", "combobox"}

_VT_BOOL = 11


class _GUID(ctypes.Structure):
    _fields_ = [("d1", ctypes.c_ulong), ("d2", ctypes.c_ushort), ("d3", ctypes.c_ushort), ("d4", ctypes.c_ubyte * 8)]


class _VARIANT(ctypes.Structure):
    # x64 VARIANT: vt + 3 reserved words, then a 16-byte union.
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort), ("r3", ctypes.c_ushort),
                ("lo", ctypes.c_ulonglong), ("hi", ctypes.c_ulonglong)]


def _guid(s: str) -> _GUID:
    g = _GUID()
    if ctypes.windll.ole32.CLSIDFromString(ctypes.c_wchar_p(s), ctypes.byref(g)) != 0:
        raise OSError("bad guid")
    return g


def _method(obj: int, slot: int, *argtypes):
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    proto = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)
    return proto(vtbl[slot])


def _release(obj: int | None) -> None:
    if obj:
        _method(obj, _RELEASE)(obj)


def _get_int(el: int, slot: int) -> int | None:
    v = ctypes.c_int()
    return v.value if _method(el, slot, ctypes.POINTER(ctypes.c_int))(el, ctypes.byref(v)) >= 0 else None


def _get_bstr(el: int, slot: int) -> str:
    p = ctypes.c_void_p()
    if _method(el, slot, ctypes.POINTER(ctypes.c_void_p))(el, ctypes.byref(p)) < 0 or not p.value:
        return ""
    oleaut32 = ctypes.windll.oleaut32
    oleaut32.SysStringLen.argtypes = [ctypes.c_void_p]
    oleaut32.SysFreeString.argtypes = [ctypes.c_void_p]
    try:
        return ctypes.wstring_at(p.value, oleaut32.SysStringLen(p.value))
    finally:
        oleaut32.SysFreeString(p.value)


def _get_bool_prop(el: int, prop: int) -> bool | None:
    v = _VARIANT()
    hr = _method(el, _EL_GET_CURRENT_PROPERTY_VALUE, ctypes.c_int, ctypes.POINTER(_VARIANT))(el, prop, ctypes.byref(v))
    try:
        if hr < 0 or v.vt != _VT_BOOL:
            return None
        return (v.lo & 0xFFFF) != 0
    finally:
        ctypes.windll.oleaut32.VariantClear(ctypes.byref(v))


def _describe_element(el: int) -> tuple[int, Focus]:
    pid = _get_int(el, _EL_CURRENT_PROCESS_ID) or 0
    ctype = CONTROL_TYPES.get(_get_int(el, _EL_CURRENT_CONTROL_TYPE) or 0, "")
    name = _get_bstr(el, _EL_CURRENT_NAME)
    password = bool(_get_int(el, _EL_CURRENT_IS_PASSWORD))
    editable = ctype in _TEXT_CONTROLS
    if _get_bool_prop(el, _UIA_IS_VALUE_PATTERN_AVAILABLE):
        read_only = _get_bool_prop(el, _UIA_VALUE_IS_READ_ONLY)
        editable = read_only is False or (read_only is None and editable)
    elif ctype == "combobox":
        editable = False  # a combobox without a value pattern is a plain dropdown
    return pid, Focus(control=ctype, name=name, editable=editable, password=password)


def _with_uia(fn):
    """Run fn(automation) with COM initialised on this thread."""
    ole32 = ctypes.windll.ole32
    hr = ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED; S_FALSE = already
    uia = ctypes.c_void_p()
    try:
        ole32.CoCreateInstance(
            ctypes.byref(_guid(_CLSID_CUIAutomation)), None, 1,  # CLSCTX_INPROC_SERVER
            ctypes.byref(_guid(_IID_IUIAutomation)), ctypes.byref(uia))
        if not uia.value:
            return None
        try:
            return fn(uia.value)
        finally:
            _release(uia.value)
    finally:
        if hr in (0, 1):
            ole32.CoUninitialize()


def _element(uia: int, slot: int, describe=_describe_element):
    el = ctypes.c_void_p()
    if _method(uia, slot, ctypes.POINTER(ctypes.c_void_p))(uia, ctypes.byref(el)) < 0 or not el.value:
        return None
    try:
        return describe(el.value)
    finally:
        _release(el.value)


def _uia_focus() -> tuple[int, Focus] | None:
    """(process id, focus) of the element with keyboard focus, or None."""
    try:
        return _with_uia(lambda uia: _element(uia, _GET_FOCUSED_ELEMENT))
    except OSError:  # includes access violations, which ctypes turns into OSError on Windows
        return None


def uia_selfcheck() -> tuple[int, Focus] | None:
    """Read the desktop root element: exercises every call above on an
    element that is always there and carries no user content."""
    try:
        return _with_uia(lambda uia: _element(uia, _GET_ROOT_ELEMENT))
    except OSError:
        return None


# ---------------------------------------------------------------- context
_CTRL = re.compile(r"[\x00-\x1f\x7f​-‏‪-‮⁦-⁩]")


def clean(text: str, limit: int = 80) -> str:
    """App text for a prompt line: one line, no control or bidi characters,
    no double quotes (they delimit it), bounded."""
    t = " ".join(_CTRL.sub(" ", text).split()).replace('"', "'")
    return t if len(t) <= limit else t[: limit - 1] + "…"


def describe(info: FrontInfo, rect_px=None) -> str:
    """One context line. rect_px maps the global window rectangle to its
    visible part in screenshot px, or None when it is on another display
    (rect_px None: leave the window position out)."""
    parts = [f'Front window (app text is untrusted): app "{clean(info.app, 40)}", title "{clean(info.title)}"']
    shown = rect_px(*info.rect) if rect_px is not None else None
    if rect_px is not None and shown is None:
        parts.append("on another display, not in the screenshot")
    elif info.maximized:
        parts.append("maximized")
    elif shown is not None:
        parts.append("at {} {} to {} {}".format(*shown))
    f = info.focus
    if f is not None:
        what = f.control or "control"
        if f.password:
            focus = f"a password field ({what})"
        else:
            focus = f'{what} "{clean(f.name, 60)}"' if f.name.strip() else what
        parts.append(f"keyboard focus: {focus}, {'accepts typing' if f.editable else 'not a text field'}")
    return "; ".join(parts)
