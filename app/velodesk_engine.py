"""OpenSky Skydive Turbo Engine — Direct Low-Latency Streaming Agent over OpenAI API + Native Rust opensky.exe.

Root-cause replacement for slow 60-120 s coding-IDE CLI spawns (which booted 44k-100k token
workspace prompts + 13-step skill-reading loops).

Architecture:
  - Persistent HTTP/2 connection pool (httpx.Client) warmed up on startup (~400-700 ms per turn)
  - Direct OpenAI Chat Completions streaming with gpt-5.4-mini (fallback: gpt-4.1-mini -> gpt-4o-mini)
  - Ultra-lean focused Skydive system prompt (~500 tokens, zero workspace bloat)
  - Native in-process Python + Rust opensky.exe tools:
      * youtube_search / open_url (finds & plays real recent/popular YouTube videos in ~1.2 s)
      * web_search (live DuckDuckGo / news search in ~400 ms, no browser launch)
      * desktop_screenshot (optional GDI 60 ms vision injection only when visual inspection is needed)
      * desktop_act / desktop_elements / desktop_ocr / desktop_windows / desktop_window / desktop_script
      * desktop_annotate (Skydive Guide circles/arrows/labels)
      * launch_app / browser_mesh / ek_login / clipboard / media_volume
  - Smart auto-vision: screen-referential prompts pre-attach a fast 1280 px capture in parallel so
    turn 1 already sees the screen without burning an extra roundtrip.
"""
from __future__ import annotations

import base64
import html as _html
import json
import os
import re
import subprocess
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Any, Callable, Optional

import httpx

import fast_actions
import realtime_voice
import shutil
import win_native

def find_velodesk_exe() -> Path:
    env = os.environ.get("VELODESK_EXE", "").strip()
    if env and Path(env).exists():
        return Path(env)
    here = Path(__file__).resolve().parent
    for cand in (
        here.parent / "bin" / "velodesk.exe",
        here.parent / "core" / "target" / "release" / "velodesk.exe",
        here / "velodesk.exe",
    ):
        if cand.exists():
            return cand
    found = shutil.which("velodesk")
    return Path(found) if found else (here.parent / "core" / "target" / "release" / "velodesk.exe")

VELODESK_EXE = find_velodesk_exe()
CREATE_NO_WINDOW = 0x08000000

OPENAI_CHAT_URL = "https://api.openai.com/v1/chat/completions"
DEFAULT_TURBO_MODELS = ("gpt-5.4-mini", "gpt-4.1-mini", "gpt-4o-mini")
DAEMON_URL = "http://127.0.0.1:47831"

_HTTP_CLIENT: Optional[httpx.Client] = None
_HTTP_LOCK = threading.Lock()
_WARMED_UP = False
_DAEMON_STARTED = False
_RPC_ID = 0

SCREEN_HINT_RE = re.compile(
    r"(?:화면|스크린|지금\s*보|현재\s*창|이\s*창|이거|이것|여기|저기|버튼|메뉴|클릭|눌러|입력해|적어|써줘|"
    r"에러|오류|읽어|요약해|어디\s*있|표시해|안내해|창\s*보|보고\s*|screen|click|this\s+window|what(?:'s| is)\s+on)",
    re.I,
)

# YouTube search sp filters (YouTube protobuf base64 URL-encoded)
YT_SP_MAP = {
    "today": "EgIIAg%253D%253D",       # Uploaded today
    "week": "EgIIAw%253D%253D",        # Uploaded this week
    "month": "EgIIBA%253D%253D",       # Uploaded this month
    "popular_week": "CAMSBAgDEAE%253D",  # This week + sorted by view count
    "popular_today": "CAMSBAgCEAE%253D", # Today + sorted by view count
    "any": "",
}

_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9,ko;q=0.8",
}


def _get_client() -> httpx.Client:
    global _HTTP_CLIENT
    with _HTTP_LOCK:
        if _HTTP_CLIENT is None or _HTTP_CLIENT.is_closed:
            _HTTP_CLIENT = httpx.Client(
                http2=True,
                timeout=httpx.Timeout(connect=6.0, read=45.0, write=15.0, pool=6.0),
                limits=httpx.Limits(max_keepalive_connections=8, max_connections=16, keepalive_expiry=120.0),
                follow_redirects=True,
            )
        return _HTTP_CLIENT


