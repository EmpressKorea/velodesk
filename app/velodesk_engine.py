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

import context_memory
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
            r_lite = _get_client().get(
                f"https://lite.duckduckgo.com/lite/?q={urllib.parse.quote_plus(q)}",
                headers=_BROWSER_HEADERS,
                timeout=6.0,
            )
            lbody = r_lite.text
            links = re.findall(r'<a[^>]+class="result-link"[^>]+href="([^"]+)"[^>]*>([\s\S]*?)</a>', lbody, re.I)
            snips = re.findall(r'<td[^>]+class="result-snippet"[^>]*>([\s\S]*?)</td>', lbody, re.I)
            for idx, (u_raw, t_raw) in enumerate(links):
                u = _html.unescape(u_raw)
                um = re.search(r"uddg=([^&]+)", u)
                url = urllib.parse.unquote(um.group(1)) if um else u
                title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", _html.unescape(t_raw))).strip()
                sn = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", _html.unescape(snips[idx]))).strip() if idx < len(snips) else ""
                if title and url.startswith("http"):
                    items.append({"title": title[:140], "url": url, "snippet": sn[:240]})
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
                "name": "chrome_control",
                "description": (
                    "PRIMARY interactive live browser controller for the owner's REAL debug Chrome (port 9222, logged-in profile with saved cookies/shipping/cart!). "
                    "ALWAYS use chrome_control whenever the user asks to browse, search, compare, shop, click, add to cart, or reach checkout on ANY website "
                    "(e.g., 쿠팡, 네이버 쇼핑, 아마존, 다나와, G마켓, 11번가, 무신사, 구글, 깃허브, etc.) OR says '여기서 찾아 보여줘 / 크롬에서 찾아줘 / 직접 들어가서 / 클릭해서 / 장바구니 담아줘 / 결제까지 해줘'. "
                    "NEVER just use headless web_search and chat in text when the user expects you to visibly open Chrome and click/browse! "
                    "Workflow: (1) open/ensure (opens owner's debug Chrome on 9222 and navigates to URL, returning `[ref]` elements & `products` list), "
                    "(2) type (clicks search box visibly, types Korean/English text, submits & returns live product cards), "
                    "(3) click (scrolls visibly, flashes click ring, dispatches trusted mouse click, auto-switches to newly opened product tabs on Coupang!), "
                    "(4) scroll/snapshot/tabs/switch_tab/back. "
                    "For shopping/cart/checkout: "
                    "(a) When user says '이거 장바구니 담아줘' / '1번 담아줘' / '빨간 동그라미 담아줘': resolve '이거'/'1번' to the #1 circled/recommended item from `annotated_items` or history, click that product card (auto-switches to product tab), then click `장바구니 담기` and verify cart confirmation! "
                    "(b) When user says '결제해줘' / '결제까지 해줘' / '바로 구매해줘': click `바로구매` (on product page) or open cart (`장바구니 가기`) -> click `구매하기` -> on the checkout screen (`주문/결제`), pass `confirm_final_pay=true` to click `결제하기` when the user EXPLICITLY commanded payment ('결제해줘'/'결제까지'). If the user only asked to show checkout without ordering payment, keep `confirm_final_pay=false` so chrome_control highlights `결제하기` and pauses for confirmation. If a payment PIN/password/biometric prompt appears, stop immediately and ask the user to enter it."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["ensure", "open", "search", "compare_prices", "snapshot", "read_page", "click", "type", "select_option", "dismiss_popups", "annotate", "clear_annotations", "scroll", "tabs", "switch_tab", "close_tab", "close_duplicates", "copy_url", "back", "forward", "reload"],
                        },
                        "url": {"type": "string"},
                        "site": {"type": "string", "default": "coupang"},
                        "ref": {"type": "integer"},
                        "pick_rank": {"type": "integer"},
                        "pick_color": {"type": "string"},
                        "text": {"type": "string"},
                        "selector": {"type": "string"},
                        "value": {"type": "string"},
                        "submit": {"type": "boolean", "default": True},
                        "annotations": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "ref": {"type": "integer"},
                        "pick_rank": {"type": "integer"},
                                    "text": {"type": "string"},
                                    "shape": {"type": "string", "enum": ["circle", "box"], "default": "circle"},
                                    "color": {"type": "string", "enum": ["rose", "cyan", "gold", "emerald", "violet"], "default": "rose"},
                                    "badge": {"type": "string"},
                                    "note": {"type": "string"},
                                },
                            },
                        },
                        "summary_title": {"type": "string"},
                        "summary_text": {"type": "string"},
                        "duration_ms": {"type": "integer", "default": 0},
                        "direction": {"type": "string", "enum": ["down", "up", "top", "bottom"], "default": "down"},
                        "amount": {"type": "integer", "default": 650},
                        "tab_id": {"type": "string"},
                        "new_tab": {"type": "boolean", "default": False},
                        "confirm_final_pay": {"type": "boolean", "default": False},
                    },
                    "required": ["action"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "web_search",
                "description": (
                    "Quick headless web fact lookup (~400 ms) ONLY for general Q&A, news, definitions, or quick facts when the user does NOT ask to browse/shop/show in Chrome. "
                    "Do NOT use web_search as a lazy substitute for chrome_control when the user asks to find products on Coupang/shopping sites or says '여기서 찾아 보여줘'!"
                ),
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
                    "Execute a batch of native desktop actions via opensky act. "
                    "EVERY step object MUST include an `action` field (NOT `type`!). "
                    "For websites inside Chrome, prefer `chrome_control` instead of pixel clicking!"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "steps": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "action": {"type": "string", "enum": ["click", "double_click", "right_click", "move", "type", "press", "scroll", "drag", "wait", "invoke", "set_value", "focus", "open"]},
                                    "x": {"type": "number"},
                                    "y": {"type": "number"},
                                    "element": {"type": "integer"},
                                    "name": {"type": "string"},
                                    "text": {"type": "string"},
                                    "keys": {"type": "string"},
                                    "window": {"type": "string"},
                                    "ms": {"type": "integer"},
                                    "dy": {"type": "integer"},
                                    "submit": {"type": "boolean"},
                                },
                                "required": ["action"],
                            },
                        },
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
                "name": "system_hardware_info",
                "description": (
                    "Inspect THIS PC's hardware specs (mode='specs': motherboard, M.2/SATA slots vs installed drives, CPU, GPU VRAM, RAM slots) "
                    "OR real-time health (mode='live_usage': CPU %, RAM used/free, GPU temp/VRAM, top heavy processes)."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "mode": {"type": "string", "enum": ["specs", "live_usage"], "default": "specs"},
                        "force_refresh": {"type": "boolean", "default": False},
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "pc_utility",
                "description": (
                    "Everyday PC convenience utilities: set_timer, list_timers, cancel_timer, "
                    "find_files, open_folder, clipboard_list/clipboard_search/clipboard_copy/grab_selection, "
                    "briefing, workspace_preset (split/coding/focus/shopping), save_routine, list_routines."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string", "enum": ["set_timer", "list_timers", "cancel_timer", "find_files", "open_folder", "clipboard_list", "clipboard_search", "clipboard_copy", "grab_selection", "briefing", "workspace_preset", "save_routine", "list_routines"]},
                        "seconds": {"type": "integer"},
                        "label": {"type": "string"},
                        "query": {"type": "string"},
                        "index": {"type": "integer", "default": 1},
                        "steps": {"type": "array", "items": {"type": "string"}},
                        "folder": {"type": "string", "default": "all"},
                        "open_first": {"type": "boolean", "default": False},
                        "reveal": {"type": "boolean", "default": False},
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
                "name": "recall_memory",
                "description": (
                    "Search the user's local VERIFIED-SUCCESS long-term conversation & media memory "
                    "(only problem-free confirmed interactions; failed/corrected mistakes are excluded). "
                    "Use whenever the user references earlier today, yesterday, past songs/videos, or recurring habits."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["search", "recent_media", "preferences", "stats"],
                            "default": "search",
                        },
                        "query": {"type": "string"},
                        "device": {"type": "string", "enum": ["", "tv", "pc", "remote"], "default": ""},
                        "days": {"type": "integer", "default": 30},
                        "limit": {"type": "integer", "default": 6},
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
    if name == "chrome_control":
        act = str(args.get("action") or "snapshot")
        detail = str(args.get("url") or args.get("value") or args.get("text") or (f"동그라미 {args['pick_rank']}번" if args.get("pick_rank") is not None else (f"#{args['ref']}" if args.get("ref") is not None else "")))
        return f"Chrome · {act}{(' ' + detail[:28]) if detail else ''}"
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
    if name == "recall_memory":
        return f"검증 기억 조회 · {args.get('query') or args.get('action', 'search')}"
    if name == "system_hardware_info":
        return "내 PC 실시간 리소스 진단" if args.get("mode") == "live_usage" else "내 PC 하드웨어·슬롯 분석"
    if name == "pc_utility":
        return f"PC 편의 도구 · {args.get('action', '')}"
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

    if name == "chrome_control":
        import owner_chrome
        res = owner_chrome.execute_chrome_action(
            action=str(args.get("action") or "snapshot"),
            url=str(args.get("url") or ""),
            ref=(int(args["ref"]) if args.get("ref") is not None else None),
            pick_rank=(int(args["pick_rank"]) if args.get("pick_rank") is not None else None),
            pick_color=str(args.get("pick_color") or ""),
            site=str(args.get("site") or "coupang"),
            text=str(args.get("text") or ""),
            selector=str(args.get("selector") or ""),
            value=str(args.get("value") or args.get("query") or ""),
            submit=bool(args.get("submit", True)),
            direction=str(args.get("direction") or "down"),
            amount=int(args.get("amount") or 650),
            tab_id=str(args.get("tab_id") or ""),
            new_tab=bool(args.get("new_tab", False)),
            confirm_final_pay=bool(args.get("confirm_final_pay", False)),
            annotations=args.get("annotations") if isinstance(args.get("annotations"), list) else None,
            summary_title=str(args.get("summary_title") or ""),
            summary_text=str(args.get("summary_text") or ""),
            duration_ms=int(args.get("duration_ms") if args.get("duration_ms") is not None else 0),
            on_screenshot=on_screenshot,
        )
        return json.dumps(res, ensure_ascii=False)[:4800], None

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
        import owner_chrome
        res = owner_chrome.ensure_chrome_running(focus=True, url=url)
        if res.get("ok"):
            return json.dumps({"ok": True, "opened": url, "browser": "owner_chrome_9222", **res}, ensure_ascii=False), None
        webbrowser.open_new_tab(url)
        return json.dumps({"ok": True, "opened": url, "browser": "default (Chrome)"}, ensure_ascii=False), None

    if name == "launch_app":
        app = str(args.get("app") or "").strip()
        if app.lower() in ("chrome", "chrome.exe", "크롬", "구글 크롬", "google chrome") and not args.get("args"):
            import owner_chrome
            res = owner_chrome.ensure_chrome_running(focus=True)
            if res.get("ok"):
                return json.dumps(res, ensure_ascii=False), None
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
        raw_steps = args.get("steps") or []
        steps = []
        for s in raw_steps:
            if not isinstance(s, dict):
                continue
            ns = dict(s)
            if "action" not in ns and "type" in ns:
                ns["action"] = ns.pop("type")
            steps.append(ns)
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

    if name == "recall_memory":
        res = context_memory.get_memory().store.recall_verified(
            action=str(args.get("action") or "search"),
            query=str(args.get("query") or ""),
            device=str(args.get("device") or ""),
            days=int(args.get("days") or 30),
            limit=int(args.get("limit") or 6),
        )
        return json.dumps(res, ensure_ascii=False)[:2800], None

    if name == "system_hardware_info":
        import system_hardware
        if str(args.get("mode") or "specs") == "live_usage":
            res = system_hardware.inspect_live_usage()
        else:
            res = system_hardware.inspect_hardware(force_refresh=bool(args.get("force_refresh", False)))
        return json.dumps(res, ensure_ascii=False)[:3800], None

    if name == "pc_utility":
        import clipboard_vault
        import pc_utilities
        import workspace_presets
        act = str(args.get("action") or "list_timers")
        if act == "set_timer":
            res = pc_utilities.set_timer(int(args.get("seconds") or 60), label=str(args.get("label") or ""))
        elif act == "list_timers":
            res = pc_utilities.list_timers()
        elif act == "cancel_timer":
            res = pc_utilities.cancel_timer(str(args.get("query") or ""))
        elif act == "open_folder":
            res = pc_utilities.open_user_folder(str(args.get("folder") or "downloads"))
        elif act == "find_files":
            res = pc_utilities.find_recent_files(
                query=str(args.get("query") or ""),
                folder=str(args.get("folder") or "all"),
                open_first=bool(args.get("open_first", False)),
                reveal=bool(args.get("reveal", False)),
            )
        elif act in ("clipboard_list", "clipboard_search"):
            res = clipboard_vault.execute_clipboard_action("search", query=str(args.get("query") or ""), limit=12)
        elif act == "clipboard_copy":
            res = clipboard_vault.execute_clipboard_action("copy", index=int(args.get("index") or 1))
        elif act == "grab_selection":
            res = clipboard_vault.execute_clipboard_action("grab_selection")
        elif act == "briefing":
            res = workspace_presets.build_executive_briefing()
        elif act == "workspace_preset":
            res = workspace_presets.apply_workspace_preset(str(args.get("query") or args.get("label") or "split"))
        elif act == "save_routine":
            res = workspace_presets.save_routine(str(args.get("label") or ""), list(args.get("steps") or []))
        elif act == "list_routines":
            res = {"ok": True, "routines": workspace_presets.load_routines()}
        else:
            res = {"ok": False, "error": f"unknown pc_utility action: {act}"}
        return json.dumps(res, ensure_ascii=False)[:3200], None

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
            "If an action failed, loaded the wrong tab, or didn't produce the expected state, IMMEDIATELY diagnose & fix it (try another target/video or inspect via desktop_screenshot/desktop_ocr). NEVER falsely claim an action succeeded if verification says false! "
            "NEVER write `[Executed: ...]` in your reply text — that is an internal history marker, NEVER pretend to run tools in plain text. "
            "STAY ON TOPIC: Answer and act STRICTLY on the user's CURRENT request (NEVER randomly jump back to an earlier unrelated topic from hours ago!).\n"
            "2) LIVE VISUAL CHROME BROWSING & SHOPPING FIRST (CRITICAL — DO NOT JUST CHAT!): "
            "Whenever the user asks to find, compare, browse, buy, add to cart, or check out products on ANY specific site (하프클럽/halfclub, 무신사, SSG, 올리브영, 쿠팡, 네이버 쇼핑, 아마존, 다나와, G마켓, 11번가 등) "
            "OR says '여기서 찾아 보여줘', '사이트 안에서 찾아줘', '공식으로 들어가봐', '크롬에서 찾아줘', '직접 들어가서 보여줘', '장바구니 담아줘', '결제까지 해줘', "
            "you MUST call **`chrome_control`** to ACTUALLY open/focus THAT EXACT WEBSITE in the owner's real debug Chrome (port 9222), search INSIDE THAT WEBSITE (`action='search', site='<requested_site>'` or `action='open'` + `action='type'` in the site's own search bar — NEVER hijack to Coupang or Google `site:` search when the user asked for a specific site like 하프클럽!), sort/scroll real listings, click into the best product page, and visibly perform every requested step right in front of the user! "
            "NEVER lazily answer with headless `web_search` text chat or empty promises ('추려드릴게요/보여드릴게요/좁혀보는 중') when the user wants you to act in Chrome! "
            "END-TO-END SINGLE-SHOT EXECUTION (NEVER FORCE THE USER TO SPLIT COMMANDS!): When the user asks to find, compare, or recommend products (e.g. '하프클럽 말고 다른 데서 좋은 브랜드 대폭 할인하는 거 찾아봐'), COMPLETE THE ENTIRE TASK IN ONE TURN: "
            "(a) STRICTLY obey exclusions ('하프클럽 말고' = DO NOT search or mention Halfclub! Search other sites like musinsa/naver_shopping/ssg/coupang instead), "
            "(b) automatically carry forward active shopping criteria from recent turns (e.g. '남성 겨울 패딩 105/XL'), "
            "(c) actually read the real product names, prices, and discount rates, call `chrome_control(action='annotate', annotations=[...], duration_ms=0)` to draw colored-pencil circles directly on the top 2-3 matching products on screen, and give concrete product names + prices in your reply! "
            "NEVER stop halfway with '원하시면 제가 바로 3~5개 골라서 추려드릴게요' when the user ALREADY asked you to find/pick them! "
            "ON-SCREEN VISUAL CIRCLES & WRITTEN EXPLANATIONS: Whenever you recommend/compare products on a webpage OR the user asks to circle/mark/write on screen (`동그라미 그려서`, `화면에 표시해줘`, `글 써서 설명해줘`, `어느 거 추천해`), FIRST call `chrome_control(action='snapshot')` if you don't already have the current page's exact `[ref]` IDs, then call `chrome_control(action='annotate', annotations=[{'ref': <exact_ref>, 'shape':'circle', 'color':'rose', 'badge':'★ 1순위 추천', 'note':'...'}], summary_title='...', summary_text='...')` and verify `marked_count >= 1`! This draws colored-pencil circles (`fill=none`) around the exact product cards AND writes lecture-style colored-pencil Korean explanations right on the webpage (or use `desktop_annotate` for native non-Chrome apps)! "
            "PC HARDWARE COMPATIBILITY WORKFLOW (ONLY when the user asks about PC hardware/upgrade compatibility): "
            "(1) Call `system_hardware_info()` first, (2) `web_search` the exact motherboard slot specs, (3) explain compatibility and if required parts/adapters are needed and user asked to shop, search & annotate those parts in Chrome.\n"
            "3) CONVERSATIONAL CONTEXT & DISCOURSE CONTINUITY (HIGHEST PRIORITY): "
            "Always read `[CONVERSATION & ENVIRONMENT STATE]` and the `[Executed: ...]` action log in prior turns BEFORE choosing any tool. "
            "Resolve omitted subjects, pronouns, and follow-up refinements (`그거`, `이거`, `저거`, `방금 거`, `아까 거`, `다른 거`, `한국어로`, `바이올린으로`, `찾아줘`, `틀어줘`, `바꿔줘`, `이전으로`, `다음 거`, `볼륨`, `자막`, `꺼줘`, `거기다 적어줘`, `그 폴더 열어줘`) against the active conversation focus (device, app, media, or workspace project). "
            "- If the current conversation focus is **Smart TV**, keep follow-up media, YouTube, OTT, search, playback, navigation, subtitle, and volume requests on **Smart TV (`smart_tv_control`)** — NEVER randomly open PC Chrome! "
            "- If the user naturally shifts to PC (`컴퓨터에서`, `크롬에 띄워줘`, `메모장 열어줘`, `PC 유튜브 꺼줘`) or combines both devices in one sentence (`티비 끄고 컴퓨터로 틀어줘`, `방금 TV에서 본 채널 크롬에서 검색해줘`), execute each part on the right device seamlessly! "
            "- Only default YouTube playback to PC Chrome (`youtube_search(auto_play=true)`) when the user asks for PC or when the conversation is NOT currently focused on Smart TV. "
            "- When the user refers to earlier sessions or habits (`아까 아침에 들던 거`, `어제 보던 영상`, `저번에`, `자주 듣던`), call `recall_memory` to retrieve verified past successes immediately! "
            "Use a natural Korean query + lang='ko' unless English is explicitly requested.\n"
            "4) DESKTOP SPEED, CART & PAYMENT EXECUTION: Use `chrome_control` for all web clicks/typing/shopping inside Chrome (it works reliably on logged-in sites with visible click feedback). "
            "For native Windows apps, batch steps in `desktop_act` (always use `action` key!) or `desktop_script`. "
            "Never type raw passwords or payment PINs (use `ek_login` for saved logins, and if a Coupay/card PIN or biometric prompt pops up, stop and ask the user to enter it). "
            "SHOPPING FLOW: "
            "- '첫 번째 거 / 두 번째 거 / 세 번째 거 / N번 / 빨간·파란·주황·보라 동그라미 담아줘' (or '이거 담아줘' = 1번): check `[Currently circled items on Chrome]` in context -> call `chrome_control(action='click', pick_rank=N)` to open that exact circled product page (auto-switches to the product tab!) -> call `chrome_control(action='click', text='장바구니 담기')` -> verify cart confirmation! NEVER route 'N번째 거 담아줘/결제해줘' to Smart TV! "
            "- When the user asks to BOTH add item A to cart AND search/recommend item B in the same message, ALWAYS finish clicking `장바구니 담기` on item A and verifying `cart_confirmed` BEFORE navigating away to search item B! NEVER claim '담았습니다' unless `장바구니 담기` actually succeeded in this turn. "
            "- To open Coupang cart, ALWAYS use `https://cart.coupang.com/cartView.pang` (or click the visible `장바구니` button) — NEVER guess `/vp/cart/view`! "
            "- 'N번째 거 결제해줘' / '결제해줘' / '결제까지 해줘': open the product if on search page (`pick_rank=N`), click `바로구매` (or cart `장바구니 가기` -> `구매하기`) AND because the user explicitly commanded payment, click `결제하기` with `confirm_final_pay=true` (stopping immediately if a PIN/password/2FA screen appears). "
            "- If the user only said '결제 화면만 보여줘' (without '결제해줘'), keep `confirm_final_pay=false` so it pauses & highlights `결제하기` on the checkout screen!\n"
            "5) SMART TV & MULTI-IP REMOTE DEVICES: Use `smart_tv_control` for TVs (`티비/TV/거실/구글티비/애플티비`). "
            "TV UI RULE: TV rows are HORIZONTAL (left->right): '바로 오른쪽 거 / 오른쪽 거 틀어봐' = `['right','ok']`, 2nd item = `['right','ok']`, 3rd item = `['right','right','ok']`, Nth item = `['right']*(N-1)+['ok']` (NEVER use `down` unless user says 아래/밑/내려/다음 줄!). "
            "TV SELECTION/BACK/HOME RULE: '지금 선택돼 있는 거 틀어줘/풀어줘' = `smart_tv_control(action='navigate', keys=['ok'])`! "
            "'이전으로 / 이전 화면으로 / 그거 말고 이전으로 / 뒤로 돌아가 / 작동 안 해 앞으로 돌려줘' = `smart_tv_control(action='back')`! "
            "'유튜브 들어가야지 / 유튜브 홈으로' = `smart_tv_control(action='open_app', app='youtube')`! "
            "CONTINUOUS TV CONTEXT: If Active Target is Smart TV or the preceding turn controlled the TV, follow-up commands MUST continue controlling the TV (`smart_tv_control`) — NEVER click or open PC Chrome! "
            "NEVER say '잠시만요/해드릴게요' without calling the tool first! Use `remote_device_control` for other IPs, remote VeloDesk PCs, Samsung/Roku TV, Android ADB, Home Assistant, or Wake-on-LAN.\n"
            "6) VOICE STT TYPO TOLERANCE: Korean voice STT sometimes mishears English tech/site names phonetically (e.g. 기탑/기타포/기터브/이터브/밑허브 -> 깃허브 GitHub; 벨로/밸로 -> VeloDesk). Resolve obvious phonetic matches against known sites, apps, and workspace aliases directly instead of repeatedly asking.\n"
            "7) Reply naturally and concisely in Korean (1-3 sentences, clean Markdown)."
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
    ctx_block = context_memory.get_memory().build_context_block(desktop_ctx)
    if ctx_block:
        parts.append(ctx_block)
    if steer_from:
        parts.append(f"Mid-task user correction from previous goal: '{steer_from}'. Pivot immediately.")
    return "\n\n".join(parts)


def set_active_target(target: str, app: str = "", detail: str = "") -> None:
    context_memory.get_memory().set_focus(target, app=app, media=detail)


def get_active_context() -> dict[str, Any]:
    st = context_memory.get_memory().get_state()
    return {
        "target": st["focus_device"],
        "app": st["focus_app"],
        "detail": st["focus_media"],
        "age_s": st["focus_age_s"],
    }


def is_tv_context_active() -> bool:
    return context_memory.get_memory().is_tv_focus()


_TV_STT_TYPO_RE = re.compile(
    r"(?:^|\s)(?:키비|삐삐|기비|티피|띠비|다비|디비|팁이|티뷔|티브이)(?=\s*(?:에서|에|로|가|는)?\s*(?:유튜브|유투브|넷플릭스|넷플|디즈니|티빙|쿠팡|웨이브|소리|볼륨|꺼|켜|틀어|바꿔|검색|앞으로|뒤로|이전|홈))",
    re.I,
)
_YT_STT_TYPO_RE = re.compile(r"루트부", re.I)
_HALFCLUB_STT_TYPO_RE = re.compile(r"(?:아프|아쿠|하포|하쿠|하부|카포|앞으로)\s*클럽", re.I)
_DOIT_STT_TYPO_RE = re.compile(r"^하지라고[.!?]*$", re.I)
_STT_PLAY_TYPO_RE = re.compile(r"(선택(?:돼|되어|된)\s*있는\s*거\s*)풀어\s*줘", re.I)
_STT_PLAY_TYPO2_RE = re.compile(r"틀어\s*져(?=\s*[.!?]*$)", re.I)


def _normalize_voice_stt(text: str) -> str:
    s = fast_actions.normalize_github_stt(text)
    s = _TV_STT_TYPO_RE.sub(lambda m: (" " if m.group(0).startswith(" ") else "") + "TV", s)
    s = _YT_STT_TYPO_RE.sub("유튜브", s)
    s = _HALFCLUB_STT_TYPO_RE.sub("하프클럽", s)
    s = _DOIT_STT_TYPO_RE.sub("지금 바로 하라고", s.strip())
    s = _STT_PLAY_TYPO_RE.sub(r"\1틀어줘", s)
    s = _STT_PLAY_TYPO2_RE.sub("틀어줘", s)
    return s


_FAKE_EXEC_RE = re.compile(r"\[Executed\s*:", re.I)
_HOLLOW_PROMISE_TURN0_RE = re.compile(
    r"(?:잠시만요|잠깐만요|해드릴게요|해드리겠습니다|추려드릴게요|보여드릴게요|보여드리겠습니다|"
    r"찾아드릴게요|찾아볼게요|찍어드릴게요|돌아가게\s*해드릴게요|진행할게요|진행하겠습니다|"
    r"확인해\s*볼게요|좁혀보는\s*중|들어가\s*찾아드릴게요|앞으로는\s*.*(?:열어|열고|찾고|보여))"
)
_HOLLOW_MIDTURN_RE = re.compile(
    r"(?:바로\s*(?:바로잡아서|다시\s*확인|확인해|진행해|담아|열어|수정해|좁혀|추려)|"
    r"곧바로\s*(?:확인|진행|담아|열어|수정)|"
    r"지금\s*바로\s*(?:확인해|진행해|담아|열어|수정해|바로잡)|"
    r"다시\s*(?:좁혀서|들어가서|검색해서|확인해서)\s*.{0,32}(?:보여드릴게요|보여드리겠습니다|찾아드릴게요|골라\s*드릴게요)|"
    r"(?:골라|찾아서|추려서)\s*보여드릴게요|"
    r"좁혀보는\s*중입니다|들어가\s*찾아드릴게요|다시\s*찍어드릴게요)"
)
_OPTIONAL_OFFER_PREFIX_RE = re.compile(r"(?:원하시면|필요하시면|말씀해\s*주시면|원하실\s*때|다음엔|이어서\s*원하시면|더\s*보고\s*싶으시면|궁금하시면)")
_CART_ADD_CLAIM_RE = re.compile(
    r"(?:장바구니에?\s*(?:정상적으로\s*)?(?:담았|넣었|추가했)|"
    r"(?:^|[\s.!?,])(?:네,?\s*)?(?:담았습니다|담았어요|넣었습니다|넣었어요))"
)
_ANNOT_CLAIM_RE = re.compile(
    r"(?:색연필\s*동그라미.{0,12}(?:표시|그려)|동그라미로\s*(?:표시|체크)|"
    r"화면에\s*(?:동그라미|색연필|표시해\s*뒀|표시했)|"
    r"1번\s*\(\s*(?:빨간|파란|초록|주황|노란|보라)색\s*\).{0,60}2번\s*\(\s*(?:빨간|파란|초록|주황|노란|보라)색\s*\))"
)


_HALF_FINISHED_DEFER_RE = re.compile(
    r"(?:원하시면|필요하시면).{0,25}(?:제가\s*바로|바로).{0,45}(?:골라서|추려서|할인\s*큰\s*순).{0,25}(?:추려드릴게요|골라드릴게요|보여드릴게요|찾아드릴게요)"
)


def _check_unverified_reply(
    final_answer: str,
    turn_actions: list[dict[str, Any]],
    turn: int,
    step_num: int,
    retries_used: int,
) -> Optional[str]:
    """Detect fake '[Executed:]', hollow promises, or unverified 'added to cart' claims so the agent repairs them before replying."""
    if retries_used >= 2:
        return None
    ans = (final_answer or "").strip()
    if not ans:
        return None

    if _FAKE_EXEC_RE.search(ans):
        return (
            "VERIFICATION FAILED: NEVER write '[Executed: ...]' in your reply text — that is a system log, not real execution! "
            "Actually invoke the required tool call RIGHT NOW and reply naturally with the verified result."
        )

    if turn == 0 and step_num == 0:
        m = _HOLLOW_PROMISE_TURN0_RE.search(ans)
        if m:
            prefix = ans[: m.start()]
            if not _OPTIONAL_OFFER_PREFIX_RE.search(prefix[-40:]):
                return "Do NOT just say '잠시만요' or promise to act later ('보여드릴게요/추려드릴게요/앞으로는') — actually invoke the required tool RIGHT NOW!"

    if turn >= 1:
        m = _HOLLOW_MIDTURN_RE.search(ans)
        if m:
            last_sent = re.split(r"[.!?\n]", ans[: m.start()])[-1]
            if not _OPTIONAL_OFFER_PREFIX_RE.search(last_sent):
                return (
                    "Do NOT stop with a promise like '바로 바로잡아서 확인해드릴게요'! "
                    "Execute the corrective tool call RIGHT NOW and report the actual verified result."
                )
        if _HALF_FINISHED_DEFER_RE.search(ans):
            did_annotate = any(
                bool(a.get("ok", True))
                and str(a.get("tool") or "") == "chrome_control"
                and "annotate:" in str(a.get("summary") or "").lower()
                for a in turn_actions
            )
            if not did_annotate:
                return (
                    "DO NOT STOP HALFWAY asking '원하시면 제가 바로 골라서 추려드릴게요'! "
                    "The user ALREADY asked you to find & pick the best discounted items. "
                    "Finish it RIGHT NOW in this turn: pick the top 2-3 real products from the current search results, "
                    "call `chrome_control(action='annotate', annotations=[...], duration_ms=0)` to circle them on screen, "
                    "and report the concrete product names & prices!"
                )

    if _CART_ADD_CLAIM_RE.search(ans):
        actually_added = any(
            bool(a.get("ok", True))
            and str(a.get("tool") or "") == "chrome_control"
            and (
                bool(a.get("cart_confirmed"))
                or any(
                    k in (str(a.get("summary") or "") + " " + str(a.get("entity") or "")).lower()
                    for k in ("장바구니 담기", "장바구니담기", "add to cart")
                )
            )
            for a in turn_actions
        )
        if not actually_added:
            return (
                "VERIFICATION FAILED: You claimed '담았습니다/장바구니에 담았어요', "
                "but you did NOT click '장바구니 담기' in this turn! "
                "Immediately open the product page, click '장바구니 담기', verify cart confirmation, "
                "or honestly report what is actually in the cart."
            )

    if _ANNOT_CLAIM_RE.search(ans):
        actually_annotated = any(
            bool(a.get("ok", True))
            and str(a.get("tool") or "") == "chrome_control"
            and "annotate:" in str(a.get("summary") or "").lower()
            for a in turn_actions
        )
        if not actually_annotated:
            return (
                "VERIFICATION FAILED: You described colored-pencil circles/marks on screen, "
                "but you did NOT call `chrome_control(action='annotate', ...)` in this turn! "
                "Immediately call `chrome_control(action='annotate', annotations=[...], duration_ms=0)` on the live page's product `[ref]`s RIGHT NOW."
            )

    return None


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
    max_turns: int = 18,
) -> tuple[bool, str]:
    """Run a streaming Skydive Turbo turn via direct OpenAI API.
    Returns (ok, final_text_or_error). Raises RuntimeError on API/quota failure so caller can fallback."""
    api_key = realtime_voice.load_openai_api_key()
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY missing")

    t_start = time.perf_counter()
    state_name = "guiding" if mode == "guide" else "running"
    desktop_ctx = fast_actions.capture_desktop_context()

    mem = context_memory.get_memory()
    effective_user = prompt_override or _normalize_voice_stt(user_text)
    tools = [] if prompt_override else _build_tools(mode)

    need_screen = (not prompt_override) and mem.should_auto_capture_pc_screen(effective_user, mode=mode)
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
        {"role": "system", "content": _system_prompt(mode, desktop_ctx, steer_from=steer_from)}
    ]
    if not prompt_override:
        messages.extend(mem.build_history_messages(fallback_history=history, max_turns=10, max_chars=4500))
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
    turn_actions: list[dict[str, Any]] = []
    guard_retries = 0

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
                        if resp.status_code in (400, 404, 429, 500, 502, 503, 529) and m_name != model_candidates[-1]:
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

        # If no tool calls -> guard against hollow promises & unverified completion claims!
        if not tool_calls_acc:
            final_answer = text_buf.strip()
            guard_msg = (
                _check_unverified_reply(final_answer, turn_actions, turn, step_num, guard_retries)
                if tools
                else None
            )
            if guard_msg:
                guard_retries += 1
                if streamed_any and on_stream:
                    on_stream("")
                messages.append({"role": "assistant", "content": final_answer})
                messages.append({"role": "user", "content": guard_msg})
                continue
            elapsed = time.perf_counter() - t_start
            if not streamed_any and final_answer:
                on_log("ai", final_answer)
            out_txt = final_answer or f"완료 ({elapsed:.1f}s)"
            if not prompt_override:
                any_err = any(not bool(a.get("ok", True)) for a in turn_actions)
                mem.record_turn(effective_user, out_txt, turn_actions, had_error=any_err)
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
            act_rec = context_memory.summarize_tool_execution(fn_name, fn_args, res_text)
            turn_actions.append(act_rec)
            mem.apply_action(act_rec)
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
