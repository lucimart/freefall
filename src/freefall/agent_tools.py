"""Read-only agent tools for the planner: `search "words"` and `read "ref"`.

search looks through what the user has on this computer:
- unsaved tabs of the Windows 11 Notepad (its TabState files), which hold
  text that is on no file at all, and
- the Windows Search index of the user's profile (names and contents).
read returns the text of a hit (a file path, or `notepad:<id>`).

Everything stays inside the user's home folder, refuses secrets (key files,
.env, password databases, .ssh and similar) and is returned to the planner as
untrusted data. Nothing is written, moved or deleted.
"""
from __future__ import annotations

import datetime as _dt
import os
import re
import subprocess
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path

MAX_READ_CHARS = 6000
MAX_FILE_BYTES = 4 * 1024 * 1024
MAX_DOCX_XML_BYTES = 2 * 1024 * 1024
MAX_HITS = 8
TEXT_EXT = {
    ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".log", ".ini", ".cfg", ".toml", ".yaml", ".yml",
    ".xml", ".html", ".htm", ".py", ".js", ".ts", ".tsx", ".jsx", ".css", ".sql", ".sh", ".ps1", ".bat",
    ".rtf", ".srt", ".org", ".tex", ".docx",
}
# Directories never searched or read, matched on any path component.
_BLOCKED_DIRS = {
    ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".config", ".git", "appdata",
    ".password-store", "keepass", "1password", "bitwarden",
}
_SECRET_NAME = re.compile(
    r"(^\.env|\.pem$|\.key$|\.pfx$|\.p12$|\.kdbx$|\.keychain|id_rsa|id_ed25519|id_ecdsa|"
    r"credential|secret|passw|token|\.npmrc$|\.netrc$|\.pgpass$)",
    re.I,
)
NOTEPAD_TABS = Path(os.path.expandvars(
    r"%LOCALAPPDATA%\Packages\Microsoft.WindowsNotepad_8wekyb3d8bbwe\LocalState\TabState"))


@dataclass
class Hit:
    ref: str
    title: str
    modified: str
    snippet: str

    def line(self, n: int) -> str:
        return f"[{n}] {self.ref} ({self.title}, modified {self.modified}): {self.snippet}"


# --------------------------------------------------------------------- safety
def _home() -> Path:
    return Path.home().resolve()


def _lexically_allowed(path: str | Path) -> Path | None:
    """Checks that touch no filesystem: a local absolute path under home,
    outside blocked directories, not a secret, a text-like type. UNC and
    device paths are refused here, before anything could open them (Windows
    would authenticate to a remote host, leaking the user's NTLM hash)."""
    raw = str(path).strip()
    if raw.startswith(("\\\\", "//")) or raw.startswith("\\??\\"):
        return None
    p = Path(raw).expanduser()
    home = _home()
    if not p.is_absolute() or p.drive.lower() != home.drive.lower() or ".." in p.parts:
        return None
    norm = Path(os.path.normcase(str(p)))
    home_norm = Path(os.path.normcase(str(home)))
    if norm == home_norm or home_norm not in norm.parents:
        return None
    below_home = p.parts[len(home.parts):]  # same prefix as home, compared case-insensitively above
    if any(part.lower() in _BLOCKED_DIRS for part in below_home[:-1]):
        return None
    if _SECRET_NAME.search(p.name) or p.suffix.lower() not in TEXT_EXT:
        return None
    return p


def allowed_path(path: str | Path) -> Path | None:
    """The resolved path when it may be read: the lexical checks, then the
    same checks again on the resolved target (a link must not lead out)."""
    p = _lexically_allowed(path)
    if p is None:
        return None
    try:
        real = p.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if _lexically_allowed(real) is None or not real.is_file() or real.stat().st_size > MAX_FILE_BYTES:
        return None
    return real


# Secret-looking values are masked in everything handed to the planner (it
# goes to a cloud model): file text, Notepad tabs and search snippets.
_SECRET_VALUE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(-----END [A-Z ]*PRIVATE KEY-----|\Z)"
    r"|\b(?:sk|pk|rk)-[A-Za-z0-9_\-]{16,}"
    r"|\bapikey_[A-Za-z0-9_\-]{8,}"
    r"|\bgh[pousr]_[A-Za-z0-9]{20,}"
    r"|\bxox[abprs]-[A-Za-z0-9\-]{10,}"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"
    r"|(?i:\b(?:password|passwd|pwd|contrase(?:ñ|n)a|clave|token|secret|api[_\- ]?key)\b\s*[:=]\s*)\S+",
    re.S,
)