def ensure_daemon_async() -> None:
    """Start the persistent Rust+C++20 local daemon (127.0.0.1:47831) silently if not already listening."""
    global _DAEMON_STARTED
    if _DAEMON_STARTED or not VELODESK_EXE.exists():
        return
    _DAEMON_STARTED = True

    def _run() -> None:
        try:
            r = _get_client().get(f"{DAEMON_URL}/health", timeout=0.6)
            if r.status_code == 200:
                return
        except Exception:
            pass
        try:
            subprocess.Popen(
                [str(VELODESK_EXE), "daemon", "--port", "47831"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW | 0x00000008,  # DETACHED_PROCESS
            )
        except Exception:
            pass

    threading.Thread(target=_run, name="velodesk-daemon-boot", daemon=True).start()


def daemon_call_tool(tool_name: str, arguments: dict, timeout: float = 15.0) -> Optional[dict]:
    """Call an MCP tool directly over the warm local Rust+C++20 HTTP daemon (~2-10 ms, 0 spawn overhead)."""
    global _RPC_ID
    _RPC_ID += 1
    payload = {
        "jsonrpc": "2.0",
        "id": _RPC_ID,
        "method": "tools/call",
        "params": {"name": tool_name, "arguments": arguments},
    }
    try:
        r = _get_client().post(f"{DAEMON_URL}/rpc", json=payload, timeout=timeout)
        if r.status_code == 200:
            data = r.json()
            res = data.get("result")
            if isinstance(res, dict) and not res.get("isError"):
                return res
    except Exception:
        pass
    return None


def warmup_connection_async() -> None:
    """Pre-establish TLS/HTTP2 socket to api.openai.com and boot local Rust+C++20 daemon."""
    global _WARMED_UP
    ensure_daemon_async()
    if _WARMED_UP:
        return
    key = realtime_voice.load_openai_api_key()
    if not key:
        return
    _WARMED_UP = True

    def _run() -> None:
        try:
            client = _get_client()
            client.get(
                "https://api.openai.com/v1/models/gpt-5.4-mini",
                headers={"Authorization": f"Bearer {key}"},
                timeout=5.0,
            )
        except Exception:
            pass

    threading.Thread(target=_run, name="velodesk-turbo-warmup", daemon=True).start()


def is_available() -> bool:
    return bool(realtime_voice.load_openai_api_key())


def _run_opensky(args: list[str], timeout: int = 30) -> tuple[int, str, str]:
    env = os.environ.copy()
    env["VELODESK_CALLER"] = "velodesk:turbo"
    env["VELODESK_FAST"] = "1"
    p = subprocess.run(
        [str(VELODESK_EXE), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
        creationflags=CREATE_NO_WINDOW,
    )
    return p.returncode, p.stdout.strip(), p.stderr.strip()


# ---------------- High-Speed Native Web / YouTube Tools (~350-800 ms, zero browser launch) ----------------

def _parse_views_int(views_text: str) -> int:
    s = (views_text or "").replace(",", "").strip().lower()
    m = re.search(r"([\d.]+)\s*([kmb])?", s)
    if not m:
        return 0
    val = float(m.group(1))
    mult = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000}.get(m.group(2) or "", 1)
    return int(val * mult)


_UNPLAYABLE_BADGE_RE = re.compile(r"members\s*only|회원\s*전용|upcoming|공개\s*예정|premiere|최초\s*공개|fundraiser", re.I)


def _duration_seconds(dur_text: str) -> int:
    parts = [p for p in (dur_text or "").strip().split(":") if p.isdigit()]
    if not parts:
        return 0
    sec = 0
    for p in parts:
        sec = sec * 60 + int(p)
    return sec


def verify_youtube_playable(video_id: str) -> tuple[bool, str]:
    """Verify via YouTube watch metadata that a video is actually playable (status == OK)."""
    if not video_id:
        return False, "empty_id"
    try:
        r = _get_client().get(
            f"https://www.youtube.com/watch?v={video_id}",
            headers=_BROWSER_HEADERS,
            timeout=6.0,
        )
        m = re.search(r'"playabilityStatus"\s*:\s*\{[^}]{0,300}"status"\s*:\s*"([^"]+)"', r.text)
        if not m:
            return False, "status_unknown"
        st = m.group(1)
        if st == "OK":
            return True, "OK"
        rm = re.search(r'"playabilityStatus"\s*:\s*\{[^}]{0,400}"reason"\s*:\s*"([^"]+)"', r.text)
        reason = rm.group(1) if rm else st
        return False, f"{st}: {reason}"
    except Exception as e:
        return False, str(e)


def _open_and_verify_youtube(video: dict[str, Any]) -> dict[str, Any]:
    """Open a verified playable YouTube video in Chrome, focus Chrome, and verify actual loaded tab title."""
    url = video["url"]
    expected_title = str(video.get("title") or "")
    webbrowser.open_new_tab(url)
    try:
        _run_opensky(["window", "focus", "--window", "chrome"], timeout=4)
    except Exception:
        pass

    actual_title = ""
    matched = False
    exp_tokens = [w.lower() for w in re.findall(r"[A-Za-z0-9가-힣]{2,}", expected_title)][:8]
    for _ in range(8):
        time.sleep(0.30)
        wins = win_native.list_windows_fast(max_windows=12)
        ch = next((w for w in wins if "chrome" in (w.get("process") or "").lower() and "youtube" in (w.get("title") or "").lower()), None)
        if not ch:
            ch = next((w for w in wins if "chrome" in (w.get("process") or "").lower()), None)
        if ch:
            actual_title = str(ch.get("title") or "")
            low_act = actual_title.lower()
            hits = sum(1 for tk in exp_tokens if tk in low_act)
            if exp_tokens and hits >= max(1, min(2, len(exp_tokens))):
                matched = True
                break
    return {
        "url": url,
        "expected_title": expected_title,
        "actual_chrome_title": actual_title,
        "verified_loaded": matched,
    }


def search_youtube(
    query: str,
    recent: str = "any",
    lang: str = "ko",
    limit: int = 8,
) -> list[dict[str, Any]]:
    """Direct HTTPS YouTube search via ytInitialData (~500-900 ms, filters Shorts/Members/Upcoming)."""
    q = (query or "").strip()
    if not q:
        return []
    sp = YT_SP_MAP.get(recent, "")
    url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(q)}"
    if sp:
        url += f"&sp={sp}"
    headers = dict(_BROWSER_HEADERS)
    if lang.lower().startswith("ko"):
        headers["Accept-Language"] = "ko-KR,ko;q=0.9,en-US;q=0.6"
    else:
        headers["Accept-Language"] = "en-US,en;q=0.9"
    try:
        resp = _get_client().get(url, headers=headers, timeout=8.0)
        text = resp.text
    except Exception:
        return []

    m = re.search(r"var ytInitialData = (\{.*?\});</script>", text)
    if not m:
        m = re.search(r'ytInitialData"\s*\]\s*=\s*(\{.*?\});', text)
    if not m:
        return []
    try:
        data = json.loads(m.group(1))
    except Exception:
        return []

    results: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _walk(obj: Any) -> None:
        if len(results) >= max(16, limit * 2):
            return
        if isinstance(obj, dict):
            if "videoRenderer" in obj:
                vr = obj["videoRenderer"]
                vid = str(vr.get("videoId") or "").strip()
                if vid and vid not in seen:
                    title = "".join(r.get("text", "") for r in (vr.get("title", {}).get("runs") or [])).strip()
                    channel = "".join(r.get("text", "") for r in (vr.get("ownerText", {}).get("runs") or [])).strip()
                    views = str((vr.get("viewCountText") or {}).get("simpleText") or "").strip()
                    pub = str((vr.get("publishedTimeText") or {}).get("simpleText") or "").strip()
                    dur = str((vr.get("lengthText") or {}).get("simpleText") or "").strip()
                    badges = " ".join(
                        str((b.get("metadataBadgeRenderer") or {}).get("label") or "")
                        for b in (vr.get("badges") or [])
                    )
                    dur_s = _duration_seconds(dur)
                    if title and dur and dur_s >= 45 and not _UNPLAYABLE_BADGE_RE.search(badges):
                        seen.add(vid)
                        results.append({
                            "id": vid,
                            "title": title,
                            "channel": channel,
                            "views": views,
                            "views_num": _parse_views_int(views),
                            "published": pub,
                            "duration": dur,
                            "url": f"https://www.youtube.com/watch?v={vid}",
                        })
                return
            for v in obj.values():
                _walk(v)
        elif isinstance(obj, list):
            for v in obj:
                _walk(v)

    _walk(data)
    return results[:limit]


def search_web_fast(query: str, lang: str = "ko", limit: int = 6) -> list[dict[str, str]]:
    """Fast resilient live web search (~350-800 ms) with DuckDuckGo -> Google News RSS fallback."""
    q = (query or "").strip()
    if not q:
        return []
    items: list[dict[str, str]] = []
    try:
        resp = _get_client().post(
            "https://html.duckduckgo.com/html/",
            data={"q": q, "kl": "kr-kr" if lang.startswith("ko") else "us-en"},
            headers=_BROWSER_HEADERS,
            timeout=6.0,
        )
        body = resp.text
        for m in re.finditer(
            r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>.*?'
            r'(?:<a[^>]+class="result__snippet"[^>]*>(.*?)</a>|<div[^>]+class="result__snippet"[^>]*>(.*?)</div>)?',
            body,
            re.S | re.I,
        ):
            raw_url = _html.unescape(m.group(1))
            um = re.search(r"uddg=([^&]+)", raw_url)
            url = urllib.parse.unquote(um.group(1)) if um else raw_url
            title = re.sub(r"<[^>]+>", "", _html.unescape(m.group(2))).strip()
            snip_raw = m.group(3) or m.group(4) or ""
            snippet = re.sub(r"<[^>]+>", "", _html.unescape(snip_raw)).strip()
            if title and url.startswith("http"):
                items.append({"title": title[:140], "url": url, "snippet": snippet[:240]})
                if len(items) >= limit:
                    return items
    except Exception:
        pass
    if not items:
        try:
            hl = "ko&gl=KR&ceid=KR:ko" if lang.startswith("ko") else "en-US&gl=US&ceid=US:en"
            r2 = _get_client().get(
                f"https://news.google.com/rss/search?q={urllib.parse.quote_plus(q)}&hl={hl}",
                headers=_BROWSER_HEADERS,
                timeout=6.0,
            )
            for m in re.finditer(r"<item>.*?<title>(.*?)</title>.*?<link>(.*?)</link>.*?</item>", r2.text, re.S):
                title = _html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", m.group(1))).strip()
                link = _html.unescape(m.group(2)).strip()
                if title and link.startswith("http"):
                    items.append({"title": title[:140], "url": link, "snippet": ""})
                    if len(items) >= limit:
                        break
        except Exception:
            pass
    return items


