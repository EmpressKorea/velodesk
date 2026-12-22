"""VeloDesk Everyday PC Convenience Utilities: Voice Timers/Reminders & Recent File/Download Finder.

Zero-bloat, 100% local Windows helpers that make daily voice & desktop control effortless:
  - Timers & reminders ("10분 타이머 맞춰줘", "3분 뒤에 라면 알려줘") with chime + spoken voice alert
  - Recent Downloads / Desktop / Documents file finder & instant opener ("방금 다운받은 파일 열어줘")
  - Quick user folder shortcuts ("다운로드 폴더 열어줘", "바탕화면 폴더 열어줘", "문서 폴더 열어줘")
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

CREATE_NO_WINDOW = 0x08000000

_TIMER_LOCK = threading.Lock()
_TIMERS: dict[int, dict[str, Any]] = {}
_NEXT_TIMER_ID = 1

USER_FOLDERS: dict[str, tuple[str, Callable[[], Path]]] = {
    "다운로드": ("다운로드 폴더", lambda: Path.home() / "Downloads"),
    "downloads": ("Downloads", lambda: Path.home() / "Downloads"),
    "문서": ("문서 폴더", lambda: Path.home() / "Documents"),
    "내 문서": ("문서 폴더", lambda: Path.home() / "Documents"),
    "documents": ("Documents", lambda: Path.home() / "Documents"),
    "바탕화면 폴더": ("바탕화면 폴더", lambda: Path.home() / "Desktop"),
    "desktop": ("Desktop", lambda: Path.home() / "Desktop"),
    "사진": ("사진 폴더", lambda: Path.home() / "Pictures"),
    "pictures": ("Pictures", lambda: Path.home() / "Pictures"),
    "동영상": ("동영상 폴더", lambda: Path.home() / "Videos"),
    "videos": ("Videos", lambda: Path.home() / "Videos"),
    "음악 폴더": ("음악 폴더", lambda: Path.home() / "Music"),
}


def parse_korean_duration(text: str) -> Optional[int]:
    """Parse natural Korean/English durations like '10분', '1시간 30분', '45초', '5 min 20 sec' -> seconds."""
    s = (text or "").strip().lower()
    if not s:
        return None
    total = 0
    matched = False
    for m in re.finditer(r"(\d+)\s*(시간|시|hours?|hrs?|h)\b|(\d+)\s*(분|mins?|minutes?|m)\b|(\d+)\s*(초|secs?|seconds?|s)\b", s):
        if m.group(1):
            total += int(m.group(1)) * 3600
            matched = True
        elif m.group(3):
            total += int(m.group(3)) * 60
            matched = True
        elif m.group(5):
            total += int(m.group(5))
            matched = True
    if "반" in s and re.search(r"시간\s*반", s):
        total += 1800
        matched = True
    elif "반" in s and re.search(r"분\s*반", s):
        total += 30
        matched = True
    if not matched or total <= 0 or total > 86400:
        return None
    return total


def format_duration_ko(seconds: int) -> str:
    sec = max(0, int(round(seconds)))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    parts = []
    if h:
        parts.append(f"{h}시간")
    if m:
        parts.append(f"{m}분")
    if s or not parts:
        parts.append(f"{s}초")
    return " ".join(parts)


def _alert_timer_done(label: str, dur_str: str) -> None:
    try:
        import winsound
        winsound.MessageBeep(winsound.MB_ICONASTERISK)
    except Exception:
        pass
    spoken = f"{dur_str} 타이머가 끝났습니다." + (f" {label} 확인해 주세요." if label else "")
    try:
        import fast_actions
        fast_actions.VoiceSpeaker().speak(spoken)
    except Exception:
        pass


def set_timer(seconds: int, label: str = "") -> dict[str, Any]:
    """Start a background timer that chimes and speaks out loud when finished."""
    global _NEXT_TIMER_ID
    secs = max(1, min(86400, int(seconds)))
    clean_lbl = (label or "").strip()[:60]
    dur_str = format_duration_ko(secs)
    end_ts = time.time() + secs
    end_clock = datetime.fromtimestamp(end_ts).strftime("%H:%M:%S")
    cancel_ev = threading.Event()

    with _TIMER_LOCK:
        tid = _NEXT_TIMER_ID
        _NEXT_TIMER_ID += 1
        entry = {
            "id": tid,
            "label": clean_lbl,
            "seconds": secs,
            "duration_str": dur_str,
            "end_ts": end_ts,
            "end_clock": end_clock,
            "cancel": cancel_ev,
        }
        _TIMERS[tid] = entry

    def _run() -> None:
        if cancel_ev.wait(secs):
            return
        with _TIMER_LOCK:
            _TIMERS.pop(tid, None)
        _alert_timer_done(clean_lbl, dur_str)

    threading.Thread(target=_run, name=f"velodesk-timer-{tid}", daemon=True).start()
    return {
        "ok": True,
        "id": tid,
        "duration": dur_str,
        "label": clean_lbl,
        "ends_at": end_clock,
    }


def list_timers() -> dict[str, Any]:
    now = time.time()
    out = []
    with _TIMER_LOCK:
        for tid, info in list(_TIMERS.items()):
            rem = int(round(info["end_ts"] - now))
            if rem <= 0:
                _TIMERS.pop(tid, None)
                continue
            out.append({
                "id": tid,
                "label": info["label"],
                "remaining": format_duration_ko(rem),
                "remaining_s": rem,
                "ends_at": info["end_clock"],
            })
    return {"ok": True, "count": len(out), "timers": out}


def cancel_timer(query: str = "") -> dict[str, Any]:
    q = (query or "").strip().lower()
    cancelled = []
    with _TIMER_LOCK:
        for tid, info in list(_TIMERS.items()):
            if not q or q in ("all", "모두", "전부", "다") or q in (info["label"] or "").lower() or str(tid) == q:
                info["cancel"].set()
                _TIMERS.pop(tid, None)
                cancelled.append({"id": tid, "label": info["label"], "duration": info["duration_str"]})
    return {"ok": len(cancelled) > 0, "cancelled_count": len(cancelled), "cancelled": cancelled}


def open_user_folder(name: str) -> dict[str, Any]:
    key = (name or "").strip().lower()
    entry = USER_FOLDERS.get(key)
    if not entry:
        return {"ok": False, "error": f"알 수 없는 폴더: {name}"}
    display, getter = entry
    path = getter()
    if not path.exists():
        return {"ok": False, "error": f"폴더가 존재하지 않습니다: {path}"}
    os.startfile(str(path))
    return {"ok": True, "folder": display, "path": str(path)}


def find_recent_files(
    query: str = "",
    folder: str = "all",
    limit: int = 8,
    open_first: bool = False,
    reveal: bool = False,
) -> dict[str, Any]:
    """Find newest files in Downloads / Desktop / Documents (optionally filtered by name) and open or reveal."""
    folder_map = {
        "downloads": [Path.home() / "Downloads"],
        "다운로드": [Path.home() / "Downloads"],
        "desktop": [Path.home() / "Desktop"],
        "바탕화면": [Path.home() / "Desktop"],
        "documents": [Path.home() / "Documents"],
        "문서": [Path.home() / "Documents"],
        "pictures": [Path.home() / "Pictures"],
        "사진": [Path.home() / "Pictures"],
    }
    roots = folder_map.get((folder or "all").strip().lower()) or [
        Path.home() / "Downloads",
        Path.home() / "Desktop",
        Path.home() / "Documents",
    ]
    q = (query or "").strip().lower()
    q_toks = [t for t in re.split(r"\s+", q) if t]

    found: list[tuple[float, Path, int]] = []
    for root in roots:
        if not root.exists():
            continue
        try:
            for item in root.iterdir():
                if item.name.startswith(".") or item.name.lower() in ("desktop.ini", "thumbs.db"):
                    continue
                if item.name.lower().endswith((".crdownload", ".tmp", ".part")):
                    continue
                if q_toks:
                    low_name = item.name.lower()
                    if not all(t in low_name for t in q_toks):
                        continue
                try:
                    st = item.stat()
                    found.append((st.st_mtime, item, st.st_size))
                except OSError:
                    continue
        except OSError:
            continue

    found.sort(key=lambda x: x[0], reverse=True)
    top = found[: max(1, min(20, int(limit or 8)))]
    items = [
        {
            "name": p.name,
            "path": str(p),
            "folder": p.parent.name,
            "size_kb": round(sz / 1024.0, 1),
            "modified": datetime.fromtimestamp(mt).strftime("%Y-%m-%d %H:%M"),
            "is_dir": p.is_dir(),
        }
        for mt, p, sz in top
    ]

    opened = None
    if items and (open_first or reveal):
        target_path = items[0]["path"]
        try:
            if reveal:
                subprocess.Popen(["explorer", f"/select,{target_path}"], creationflags=CREATE_NO_WINDOW)
            else:
                os.startfile(target_path)
            opened = target_path
        except Exception as e:
            return {"ok": False, "error": f"파일 열기 실패: {e}", "files": items}

    return {"ok": bool(items), "count": len(items), "opened": opened, "files": items}
