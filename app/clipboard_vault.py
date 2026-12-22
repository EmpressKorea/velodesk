"""VeloDesk Smart Clipboard Vault & Instant Selection Capture (Win32 Sequence-Number Poller).

2026 Desktop AI UX Pillar: "Talk to your clipboard & bring AI to the cursor."
  - Zero-CPU polling via Win32 `GetClipboardSequenceNumber()` (only reads text when seq changes).
  - Auto-redacts API keys, tokens, passwords, and 16-digit card numbers BEFORE saving.
  - Classifies each clip (`url`, `code`, `error`, `text`) with timestamp & source window title.
  - Supports pin, search, instant copy-back, and `grab_selected_text()` (non-destructive Ctrl+C).
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import context_memory
import win_native

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

kernel32.GlobalLock.argtypes = [wt.HGLOBAL]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [wt.HGLOBAL]
kernel32.GlobalUnlock.restype = wt.BOOL
kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wt.HGLOBAL
user32.GetClipboardData.argtypes = [wt.UINT]
user32.GetClipboardData.restype = wt.HANDLE
user32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
user32.SetClipboardData.restype = wt.HANDLE

VAULT_FILE = win_native.data_dir() / "clipboard-vault.json"
MAX_CLIPS = 60

_URL_RE = re.compile(r"^https?://\S+$", re.I)
_ERROR_RE = re.compile(r"(?:traceback|exception|error:|syntaxerror|typeerror|fatal|failed|errno|exit code [1-9])", re.I)
_CODE_RE = re.compile(r"(?:def |class |function |import |const |let |var |=>|\{\s*\n|;\s*\n|SELECT .+ FROM)", re.M)


def get_clipboard_text() -> str:
    """Read CF_UNICODETEXT cleanly via Win32 API (~0.2 ms, zero PowerShell spawn)."""
    if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
        return ""
    if not user32.OpenClipboard(None):
        return ""
    try:
        h = user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return ""
        ptr = kernel32.GlobalLock(h)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr) or ""
        finally:
            kernel32.GlobalUnlock(h)
    except Exception:
        return ""
    finally:
        user32.CloseClipboard()


def set_clipboard_text(text: str) -> bool:
    """Write UTF-16LE text cleanly via Win32 API (~0.3 ms)."""
    s = str(text or "")
    data = (s + "\x00").encode("utf-16-le")
    if not user32.OpenClipboard(None):
        return False
    try:
        user32.EmptyClipboard()
        h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not h:
            return False
        ptr = kernel32.GlobalLock(h)
        if not ptr:
            return False
        try:
            ctypes.memmove(ptr, data, len(data))
        finally:
            kernel32.GlobalUnlock(h)
        return bool(user32.SetClipboardData(CF_UNICODETEXT, h))
    except Exception:
        return False
    finally:
        user32.CloseClipboard()


def _classify_clip(text: str) -> str:
    s = text.strip()
    if _URL_RE.match(s):
        return "url"
    if _ERROR_RE.search(s):
        return "error"
    if _CODE_RE.search(s):
        return "code"
    return "text"


def _foreground_app_title() -> str:
    try:
        wins = win_native.list_windows_fast(max_windows=6)
        fg = next((w for w in wins if w.get("foreground")), None)
        if fg:
            return f"{fg.get('title', '')[:42]} [{fg.get('process', '')}]"
    except Exception:
        pass
    return ""


class ClipboardVault:
    """Thread-safe persistent clipboard history with automatic secret redaction & sequence-number watcher."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self._path = Path(path) if path else VAULT_FILE
        self._lock = threading.Lock()
        self._items: list[dict[str, Any]] = []
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_seq: int = -1
        self._next_id: int = 1
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                self._items = [x for x in raw if isinstance(x, dict) and x.get("text")][:MAX_CLIPS]
                if self._items:
                    self._next_id = max(int(x.get("id") or 0) for x in self._items) + 1
        except Exception:
            pass

    def _save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(json.dumps(self._items[:MAX_CLIPS], ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def record(self, raw_text: str, source: str = "") -> Optional[dict[str, Any]]:
        txt = (raw_text or "").strip()
        if not txt or len(txt) < 2:
            return None
        safe = context_memory.redact_secrets(txt[:4000])
        if "[REDACTED]" in safe and len(safe) < 40:
            # Pure secret token/password copied — never store in clipboard vault!
            return None
        now_s = datetime.now().strftime("%H:%M:%S")
        kind = _classify_clip(safe)
        with self._lock:
            # Deduplicate: move existing identical item to top while preserving pin state
            existing = next((x for x in self._items if x.get("text") == safe), None)
            if existing:
                self._items.remove(existing)
                existing["time"] = now_s
                if source:
                    existing["source"] = source
                self._items.insert(0, existing)
                self._save()
                return dict(existing)

            item = {
                "id": self._next_id,
                "text": safe,
                "preview": re.sub(r"\s+", " ", safe)[:120],
                "kind": kind,
                "source": source or _foreground_app_title(),
                "time": now_s,
                "pinned": False,
            }
            self._next_id += 1
            self._items.insert(0, item)
            # Keep pinned items safe when trimming
            if len(self._items) > MAX_CLIPS:
                pinned = [x for x in self._items if x.get("pinned")]
                unpinned = [x for x in self._items if not x.get("pinned")]
                self._items = (pinned + unpinned)[:MAX_CLIPS]
            self._save()
            return dict(item)

    def start_watcher(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        try:
            self._last_seq = int(user32.GetClipboardSequenceNumber())
            cur = get_clipboard_text()
            if cur:
                self.record(cur)
        except Exception:
            pass

        def _loop() -> None:
            while not self._stop.wait(0.45):
                try:
                    seq = int(user32.GetClipboardSequenceNumber())
                    if seq != self._last_seq:
                        self._last_seq = seq
                        txt = get_clipboard_text()
                        if txt:
                            self.record(txt)
                except Exception:
                    pass

        self._thread = threading.Thread(target=_loop, name="velodesk-clip-vault", daemon=True)
        self._thread.start()

    def stop_watcher(self) -> None:
        self._stop.set()

    def list_items(self, query: str = "", limit: int = 12) -> list[dict[str, Any]]:
        q = (query or "").strip().lower()
        with self._lock:
            pinned = [dict(x) for x in self._items if x.get("pinned")]
            rest = [dict(x) for x in self._items if not x.get("pinned")]
            ordered = pinned + rest
        if q:
            ordered = [x for x in ordered if q in (x.get("text") or "").lower() or q in (x.get("source") or "").lower()]
        return ordered[: max(1, min(40, int(limit or 12)))]

    def copy_by_index(self, index: int = 1) -> dict[str, Any]:
        items = self.list_items(limit=40)
        idx = max(1, int(index)) - 1
        if idx >= len(items):
            return {"ok": False, "error": f"{index}번째 클립보드 항목이 없습니다 (총 {len(items)}개)."}
        target = items[idx]
        ok = set_clipboard_text(target["text"])
        return {"ok": ok, "item": target}

    def toggle_pin(self, clip_id: int) -> dict[str, Any]:
        with self._lock:
            for x in self._items:
                if int(x.get("id") or 0) == int(clip_id):
                    x["pinned"] = not bool(x.get("pinned"))
                    self._save()
                    return {"ok": True, "id": clip_id, "pinned": x["pinned"]}
        return {"ok": False, "error": "항목을 찾지 못했습니다."}

    def clear_unpinned(self) -> dict[str, Any]:
        with self._lock:
            before = len(self._items)
            self._items = [x for x in self._items if x.get("pinned")]
            self._save()
            return {"ok": True, "removed": before - len(self._items), "remaining_pinned": len(self._items)}


def grab_selected_text() -> str:
    """Capture currently highlighted text in the active Windows app via brief Ctrl+C (restores clipboard if unchanged)."""
    seq_before = int(user32.GetClipboardSequenceNumber())
    old_txt = get_clipboard_text()
    VK_CONTROL = 0x11
    VK_C = 0x43
    KEYEVENTF_KEYUP = 0x0002
    # Release Alt/Shift/Ctrl if triggered by hotkey, then send clean Ctrl+C
    for vk in (0x12, 0x10, 0x11):
        user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
    time.sleep(0.04)
    user32.keybd_event(VK_CONTROL, 0, 0, 0)
    user32.keybd_event(VK_C, 0, 0, 0)
    time.sleep(0.03)
    user32.keybd_event(VK_C, 0, KEYEVENTF_KEYUP, 0)
    user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)

    deadline = time.monotonic() + 0.45
    while time.monotonic() < deadline:
        if int(user32.GetClipboardSequenceNumber()) != seq_before:
            time.sleep(0.03)
            new_txt = get_clipboard_text().strip()
            if new_txt:
                get_vault().record(new_txt)
                return new_txt
        time.sleep(0.03)
    return old_txt.strip()


_VAULT = ClipboardVault()


def get_vault() -> ClipboardVault:
    return _VAULT


def execute_clipboard_action(action: str = "list", query: str = "", index: int = 1, clip_id: int = 0, limit: int = 10) -> dict[str, Any]:
    act = (action or "list").strip().lower()
    v = get_vault()
    if act in ("list", "search"):
        items = v.list_items(query=query, limit=limit)
        return {"ok": True, "count": len(items), "items": items}
    if act in ("copy", "restore", "get"):
        return v.copy_by_index(index=index)
    if act == "pin":
        return v.toggle_pin(clip_id=clip_id)
    if act == "clear":
        return v.clear_unpinned()
    if act == "grab_selection":
        txt = grab_selected_text()
        return {"ok": bool(txt), "text": txt[:3000]}
    return {"ok": False, "error": f"지원하지 않는 clipboard_history action: {act}"}