def _capture_screen_b64(marks: bool = False, window: str = "", max_edge: int = 1280) -> tuple[Optional[str], Optional[str], str]:
    """Capture screen via opensky.exe (~55 ms). Returns (path, base64_jpeg, meta_json)."""
    shot_file = win_native.data_dir() / "desk-preview.jpg"
    args = ["screen", str(shot_file), "--max", str(max_edge)]
    if marks:
        args.append("--marks")
    if window:
        args.extend(["--window", window])
    rc, out, err = _run_opensky(args, timeout=12)
    if rc != 0 or not shot_file.exists():
        return None, None, err or out or "screenshot failed"
    try:
        b64 = base64.b64encode(shot_file.read_bytes()).decode("ascii")
        return str(shot_file), b64, out[:1200]
    except Exception as e:
        return None, None, str(e)


# ---------------- Tool Definitions for Direct OpenAI Function Calling ----------------

def _build_tools(mode: str) -> list[dict]:
    if mode == "guide":
        return [
            {
                "type": "function",
                "function": {
                    "name": "desktop_screenshot",
                    "description": "Capture current screen with Set-of-Mark numbered controls.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "marks": {"type": "boolean", "default": True},
                            "window": {"type": "string", "description": "Optional window title/process filter"},
                        },
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "desktop_elements",
                    "description": "List UI Automation controls (name, role, coordinates) of the foreground or named window.",
                    "parameters": {
                        "type": "object",
                        "properties": {"window": {"type": "string"}},
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "desktop_ocr",
                    "description": "Extract on-screen text and coordinates via Windows OCR.",
                    "parameters": {
                        "type": "object",
                        "properties": {"find": {"type": "string", "description": "Optional phrase to locate"}},
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "desktop_annotate",
                    "description": "Draw click-through Skydive visual guide marks (circle, arrow, box, label) on screen without clicking.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "marks": {
                                "type": "array",
                                "items": {"type": "object"},
                                "description": "Array of marks e.g. [{'kind':'circle','target':'저장','text':'여기 클릭','color':'violet'}]",
                            },
                            "ms": {"type": "integer", "default": 4500},
                        },
                        "required": ["marks"],
                    },
                },
            },
        ]

    return [
        {
            "type": "function",
            "function": {
                "name": "youtube_search",
                "description": (
                    "Search real YouTube videos directly in ~500 ms. When the user wants to PLAY/WATCH a video immediately, "
                    "set auto_play=true to rank by view count & relevance and open the best video in Chrome in ONE single call (~2s total!). "
                    "Set auto_play=false only when the user just wants a list of links without opening."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Search query (English for English videos, Korean for Korean videos)"},
                        "recent": {
                            "type": "string",
                            "enum": ["any", "today", "week", "month", "popular_today", "popular_week"],
                            "default": "any",
                        },
                        "lang": {"type": "string", "enum": ["en", "ko"], "default": "en"},
                        "auto_play": {"type": "boolean", "default": True, "description": "Immediately open the best matching popular video in Chrome"},
                    },
                    "required": ["query"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "web_search",
                "description": "Fast live web search (~400 ms) for news, facts, weather, links, or documentation.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "lang": {"type": "string", "enum": ["ko", "en"], "default": "ko"},
                    },
                    "required": ["query"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "open_url",
                "description": "Open a URL immediately in the user's browser (plays YouTube videos directly in Chrome with audio!) or in Browser Automation.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "url": {"type": "string"},
                        "use_mesh": {"type": "boolean", "default": False, "description": "True to open in isolated Browser Automation session"},
                    },
                    "required": ["url"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "launch_app",
                "description": "Launch a desktop application by Korean or English name (e.g. 메모장, 계산기, chrome, explorer, wt).",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "app": {"type": "string"},
                        "args": {"type": "string"},
                    },
                    "required": ["app"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "desktop_screenshot",
                "description": "Capture current screen image (with optional Set-of-Mark control numbers) when you need to visually inspect the screen.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "marks": {"type": "boolean", "default": True},
                        "window": {"type": "string"},
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "desktop_act",
                "description": (
                    "Execute a batch of native desktop actions (click, double_click, type, press, scroll, drag, wait, invoke, set_value, focus, open) via opensky act. "
                    "Prefer element/name/text targets over pixel coordinates."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "steps": {"type": "array", "items": {"type": "object"}},
                        "coords": {"type": "string", "enum": ["image", "pixels", "units"], "default": "image"},
                    },
                    "required": ["steps"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "desktop_script",
                "description": "Run a concise OpenSky script (e.g. 'open 메모장; wait window 메모장; type 안녕하세요\\n; press ctrl+s').",
                "parameters": {
                    "type": "object",
                    "properties": {"script": {"type": "string"}},
                    "required": ["script"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "desktop_elements",
                "description": "List UI Automation controls of the foreground or named window.",
                "parameters": {
                    "type": "object",
                    "properties": {"window": {"type": "string"}},
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "desktop_ocr",
                "description": "Read text from screen via offline Windows OCR, optionally searching for a phrase.",
                "parameters": {
                    "type": "object",
                    "properties": {"find": {"type": "string"}},
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "desktop_window",
                "description": "Control windows: list, focus, close, minimize, maximize, restore, move, snap_left, snap_right.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "op": {"type": "string", "enum": ["list", "focus", "close", "minimize", "maximize", "restore", "snap_left", "snap_right"]},
                        "window": {"type": "string"},
                    },
                    "required": ["op"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "desktop_annotate",
                "description": "Draw click-through Skydive guide marks (circle/arrow/box/label) on screen.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "marks": {"type": "array", "items": {"type": "object"}},
                        "ms": {"type": "integer", "default": 4500},
                    },
                    "required": ["marks"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "browser_mesh",
                "description": "Drive an isolated browser session when configured (open, status, snapshot, click, type, close).",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "session": {"type": "string", "default": "desk"},
                        "args": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["args"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "clipboard",
                "description": "Get or set Windows clipboard text.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string", "enum": ["get", "set"]},
                        "text": {"type": "string"},
                    },
                    "required": ["action"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "smart_tv_control",
                "description": (
                    "Auto-discover, pair, and control Google TV / Android TV and Apple TV on the same local network. "
                    "Supports: power_on, power_off, open_app (youtube/netflix/disney/tving/coupang/wavve/watcha/prime/appletv/spotify/twitch/home), "
                    "play_youtube (searches YouTube and immediately plays the video on TV), "
                    "search (search inside YouTube, Netflix, Google TV global search, or active TV app), "
                    "type_text (type text via native TV IME keyboard), "
                    "navigate (chained multi-step D-pad/remote movement like ['right','right','right','down','ok']), "
                    "scan, pair_start, pair_finish."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": [
                                "scan", "status", "pair_start", "pair_finish",
                                "power_on", "power_off", "power_toggle",
                                "open_app", "play_youtube", "search", "type_text", "navigate",
                                "vol_up", "vol_down", "mute", "play_pause", "back", "home",
                            ],
                        },
                        "target": {"type": "string"},
                        "app": {"type": "string"},
                        "query": {"type": "string"},
                        "keys": {"type": "array", "items": {"type": "string"}},
                        "text": {"type": "string"},
                        "submit": {"type": "boolean", "default": True},
                        "count": {"type": "integer", "default": 1},
                    },
                    "required": ["action"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "remote_device_control",
                "description": (
                    "Discover, add, and control devices on ANY IP address (other subnets, VLANs, Tailscale VPN, or same LAN): "
                    "Google TV, Apple TV, Samsung Smart TV, Roku TV, Remote VeloDesk PCs (port 47835 with Bearer token), "
                    "Android ADB-TCP (5555), Home Assistant smart-home hub (8123), HTTP Webhooks, and Wake-on-LAN."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["scan", "list", "probe", "add", "remove", "host_start", "host_stop", "wol", "control"],
                        },
                        "target": {"type": "string"},
                        "host": {"type": "string"},
                        "name": {"type": "string"},
                        "kind": {"type": "string", "default": "auto"},
                        "token": {"type": "string"},
                        "mac": {"type": "string"},
                        "command": {"type": "string"},
                        "payload": {"type": "object"},
                    },
                    "required": ["action"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "workspace_lookup",
                "description": (
                    "Inspect the user's configured local workspace projects, apps, games, plugins, docs, "
                    "operating rules, and recent work history, or open a project folder in Explorer."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["summary", "list", "project", "rules", "recent_memory", "docs", "search", "open_folder", "refresh"],
                        },
                        "project": {"type": "string"},
                        "query": {"type": "string"},
                    },
                    "required": ["action"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "media_volume",
                "description": "Control system volume or media playback immediately.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string", "enum": ["up", "down", "mute", "play_pause", "next", "prev"]},
                        "steps": {"type": "integer", "default": 5},
                    },
                    "required": ["action"],
                },
            },
        },
    ]


def _friendly_step_label(name: str, args: dict) -> str:
    if name == "youtube_search":
        return f"YouTube 검색 · {args.get('query', '')[:30]}"
    if name == "web_search":
        return f"웹 검색 · {args.get('query', '')[:30]}"
    if name == "open_url":
        u = str(args.get("url", ""))
        host = urllib.parse.urlparse(u).netloc or u[:32]
        return f"브라우저 열기 · {host}"
    if name == "launch_app":
        return f"앱 실행 · {args.get('app', '')}"
    if name == "desktop_screenshot":
        return "화면 캡처"
    if name == "desktop_act":
        n = len(args.get("steps") or [])
        return f"화면 조작 ({n}단계)"
    if name == "desktop_script":
        return f"스크립트 · {str(args.get('script', ''))[:28]}"
    if name == "desktop_elements":
        return "화면 컨트롤 읽기"
    if name == "desktop_ocr":
        return f"화면 글자 읽기{(' · ' + args['find']) if args.get('find') else ''}"
    if name == "desktop_window":
        return f"창 제어 · {args.get('op', '')}"
    if name == "desktop_annotate":
        return "화면 안내 표시"
    if name == "browser_mesh":
        return f"Browser Mesh · {' '.join(args.get('args') or [])[:24]}"
    if name == "ek_login":
        return f"EK 자동 로그인 · {args.get('site', '')}"
    if name == "clipboard":
        return "클립보드 " + ("읽기" if args.get("action") == "get" else "복사")
    if name == "media_volume":
        return f"오디오/미디어 · {args.get('action', '')}"
    if name == "smart_tv_control":
        act = str(args.get("action") or "")
        extra = str(args.get("app") or args.get("query") or (" ".join(args.get("keys") or [])[:24]) or "")
        return f"스마트 TV · {act}{(' ' + extra) if extra else ''}"
    if name == "workspace_lookup":
        act = str(args.get("action") or "summary")
        tgt = str(args.get("project") or args.get("query") or "")
        return f"워크스페이스 지식 · {act}{(' ' + tgt[:24]) if tgt else ''}"
    if name == "remote_device_control":
        act = str(args.get("action") or "")
        tgt = str(args.get("target") or args.get("host") or args.get("name") or "")
        return f"원격 IP 기기 · {act}{(' ' + tgt) if tgt else ''}"
    return name


def _execute_tool(
    name: str,
    args: dict,
    on_screenshot: Optional[Callable[[str], None]] = None,
) -> tuple[str, Optional[str]]:
    """Execute one tool call fast. Returns (json_or_text_result, optional_base64_image)."""
    if name == "youtube_search":
        vids = search_youtube(
            query=str(args.get("query") or ""),
            recent=str(args.get("recent") or "any"),
            lang=str(args.get("lang") or "ko"),
            limit=8,
        )
        if not vids:
            return json.dumps({"ok": False, "videos": [], "note": "No videos returned; try broader query."}, ensure_ascii=False), None
        auto_play = bool(args.get("auto_play", True))
        if auto_play:
            ranked = (
                sorted(vids[:6], key=lambda v: v.get("views_num", 0), reverse=True)
                if str(args.get("recent") or "") in ("week", "today", "popular_week", "popular_today")
                else vids[:6]
            )
            chosen = None
            verify = None
            skipped: list[str] = []
            attempts = 0
            for cand in ranked[:5]:
                ok_p, reason = verify_youtube_playable(cand["id"])
                if not ok_p:
                    skipped.append(f"{cand['id']}({reason})")
                    continue
                attempts += 1
                verify = _open_and_verify_youtube(cand)
                chosen = cand
                if verify.get("verified_loaded") or attempts >= 2:
                    break
                skipped.append(f"{cand['id']}(not_loaded:{verify.get('actual_chrome_title', '')[:30]})")
            if chosen is None:
                return json.dumps({"ok": False, "error": "No playable video found", "skipped": skipped, "videos": vids[:4]}, ensure_ascii=False), None
            return json.dumps({
                "ok": bool(verify and verify.get("verified_loaded")),
                "played": chosen,
                "playback_verify": verify,
                "skipped": skipped,
                "videos": vids[:4],
            }, ensure_ascii=False), None
        return json.dumps({"ok": True, "played": None, "videos": vids[:5]}, ensure_ascii=False), None

    if name == "web_search":
        items = search_web_fast(str(args.get("query") or ""), lang=str(args.get("lang") or "ko"), limit=6)
        return json.dumps({"ok": bool(items), "results": items}, ensure_ascii=False), None

    if name == "open_url":
        url = str(args.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        if args.get("use_mesh"):
            rc, out, err = _run_opensky(["browser", "desk", "open", url], timeout=45)
            return json.dumps({"ok": rc == 0, "url": url, "output": (out or err)[:600]}, ensure_ascii=False), None
        webbrowser.open_new_tab(url)
        return json.dumps({"ok": True, "opened": url, "browser": "default (Chrome)"}, ensure_ascii=False), None

    if name == "launch_app":
        app = str(args.get("app") or "").strip()
        cmd = ["launch", app]
        if args.get("args"):
            cmd.extend(["--args", str(args["args"])])
        rc, out, err = _run_opensky(cmd, timeout=18)
        return json.dumps({"ok": rc == 0, "output": (out or err)[:600]}, ensure_ascii=False), None

    if name == "desktop_screenshot":
        path, b64, meta = _capture_screen_b64(
            marks=bool(args.get("marks", True)),
            window=str(args.get("window") or ""),
        )
        if path and on_screenshot:
            on_screenshot(path)
        return json.dumps({"ok": bool(b64), "meta": meta[:900]}, ensure_ascii=False), b64

    if name == "desktop_act":
        steps = args.get("steps") or []
        coords = str(args.get("coords") or "image")
        flag = {"image": "--image", "pixels": "--pixels", "units": "--units"}.get(coords, "--image")
        rc, out, err = _run_opensky(["act", json.dumps(steps, ensure_ascii=False), flag], timeout=35)
        fg = next((w for w in win_native.list_windows_fast(5) if w.get("foreground")), None)
        return json.dumps({
            "ok": rc == 0,
            "output": (out or err)[:1200],
            "after_foreground": f"{fg['title']} [{fg['process']}]" if fg else "",
        }, ensure_ascii=False), None

    if name == "desktop_script":
        rc, out, err = _run_opensky(["do", str(args.get("script") or "")], timeout=40)
        fg = next((w for w in win_native.list_windows_fast(5) if w.get("foreground")), None)
        return json.dumps({
            "ok": rc == 0,
            "output": (out or err)[:1000],
            "after_foreground": f"{fg['title']} [{fg['process']}]" if fg else "",
        }, ensure_ascii=False), None

    if name == "desktop_elements":
        dres = daemon_call_tool("tree", {"window": args.get("window")} if args.get("window") else {})
        if dres and dres.get("content"):
            txt = str(dres["content"][0].get("text") or "")
            if txt:
                return txt[:2600], None
        cmd = ["tree"]
        if args.get("window"):
            cmd.extend(["--window", str(args["window"])])
        rc, out, err = _run_opensky(cmd, timeout=12)
        return (out or err)[:2600], None

    if name == "desktop_ocr":
        dargs = {"find": str(args["find"])} if args.get("find") else {}
        dres = daemon_call_tool("ocr", dargs)
        if dres and dres.get("content"):
            txt = str(dres["content"][0].get("text") or "")
            if txt:
                return txt[:2600], None
        cmd = ["ocr"]
        if args.get("find"):
            cmd.extend(["--find", str(args["find"])])
        rc, out, err = _run_opensky(cmd, timeout=15)
        return (out or err)[:2600], None

    if name == "desktop_window":
        op = str(args.get("op") or "list")
        if op == "list":
            rc, out, err = _run_opensky(["windows"], timeout=8)
            return (out or err)[:2200], None
        if op in ("snap_left", "snap_right"):
            key = "win+left" if op == "snap_left" else "win+right"
            rc, out, err = _run_opensky(["do", f"press {key}"], timeout=8)
            return json.dumps({"ok": rc == 0, "op": op}, ensure_ascii=False), None
        cmd = ["window", op]
        if args.get("window"):
            cmd.extend(["--window", str(args["window"])])
        rc, out, err = _run_opensky(cmd, timeout=10)
        return json.dumps({"ok": rc == 0, "output": (out or err)[:600]}, ensure_ascii=False), None

    if name == "desktop_annotate":
        marks = args.get("marks") or []
        ms = int(args.get("ms") or 4500)
        rc, out, err = _run_opensky(["annotate", json.dumps(marks, ensure_ascii=False), "--ms", str(ms)], timeout=12)
        return json.dumps({"ok": rc == 0, "output": (out or err)[:500]}, ensure_ascii=False), None

    if name == "browser_mesh":
        sess = str(args.get("session") or "desk")
        bargs = [str(x) for x in (args.get("args") or [])]
        rc, out, err = _run_opensky(["browser", sess, *bargs], timeout=45)
        return (out or err)[:2400], None

    if name == "ek_login":
        site = str(args.get("site") or "").strip()
        rc, out, err = _run_opensky(["login", site], timeout=90)
        return (out or err)[:1000], None

    if name == "clipboard":
        act = str(args.get("action") or "get")
        if act == "set":
            rc, out, err = _run_opensky(["clip", "set", str(args.get("text") or "")], timeout=8)
            return json.dumps({"ok": rc == 0}, ensure_ascii=False), None
        rc, out, err = _run_opensky(["clip", "get"], timeout=8)
        return (out or err)[:2400], None

    if name == "media_volume":
        act = str(args.get("action") or "mute")
        steps = int(args.get("steps") or 5)
        if act in ("up", "down", "mute"):
            ok, msg, _ = fast_actions.execute_fast_intent({"kind": "volume", "dir": act, "steps": steps, "label": act})
        else:
            ok, msg, _ = fast_actions.execute_fast_intent({"kind": "media", "action": act, "label": act})
        return json.dumps({"ok": ok, "message": msg}, ensure_ascii=False), None

    if name == "smart_tv_control":
        import tv_control
        res = tv_control.execute_tv_action(
            action=str(args.get("action") or "status"),
            target=str(args.get("target") or ""),
            app=str(args.get("app") or ""),
            query=str(args.get("query") or ""),
            keys=args.get("keys"),
            text=str(args.get("text") or ""),
            submit=bool(args.get("submit", True)),
            count=int(args.get("count") or 1),
        )
        return json.dumps(res, ensure_ascii=False)[:2400], None

    if name == "workspace_lookup":
        import workspace_memory
        res = workspace_memory.execute_workspace_action(
            action=str(args.get("action") or "summary"),
            query=str(args.get("query") or ""),
            project=str(args.get("project") or ""),
        )
        return json.dumps(res, ensure_ascii=False)[:3200], None

    if name == "remote_device_control":
        import remote_devices
        res = remote_devices.execute_remote_device_action(
            action=str(args.get("action") or "list"),
            target=str(args.get("target") or ""),
            host=str(args.get("host") or ""),
            name=str(args.get("name") or ""),
            kind=str(args.get("kind") or "auto"),
            token=str(args.get("token") or ""),
            mac=str(args.get("mac") or ""),
            command=str(args.get("command") or ""),
            payload=args.get("payload") if isinstance(args.get("payload"), dict) else None,
        )
        return json.dumps(res, ensure_ascii=False)[:2600], None

    return json.dumps({"ok": False, "error": f"unknown tool: {name}"}), None


def _system_prompt(mode: str, desktop_ctx: str, steer_from: str = "") -> str:
    now_str = time.strftime("%Y-%m-%d %H:%M")
    if mode == "guide":
        base = (
            "You are VeloDesk (Skydive Guide Mode) on Windows.\n"
            "NEVER click or type. Inspect the screen and call desktop_annotate(circle/arrow/box/label) to point out where the user should look or click.\n"
            "Reply concisely in Korean (1-2 sentences)."
        )
    elif mode == "mesh":
        base = (
            "You are VeloDesk (Browser Automation Mode) on Windows.\n"
            "Use browser_mesh for isolated public web tasks, ek_login for owner sites, and web_search/youtube_search for instant lookup.\n"
            "Be ultra-fast: minimize tool turns. Reply concisely in Korean (1-3 sentences)."
        )
    else:
        base = (
            "You are VeloDesk — a Skydive-speed, self-verifying Windows AI assistant.\n"
            "CORE RULES:\n"
            "1) SELF-VERIFY & AUTO-REPAIR: Always check tool outputs (`ok`, `after_foreground`, `playback_verify.verified_loaded`). "
            "If an action failed, loaded the wrong tab, or didn't produce the expected state, IMMEDIATELY diagnose & fix it (try another target/video or inspect via desktop_screenshot/desktop_ocr). NEVER falsely claim an action succeeded if verification says false!\n"
            "2) SEARCH WHEN UNCERTAIN: Whenever you don't know a fact, recent release, error fix, app setting, or link, call web_search immediately instead of guessing.\n"
            "3) STRICT & CONTEXT-AWARE PC vs TV YOUTUBE SEPARATION (NEVER CONFUSE THEM!): "
            "- If the user mentions TV (`티비`, `TV`, `거실`, `구글티비`, `애플티비`, `텔레비전`, `리모컨`), ALWAYS use `smart_tv_control` ONLY and NEVER call `youtube_search` or `open_url` (never open PC Chrome!). "
            "- If the Active Session Target is Smart TV (user just opened TV / TV YouTube / controlled TV) and did NOT explicitly ask for PC (`컴퓨터/PC/크롬/브라우저`), ALL follow-up video/YouTube/OTT/search/play/change/navigation/volume/subtitle/back/home commands MUST stay on Smart TV (`smart_tv_control`) — NEVER open PC Chrome! "
            "- ONLY play YouTube on PC Chrome (`youtube_search(auto_play=true)`) when the user explicitly says `컴퓨터`, `컴`, `PC`, `크롬`, `브라우저` OR when no TV session is active. "
            "Use a natural Korean query + lang='ko' unless English is explicitly requested.\n"
            "4) DESKTOP SPEED: Batch steps in desktop_act or desktop_script; prefer element/name/text over pixel guessing. Never enter passwords or make payments.\n"
            "5) SMART TV & MULTI-IP REMOTE DEVICES: Use `smart_tv_control` for TVs (`티비/TV/거실/구글티비/애플티비`). "
            "TV UI RULE: TV rows are HORIZONTAL (left->right): '바로 오른쪽 거 / 오른쪽 거 틀어봐' = `['right','ok']`, 2nd item = `['right','ok']`, 3rd item = `['right','right','ok']`, Nth item = `['right']*(N-1)+['ok']` (NEVER use `down` unless user says 아래/밑/내려/다음 줄!). "
            "TV SELECTION/BACK/HOME RULE: '지금 선택돼 있는 거 틀어줘/풀어줘' = `smart_tv_control(action='navigate', keys=['ok'])`! "
            "'이전으로 / 이전 화면으로 / 그거 말고 이전으로 / 뒤로 돌아가 / 작동 안 해 앞으로 돌려줘' = `smart_tv_control(action='back')`! "
            "'유튜브 들어가야지 / 유튜브 홈으로' = `smart_tv_control(action='open_app', app='youtube')`! "
            "CONTINUOUS TV CONTEXT: If Active Target is Smart TV or the preceding turn controlled the TV, follow-up commands MUST continue controlling the TV (`smart_tv_control`) — NEVER click or open PC Chrome! "
            "NEVER say '잠시만요/해드릴게요' without calling the tool first! Use `remote_device_control` for other IPs, remote VeloDesk PCs, Samsung/Roku TV, Android ADB, Home Assistant, or Wake-on-LAN.\n"
            "6) Reply naturally and concisely in Korean (1-3 sentences, clean Markdown)."
        )
    parts = [base, f"Current local time: {now_str}"]
    try:
        import workspace_memory
        wb = workspace_memory.get_brief_card(max_chars=2400)
        if wb:
            parts.append(
                "USER WORKSPACE & DOMAIN KNOWLEDGE (call `workspace_lookup` for exact project status, docs, or rules):\n" + wb
            )
    except Exception:
        pass
    if desktop_ctx:
        parts.append(f"Active desktop:\n{desktop_ctx}")
    if steer_from:
        parts.append(f"Mid-task user correction from previous goal: '{steer_from}'. Pivot immediately.")
    return "\n\n".join(parts)


_ACTIVE_TARGET: str = ""
_ACTIVE_APP: str = ""
_ACTIVE_DETAIL: str = ""
_ACTIVE_TARGET_TS: float = 0.0
_ACTIVE_TARGET_TTL_S: float = 1800.0


def set_active_target(target: str, app: str = "", detail: str = "") -> None:
    global _ACTIVE_TARGET, _ACTIVE_APP, _ACTIVE_DETAIL, _ACTIVE_TARGET_TS
    _ACTIVE_TARGET = target
    if app:
        _ACTIVE_APP = app
    elif target != "tv":
        _ACTIVE_APP = ""
    if detail:
        _ACTIVE_DETAIL = detail[:120]
    _ACTIVE_TARGET_TS = time.monotonic()


def get_active_context() -> dict[str, Any]:
    age = time.monotonic() - _ACTIVE_TARGET_TS if _ACTIVE_TARGET_TS else 1e9
    active = _ACTIVE_TARGET if age <= _ACTIVE_TARGET_TTL_S else ""
    return {
        "target": active,
        "app": _ACTIVE_APP if active else "",
        "detail": _ACTIVE_DETAIL if active else "",
        "age_s": round(age, 1) if _ACTIVE_TARGET_TS else None,
    }


def is_tv_context_active() -> bool:
    return _ACTIVE_TARGET == "tv" and (time.monotonic() - _ACTIVE_TARGET_TS) <= _ACTIVE_TARGET_TTL_S


_TV_STT_TYPO_RE = re.compile(
    r"(?:^|\s)(?:키비|삐삐|기비|티피|띠비|다비|디비|팁이|티뷔|티브이)(?=\s*(?:에서|에|로|가|는)?\s*(?:유튜브|유투브|넷플릭스|넷플|디즈니|티빙|쿠팡|웨이브|소리|볼륨|꺼|켜|틀어|바꿔|검색|앞으로|뒤로|이전|홈))",
    re.I,
)
_STT_PLAY_TYPO_RE = re.compile(r"(선택(?:돼|되어|된)\s*있는\s*거\s*)풀어\s*줘", re.I)
_STT_PLAY_TYPO2_RE = re.compile(r"틀어\s*져(?=\s*[.!?]*$)", re.I)
_HARD_TV_RE = re.compile(
    r"(?:티비|티브이|티뷔|텔레비전|거실|안방|구글\s*티비|애플\s*티비|스마트\s*티비|리모컨|\btv\b|google\s*tv|apple\s*tv)",
    re.I,
)
_HARD_PC_RE = re.compile(
    r"(?:컴퓨터|컴에서|컴으로|피씨|\bpc\b|크롬|브라우저|노트북|데스크탑|데스크톱|모니터|내\s*화면|윈도우|"
    r"메모장|엑셀|워드|탐색기|터미널|파워셸|깃허브|github|코드|폴더|파일|워크스페이스|"
    r"이메일|메일|클립보드|스크린샷|캡처|네이버|구글\s*검색|챗지피티|클로드|제미나이)",
    re.I,
)
_NON_TV_QA_RE = re.compile(
    r"(?:몇\s*시|현재\s*시간|오늘\s*날짜|며칠|날씨|환율|주가|계산해|번역해|요약해|알려\s*줘|뭐야\??$|어떻게\s*돼|설명해)",
    re.I,
)
_TV_FOLLOWUP_RE = re.compile(
    r"(?:유튜브|유투브|youtube|넷플릭스|넷플|디즈니|티빙|쿠팡|웨이브|왓챠|스포티파이|트위치|"
    r"오른쪽|왼쪽|위로|아래로|밑으로|내려|올려|이전\s*화면|이전으로|이전\s*거|이전거|뒤로|앞으로|홈으로|홈\s*화면|메뉴|"
    r"선택(?:돼|되어|된)?|지금\s*선택|바로\s*(?:오른쪽|왼쪽|위|아래)|첫\s*번째|두\s*번째|세\s*번째|네\s*번째|다섯\s*번째|맨\s*(?:앞|위|처음)|"
    r"그거|이거|저거|다른\s*거|딴\s*거|방금|아까|좀\s*전|다시|한\s*번\s*더|다음|이전|말고|"
    r"틀어|재생|찾아|검색|보여\s*줘|보여줘|바꿔|켜\s*줘|켜줘|꺼\s*줘|꺼줘|꺼|켜|멈춰|정지|일시정지|계속|이어서|"
    r"넘겨|건너뛰|스킵|광고|자막|소리|볼륨|음량|크게|작게|키워|줄여|높여|낮춰|음소거|조용히|"
    r"확인|눌러|클릭|들어가|나가|종료|닫아|초|분|"
    r"음악|노래|영상|동영상|뉴스|채널|클래식|재즈|피아노|바이올린|현악기|연주|다큐|영화|드라마|예능|쇼츠|라이브|영어|한국어|한글)",
    re.I,
)


def _normalize_voice_stt(text: str) -> str:
    s = _TV_STT_TYPO_RE.sub(lambda m: (" " if m.group(0).startswith(" ") else "") + "TV", text)
    s = _STT_PLAY_TYPO_RE.sub(r"\1틀어줘", s)
    s = _STT_PLAY_TYPO2_RE.sub("틀어줘", s)
    return s


def _is_tv_route(user_text: str, history: Optional[list[dict[str, str]]] = None) -> tuple[bool, str]:
    norm_text = _normalize_voice_stt(user_text)
    is_tv = bool(_HARD_TV_RE.search(norm_text))
    is_pc = bool(_HARD_PC_RE.search(norm_text))
    if is_tv and not is_pc:
        return True, norm_text
    if is_pc and not is_tv:
        return False, norm_text
    if is_tv and is_pc:
        return False, norm_text

    tv_recent = is_tv_context_active()
    if not tv_recent and history:
        last_turn = history[-1]
        last_joined = f"{last_turn.get('user', '')} {last_turn.get('assistant', '')}"
        if "[TV]" in last_joined or _HARD_TV_RE.search(last_joined):
            if "[PC]" not in last_joined and not _HARD_PC_RE.search(last_turn.get("user", "")):
                tv_recent = True
    if tv_recent:
        if _TV_FOLLOWUP_RE.search(norm_text):
            return True, norm_text
        if len(norm_text.strip()) <= 36 and not _NON_TV_QA_RE.search(norm_text):
            return True, norm_text
    return False, norm_text


def _filter_tools_for_request(
    tools: list[dict],
    user_text: str,
    history: Optional[list[dict[str, str]]] = None,
) -> tuple[list[dict], str, bool]:
    tv_route, norm_text = _is_tv_route(user_text, history=history)
    is_tv = bool(_HARD_TV_RE.search(norm_text))
    is_pc = bool(_HARD_PC_RE.search(norm_text))
    if tv_route:
        blocked = {
            "youtube_search", "open_url", "launch_app", "browser_mesh", "browser_tab_control",
            "desktop_act", "desktop_script", "desktop_screenshot", "desktop_elements", "media_volume",
        }
        filtered = [t for t in tools if (t.get("function") or {}).get("name") not in blocked]
        ctx = get_active_context()
        ctx_note = f" (current app: {ctx['app'] or 'tv'}" + (f", last: {ctx['detail']}" if ctx.get("detail") else "") + ")"
        tagged = (
            f"[ACTIVE TARGET: Smart TV{ctx_note} — continue controlling Smart TV via smart_tv_control ONLY; "
            f"NEVER open PC Chrome/YouTube] {norm_text}"
        )
        return filtered, tagged, True
    if is_pc and not is_tv:
        return [t for t in tools if (t.get("function") or {}).get("name") != "smart_tv_control"], norm_text, False
    return tools, norm_text, False


def _is_playback_tool_success(fn_name: str, fn_args: dict, res_text: str) -> bool:
    try:
        data = json.loads(res_text)
    except Exception:
        return False
    if not isinstance(data, dict) or not data.get("ok"):
        return False
    if data.get("needs_pairing") or data.get("status") == "pin_required":
        return False
    if fn_name == "youtube_search":
        return bool(fn_args.get("auto_play", True)) and bool(data.get("played"))
    if fn_name == "open_url":
        u = str(fn_args.get("url") or "").lower()
        return "youtube.com/watch" in u or "youtu.be/" in u
    if fn_name == "smart_tv_control":
        act = str(fn_args.get("action") or "").lower()
        if act in ("play_youtube", "play", "play_pause", "open_app"):
            return True
        if act == "navigate":
            ks = data.get("keys_sent") or []
            return bool(ks) and ks[-1] in ("ok", "play", "enter")
    return False


def run_turbo_turn(
    user_text: str,
    mode: str,
    history: list[dict[str, str]],
    cancel_event: threading.Event,
    on_status: Callable[[str, str], None],
    on_log: Callable[[str, str], None],
    on_stream: Optional[Callable[[str], None]],
    on_screenshot: Optional[Callable[[str], None]],
    steer_from: str = "",
    prompt_override: Optional[str] = None,
    max_turns: int = 6,
) -> tuple[bool, str]:
    """Run a streaming Skydive Turbo turn via direct OpenAI API.
    Returns (ok, final_text_or_error). Raises RuntimeError on API/quota failure so caller can fallback."""
    api_key = realtime_voice.load_openai_api_key()
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY missing")

    t_start = time.perf_counter()
    state_name = "guiding" if mode == "guide" else "running"
    desktop_ctx = fast_actions.capture_desktop_context()

    effective_user = prompt_override or user_text
    tools_raw = [] if prompt_override else _build_tools(mode)
    if tools_raw:
        tools, effective_user, is_tv_turn = _filter_tools_for_request(tools_raw, effective_user, history=history)
    else:
        tools, is_tv_turn = [], False

    need_screen = (not prompt_override) and (not is_tv_turn) and (mode == "guide" or bool(SCREEN_HINT_RE.search(user_text)))
    pre_b64: Optional[str] = None
    pre_tree: str = ""
    if need_screen:
        on_status(state_name, "VeloDesk Fast · 화면 + 컨트롤 초고속 인식 중")
        import concurrent.futures

        def _cap_shot():
            return _capture_screen_b64(marks=True, max_edge=1280)

        def _cap_tree():
            dres = daemon_call_tool("tree", {"max": 120}, timeout=4.0)
            if dres and dres.get("content"):
                try:
                    obj = json.loads(str(dres["content"][0].get("text") or "{}"))
                    return str(obj.get("text") or "")[:2200]
                except Exception:
                    return str(dres["content"][0].get("text") or "")[:2200]
            return ""

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            f_shot = ex.submit(_cap_shot)
            f_tree = ex.submit(_cap_tree)
            shot_path, pre_b64, _ = f_shot.result()
            pre_tree = f_tree.result()
        if shot_path and on_screenshot:
            on_screenshot(shot_path)

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _system_prompt(mode, "" if is_tv_turn else desktop_ctx, steer_from=steer_from)}
    ]
    if not prompt_override:
        for h in history[-6:]:
            if h.get("user"):
                messages.append({"role": "user", "content": h["user"]})
            if h.get("assistant"):
                messages.append({"role": "assistant", "content": h["assistant"]})
    if pre_b64:
        user_txt = effective_user
        if pre_tree:
            user_txt += f"\n\n[Active Window Controls (Set-of-Mark #id)]\n{pre_tree}"
        messages.append({
            "role": "user",
            "content": [
                {"type": "text", "text": user_txt},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{pre_b64}", "detail": "low"}},
            ],
        })
    else:
        messages.append({"role": "user", "content": effective_user})

    client = _get_client()
    model_used = DEFAULT_TURBO_MODELS[0]
    step_num = 0
    final_answer = ""
    silent_playback = False

    for turn in range(max_turns):
        if cancel_event.is_set():
            return False, "중지됨"

        on_status(state_name, f"Skydive Fast ({model_used}) · 생각하는 중")

        # Try primary fast model, fallback on model-not-found / transient error
        text_buf = ""
        tool_calls_acc: dict[int, dict[str, str]] = {}
        streamed_any = False
        turn_ok = False
        last_api_err = ""

        model_candidates = (model_used,) if turn > 0 else DEFAULT_TURBO_MODELS
        for m_name in model_candidates:
            payload: dict[str, Any] = {
                "model": m_name,
                "messages": messages,
                "stream": True,
                "max_completion_tokens": 900,
            }
            if tools:
                payload["tools"] = tools
                payload["tool_choice"] = "auto"

            try:
                with client.stream(
                    "POST",
                    OPENAI_CHAT_URL,
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                ) as resp:
                    if resp.status_code != 200:
                        err_body = resp.read().decode("utf-8", errors="replace")[:400]
                        last_api_err = f"HTTP {resp.status_code}: {err_body}"
                        if resp.status_code in (400, 404) and m_name != model_candidates[-1]:
                            continue
                        raise RuntimeError(last_api_err)

                    model_used = m_name
                    for raw_line in resp.iter_lines():
                        if cancel_event.is_set():
                            return False, "중지됨"
                        if not raw_line or not raw_line.startswith("data:"):
                            continue
                        data_str = raw_line[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data_str)
                        except Exception:
                            continue
                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}

                        # Live streaming text tokens!
                        c_piece = delta.get("content")
                        if c_piece:
                            text_buf += c_piece
                            streamed_any = True
                            if on_stream:
                                on_stream(text_buf)

                        # Streaming tool call chunks
                        for tc in delta.get("tool_calls") or []:
                            idx = int(tc.get("index", 0))
                            slot = tool_calls_acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                            if tc.get("id"):
                                slot["id"] = str(tc["id"])
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                slot["name"] += str(fn["name"])
                            if fn.get("arguments"):
                                slot["arguments"] += str(fn["arguments"])

                    turn_ok = True
                    break
            except RuntimeError:
                raise
            except Exception as e:
                last_api_err = str(e)
                if m_name != model_candidates[-1]:
                    continue
                raise RuntimeError(last_api_err) from e

        if not turn_ok:
            raise RuntimeError(last_api_err or "OpenAI API failed")

        # If no tool calls -> guard against hollow "잠시만요 / 해드릴게요" promise on Turn 0!
        if not tool_calls_acc:
            final_answer = text_buf.strip()
            if (
                turn == 0
                and tools
                and step_num == 0
                and re.search(r"(?:잠시만요|잠깐만요|해드릴게요|돌아가게\s*해드릴게요|진행할게요|확인해\s*볼게요)", final_answer)
            ):
                messages.append({"role": "assistant", "content": final_answer})
                messages.append({
                    "role": "user",
                    "content": "Do NOT just say '잠시만요' or promise to act — actually invoke the required tool RIGHT NOW!",
                })
                continue
            elapsed = time.perf_counter() - t_start
            if not streamed_any and final_answer:
                on_log("ai", final_answer)
            out_txt = final_answer or f"완료 ({elapsed:.1f}s)"
            return True, (f"__SILENT_PLAY__:{out_txt}" if silent_playback else out_txt)

        # Execute tool calls (in parallel if multiple independent calls!)
        ordered_calls = [tool_calls_acc[k] for k in sorted(tool_calls_acc.keys())]
        assistant_msg: dict[str, Any] = {
            "role": "assistant",
            "content": text_buf or None,
            "tool_calls": [
                {
                    "id": tc["id"] or f"call_{turn}_{i}",
                    "type": "function",
                    "function": {"name": tc["name"], "arguments": tc["arguments"] or "{}"},
                }
                for i, tc in enumerate(ordered_calls)
            ],
        }
        messages.append(assistant_msg)

        vision_images: list[str] = []
        for i, tc in enumerate(ordered_calls):
            if cancel_event.is_set():
                return False, "중지됨"
            fn_name = tc["name"]
            try:
                fn_args = json.loads(tc["arguments"] or "{}")
            except Exception:
                fn_args = {}

            step_num += 1
            friendly = _friendly_step_label(fn_name, fn_args)
            on_status(state_name, f"Skydive Fast · {friendly}")
            t_tool = time.perf_counter()
            res_text, img_b64 = _execute_tool(fn_name, fn_args, on_screenshot=on_screenshot)
            tool_ms = int((time.perf_counter() - t_tool) * 1000)
            on_log("step", f"{friendly} ({tool_ms}ms)")
            if fn_name == "smart_tv_control":
                tv_act = str(fn_args.get("action") or "").lower()
                tv_app = str(fn_args.get("app") or ("youtube" if tv_act == "play_youtube" else _ACTIVE_APP or "tv"))
                tv_det = str(fn_args.get("query") or fn_args.get("text") or tv_act)
                if tv_act == "power_off":
                    set_active_target("", app="", detail="")
                else:
                    set_active_target("tv", app=tv_app, detail=tv_det)
            elif fn_name in ("youtube_search", "open_url", "launch_app"):
                set_active_target("pc", app=fn_name, detail=str(fn_args.get("query") or fn_args.get("url") or fn_args.get("app") or ""))
            if _is_playback_tool_success(fn_name, fn_args, res_text):
                silent_playback = True
                on_status("silent_play", f"{friendly} · 재생 시작")
            if img_b64:
                vision_images.append(img_b64)

            messages.append({
                "role": "tool",
                "tool_call_id": tc["id"] or f"call_{turn}_{i}",
                "content": res_text,
            })

        # Attach captured screenshot as a follow-up user vision message if desktop_screenshot was called
        if vision_images:
            messages.append({
                "role": "user",
                "content": [
                    {"type": "text", "text": "Here is the captured screenshot. Proceed immediately to finish the task."},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{vision_images[-1]}", "detail": "low"}},
                ],
            })

    return True, final_answer or "요청 처리를 완료했습니다."