def mask_secrets(text: str) -> str:
    return _SECRET_VALUE.sub("[secret hidden]", text)


# ------------------------------------------------------------ Notepad tabs
def _uleb(b: bytes, i: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        byte = b[i]
        i += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, i
        shift += 7


def _utf16(b: bytes, i: int, n: int) -> tuple[str, int]:
    end = i + 2 * n
    return b[i:end].decode("utf-16-le", "replace"), end


def parse_tab_state(b: bytes) -> tuple[str | None, str]:
    """(saved file path or None, text) of a Notepad TabState file.

    Layout (Windows 11 Notepad 11.x): "NP", sequence, type (0 unsaved,
    1 saved file [+ path, saved length, encoding, line ending, timestamp,
    sha256, 2 bytes]), a byte, cursor start/end, word wrap/rtl/unicode bytes,
    option count + options, content length + UTF-16 content, unsaved flag,
    CRC32, then edit chunks: position, deleted, added + UTF-16 text, CRC32.
    """
    if not b.startswith(b"NP"):
        raise ValueError("not a Notepad tab state")
    i = 2
    _, i = _uleb(b, i)  # sequence
    kind, i = _uleb(b, i)
    path = None
    if kind == 1:
        n, i = _uleb(b, i)
        path, i = _utf16(b, i, n)
        _, i = _uleb(b, i)  # saved content length
        i += 2  # encoding, line ending
        _, i = _uleb(b, i)  # timestamp
        i += 32 + 2  # sha256, unknown
    else:
        i += 1
    _, i = _uleb(b, i)  # cursor start
    _, i = _uleb(b, i)  # cursor end
    i += 3  # word wrap, rtl, unicode
    count, i = _uleb(b, i)
    i += count
    n, i = _uleb(b, i)
    text, i = _utf16(b, i, n)
    i += 1 + 4  # unsaved flag, crc32
    while i < len(b) - 4:
        pos, i = _uleb(b, i)
        deleted, i = _uleb(b, i)
        added, i = _uleb(b, i)
        insert, i = _utf16(b, i, added)
        i += 4  # crc32
        text = text[:pos] + insert + text[pos + deleted:]
    return path, text.replace("\r\n", "\n").replace("\r", "\n")


def notepad_tabs() -> list[tuple[str, Path, str, str]]:
    """(ref, file, title, text) for every Notepad tab with unsaved text."""
    out = []
    if not NOTEPAD_TABS.is_dir():
        return out
    for f in sorted(NOTEPAD_TABS.glob("*.bin"), key=lambda p: p.stat().st_mtime, reverse=True):
        if f.stem.endswith((".0", ".1")):
            continue  # per-tab view state, not content
        try:
            path, text = parse_tab_state(f.read_bytes())
        except (ValueError, IndexError):
            continue
        if not text.strip():
            continue
        if path and _lexically_allowed(path) is None:
            continue  # a tab of a file read would refuse (a key, .env, outside home...)
        title = f"Notepad tab of {Path(path).name}" if path else "unsaved Notepad tab"
        out.append((f"notepad:{f.stem}", f, title, mask_secrets(text)))  # whole text, before snippets
    return out


# --------------------------------------------------------- Windows Search
_PS_SEARCH = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$c = New-Object -ComObject ADODB.Connection
$c.Open("Provider=Search.CollatorDSO;Extended Properties='Application=Windows';")
$rs = $c.Execute($env:FF_QUERY)
while (-not $rs.EOF) {
  $p = $rs.Fields.Item('System.ItemPathDisplay').Value
  $m = $rs.Fields.Item('System.DateModified').Value
  "$p`t$m"
  $rs.MoveNext()
}
"""


_STOPWORDS = {
    "de", "la", "el", "los", "las", "un", "una", "y", "o", "en", "del", "al", "mi", "mis", "por", "para", "con",
    "the", "of", "and", "or", "a", "an", "to", "in", "my", "for", "on", "with",
}


def _words(query: str) -> list[str]:
    words = re.findall(r"\w+", query.lower())
    return [w for w in words if len(w) > 1 and w not in _STOPWORDS][:6] or words[:6]


def windows_search(query: str, limit: int = 20) -> list[tuple[Path, str]]:
    words = _words(query)
    if sys.platform != "win32" or not words:
        return []
    scope = _home().as_posix()
    content = " AND ".join(f'"{w}"' for w in words)  # \w only: nothing to escape
    names = " AND ".join(f"System.FileName LIKE '%{w}%'" for w in words)
    sql = (f"SELECT TOP {limit} System.ItemPathDisplay, System.DateModified FROM SystemIndex "
           f"WHERE SCOPE='file:{scope}' AND (CONTAINS(*, '{content}') OR ({names})) "
           f"ORDER BY System.DateModified DESC")
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS_SEARCH],
            capture_output=True, text=True, encoding="utf-8", timeout=6,
            env={**os.environ, "FF_QUERY": sql},
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    hits = []
    for line in out.splitlines():
        path, _, modified = line.partition("\t")
        p = allowed_path(path.strip())
        if p is not None:
            hits.append((p, modified.strip()))
    return hits


# ------------------------------------------------------------------ tools
def _snippet(text: str, words: list[str], width: int = 160) -> str:
    low = text.lower()
    at = min((low.find(w) for w in words if low.find(w) >= 0), default=0)
    start = max(0, at - 40)
    s = text[start:start + width].replace("\n", " / ")
    return ("..." if start else "") + s + ("..." if start + width < len(text) else "")


def _read_text(p: Path) -> str:
    if p.suffix.lower() == ".docx":
        with zipfile.ZipFile(p) as z, z.open("word/document.xml") as f:
            # Bounded read: a small .docx can inflate to gigabytes.
            xml = f.read(MAX_DOCX_XML_BYTES).decode("utf-8", "replace")
        xml = re.sub(r"</w:p>", "\n", xml)
        return re.sub(r"<[^>]+>", "", xml)
    data = p.read_bytes()[: MAX_READ_CHARS * 8]
    text = None
    for enc in ("utf-8-sig", "utf-16", "cp1252"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    text = text if text is not None else data.decode("utf-8", "replace")
    if p.suffix.lower() in (".html", ".htm", ".xml"):
        text = re.sub(r"(?is)<(script|style|head)\b.*?</\1>", " ", text)
        text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n", text)).strip()
    # Masked here, on the whole text, before any snippet or truncation could
    # cut a secret in two and let the half the pattern no longer sees through.
    return mask_secrets(text)


def _search(query: str) -> str:
    words = _words(query)
    if not words:
        return f'search "{query}": give one or more words to look for'
    hits: list[Hit] = []
    for ref, f, title, text in notepad_tabs():
        low = text.lower()
        if all(w in low for w in words):
            modified = _dt.datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
            hits.append(Hit(ref, title, modified, _snippet(text, words)))
    for p, modified in windows_search(query):
        try:
            snippet = _snippet(_read_text(p), words)
        except (OSError, ValueError, KeyError, zipfile.BadZipFile):
            snippet = ""
        hits.append(Hit(str(p), p.name, modified, snippet))
    hits = hits[:MAX_HITS]
    if not hits:
        return f'search "{query}": nothing found in Notepad tabs or indexed files of the user folder'
    return f'search "{query}":\n' + "\n".join(h.line(n) for n, h in enumerate(hits, 1))


def _read(ref: str) -> str:
    ref = ref.strip()
    if ref.startswith("notepad:"):
        for r, _, title, text in notepad_tabs():
            if r == ref:
                return f'read "{ref}" ({title}):\n{text[:MAX_READ_CHARS]}'
        return f'read "{ref}": no such Notepad tab (search again)'
    p = allowed_path(ref)
    if p is None:
        return (f'read "{ref}": not readable (only text files inside the user folder, '
                "never secrets or app data; use a path from search)")
    try:
        text = _read_text(p)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        return f'read "{ref}": could not read it ({type(exc).__name__})'
    more = "\n[... truncated]" if len(text) > MAX_READ_CHARS else ""
    return f'read "{ref}":\n{text[:MAX_READ_CHARS]}{more}'


def search(query: str) -> str:
    """Hits for `query`. Texts are masked whole at the source (_read_text,
    notepad_tabs); this second pass covers names and paths in the listing."""
    return mask_secrets(_search(query))


def read(ref: str) -> str:
    """The text of a hit, masked whole at the source, then again here."""
    return mask_secrets(_read(ref))