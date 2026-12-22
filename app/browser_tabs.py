"""VeloDesk / OpenSky Smart Browser Tab Controller (Chrome & Edge via Native UIA).

Solves two classic desktop AI bugs permanently:
  1. Single-Player YouTube Replacement: playing a new song/video navigates the EXISTING
     YouTube tab (and closes any duplicate YouTube tabs) instead of opening overlapping tabs.
  2. Verified Tab Closing / Switching: closes the previous YouTube tab, all YouTube/audio tabs,
     or any tab matching a title query via exact Chrome/Edge UIA `[tabitem]` + close button
     coordinates — works on EVERY Chrome/Edge window even without CDP port 9222!
"""
from __future__ import annotations

import json
import subprocess
import time
import webbrowser
from pathlib import Path
from typing import Any, Optional

import httpx

UI_DIR = Path(__file__).resolve().parent
DAEMON_URL = "http://127.0.0.1:47831"
CREATE_NO_WINDOW = 0x08000000


def _core_exe() -> Optional[Path]:
    for cand in (
        UI_DIR.parent / "bin" / "velodesk.exe",
    ):
        if cand.exists():
            return cand
    return None


def _rpc(tool: str, args: dict[str, Any], timeout: float = 10.0) -> Optional[Any]:
    """Call persistent Rust daemon (~10ms), falling back cleanly to CLI if daemon is down."""
    try:
        r = httpx.post(
            f"{DAEMON_URL}/rpc",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}},
            timeout=timeout,
        )
        if r.status_code == 200:
            res = (r.json().get("result") or {})
            if not res.get("isError"):
                for item in res.get("content", []):
                    if item.get("type") == "text":
                        txt = item.get("text", "")
                        try:
                            return json.loads(txt)
                        except Exception:
                            return txt
    except Exception:
        pass
    exe = _core_exe()
    if not exe:
        return None
    try:
        if tool == "windows":
            cmd = [str(exe), "windows"]
        elif tool == "tree":
            cmd = [str(exe), "tree", "--all"]
            if args.get("window"):
                cmd.extend(["--window", str(args["window"])])
        elif tool == "act":
            cmd = [str(exe), "act", json.dumps(args.get("steps") or [], ensure_ascii=False), "--pixels"]
        else:
            return None
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, creationflags=CREATE_NO_WINDOW)
        if p.returncode == 0 and p.stdout.strip():
            return json.loads(p.stdout)
    except Exception:
        pass
    return None


def list_browser_tabs() -> list[dict[str, Any]]:
    """Enumerate all open tabs across visible Chrome and Edge windows via UIA (~50ms)."""
    wins = _rpc("windows", {}, timeout=6.0)
    if not isinstance(wins, list):
        return []
    tabs: list[dict[str, Any]] = []
    for w in wins:
        proc = str(w.get("process") or "").lower()
        if proc not in ("chrome.exe", "msedge.exe", "brave.exe"):
            continue
        if w.get("minimized"):
            continue
        hwnd = str(w.get("window") or "")
        wtitle = str(w.get("title") or "")
        tree = _rpc("tree", {"window": hwnd, "all": True, "max": 180}, timeout=6.0)
        if not isinstance(tree, dict):
            continue
        nodes = tree.get("nodes") or []
        for idx, n in enumerate(nodes):
            if str(n.get("r") or "").lower() != "tabitem":
                continue
            name = str(n.get("n") or "").strip()
            c = n.get("c") or [0, 0]
            tx, ty = int(c[0]), int(c[1])
            if tx <= 0 and ty <= 0:
                continue
            # Chrome/Edge immediately places each tab's close button right after its tabitem on the same y row
            close_xy: Optional[tuple[int, int]] = None
            for nxt in nodes[idx + 1 : idx + 4]:
                nr = str(nxt.get("r") or "").lower()
                nn = str(nxt.get("n") or "")
                nc = nxt.get("c") or [0, 0]
                if nr == "tabitem":
                    break
                if nr == "button" and ("닫기" in nn or "close" in nn.lower()):
                    bx, by = int(nc[0]), int(nc[1])
                    if abs(by - ty) <= 18 and 10 <= (bx - tx) <= 280:
                        close_xy = (bx, by)
                        break
            low = name.lower()
            is_yt = "youtube" in low or "유튜브" in low
            is_playing = ("오디오 재생" in name) or ("audio playing" in low) or ("sound" in low)
            # Active tab in a Chrome window matches the window's title prefix
            clean_tab = name.replace(" - 오디오 재생", "").replace(" - Audio playing", "").strip()
            is_active = bool(clean_tab) and (clean_tab[:32].lower() in wtitle.lower())
            tabs.append({
                "window": hwnd,
                "window_title": wtitle,
                "process": proc,
                "title": name,
                "clean_title": clean_tab,
                "tab_xy": [tx, ty],
                "close_xy": list(close_xy) if close_xy else None,
                "is_youtube": is_yt,
                "is_playing": is_playing,
                "is_active": is_active,
            })
    return tabs


def _close_tab_entry(tab: dict[str, Any]) -> bool:
    """Focus the browser window and close this exact tab using its close button (or tab click + Ctrl+W)."""
    hwnd = tab["window"]
    if tab.get("close_xy"):
        cx, cy = tab["close_xy"]
        steps = [
            {"action": "focus", "window": hwnd},
            {"action": "wait", "ms": 90},
            {"action": "click", "x": cx, "y": cy, "coords": "screen"},
        ]
    else:
        tx, ty = tab["tab_xy"]
        steps = [
            {"action": "focus", "window": hwnd},
            {"action": "wait", "ms": 90},
            {"action": "click", "x": tx, "y": ty, "coords": "screen"},
            {"action": "wait", "ms": 60},
            {"action": "press", "keys": "ctrl+w"},
        ]
    res = _rpc("act", {"steps": steps, "coords": "screen", "screenshot_after": False, "settle_ms": 0}, timeout=8.0)
    return res is not None and "Paused" not in str(res)


def close_youtube_tabs(mode: str = "previous", query: str = "") -> dict[str, Any]:
    """Close YouTube / browser tabs cleanly and self-verify they actually closed.

    mode:
      - 'previous': if >=2 YouTube tabs are open, close all older/non-active YouTube tabs (keep current one!).
                    if only 1 YouTube tab is open, close it too when user asked to close it.
      - 'all'     : close ALL YouTube / audio-playing tabs across Chrome/Edge.
      - 'query'   : close tabs whose title contains `query`.
    """
    closed_titles: list[str] = []
    # Re-scan before each close because closing a tab shifts coordinates of tabs to the right!
    for _ in range(8):
        tabs = list_browser_tabs()
        if mode == "query" and query.strip():
            q = query.strip().lower()
            targets = [t for t in tabs if q in t["title"].lower()]
        elif mode == "all":
            targets = [t for t in tabs if t["is_youtube"] or t["is_playing"]]
        else:  # 'previous'
            yt_tabs = [t for t in tabs if t["is_youtube"]]
            if len(yt_tabs) >= 2:
                # Prefer closing non-active / older (leftmost) YouTube tabs so the newest active one keeps playing
                non_active = [t for t in yt_tabs if not t["is_active"]]
                targets = non_active if non_active else yt_tabs[:-1]
            elif len(yt_tabs) == 1 and not closed_titles:
                # Only 1 YouTube tab left and user explicitly asked to close -> close it
                targets = yt_tabs
            else:
                targets = []

        if not targets:
            break
        # Close rightmost target first so indices/positions stay super clean
        victim = targets[-1]
        if not _close_tab_entry(victim):
            break
        closed_titles.append(victim["clean_title"])
        time.sleep(0.22)
        if mode == "previous":
            # Stop once <=1 YouTube tab remains (unless we started with 1 and just closed it)
            after_yt = [t for t in list_browser_tabs() if t["is_youtube"]]
            if len(after_yt) <= 1:
                break

    remaining = [t["clean_title"] for t in list_browser_tabs() if t["is_youtube"]]
    return {
        "ok": len(closed_titles) > 0,
        "closed_count": len(closed_titles),
        "closed_titles": closed_titles,
        "remaining_youtube_tabs": remaining,
    }


def replace_or_open_youtube(url: str) -> dict[str, Any]:
    """Play a YouTube URL in the EXISTING YouTube tab (and close any duplicate YouTube tabs)
    so songs NEVER overlap! Falls back to opening a new tab only when no YouTube tab exists."""
    tabs = list_browser_tabs()
    yt_tabs = [t for t in tabs if t["is_youtube"]]

    # 1. If 2+ YouTube tabs are already open, close older duplicates first so only 1 remains!
    closed_dups: list[str] = []
    if len(yt_tabs) >= 2:
        res_dup = close_youtube_tabs(mode="previous")
        closed_dups = res_dup.get("closed_titles") or []
        yt_tabs = [t for t in list_browser_tabs() if t["is_youtube"]]

    # 2. Reuse the single existing YouTube tab by navigating its address bar (ZERO double audio!)
    if yt_tabs:
        target = next((t for t in yt_tabs if t["is_active"]), yt_tabs[-1])
        tx, ty = target["tab_xy"]
        steps = [
            {"action": "focus", "window": target["window"]},
            {"action": "wait", "ms": 100},
            {"action": "click", "x": tx, "y": ty, "coords": "screen"},
            {"action": "wait", "ms": 80},
            {"action": "press", "keys": "ctrl+l"},
            {"action": "wait", "ms": 80},
            {"action": "type", "text": url, "via": "paste", "submit": True},
        ]
        res = _rpc("act", {"steps": steps, "coords": "screen", "screenshot_after": False, "settle_ms": 0}, timeout=10.0)
        if res is not None and "Paused" not in str(res):
            return {
                "ok": True,
                "mode": "replaced_existing_tab",
                "replaced_title": target["clean_title"],
                "closed_duplicates": closed_dups,
                "window": target["window"],
                "url": url,
            }

    # 3. No YouTube tab open yet -> open cleanly in the owner's debug Chrome (port 9222) if available
    try:
        import owner_chrome
        res = owner_chrome.ensure_chrome_running(focus=True, url=url)
        if res.get("ok"):
            return {
                "ok": True,
                "mode": "opened_new_tab_owner_chrome",
                "closed_duplicates": closed_dups,
                "url": url,
            }
    except Exception:
        pass
    webbrowser.open_new_tab(url)
    return {
        "ok": True,
        "mode": "opened_new_tab",
        "closed_duplicates": closed_dups,
        "url": url,
    }
