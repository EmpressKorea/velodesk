"""VeloDesk Owner Chrome Live Controller (CDP 127.0.0.1:9222 + Real Visible Mouse & DOM).

Ensures VeloDesk ALWAYS uses the owner's real Chrome (debug profile on port 9222 with saved
logins/cookies/shipping info) instead of launching a blank non-debug Chrome window, and provides
fast, visual, click-by-click interactive web control (open, search, sort, click products, add to
cart, navigate to checkout) right in front of the user's eyes.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

import websocket

import win_native

CDP_HOST = "127.0.0.1"
CDP_PORT = 9222
CDP_BASE = f"http://{CDP_HOST}:{CDP_PORT}"
CREATE_NO_WINDOW = 0x08000000

_LOCK = threading.Lock()
_ACTIVE_TAB_ID: str = ""
_CACHED_CHROME_CMD: Optional[tuple[str, list[str]]] = None
_LAST_CURSOR_XY: tuple[float, float] = (640.0, 360.0)
_LAST_ANNOTATED: list[dict[str, Any]] = []
_ANNOTATED_FILE = win_native.data_dir() / "chrome-annotated-items.json"

_COLOR_KO = {
    "red": "빨간색", "rose": "빨간색",
    "blue": "파란색", "cyan": "하늘색", "sky": "하늘색",
    "amber": "주황/노란색", "gold": "주황/노란색",
    "green": "초록색", "emerald": "초록색",
    "violet": "보라색",
}


def _save_annotated(items: list[dict[str, Any]]) -> None:
    try:
        _ANNOTATED_FILE.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def get_annotated_items(tab_id: str = "") -> list[dict[str, Any]]:
    """Return the currently circled colored-pencil items (#1, #2, #3...) so '두 번째 거 담아줘' resolves instantly."""
    with _LOCK:
        items = list(_LAST_ANNOTATED)
    if not items and _ANNOTATED_FILE.exists():
        try:
            loaded = json.loads(_ANNOTATED_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                items = loaded
                with _LOCK:
                    _LAST_ANNOTATED.clear()
                    _LAST_ANNOTATED.extend(items)
        except Exception:
            items = []
    now_t = time.time()
    items = [it for it in items if not (float(it.get("expires_at") or 0) > 0 and now_t > float(it.get("expires_at") or 0))]
    if tab_id:
        return [it for it in items if it.get("tab_id") == tab_id]
    return items


def is_annotation_visible(tab_id: str = "") -> bool:
    """Fast check (~15ms) whether `#velodesk-annot-layer` is ACTUALLY rendered on the active Chrome tab."""
    try:
        pg = _resolve_page(tab_id)
        if not pg or not pg.get("ws"):
            return False
        with _CDPSession(pg["ws"], timeout=2.0) as cdp:
            return bool(cdp.eval_js("Boolean(document.getElementById('velodesk-annot-layer'))", timeout=1.5))
    except Exception:
        return False

# Final irreversible charge URLs + button labels (allow reaching checkout screen, pause right before final charge!)
_CHECKOUT_URL_RE = re.compile(
    r"(?:checkout|order[_-]?sheet|ordersheet|payment|pay\.coupang|order\.coupang|billing|purchase/confirm)",
    re.I,
)
_FINAL_PAY_BTN_RE = re.compile(
    r"(?:최종\s*결제|결제\s*완료|결제하기|원\s*결제|지금\s*결제|place\s*order|pay\s*now|complete\s*purchase|confirm\s*payment)",
    re.I,
)


def _http_json(path: str, timeout: float = 2.0) -> Any:
    url = f"{CDP_BASE}{path}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}


def _http_get_text(path: str, timeout: float = 2.0) -> str:
    url = f"{CDP_BASE}{path}"
    req = urllib.request.Request(url)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def is_cdp_ready(timeout: float = 0.8) -> bool:
    try:
        v = _http_json("/json/version", timeout=timeout)
        return isinstance(v, dict) and bool(v.get("webSocketDebuggerUrl"))
    except Exception:
        return False


def _detect_owner_chrome_cmd() -> tuple[str, list[str]]:
    """Detect the owner's real debug Chrome shortcut (taskbar/desktop) or standard debug profile."""
    global _CACHED_CHROME_CMD
    if _CACHED_CHROME_CMD is not None:
        return _CACHED_CHROME_CMD

    default_exe = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    if not Path(default_exe).exists():
        alt = r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"
        if Path(alt).exists():
            default_exe = alt

    # 1. Inspect pinned Taskbar & Desktop Chrome shortcuts to match owner's exact profile/flags
    ps = (
        "$ws = New-Object -ComObject WScript.Shell; "
        "$paths = @("
        "  (Join-Path $env:APPDATA 'Microsoft\\Internet Explorer\\Quick Launch\\User Pinned\\TaskBar'),"
        "  (Join-Path $env:USERPROFILE 'Desktop')"
        "); "
        "$out = @(); "
        "foreach ($d in $paths) { "
        "  if (Test-Path $d) { "
        "    Get-ChildItem $d -Filter '*Chrome*.lnk' -ErrorAction SilentlyContinue | ForEach-Object { "
        "      $s = $ws.CreateShortcut($_.FullName); "
        "      $out += @{ target=$s.TargetPath; args=$s.Arguments } "
        "    } "
        "  } "
        "} "
        "$out | ConvertTo-Json -Compress"
    )
    try:
        p = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=4,
            creationflags=CREATE_NO_WINDOW,
        )
        raw = (p.stdout or "").strip()
        if raw:
            items = json.loads(raw)
            if isinstance(items, dict):
                items = [items]
            for it in items:
                tgt = str(it.get("target") or "").strip()
                arg_s = str(it.get("args") or "").strip()
                if tgt and Path(tgt).exists() and "--remote-debugging-port=9222" in arg_s:
                    # Parse Windows-style args preserving quoted values
                    import shlex
                    parsed = shlex.split(arg_s, posix=False)
                    cleaned = [a.strip('"') if not a.startswith("--") else a for a in parsed]
                    # Normalize --user-data-dir="C:\..." -> --user-data-dir=C:\...
                    norm_args: list[str] = []
                    for a in cleaned:
                        if a.startswith("--user-data-dir="):
                            val = a.split("=", 1)[1].strip('"')
                            norm_args.append(f"--user-data-dir={val}")
                        elif not a.startswith("--source-shortcut-location"):
                            norm_args.append(a)
                    _CACHED_CHROME_CMD = (tgt, norm_args)
                    return _CACHED_CHROME_CMD
    except Exception:
        pass

    # 2. Fallback: owner's chrome-debug-profile on port 9222
    profile_dir = Path.home() / "chrome-debug-profile"
    if not profile_dir.exists():
        profile_dir = win_native.data_dir() / "chrome-debug-profile"
        profile_dir.mkdir(parents=True, exist_ok=True)
    args = [
        f"--remote-debugging-port={CDP_PORT}",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    _CACHED_CHROME_CMD = (default_exe, args)
    return _CACHED_CHROME_CMD


def list_pages() -> list[dict[str, Any]]:
    """Return open normal page tabs in the owner's debug Chrome in MRU order."""
    try:
        items = _http_json("/json/list", timeout=2.5)
    except Exception:
        return []
    if not isinstance(items, list):
        return []
    out: list[dict[str, Any]] = []
    for t in items:
        if t.get("type") != "page":
            continue
        url = str(t.get("url") or "")
        if url.startswith(("devtools://", "chrome-extension://", "chrome-untrusted://")):
            continue
        if not t.get("webSocketDebuggerUrl"):
            continue
        out.append({
            "id": str(t.get("id") or ""),
            "title": str(t.get("title") or ""),
            "url": url,
            "ws": str(t.get("webSocketDebuggerUrl") or ""),
        })
    return out


def focus_owner_chrome(title_hint: str = "") -> bool:
    """Bring the owner's debug Chrome window (matching active tab title) to foreground."""
    try:
        wins = win_native.list_windows_fast(max_windows=24)
        chrome_wins = [w for w in wins if "chrome" in str(w.get("process") or "").lower()]
        if not chrome_wins:
            return False

        target_win = None
        if title_hint:
            hint_l = title_hint[:32].lower()
            target_win = next((w for w in chrome_wins if hint_l in str(w.get("title") or "").lower()), None)
        if not target_win:
            pages = list_pages()
            for pg in pages[:5]:
                t = str(pg.get("title") or "").strip()
                if t and len(t) >= 3:
                    tl = t[:28].lower()
                    target_win = next((w for w in chrome_wins if tl in str(w.get("title") or "").lower()), None)
                    if target_win:
                        break
        if not target_win:
            # Prefer a non-blank Chrome window over an accidental "새 탭 - Chrome"
            target_win = next(
                (w for w in chrome_wins if not str(w.get("title") or "").startswith(("새 탭", "New Tab"))),
                chrome_wins[0],
            )

        hwnd = int(target_win.get("hwnd") or 0)
        if hwnd:
            import ctypes
            import ctypes.wintypes as wt
            u32 = ctypes.windll.user32
            if u32.IsIconic(wt.HWND(hwnd)):
                u32.ShowWindow(wt.HWND(hwnd), 9)  # SW_RESTORE
            win_native.force_foreground(hwnd)
            return True
    except Exception:
        pass
    return False


def ensure_chrome_running(focus: bool = True, url: str = "") -> dict[str, Any]:
    """Ensure the owner's real debug Chrome (port 9222) is running and focused.
    Optionally open `url` inside THAT Chrome (never spawning a separate blank default-profile Chrome!)."""
    global _ACTIVE_TAB_ID
    already = is_cdp_ready(timeout=0.7)
    launched = False
    if not already:
        exe, args = _detect_owner_chrome_cmd()
        cmd = [exe, *args]
        if url:
            cmd.append(url)
        try:
            subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=0x00000008,  # DETACHED_PROCESS (keep GUI window visible!)
            )
            launched = True
        except Exception as e:
            return {"ok": False, "error": f"Chrome 실행 실패: {e}"}

        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if is_cdp_ready(timeout=0.5):
                break
            time.sleep(0.25)
        if not is_cdp_ready(timeout=0.8):
            return {"ok": False, "error": "디버그 모드 Chrome(9222) 응답 대기 시간 초과"}

    pages = list_pages()
    opened_tab: Optional[dict[str, Any]] = None

    if url and not launched:
        full_url = url if url.startswith(("http://", "https://", "about:", "chrome://")) else f"https://{url}"
        want_host = urllib.parse.urlparse(full_url).netloc.lower().removeprefix("www.")
        reuse_tab = next(
            (p for p in pages if want_host and want_host in urllib.parse.urlparse(p.get("url") or "").netloc.lower()),
            None,
        )
        if reuse_tab:
            opened_tab = reuse_tab
            with _LOCK:
                _ACTIVE_TAB_ID = reuse_tab["id"]
            try:
                _http_get_text(f"/json/activate/{reuse_tab['id']}", timeout=2.0)
            except Exception:
                pass
            # Only navigate if caller passed a deeper path or different URL than current host root
            if full_url.rstrip("/") != (reuse_tab.get("url") or "").rstrip("/") and (
                urllib.parse.urlparse(full_url).path not in ("", "/")
            ):
                _cdp_navigate(reuse_tab, full_url)
        else:
            try:
                enc = urllib.parse.quote(full_url, safe=":/?&=%#-._~")
                req = urllib.request.Request(f"{CDP_BASE}/json/new?{enc}", method="PUT")
                with urllib.request.urlopen(req, timeout=4.0) as resp:
                    tab_obj = json.loads(resp.read().decode("utf-8", errors="replace"))
                tid = str(tab_obj.get("id") or "")
                if tid:
                    with _LOCK:
                        _ACTIVE_TAB_ID = tid
                    try:
                        _http_get_text(f"/json/activate/{tid}", timeout=2.0)
                    except Exception:
                        pass
                    opened_tab = {
                        "id": tid,
                        "title": str(tab_obj.get("title") or ""),
                        "url": full_url,
                        "ws": str(tab_obj.get("webSocketDebuggerUrl") or ""),
                    }
            except Exception:
                if pages:
                    opened_tab = pages[0]
                    _cdp_navigate(opened_tab, full_url)
    elif pages:
        with _LOCK:
            cur = next((p for p in pages if p["id"] == _ACTIVE_TAB_ID), None) or pages[0]
            _ACTIVE_TAB_ID = cur["id"]
        opened_tab = cur

    if focus:
        hint = (opened_tab or {}).get("title") or ""
        focus_owner_chrome(hint)

    return {
        "ok": True,
        "cdp_port": CDP_PORT,
        "launched": launched,
        "active_tab": {
            "id": opened_tab["id"],
            "title": opened_tab["title"],
            "url": opened_tab["url"],
        } if opened_tab else None,
        "tab_count": len(list_pages()),
    }


def _resolve_page(tab_id: str = "") -> Optional[dict[str, Any]]:
    global _ACTIVE_TAB_ID
    pages = list_pages()
    if not pages:
        return None
    if tab_id:
        hit = next((p for p in pages if p["id"] == tab_id), None)
        if hit:
            with _LOCK:
                _ACTIVE_TAB_ID = hit["id"]
            return hit
    with _LOCK:
        cur_id = _ACTIVE_TAB_ID
    if cur_id:
        hit = next((p for p in pages if p["id"] == cur_id), None)
        if hit:
            return hit
    with _LOCK:
        _ACTIVE_TAB_ID = pages[0]["id"]
    return pages[0]


class _CDPSession:
    """Short-lived synchronous CDP WebSocket client for one page operation."""

    def __init__(self, ws_url: str, timeout: float = 12.0) -> None:
        self._ws = websocket.create_connection(ws_url, timeout=timeout, suppress_origin=True)
        self._id = 0

    def close(self) -> None:
        try:
            self._ws.close()
        except Exception:
            pass

    def __enter__(self) -> "_CDPSession":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def call(self, method: str, params: Optional[dict[str, Any]] = None, timeout: float = 12.0) -> dict[str, Any]:
        self._id += 1
        req_id = self._id
        self._ws.settimeout(timeout)
        self._ws.send(json.dumps({"id": req_id, "method": method, "params": params or {}}))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            raw = self._ws.recv()
            if not raw:
                break
            msg = json.loads(raw)
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method}: {msg['error']}")
                return msg.get("result") or {}
        raise TimeoutError(f"CDP {method} timeout")

    def eval_js(self, expression: str, await_promise: bool = False, timeout: float = 10.0) -> Any:
        res = self.call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": await_promise,
            },
            timeout=timeout,
        )
        if "exceptionDetails" in res:
            desc = (res["exceptionDetails"].get("exception") or {}).get("description") or str(res["exceptionDetails"])
            raise RuntimeError(f"JS error: {desc[:240]}")
        return (res.get("result") or {}).get("value")


def _cdp_navigate(page: dict[str, Any], url: str) -> None:
    with _CDPSession(page["ws"], timeout=15.0) as cdp:
        cdp.call("Page.enable")
        cdp.call("Page.navigate", {"url": url})


def _wait_page_ready(page: dict[str, Any], max_wait_s: float = 5.5) -> None:
    deadline = time.monotonic() + max_wait_s
    time.sleep(0.45)
    while time.monotonic() < deadline:
        try:
            with _CDPSession(page["ws"], timeout=3.0) as cdp:
                st = cdp.eval_js(
                    """(() => {
                        if (document.readyState !== 'complete') return 'loading';
                        if (location.pathname.includes('/vp/products/')) {
                            const hasBuy = !!document.querySelector('button.prod-cart-btn, button.prod-buy-btn, [class*="prod-cart-btn"]');
                            return hasBuy ? 'complete' : 'hydrating';
                        }
                        return 'complete';
                    })()""",
                    timeout=2.5,
                )
                if st == "complete":
                    time.sleep(0.25)
                    return
        except Exception:
            pass
        time.sleep(0.25)


def _capture_tab_screenshot(page: dict[str, Any], on_screenshot: Optional[Callable[[str], None]] = None) -> Optional[str]:
    if not on_screenshot:
        return None
    try:
        with _CDPSession(page["ws"], timeout=6.0) as cdp:
            res = cdp.call("Page.captureScreenshot", {"format": "jpeg", "quality": 72}, timeout=5.0)
            b64 = res.get("data")
            if b64:
                shot_file = win_native.data_dir() / "desk-preview.jpg"
                shot_file.write_bytes(base64.b64decode(b64))
                on_screenshot(str(shot_file))
                return str(shot_file)
    except Exception:
        pass
    return None


def _dispatch_visible_mouse_click(cdp: _CDPSession, x: float, y: float, label: str = "") -> None:
    """Draw a brief glowing click ripple on the page AND send real smooth trusted mouse events."""
    global _LAST_CURSOR_XY
    # 1. Smooth visual cursor highlight inside the webpage so the user clearly sees every click!
    safe_lbl = json.dumps(label[:36])
    fx_js = f"""(() => {{
        const old = document.getElementById('velodesk-click-fx');
        if (old) old.remove();
        const wrap = document.createElement('div');
        wrap.id = 'velodesk-click-fx';
        wrap.style.cssText = 'position:fixed;left:{x:.1f}px;top:{y:.1f}px;z-index:2147483647;pointer-events:none;transform:translate(-50%,-50%);';
        const ring = document.createElement('div');
        ring.style.cssText = 'width:34px;height:34px;border-radius:50%;border:3px solid #38bdf8;background:rgba(56,189,248,0.22);box-shadow:0 0 18px rgba(56,189,248,0.85);transition:all 0.55s ease-out;';
        wrap.appendChild(ring);
        const lblText = {safe_lbl};
        if (lblText) {{
            const tag = document.createElement('div');
            tag.textContent = 'VeloDesk · ' + lblText;
            tag.style.cssText = 'position:absolute;left:22px;top:-14px;white-space:nowrap;background:rgba(15,23,42,0.92);color:#e0f2fe;font:600 12px/1.3 "Malgun Gothic",sans-serif;padding:4px 9px;border-radius:999px;border:1px solid rgba(56,189,248,0.6);box-shadow:0 4px 12px rgba(0,0,0,0.35);';
            wrap.appendChild(tag);
        }}
        document.documentElement.appendChild(wrap);
        requestAnimationFrame(() => {{ ring.style.transform = 'scale(1.55)'; ring.style.opacity = '0.2'; }});
        setTimeout(() => {{ try {{ wrap.remove(); }} catch(e) {{}} }}, 850);
    }})()"""
    try:
        cdp.eval_js(fx_js, timeout=2.0)
    except Exception:
        pass

    # 2. Smooth multi-step mouseMoved -> mousePressed -> mouseReleased (100% isTrusted: true)
    sx, sy = _LAST_CURSOR_XY
    steps = 5
    for i in range(1, steps + 1):
        t = i / float(steps)
        mx = sx + (x - sx) * t
        my = sy + (y - sy) * t
        cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": mx, "y": my, "button": "none"})
        time.sleep(0.018)
    _LAST_CURSOR_XY = (x, y)
    cdp.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
    time.sleep(0.045)
    cdp.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})


_SNAPSHOT_JS = r"""(() => {
    const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
    const isVis = (el) => {
        if (!el || el.nodeType !== 1) return false;
        const st = getComputedStyle(el);
        if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity) === 0) return false;
        const r = el.getBoundingClientRect();
        return r.width >= 6 && r.height >= 6;
    };

    // Clear old refs
    document.querySelectorAll('[data-vd-ref]').forEach(e => e.removeAttribute('data-vd-ref'));

    let nextId = 1;
    const elements = [];
    const seenEl = new Set();

    const addEl = (el, kind, label, extra = {}) => {
        if (!el || seenEl.has(el) || elements.length >= 110) return null;
        if (!isVis(el)) return null;
        const r = el.getBoundingClientRect();
        const id = nextId++;
        el.setAttribute('data-vd-ref', String(id));
        seenEl.add(el);
        const item = {
            ref: id,
            kind,
            text: clean(label).slice(0, 120),
            in_view: r.bottom > 0 && r.top < window.innerHeight,
            ...extra,
        };
        elements.push(item);
        return item;
    };

    // 0. Highest priority: primary shopping/checkout/action <button> elements first!
    const primaryBtnRe = /장바구니\s*담기|장바구니\s*바로가기|장바구니\s*가기|장바구니\s*보기|바로구매|구매하기|주문하기|결제하기|원\s*결제|add\s*to\s*cart|buy\s*now|checkout|place\s*order|pay\s*now/i;
    for (const el of document.querySelectorAll('button, [role="button"], input[type="submit"], a[class*="buy"], a[class*="cart"], a[href*="cartView"], #paymentBtn, [class*="paymentBtn"]')) {
        if (!isVis(el)) continue;
        const txt = clean(el.innerText || el.getAttribute('aria-label') || el.value || '');
        if (txt && txt.length <= 45 && primaryBtnRe.test(txt)) {
            addEl(el, 'button', txt, { primary: true });
        }
    }

    // 1. Search & text inputs first (highest priority!)
    const inputs = [...document.querySelectorAll('input:not([type="hidden"]), textarea, select')];
    for (const el of inputs) {
        const type = (el.getAttribute('type') || el.tagName).toLowerCase();
        if (!isVis(el)) continue;
        const lbl = el.getAttribute('placeholder') || el.getAttribute('aria-label') || el.getAttribute('title') || el.getAttribute('name') || el.id || type;
        const extra = { input_type: type };
        if (el.value) extra.value = String(el.value).slice(0, 50);
        if (type === 'radio' || type === 'checkbox') {
            extra.checked = !!el.checked;
            const lab = el.id ? document.querySelector(`label[for="${CSS.escape(el.id)}"]`) : el.closest('label');
            const labTxt = lab ? clean(lab.innerText) : lbl;
            addEl(lab && isVis(lab) ? lab : el, type, labTxt || lbl, extra);
        } else {
            addEl(el, 'input', lbl, extra);
        }
    }

    // 2. High-priority action buttons (cart, buy, checkout, search, sort, options, login)
    const prioRe = /장바구니|바로구매|구매하기|결제|주문|검색|낮은가격|높은가격|판매량|최신|로켓|무료배송|쿠팡랭킹|옵션|용량|1TB|수량|다음|확인|로그인|cart|buy|checkout|search|sort|order|add/i;
    const clickables = [...document.querySelectorAll('button, [role="button"], input[type="submit"], a[href], label[for]')];
    for (const el of clickables) {
        if (!isVis(el)) continue;
        const txt = clean(el.innerText || el.getAttribute('aria-label') || el.getAttribute('title') || el.value || '');
        if (!txt || txt.length > 90) continue;
        if (prioRe.test(txt)) {
            const href = el.tagName === 'A' ? (el.getAttribute('href') || '').slice(0, 80) : undefined;
            addEl(el, el.tagName === 'A' ? 'link' : 'button', txt, href ? { href } : {});
        }
    }

    // 3. E-commerce product listings (Coupang / Naver Shopping / Danawa / Amazon / Gmarket / 11st / Musinsa / Halfclub / SPA malls)
    const extractPrice = (txt) => {
        const cleaned = txt
            .replace(/최대\s*[\d,]+\s*원\s*적립/g, '')
            .replace(/배송비?\s*[\d,]+\s*원/g, '')
            .replace(/[\d,]+\s*원\s*(?:매장직배송|일반배송|조건부|택배)/g, '');
        const explicit = cleaned.match(/(?:판매가격|할인가|최종혜택가|쿠폰적용가)\s*([\d,]{3,9})\s*원/);
        if (explicit) return explicit[1] + '원';
        const matches = [...cleaned.matchAll(/([\d,]{3,9})\s*원/g)].map(m => m[1]);
        const major = matches.filter(p => parseInt(p.replace(/,/g, ''), 10) >= 5000);
        if (major.length) return major[major.length - 1] + '원';
        return matches.length ? (matches[matches.length - 1] + '원') : '';
    };
    const products = [];
    const prodLinks = [...document.querySelectorAll(
        'a[href*="/vp/products/"], a[href*="/products/"], a[href*="/dp/"], a[href*="pcode="], a[href*="goodscode="], a[href*="nvMid="], a[class*="product"], a[class*="Product"], li.search-product a, .prod_main_info a.click_log_product_standard_title_'
    )];
    const seenHref = new Set();
    for (const a of prodLinks) {
        if (products.length >= 16) break;
        const href = a.getAttribute('href') || '';
        if (!href || href.includes('recently_viewed') || seenHref.has(href)) continue;
        const card = a.closest('li, [class*="ProductUnit"], [class*="product-card"], article') || a;
        if (!isVis(a)) continue;
        const txt = clean(card.innerText || a.innerText || '');
        if (txt.length < 10) continue;
        seenHref.add(href);
        const added = addEl(a, 'product', txt.slice(0, 140), { href: href.slice(0, 90) });
        if (added) {
            const isAd = /광고/.test(txt);
            const isRocket = /로켓/.test(txt);
            products.push({
                ref: added.ref,
                text: txt.slice(0, 95),
                price: extractPrice(txt),
                rocket: isRocket,
                ad: isAd,
            });
        }
    }
    // 3b. Vue/React SPA product cards without <a> tags (e.g. Halfclub div.product, card-click handlers)
    if (products.length < 4) {
        const cardSel = 'div.product, [class*="product-card"], [class*="product_card"], [class*="ProductCard"], [class*="goods-item"], [class*="item-card"], [class*="GoodsItem"], li[class*="product"]';
        const cardEls = [...document.querySelectorAll(cardSel)];
        const seenCards = new Set();
        for (const el of cardEls) {
            if (products.length >= 16) break;
            if (!isVis(el) || seenEl.has(el)) continue;
            // Skip outer wrapper if it contains a nested matching card
            if (el.querySelector(cardSel)) continue;
            let insideSeen = false;
            for (const sc of seenCards) {
                if (sc.contains(el) || el.contains(sc)) { insideSeen = true; break; }
            }
            if (insideSeen) continue;
            const r = el.getBoundingClientRect();
            if (r.width < 130 || r.width > 540 || r.height < 150 || r.height > 760) continue;
            const txt = clean(el.innerText || '');
            if (txt.length < 12 || txt.length > 450) continue;
            const pr = extractPrice(txt);
            if (!pr && !/\$[\d,.]+/.test(txt)) continue;
            seenCards.add(el);
            const added = addEl(el, 'product', txt.slice(0, 140));
            if (added) {
                products.push({
                    ref: added.ref,
                    text: txt.slice(0, 95),
                    price: pr,
                    rocket: /로켓/.test(txt),
                    ad: /광고/.test(txt),
                });
            }
        }
    }

    // 4. Other visible buttons & prominent links in viewport
    for (const el of clickables) {
        if (elements.length >= 90) break;
        if (seenEl.has(el) || !isVis(el)) continue;
        const r = el.getBoundingClientRect();
        if (r.bottom < 0 || r.top > window.innerHeight + 300) continue;
        const txt = clean(el.innerText || el.getAttribute('aria-label') || el.getAttribute('title') || '');
        if (!txt || txt.length < 2 || txt.length > 50) continue;
        addEl(el, el.tagName === 'A' ? 'link' : 'button', txt);
    }

    // Compact page text summary
    const bodyText = clean(document.body ? document.body.innerText : '').slice(0, 500);

    return JSON.stringify({
        url: location.href,
        title: document.title,
        scroll_y: Math.round(window.scrollY),
        viewport_h: window.innerHeight,
        page_h: document.documentElement ? document.documentElement.scrollHeight : 0,
        products,
        elements: elements.filter(e => e.kind !== 'product').slice(0, 28),
        text_preview: bodyText,
    });
})()"""


_HTTP_ERROR_TITLE_RE = re.compile(
    r"^(?:301\s+moved\s+permanently|302\s+found|400\s+bad\s+request|403\s+forbidden|"
    r"404\s+not\s+found|500\s+internal\s+server\s+error|502\s+bad\s+gateway|"
    r"503\s+service\s+unavailable|access\s+denied|error\s+404|페이지를\s*찾을\s*수\s*없)",
    re.I,
)
_COUPANG_BAD_CART_RE = re.compile(
    r"^https?://(?:www\.|m\.)?coupang\.com/(?:vp/cart(?:/view)?|cart(?:/view)?)/?(?:\?.*)?$",
    re.I,
)


def _normalize_known_url(url: str) -> str:
    """Normalize commonly guessed broken e-commerce URLs (e.g. Coupang cart -> cartView.pang)."""
    u = (url or "").strip()
    if not u:
        return u
    if _COUPANG_BAD_CART_RE.match(u):
        return "https://cart.coupang.com/cartView.pang"
    return u


def _detect_http_error_page(title: str, body_text: str = "") -> str:
    """Return error description if the loaded page is an HTTP redirect/error stub (301/403/404/5xx)."""
    t = (title or "").strip()
    if t and _HTTP_ERROR_TITLE_RE.search(t):
        return t
    b = (body_text or "").strip()
    if b and len(b) < 260 and re.search(r"\b(?:301\s+Moved\s+Permanently|404\s+Not\s+Found|403\s+Forbidden|502\s+Bad\s+Gateway)\b", b, re.I):
        return b[:80]
    return ""


def snapshot_page(
    tab_id: str = "",
    on_screenshot: Optional[Callable[[str], None]] = None,
) -> dict[str, Any]:
    """Inspect active Chrome tab: returns URL, title, product cards, interactive `[ref]` controls."""
    ens = ensure_chrome_running(focus=False)
    if not ens.get("ok"):
        return ens
    page = _resolve_page(tab_id)
    if not page:
        return {"ok": False, "error": "열려 있는 Chrome 탭이 없습니다."}
    try:
        with _CDPSession(page["ws"], timeout=10.0) as cdp:
            raw = cdp.eval_js(_SNAPSHOT_JS, timeout=8.0)
            data = json.loads(raw) if isinstance(raw, str) else {}
        _capture_tab_screenshot(page, on_screenshot=on_screenshot)
        out = {"ok": True, "tab_id": page["id"], **data}
        err_stub = _detect_http_error_page(str(out.get("title") or ""), str(out.get("body_text") or ""))
        if err_stub:
            out["ok"] = False
            out["http_error_page"] = True
            out["error"] = f"오류/리다이렉트 페이지가 열렸습니다 ({err_stub}). 올바른 URL이나 페이지 내 버튼으로 이동하세요."
        ann = get_annotated_items(tab_id=page["id"])
        if ann:
            out["annotated_items"] = ann
        return out
    except Exception as e:
        return {"ok": False, "error": f"페이지 스냅샷 실패: {e}"}


def _locate_element_js(ref: Optional[int], text: str, selector: str) -> str:
    """Return JS expression that scrolls target into view and returns its viewport center + metadata."""
    ref_js = json.dumps(str(ref)) if ref is not None else "null"
    txt_js = json.dumps((text or "").strip())
    sel_js = json.dumps((selector or "").strip())
    return f"""(() => {{
        const refId = {ref_js};
        const wantText = {txt_js};
        const wantSel = {sel_js};
        const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim();
        const isVis = (el) => {{
            if (!el || el.nodeType !== 1) return false;
            const st = getComputedStyle(el);
            if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity) === 0) return false;
            const r = el.getBoundingClientRect();
            return r.width >= 4 && r.height >= 4;
        }};
        let el = null;
        if (refId) {{
            el = document.querySelector('[data-vd-ref="' + refId + '"]');
        }}
        if (!el && wantSel) {{
            const all = [...document.querySelectorAll(wantSel)];
            el = all.find(isVis) || all[0] || null;
        }}
        if (!el && wantText) {{
            const low = wantText.toLowerCase();
            const cands = [...document.querySelectorAll('button, a, [role="button"], input, textarea, label, span, div')].filter(isVis);
            // Exact text match first
            el = cands.find(e => clean(e.innerText || e.getAttribute('aria-label') || e.getAttribute('placeholder') || e.value || '').toLowerCase() === low);
            // Then startsWith / contains on interactive elements
            if (!el) {{
                const inter = [...document.querySelectorAll('button, a, [role="button"], input, textarea, label')].filter(isVis);
                el = inter.find(e => clean(e.innerText || e.getAttribute('aria-label') || e.getAttribute('placeholder') || e.value || '').toLowerCase().includes(low));
            }}
        }}
        if (!el) return JSON.stringify({{found: false}});
        el.scrollIntoView({{behavior: 'instant', block: 'center', inline: 'center'}});
        let r = el.getBoundingClientRect();
        // If a fixed top header overlaps the element, nudge scroll down slightly
        if (r.top < 110) {{
            window.scrollBy(0, r.top - 160);
            r = el.getBoundingClientRect();
        }}
        const cx = Math.max(4, Math.min(window.innerWidth - 4, r.left + r.width / 2));
        const cy = Math.max(4, Math.min(window.innerHeight - 4, r.top + r.height / 2));
        const hit = document.elementFromPoint(cx, cy);
        const covered = !!(hit && hit !== el && !el.contains(hit) && !hit.contains(el));
        const label = clean(el.innerText || el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.value || el.tagName).slice(0, 80);
        return JSON.stringify({{
            found: true,
            x: cx,
            y: cy,
            covered,
            tag: el.tagName.toLowerCase(),
            input_type: (el.getAttribute('type') || '').toLowerCase(),
            label,
            href: el.tagName === 'A' ? (el.getAttribute('href') || '') : '',
            url: location.href,
        }});
    }})()"""


_SEARCH_SITE_URLS: dict[str, str] = {
    "coupang": "https://www.coupang.com/np/search?q={q}",
    "쿠팡": "https://www.coupang.com/np/search?q={q}",
    "naver_shopping": "https://search.shopping.naver.com/search/all?query={q}",
    "네이버쇼핑": "https://search.shopping.naver.com/search/all?query={q}",
    "네이버 쇼핑": "https://search.shopping.naver.com/search/all?query={q}",
    "danawa": "https://search.danawa.com/dsearch.php?query={q}",
    "다나와": "https://search.danawa.com/dsearch.php?query={q}",
    "amazon": "https://www.amazon.com/s?k={q}",
    "아마존": "https://www.amazon.com/s?k={q}",
    "aliexpress": "https://www.aliexpress.com/wholesale?SearchText={q}",
    "알리": "https://www.aliexpress.com/wholesale?SearchText={q}",
    "알리익스프레스": "https://www.aliexpress.com/wholesale?SearchText={q}",
    "gmarket": "https://browse.gmarket.co.kr/search?keyword={q}",
    "지마켓": "https://browse.gmarket.co.kr/search?keyword={q}",
    "11st": "https://search.11st.co.kr/Search.tmall?kwd={q}",
    "11번가": "https://search.11st.co.kr/Search.tmall?kwd={q}",
    "musinsa": "https://www.musinsa.com/search/goods?keyword={q}",
    "무신사": "https://www.musinsa.com/search/goods?keyword={q}",
    "ssg": "https://www.ssg.com/search.ssg?target=all&query={q}",
    "쓱닷컴": "https://www.ssg.com/search.ssg?target=all&query={q}",
    "신세계몰": "https://www.ssg.com/search.ssg?target=all&query={q}",
    "lotteon": "https://www.lotteon.com/search/search/search.ecn?render=search&platform=pc&q={q}",
    "롯데온": "https://www.lotteon.com/search/search/search.ecn?render=search&platform=pc&q={q}",
    "oliveyoung": "https://www.oliveyoung.co.kr/store/search/getSearchMain.do?query={q}",
    "올리브영": "https://www.oliveyoung.co.kr/store/search/getSearchMain.do?query={q}",
    "29cm": "https://search.29cm.co.kr/?keyword={q}",
    "wconcept": "https://www.wconcept.co.kr/Search?kwd={q}",
    "더블유컨셉": "https://www.wconcept.co.kr/Search?kwd={q}",
    "kurly": "https://www.kurly.com/search?sword={q}",
    "컬리": "https://www.kurly.com/search?sword={q}",
    "마켓컬리": "https://www.kurly.com/search?sword={q}",
    "todayhouse": "https://ohou.se/search/index?query={q}",
    "오늘의집": "https://ohou.se/search/index?query={q}",
    "boribori": "https://www.boribori.co.kr/search?keyword={q}",
    "보리보리": "https://www.boribori.co.kr/search?keyword={q}",
    "halfclub": "https://www.halfclub.com/search/{q_path}",
    "하프클럽": "https://www.halfclub.com/search/{q_path}",
    "하프": "https://www.halfclub.com/search/{q_path}",
    "kream": "https://kream.co.kr/search?keyword={q}",
    "크림": "https://kream.co.kr/search?keyword={q}",
    "zigzag": "https://zigzag.kr/search?keyword={q}",
    "지그재그": "https://zigzag.kr/search?keyword={q}",
    "google": "https://www.google.com/search?q={q}",
    "구글": "https://www.google.com/search?q={q}",
    "naver": "https://search.naver.com/search.naver?query={q}",
    "네이버": "https://search.naver.com/search.naver?query={q}",
    "youtube": "https://www.youtube.com/results?search_query={q}",
    "유튜브": "https://www.youtube.com/results?search_query={q}",
}


_SITE_HOMEPAGES: dict[str, str] = {}


def _format_search_url(tmpl: str, q: str) -> str:
    if "{q_path}" in tmpl:
        return tmpl.format(q_path=urllib.parse.quote(q, safe=""))
    return tmpl.format(q=urllib.parse.quote_plus(q))


def _resolve_search_target(site: str, query: str, current_url: str = "") -> tuple[str, str, str]:
    """Determine how `action='search'` should execute WITHOUT ever silently hijacking to Coupang!
    Returns (mode, target_or_url, cleaned_query):
      - ('url', full_search_url, clean_q): navigate to known site's search URL
      - ('open_then_type', homepage_url, clean_q): open SPA site homepage (or reuse tab) then type in its search box
      - ('in_page', current_host, clean_q): search INSIDE the currently open website's search box
      - ('error', error_message, clean_q): unknown site -> tell caller to open official site + type
    """
    q = (query or "").strip()
    site_raw = (site or "").strip().lower()

    # If LLM accidentally wrote Google 'site:example.com ...' operator into a site search, extract domain!
    m_site_op = re.search(r"\bsite:([a-z0-9.-]+\.[a-z]{2,})\b", q, re.I)
    if m_site_op:
        dom = m_site_op.group(1).lower().removeprefix("www.")
        q = re.sub(r"\bsite:[a-z0-9.-]+\.[a-z]{2,}\b", "", q, flags=re.I).strip()
        if not site_raw:
            site_raw = dom.split(".")[0]

    # Auto-detect Korean site name embedded inside query when site was omitted (e.g. '하프클럽 남성 패딩')
    if not site_raw:
        for k in ("하프클럽", "halfclub", "무신사", "musinsa", "올리브영", "쓱닷컴", "롯데온", "다나와", "네이버쇼핑", "지마켓", "11번가", "오늘의집", "마켓컬리", "컬리", "크림", "지그재그", "쿠팡"):
            if k in q.lower():
                site_raw = k
                q = re.sub(re.escape(k), "", q, flags=re.I).strip() or q
                break

    cur_host = urllib.parse.urlparse(current_url or "").netloc.lower().removeprefix("www.")
    is_real_page = bool(cur_host) and not cur_host.startswith(("newtab", "extensions")) and "google." not in cur_host

    # 1. Explicit 'current'/'this' OR omitted site while already on a non-blank site -> search INSIDE current site!
    if site_raw in ("", "current", "this", "현재", "여기"):
        if is_real_page:
            cur_base = cur_host.split(".")[0]
            if cur_base in _SEARCH_SITE_URLS:
                return ("url", _format_search_url(_SEARCH_SITE_URLS[cur_base], q), q)
            return ("in_page", cur_host, q)
        return ("url", _format_search_url(_SEARCH_SITE_URLS["coupang"], q), q)

    # 2. SPA sites that require in-page search box
    base_key = site_raw.removeprefix("https://").removeprefix("http://").removeprefix("www.").split("/")[0].split(".")[0]
    for cand in (site_raw, base_key):
        if cand in _SITE_HOMEPAGES:
            hp = _SITE_HOMEPAGES[cand]
            hp_host = urllib.parse.urlparse(hp).netloc.lower().removeprefix("www.")
            if is_real_page and hp_host in cur_host:
                return ("in_page", cur_host, q)
            return ("open_then_type", hp, q)

    # 3. Known registered site template (exact or base domain match)
    for cand in (site_raw, base_key):
        if cand in _SEARCH_SITE_URLS:
            return ("url", _format_search_url(_SEARCH_SITE_URLS[cand], q), q)

    # 4. Unknown site that matches the currently open tab -> search INSIDE that site's own search bar!
    if is_real_page and (base_key in cur_host or cur_host.split(".")[0] in site_raw):
        return ("in_page", cur_host, q)

    # 5. Unknown external site -> NEVER silently hijack to Coupang!
    return (
        "error",
        f"'{site}'는 전용 검색 URL이 등록되어 있지 않습니다. 쿠팡이나 구글로 우회하지 말고, "
        f"먼저 chrome_control(action='open', url='https://www.<도메인>')으로 해당 공식 사이트에 직접 들어간 뒤 "
        f"chrome_control(action='type', value='{q}', submit=True)으로 사이트 내부 검색창에서 검색하세요.",
        q,
    )

_COLOR_ALIASES: dict[str, tuple[str, ...]] = {
    "red": ("red", "rose", "빨강", "빨간", "붉은", "분홍", "핑크"),
    "blue": ("blue", "cyan", "sky", "파랑", "파란", "하늘", "청색"),
    "green": ("green", "emerald", "초록", "녹색", "연두"),
    "amber": ("amber", "gold", "주황", "노랑", "노란", "황금", "오렌지", "골드"),
    "violet": ("violet", "purple", "보라", "자주", "퍼플"),
}


def _match_color_family(raw_color: str, target_color: str) -> bool:
    rc = (raw_color or "").strip().lower()
    tc = (target_color or "").strip().lower()
    if not rc or not tc:
        return False
    if rc == tc or rc in tc or tc in rc:
        return True
    for fam in _COLOR_ALIASES.values():
        if any(k in rc for k in fam) and any(k in tc for k in fam):
            return True
    return False


def execute_chrome_action(
    action: str,
    url: str = "",
    ref: Optional[int] = None,
    pick_rank: Optional[int] = None,
    pick_color: str = "",
    site: str = "coupang",
    text: str = "",
    selector: str = "",
    value: str = "",
    submit: bool = True,
    direction: str = "down",
    amount: int = 650,
    tab_id: str = "",
    new_tab: bool = False,
    confirm_final_pay: bool = False,
    annotations: Optional[list[dict[str, Any]]] = None,
    summary_title: str = "",
    summary_text: str = "",
    duration_ms: int = 0,
    on_screenshot: Optional[Callable[[str], None]] = None,
) -> dict[str, Any]:
    """Unified high-level live controller for the owner's real debug Chrome (port 9222)."""
    global _ACTIVE_TAB_ID
    act = (action or "snapshot").strip().lower()

    if act in ("ensure", "launch", "focus"):
        res = ensure_chrome_running(focus=True, url=url)
        if res.get("ok") and url:
            pg = _resolve_page()
            if pg:
                _wait_page_ready(pg, 3.5)
                snap = snapshot_page(pg["id"], on_screenshot=on_screenshot)
                return {**res, **snap}
        return res

    if act == "tabs":
        ens = ensure_chrome_running(focus=False)
        if not ens.get("ok"):
            return ens
        pages = list_pages()
        with _LOCK:
            cur_id = _ACTIVE_TAB_ID
        return {
            "ok": True,
            "active_tab_id": cur_id or (pages[0]["id"] if pages else ""),
            "tabs": [{"id": p["id"], "title": p["title"], "url": p["url"]} for p in pages[:20]],
        }

    if act == "switch_tab":
        ens = ensure_chrome_running(focus=False)
        if not ens.get("ok"):
            return ens
        pages = list_pages()
        chosen = None
        if tab_id:
            chosen = next((p for p in pages if p["id"] == tab_id), None)
        if not chosen and text:
            q = text.lower()
            chosen = next((p for p in pages if q in p["title"].lower() or q in p["url"].lower()), None)
        if not chosen and pages:
            chosen = pages[0]
        if not chosen:
            return {"ok": False, "error": "전환할 탭을 찾지 못했습니다."}
        with _LOCK:
            _ACTIVE_TAB_ID = chosen["id"]
        try:
            _http_get_text(f"/json/activate/{chosen['id']}", timeout=2.0)
        except Exception:
            pass
        focus_owner_chrome(chosen["title"])
        return snapshot_page(chosen["id"], on_screenshot=on_screenshot)

    if act == "close_tab":
        ens = ensure_chrome_running(focus=False)
        if not ens.get("ok"):
            return ens
        pages = list_pages()
        if not pages:
            return {"ok": False, "error": "닫을 탭이 없습니다."}
        target = None
        if tab_id:
            target = next((p for p in pages if p["id"] == tab_id), None)
        elif text:
            q = text.lower()
            target = next((p for p in pages if q in p["title"].lower() or q in p["url"].lower()), None)
        else:
            target = _resolve_page()
        if not target:
            return {"ok": False, "error": f"'{text or tab_id}' 탭을 찾지 못했습니다."}
        try:
            _http_get_text(f"/json/close/{target['id']}", timeout=2.5)
        except Exception as e:
            return {"ok": False, "error": f"탭 닫기 실패: {e}"}
        with _LOCK:
            if _ACTIVE_TAB_ID == target["id"]:
                _ACTIVE_TAB_ID = ""
        return {"ok": True, "closed_title": target["title"], "closed_url": target["url"], "remaining_tabs": len(list_pages())}

    if act == "close_duplicates":
        ens = ensure_chrome_running(focus=False)
        if not ens.get("ok"):
            return ens
        pages = list_pages()
        seen_urls: set[str] = set()
        closed: list[str] = []
        for p in pages:
            norm_u = (p.get("url") or "").split("#")[0].rstrip("/")
            if not norm_u or norm_u.startswith("chrome://"):
                continue
            if norm_u in seen_urls:
                try:
                    _http_get_text(f"/json/close/{p['id']}", timeout=2.0)
                    closed.append(p.get("title") or norm_u[:50])
                except Exception:
                    pass
            else:
                seen_urls.add(norm_u)
        return {"ok": True, "closed_count": len(closed), "closed_titles": closed[:10], "remaining_tabs": len(list_pages())}

    if act == "copy_url":
        ens = ensure_chrome_running(focus=False)
        if not ens.get("ok"):
            return ens
        pg = _resolve_page(tab_id)
        if not pg:
            return {"ok": False, "error": "열려 있는 탭이 없습니다."}
        u = str(pg.get("url") or "")
        try:
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value $args[0]", u],
                timeout=3,
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception:
            pass
        return {"ok": True, "url": u, "title": pg.get("title", ""), "copied": True}

    if act == "read_page":
        ens = ensure_chrome_running(focus=False)
        if not ens.get("ok"):
            return ens
        pg = _resolve_page(tab_id)
        if not pg:
            return {"ok": False, "error": "활성 탭 없음"}
        read_js = r"""(() => {
            const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
            const main = document.querySelector('main, article, [role="main"], #contents, .prod-atf, #content') || document.body;
            const headings = [...(main ? main.querySelectorAll('h1, h2, h3') : [])].map(h => clean(h.innerText)).filter(Boolean).slice(0, 12);
            const tables = [...document.querySelectorAll('table')].slice(0, 3).map(tb => clean(tb.innerText).slice(0, 600)).filter(Boolean);
            const reviews = [...document.querySelectorAll('[class*="review"], [class*="sdp-review"], article[class*="review"]')].slice(0, 6).map(r => clean(r.innerText).slice(0, 260)).filter(t => t.length > 25);
            const text = clean(main ? main.innerText : '').slice(0, 4800);
            return JSON.stringify({url: location.href, title: document.title, headings, tables, reviews, text});
        })()"""
        try:
            with _CDPSession(pg["ws"], timeout=10.0) as cdp:
                raw = cdp.eval_js(read_js, timeout=8.0)
                data = json.loads(raw) if isinstance(raw, str) else {}
            return {"ok": True, "tab_id": pg["id"], **data}
        except Exception as e:
            return {"ok": False, "error": f"페이지 본문 읽기 실패: {e}"}

    if act == "compare_prices":
        q = (value or text or "").strip()
        if not q:
            return {"ok": False, "error": "가격 비교할 상품명(value)을 입력해 주세요."}
        ens = ensure_chrome_running(focus=True)
        if not ens.get("ok"):
            return ens
        site_list = [s.strip().lower() for s in (site or "coupang,danawa,naver_shopping").split(",") if s.strip()]
        if not site_list:
            site_list = ["coupang", "danawa"]
        comparison: list[dict[str, Any]] = []
        first_tab_id = ""
        for idx, s_key in enumerate(site_list[:3]):
            res_s = execute_chrome_action(
                "search",
                site=s_key,
                value=q,
                new_tab=(idx > 0),
                on_screenshot=(on_screenshot if idx == 0 else None),
            )
            if idx == 0 and res_s.get("tab_id"):
                first_tab_id = str(res_s["tab_id"])
            prods = [p for p in (res_s.get("products") or []) if not p.get("ad")][:5]
            if not prods:
                prods = (res_s.get("products") or [])[:5]
            comparison.append({
                "site": s_key,
                "url": res_s.get("url", ""),
                "tab_id": res_s.get("tab_id", ""),
                "top_products": prods,
            })
        if first_tab_id:
            try:
                _http_get_text(f"/json/activate/{first_tab_id}", timeout=2.0)
                with _LOCK:
                    _ACTIVE_TAB_ID = first_tab_id
            except Exception:
                pass
        return {
            "ok": True,
            "query": q,
            "sites_compared": [c["site"] for c in comparison],
            "comparison": comparison,
        }

    if act == "select_option":
        ens = ensure_chrome_running(focus=True)
        if not ens.get("ok"):
            return ens
        pg = _resolve_page(tab_id)
        if not pg:
            return {"ok": False, "error": "활성 탭 없음"}
        want_val = (value or text or "").strip()
        if not want_val:
            return {"ok": False, "error": "선택할 옵션 값(value)을 입력해 주세요."}
        sel_js = f"""(() => {{
            const want = {json.dumps(want_val.lower())};
            const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim();
            // 1. Native <select> dropdown match
            for (const s of document.querySelectorAll('select')) {{
                const st = getComputedStyle(s);
                if (st.display === 'none' || st.visibility === 'hidden') continue;
                for (const opt of s.options) {{
                    if (clean(opt.text).toLowerCase().includes(want) || clean(opt.value).toLowerCase().includes(want)) {{
                        s.value = opt.value;
                        s.dispatchEvent(new Event('input', {{bubbles:true}}));
                        s.dispatchEvent(new Event('change', {{bubbles:true}}));
                        return JSON.stringify({{ok: true, mode: 'select', chosen: clean(opt.text)}});
                    }}
                }}
            }}
            // 2. Button / option-chip / list-item match (Coupang option picker!)
            const chips = [...document.querySelectorAll('button, li, a, label, [role="option"], [role="radio"]')];
            for (const c of chips) {{
                const r = c.getBoundingClientRect();
                if (r.width < 12 || r.height < 12 || r.width > 420 || r.height > 120) continue;
                const t = clean(c.innerText || '');
                if (t && t.length <= 60 && t.toLowerCase().includes(want)) {{
                    c.scrollIntoView({{behavior:'instant', block:'center'}});
                    c.click();
                    return JSON.stringify({{ok: true, mode: 'chip', chosen: t}});
                }}
            }}
            return JSON.stringify({{ok: false, error: '옵션을 찾지 못했습니다: ' + want}});
        }})()"""
        with _CDPSession(pg["ws"], timeout=8.0) as cdp:
            raw = cdp.eval_js(sel_js, timeout=6.0)
            res_opt = json.loads(raw) if isinstance(raw, str) else {"ok": False}
        time.sleep(0.45)
        snap = snapshot_page(pg["id"], on_screenshot=on_screenshot)
        return {**snap, **res_opt}

    if act == "dismiss_popups":
        ens = ensure_chrome_running(focus=False)
        if not ens.get("ok"):
            return ens
        pg = _resolve_page(tab_id)
        if not pg:
            return {"ok": False, "error": "활성 탭 없음"}
        pop_js = r"""(() => {
            const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
            const re = /^(?:닫기|오늘\s*하루\s*(?:보지\s*않기|열지\s*않기)|다시\s*보지\s*않기|동의|모두\s*동의|확인|close|dismiss|accept|agree|got it|×|✕)$/i;
            let closed = 0;
            for (const el of document.querySelectorAll('button, a, [role="button"], span')) {
                const r = el.getBoundingClientRect();
                if (r.width < 10 || r.height < 10 || r.width > 260) continue;
                const t = clean(el.innerText || el.getAttribute('aria-label') || '');
                if (re.test(t)) {
                    try { el.click(); closed++; } catch(e) {}
                }
            }
            return JSON.stringify({ok: true, dismissed_count: closed});
        })()"""
        with _CDPSession(pg["ws"], timeout=6.0) as cdp:
            raw = cdp.eval_js(pop_js, timeout=4.0)
            return json.loads(raw) if isinstance(raw, str) else {"ok": True, "dismissed_count": 0}

    if act == "search":
        q = (value or text or "").strip()
        if not q:
            return {"ok": False, "error": "검색어(value)를 입력해 주세요."}
        ens = ensure_chrome_running(focus=True)
        if not ens.get("ok"):
            return ens
        pg_cur = _resolve_page(tab_id)
        cur_url = str((pg_cur or {}).get("url") or "")
        mode, target, clean_q = _resolve_search_target(site, q, current_url=cur_url)
        if mode == "error":
            return {"ok": False, "error": target}
        if mode == "open_then_type":
            open_res = execute_chrome_action("open", url=target, tab_id=tab_id, new_tab=new_tab, on_screenshot=on_screenshot)
            if not open_res.get("ok"):
                return open_res
            return execute_chrome_action(
                "type",
                value=clean_q,
                submit=True,
                tab_id=str(open_res.get("tab_id") or tab_id),
                on_screenshot=on_screenshot,
            )
        if mode == "in_page":
            return execute_chrome_action(
                "type",
                value=clean_q,
                submit=True,
                tab_id=(pg_cur["id"] if pg_cur else tab_id),
                on_screenshot=on_screenshot,
            )
        return execute_chrome_action("open", url=target, tab_id=tab_id, new_tab=new_tab, on_screenshot=on_screenshot)

    if act in ("open", "navigate", "goto"):
        if not url:
            return ensure_chrome_running(focus=True)
        full_url = url.strip()
        if not full_url.startswith(("http://", "https://")):
            full_url = "https://" + full_url
        full_url = _normalize_known_url(full_url)
        ens = ensure_chrome_running(focus=True)
        if not ens.get("ok"):
            return ens
        want_host = urllib.parse.urlparse(full_url).netloc.lower().removeprefix("www.")
        pages = list_pages()
        pg = _resolve_page(tab_id)
        cur_host = urllib.parse.urlparse((pg or {}).get("url") or "").netloc.lower().removeprefix("www.")
        is_blank = (not pg) or (pg.get("url") or "").startswith(("chrome://newtab", "about:blank", "chrome://"))

        # Smart tab preservation: never clobber an unrelated work tab (e.g. WordPress/AppDesk)!
        # If a tab on the same domain is already open, reuse it; otherwise open a fresh tab!
        should_new_tab = bool(new_tab)
        if not should_new_tab and not tab_id and want_host and cur_host and cur_host != want_host and not is_blank:
            same_host_tab = next(
                (p for p in pages if want_host in urllib.parse.urlparse(p.get("url") or "").netloc.lower()),
                None,
            )
            if same_host_tab:
                pg = same_host_tab
                with _LOCK:
                    _ACTIVE_TAB_ID = pg["id"]
            else:
                should_new_tab = True

        if should_new_tab:
            ens2 = ensure_chrome_running(focus=True, url=full_url)
            pg_new = _resolve_page()
            if pg_new:
                _wait_page_ready(pg_new, 4.5)
                focus_owner_chrome(pg_new["title"])
                return snapshot_page(pg_new["id"], on_screenshot=on_screenshot)
            return ens2
        if not pg:
            return ensure_chrome_running(focus=True, url=full_url)
        try:
            _http_get_text(f"/json/activate/{pg['id']}", timeout=2.0)
        except Exception:
            pass
        focus_owner_chrome(pg["title"])
        _cdp_navigate(pg, full_url)
        _wait_page_ready(pg, 4.5)
        pg_after = _resolve_page(pg["id"]) or pg
        focus_owner_chrome(pg_after["title"])
        return snapshot_page(pg_after["id"], on_screenshot=on_screenshot)

    if act == "snapshot":
        ens = ensure_chrome_running(focus=True)
        if not ens.get("ok"):
            return ens
        return snapshot_page(tab_id, on_screenshot=on_screenshot)

    if act == "scroll":
        ens = ensure_chrome_running(focus=True)
        if not ens.get("ok"):
            return ens
        pg = _resolve_page(tab_id)
        if not pg:
            return {"ok": False, "error": "활성 탭 없음"}
        dy = abs(int(amount or 650))
        if direction.lower() in ("up", "top"):
            dy = -dy
        with _CDPSession(pg["ws"], timeout=8.0) as cdp:
            if direction.lower() == "top":
                cdp.eval_js("window.scrollTo({top: 0, behavior: 'smooth'})")
            elif direction.lower() == "bottom":
                cdp.eval_js("window.scrollTo({top: document.body.scrollHeight, behavior: 'smooth'})")
            else:
                cdp.eval_js(f"window.scrollBy({{top: {dy}, behavior: 'smooth'}})")
        time.sleep(0.45)
        return snapshot_page(pg["id"], on_screenshot=on_screenshot)

    if act in ("back", "forward", "reload"):
        ens = ensure_chrome_running(focus=True)
        if not ens.get("ok"):
            return ens
        pg = _resolve_page(tab_id)
        if not pg:
            return {"ok": False, "error": "활성 탭 없음"}
        with _CDPSession(pg["ws"], timeout=8.0) as cdp:
            if act == "back":
                cdp.eval_js("history.back()")
            elif act == "forward":
                cdp.eval_js("history.forward()")
            else:
                cdp.call("Page.reload")
        _wait_page_ready(pg, 3.5)
        return snapshot_page(pg["id"], on_screenshot=on_screenshot)

    if act == "click":
        ens = ensure_chrome_running(focus=True)
        if not ens.get("ok"):
            return ens
        # Resolve N-th or color-named colored-pencil circled item ('두 번째 거', '2번', '빨간 동그라미') deterministically!
        picked_item: Optional[dict[str, Any]] = None
        if pick_rank is not None or (pick_color and pick_color.strip()):
            ann_all = get_annotated_items()
            if pick_rank is not None:
                picked_item = next((a for a in ann_all if int(a.get("rank") or 0) == int(pick_rank)), None)
                if not picked_item and 1 <= int(pick_rank) <= len(ann_all):
                    picked_item = ann_all[int(pick_rank) - 1]
            if not picked_item and pick_color:
                picked_item = next(
                    (
                        a for a in ann_all
                        if _match_color_family(pick_color, str(a.get("color") or ""))
                        or _match_color_family(pick_color, str(a.get("color_ko") or ""))
                    ),
                    None,
                )
            if not picked_item:
                which = f"{pick_rank}번째" if pick_rank is not None else f"'{pick_color}' 색"
                return {"ok": False, "error": f"화면에 동그라미 표시된 {which} 항목을 찾지 못했습니다 (현재 {len(ann_all)}개 표시됨)."}
            if picked_item.get("tab_id") and not tab_id:
                tab_id = str(picked_item["tab_id"])
            if picked_item.get("ref") is not None and ref is None:
                ref = int(picked_item["ref"])
            if not text and picked_item.get("item_text"):
                text = str(picked_item["item_text"])[:45]

        pg = _resolve_page(tab_id)
        if not pg:
            return {"ok": False, "error": "활성 탭 없음"}
        try:
            _http_get_text(f"/json/activate/{pg['id']}", timeout=2.0)
        except Exception:
            pass
        focus_owner_chrome(pg["title"])

        before_ids = {p["id"] for p in list_pages()}
        before_url = pg["url"]

        with _CDPSession(pg["ws"], timeout=12.0) as cdp:
            loc_raw = cdp.eval_js(_locate_element_js(ref, text, selector), timeout=6.0)
            loc = json.loads(loc_raw) if isinstance(loc_raw, str) else {}
            if not loc.get("found"):
                # Fallback for pick_rank: if page navigated/changed but saved href exists, open the exact product URL directly!
                if picked_item and picked_item.get("href"):
                    href = str(picked_item["href"])
                    if href.startswith("/"):
                        parsed = urllib.parse.urlparse(pg["url"])
                        href = f"{parsed.scheme}://{parsed.netloc}{href}"
                    if href.startswith("http"):
                        res_nav = execute_chrome_action("open", url=href, new_tab=True, on_screenshot=on_screenshot)
                        res_nav["picked_rank"] = pick_rank
                        res_nav["picked_item"] = picked_item.get("item_text", "")
                        return res_nav
                return {
                    "ok": False,
                    "error": f"클릭할 요소를 찾지 못했습니다 (ref={ref}, pick_rank={pick_rank}, text='{text}', selector='{selector}'). 먼저 snapshot으로 최신 ref를 확인하세요.",
                }

            label = str(loc.get("label") or text or "")
            cur_url = str(loc.get("url") or before_url)

            # Payment final-charge safety gate: allow navigating all the way TO checkout,
            # highlight final pay button and pause for explicit confirmation before charging real money!
            if (
                not confirm_final_pay
                and _CHECKOUT_URL_RE.search(cur_url)
                and _FINAL_PAY_BTN_RE.search(label)
            ):
                _highlight_only_js = f"""(() => {{
                    const x = {float(loc['x']):.1f}, y = {float(loc['y']):.1f};
                    const old = document.getElementById('velodesk-click-fx');
                    if (old) old.remove();
                    const d = document.createElement('div');
                    d.id = 'velodesk-click-fx';
                    d.style.cssText = 'position:fixed;left:'+x+'px;top:'+y+'px;transform:translate(-50%,-50%);z-index:2147483647;pointer-events:none;padding:10px 18px;border-radius:14px;border:3px solid #f59e0b;background:rgba(15,23,42,0.92);color:#fef3c7;font:700 13px "Malgun Gothic",sans-serif;box-shadow:0 0 24px rgba(245,158,11,0.75);';
                    d.textContent = '최종 결제 버튼 · 확인 후 클릭해 주세요';
                    document.documentElement.appendChild(d);
                    setTimeout(() => {{ try {{ d.remove(); }} catch(e) {{}} }}, 6000);
                }})()"""
                try:
                    cdp.eval_js(_highlight_only_js, timeout=2.0)
                except Exception:
                    pass
                _capture_tab_screenshot(pg, on_screenshot=on_screenshot)
                return {
                    "ok": True,
                    "paused_before_final_payment": True,
                    "url": cur_url,
                    "button_label": label,
                    "message": "결제 화면에 도착해 최종 결제 버튼을 표시했습니다. 금액과 배송지를 확인하신 뒤 직접 누르시거나 '최종 결제 진행해줘'라고 말씀해 주세요.",
                }

            time.sleep(0.12)  # let scrollIntoView settle before reading final coords
            loc2_raw = cdp.eval_js(_locate_element_js(ref, text, selector), timeout=5.0)
            loc2 = json.loads(loc2_raw) if isinstance(loc2_raw, str) else loc
            x = float(loc2.get("x", loc["x"]))
            y = float(loc2.get("y", loc["y"]))
            if loc2.get("covered"):
                # Sticky banner/header covers center point: flash indicator and click the exact DOM element directly
                _dispatch_visible_mouse_click(cdp, x, y, label=label or "클릭")
                ref_js = json.dumps(str(ref)) if ref is not None else "null"
                cdp.eval_js(
                    f"(() => {{ const e = document.querySelector('[data-vd-ref=\"' + {ref_js} + '\"]'); if (e) e.click(); }})()",
                    timeout=3.0,
                )
            else:
                _dispatch_visible_mouse_click(cdp, x, y, label=label or "클릭")

        # Detect new tab opened by target="_blank" (very common on Coupang product cards!)
        new_tab_obj: Optional[dict[str, Any]] = None
        for _ in range(9):
            time.sleep(0.22)
            now_pages = list_pages()
            added = [p for p in now_pages if p["id"] not in before_ids]
            if added:
                new_tab_obj = added[0]
                break
            cur_p = next((p for p in now_pages if p["id"] == pg["id"]), None)
            if cur_p and cur_p["url"] != before_url:
                break

        if new_tab_obj:
            with _LOCK:
                _ACTIVE_TAB_ID = new_tab_obj["id"]
            try:
                _http_get_text(f"/json/activate/{new_tab_obj['id']}", timeout=2.0)
            except Exception:
                pass
            _wait_page_ready(new_tab_obj, 4.5)
            pg_final = _resolve_page(new_tab_obj["id"]) or new_tab_obj
            focus_owner_chrome(pg_final["title"])
            snap = snapshot_page(pg_final["id"], on_screenshot=on_screenshot)
            snap["clicked"] = label
            snap["opened_new_tab"] = True
            return snap

        _wait_page_ready(pg, 3.0)
        if any(k in label for k in ("장바구니", "cart", "구매", "결제")):
            time.sleep(0.55)  # allow inline cart confirmation popup or checkout redirect to appear
        pg_final = _resolve_page(pg["id"]) or pg
        focus_owner_chrome(pg_final["title"])
        snap = snapshot_page(pg_final["id"], on_screenshot=on_screenshot)
        snap["clicked"] = label
        if any(k in label for k in ("장바구니 담기", "add to cart")):
            try:
                with _CDPSession(pg_final["ws"], timeout=4.0) as cdp2:
                    toast = cdp2.eval_js(
                        """(() => {
                            const txt = (document.body ? document.body.innerText : '').replace(/\\s+/g, ' ');
                            const m = txt.match(/(?:상품이\\s*)?장바구니에\\s*담겼[^.]{0,60}|장바구니\\s*바로가기/);
                            return m ? m[0] : '';
                        })()""",
                        timeout=2.5,
                    )
                if toast:
                    snap["cart_confirmed"] = True
                    snap["cart_message"] = str(toast)
            except Exception:
                pass
        return snap

    if act == "type":
        ens = ensure_chrome_running(focus=True)
        if not ens.get("ok"):
            return ens
        pg = _resolve_page(tab_id)
        if not pg:
            return {"ok": False, "error": "활성 탭 없음"}
        try:
            _http_get_text(f"/json/activate/{pg['id']}", timeout=2.0)
        except Exception:
            pass
        focus_owner_chrome(pg["title"])

        before_url = pg["url"]
        with _CDPSession(pg["ws"], timeout=12.0) as cdp:
            # If caller didn't pass ref/selector/text, auto-target the primary visible search box!
            eff_sel = selector
            if ref is None and not text and not eff_sel:
                eff_sel = (
                    'input[type="search"], input[name*="keyword" i], input[name*="search" i], '
                    'input[name="q"], input[id*="search" i], input[class*="search" i], '
                    'input[placeholder*="검색"], input[placeholder*="찾"], input[aria-label*="검색"], input[type="text"]'
                )
            loc_raw = cdp.eval_js(_locate_element_js(ref, text, eff_sel), timeout=6.0)
            loc = json.loads(loc_raw) if isinstance(loc_raw, str) else {}
            if not loc.get("found"):
                return {"ok": False, "error": f"입력창을 찾지 못했습니다 (ref={ref}, text='{text}', selector='{eff_sel}')."}
            x, y = float(loc["x"]), float(loc["y"])
            # Count visible editable inputs before clicking so we detect SPA search overlay modals!
            try:
                pre_vis_inputs = int(cdp.eval_js(
                    "document.querySelectorAll('input:not([type=\"hidden\"]), textarea').length",
                    timeout=2.0,
                ) or 0)
            except Exception:
                pre_vis_inputs = 0
            _dispatch_visible_mouse_click(cdp, x, y, label=f"입력: {value[:18]}")
            time.sleep(0.24)

            # SPA modal search guard (Vue/React e.g. Halfclub): if clicking opened an overlay modal
            # with a newly rendered search input, ensure that modal input is focused!
            try:
                modal_info = cdp.eval_js(
                    f"""(() => {{
                        const ae = document.activeElement;
                        const isEditable = (el) => !!el && (
                            el.tagName === 'TEXTAREA' ||
                            el.isContentEditable ||
                            (el.tagName === 'INPUT' && !['hidden','button','submit','checkbox','radio','file'].includes((el.type||'text').toLowerCase()))
                        );
                        const all = [...document.querySelectorAll('input:not([type="hidden"]), textarea')].filter(el => {{
                            const cs = getComputedStyle(el);
                            const r = el.getBoundingClientRect();
                            return cs.display !== 'none' && cs.visibility !== 'hidden' && parseFloat(cs.opacity) > 0 && r.width >= 60 && r.height >= 16;
                        }});
                        if (isEditable(ae)) {{
                            // If a NEW larger modal input appeared and is not activeElement, switch to it
                            if (all.length > {pre_vis_inputs}) {{
                                const last = all[all.length - 1];
                                if (last && last !== ae) {{
                                    const lr = last.getBoundingClientRect();
                                    return JSON.stringify({{refocus: true, x: lr.left + lr.width / 2, y: lr.top + lr.height / 2}});
                                }}
                            }}
                            return JSON.stringify({{refocus: false}});
                        }}
                        const cand = all[all.length - 1];
                        if (cand) {{
                            const cr = cand.getBoundingClientRect();
                            return JSON.stringify({{refocus: true, x: cr.left + cr.width / 2, y: cr.top + cr.height / 2}});
                        }}
                        return JSON.stringify({{refocus: false}});
                    }})()""",
                    timeout=2.5,
                )
                mi = json.loads(modal_info) if isinstance(modal_info, str) else {}
                if mi.get("refocus"):
                    _dispatch_visible_mouse_click(cdp, float(mi["x"]), float(mi["y"]), label="검색창")
                    time.sleep(0.15)
            except Exception:
                pass

            # Clear existing text reliably (Ctrl+A + Backspace)
            cdp.call("Input.dispatchKeyEvent", {"type": "rawKeyDown", "modifiers": 2, "windowsVirtualKeyCode": 65, "key": "a", "code": "KeyA"})
            cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "modifiers": 2, "windowsVirtualKeyCode": 65, "key": "a", "code": "KeyA"})
            cdp.call("Input.dispatchKeyEvent", {"type": "rawKeyDown", "windowsVirtualKeyCode": 8, "key": "Backspace", "code": "Backspace"})
            cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "windowsVirtualKeyCode": 8, "key": "Backspace", "code": "Backspace"})
            time.sleep(0.06)

            # Native UTF-8 text insertion (handles Korean Hangul + triggers React/Vue input listeners cleanly!)
            val_str = str(value)
            cdp.call("Input.insertText", {"text": val_str})
            time.sleep(0.16)

            # Verify activeElement actually received the text (React/Vue controlled input fallback)
            try:
                val_json = json.dumps(val_str)
                typed_ok = cdp.eval_js(
                    f"""(() => {{
                        const ae = document.activeElement;
                        if (!ae) return false;
                        const want = {val_json};
                        if ('value' in ae) {{
                            if (String(ae.value || '').trim().includes(want.trim().slice(0, 8))) return true;
                            const proto = ae.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
                            const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
                            if (setter) setter.call(ae, want);
                            else ae.value = want;
                            ae.dispatchEvent(new InputEvent('input', {{bubbles: true, data: want, inputType: 'insertText'}}));
                            ae.dispatchEvent(new Event('change', {{bubbles: true}}));
                            return String(ae.value || '').trim().length > 0;
                        }}
                        return true;
                    }})()""",
                    timeout=2.5,
                )
            except Exception:
                typed_ok = True

            if submit and typed_ok:
                # Use keyDown (NOT rawKeyDown) with text="\r" so Chromium dispatches keypress & native form submit!
                cdp.call("Input.dispatchKeyEvent", {
                    "type": "keyDown",
                    "windowsVirtualKeyCode": 13,
                    "nativeVirtualKeyCode": 13,
                    "key": "Enter",
                    "code": "Enter",
                    "text": "\r",
                    "unmodifiedText": "\r",
                })
                cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "windowsVirtualKeyCode": 13, "key": "Enter", "code": "Enter"})
                # If Enter alone didn't navigate within 0.65s, click the SAME form's submit button (ONLY when input is non-empty!)
                time.sleep(0.65)
                try:
                    cur_u = cdp.eval_js("location.href", timeout=2.0)
                    if cur_u == before_url:
                        btn_raw = cdp.eval_js(
                            """(() => {
                                const ae = document.activeElement;
                                if (ae && 'value' in ae && !String(ae.value || '').trim()) {
                                    return JSON.stringify({skip: true});
                                }
                                const f = (ae && ae.closest) ? (ae.closest('form') || ae.parentElement) : null;
                                if (!f) return JSON.stringify({found: false});
                                const btn = f.querySelector('button[type="submit"], button.search__submit, button[class*="search"], button[aria-label*="검색"], a[class*="search"]');
                                if (btn) {
                                    const r = btn.getBoundingClientRect();
                                    if (r.width > 0 && r.height > 0) {
                                        return JSON.stringify({found: true, x: r.left + r.width / 2, y: r.top + r.height / 2});
                                    }
                                    btn.click();
                                    return JSON.stringify({clicked: true});
                                }
                                if (f.tagName === 'FORM') {
                                    if (f.requestSubmit) f.requestSubmit();
                                    else f.submit();
                                    return JSON.stringify({clicked: true});
                                }
                                return JSON.stringify({found: false});
                            })()""",
                            timeout=2.5,
                        )
                        binfo = json.loads(btn_raw) if isinstance(btn_raw, str) else {}
                        if binfo.get("found"):
                            _dispatch_visible_mouse_click(cdp, float(binfo["x"]), float(binfo["y"]), label="검색")
                except Exception:
                    pass

        if submit:
            _wait_page_ready(pg, 4.5)
        else:
            time.sleep(0.2)
        pg_final = _resolve_page(pg["id"]) or pg
        focus_owner_chrome(pg_final["title"])
        snap = snapshot_page(pg_final["id"], on_screenshot=on_screenshot)
        snap["typed"] = value
        return snap

    if act == "clear_annotations":
        ens = ensure_chrome_running(focus=False)
        if not ens.get("ok"):
            return ens
        pg = _resolve_page(tab_id)
        if not pg:
            return {"ok": False, "error": "활성 탭 없음"}
        with _CDPSession(pg["ws"], timeout=6.0) as cdp:
            cdp.eval_js(
                "(() => { document.querySelectorAll('#velodesk-annot-layer, #velodesk-annot-summary, #velodesk-annot-style, #velodesk-annot-clear').forEach(e => e.remove()); return true; })()"
            )
        with _LOCK:
            _LAST_ANNOTATED.clear()
        _save_annotated([])
        return {"ok": True, "cleared": True}

    if act == "annotate":
        ens = ensure_chrome_running(focus=True)
        if not ens.get("ok"):
            return ens
        pg = _resolve_page(tab_id)
        if not pg:
            return {"ok": False, "error": "활성 탭 없음"}
        try:
            _http_get_text(f"/json/activate/{pg['id']}", timeout=2.0)
        except Exception:
            pass
        focus_owner_chrome(pg["title"])

        items_payload = annotations if isinstance(annotations, list) else []
        # Convenience: allow single-item annotate via top-level ref/text/value
        if not items_payload and (ref is not None or text or selector):
            items_payload = [{
                "ref": ref,
                "text": text,
                "selector": selector,
                "shape": "circle",
                "badge": summary_title or "추천",
                "note": value or summary_text,
                "color": "rose",
            }]
        cfg_json = json.dumps({
            "items": items_payload,
            "summary_title": summary_title or "VeloDesk 화면 추천 설명",
            "summary_text": summary_text or "",
            "duration_ms": max(0, int(duration_ms if duration_ms is not None else 0)),
        }, ensure_ascii=False)

        annot_js = f"""(() => {{
            const cfg = {cfg_json};
            const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim();
            const isVis = (el) => {{
                if (!el || el.nodeType !== 1) return false;
                const st = getComputedStyle(el);
                if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity) === 0) return false;
                const r = el.getBoundingClientRect();
                return r.width >= 6 && r.height >= 6;
            }};

            // Remove previous annotation layer cleanly
            document.querySelectorAll('#velodesk-annot-layer, #velodesk-annot-summary, #velodesk-annot-style, #velodesk-annot-clear').forEach(e => e.remove());

            const style = document.createElement('style');
            style.id = 'velodesk-annot-style';
            style.textContent = `
                @keyframes vdPencilDraw {{ from {{ stroke-dashoffset: 2600; }} to {{ stroke-dashoffset: 0; }} }}
                @keyframes vdWriteIn {{ from {{ opacity: 0; transform: translateY(6px) rotate(-1.5deg); }} to {{ opacity: 1; transform: translateY(0) rotate(-1.2deg); }} }}
                #velodesk-annot-layer .vd-pencil-stroke {{
                    stroke-dasharray: 2600;
                    stroke-dashoffset: 0;
                    animation: vdPencilDraw 0.72s cubic-bezier(0.22, 1, 0.36, 1) both;
                }}
                #velodesk-annot-layer .vd-pencil-stroke-2 {{
                    stroke-dasharray: 2600;
                    stroke-dashoffset: 0;
                    animation: vdPencilDraw 0.85s 0.14s cubic-bezier(0.22, 1, 0.36, 1) both;
                }}
                #velodesk-annot-layer .vd-hand-note {{
                    animation: vdWriteIn 0.38s 0.2s cubic-bezier(0.22, 1, 0.36, 1) both;
                }}
            `;
            document.head.appendChild(style);

            // Vivid colored-pencil ink colors (zero dark boxes, zero center fill!)
            const palette = {{
                rose:    {{ ink: '#e11d48', soft: '#fb7185' }},
                red:     {{ ink: '#dc2626', soft: '#f87171' }},
                cyan:    {{ ink: '#0284c7', soft: '#38bdf8' }},
                sky:     {{ ink: '#0284c7', soft: '#38bdf8' }},
                blue:    {{ ink: '#1d4ed8', soft: '#60a5fa' }},
                gold:    {{ ink: '#d97706', soft: '#f59e0b' }},
                amber:   {{ ink: '#d97706', soft: '#f59e0b' }},
                emerald: {{ ink: '#059669', soft: '#34d399' }},
                green:   {{ ink: '#15803d', soft: '#4ade80' }},
                violet:  {{ ink: '#7c3aed', soft: '#a78bfa' }},
            }};
            const defaultColors = ['red', 'blue', 'green', 'amber', 'violet'];

            const findTarget = (it) => {{
                let el = null;
                const hintStr = clean(it.text || it.note || it.badge || '');
                const hintToks = (hintStr.toLowerCase().match(/[a-z0-9가-힣]{{2,}}/g) || []).filter(t => !['추천','제품','상품','가격','가성비','최고','순위','예산','저렴','성능','내구성','최상','높지만','믿고','쓰기','좋음','확인','선택','가장'].includes(t));

                if (it.ref !== undefined && it.ref !== null && String(it.ref) !== '') {{
                    const cand = document.querySelector('[data-vd-ref="' + String(it.ref) + '"]');
                    if (cand && isVis(cand)) {{
                        const cTag = cand.tagName;
                        const isFormCtrl = (cTag === 'INPUT' || cTag === 'LABEL' || cTag === 'SELECT') && !/검색|입력|필터|정렬|배송/.test(hintStr);
                        const explicitText = clean(it.text || '');
                        if (!isFormCtrl) {{
                            if (explicitText) {{
                                const cCard = cand.closest('li, [class*="ProductUnit"], [class*="product-card"], article') || cand;
                                const cTxt = clean(cCard.innerText || '').toLowerCase();
                                const eToks = (explicitText.toLowerCase().match(/[a-z0-9가-힣]{{2,}}/g) || []);
                                if (eToks.length === 0 || eToks.some(tk => cTxt.includes(tk))) el = cand;
                            }} else {{
                                el = cand;
                            }}
                        }}
                    }}
                }}
                if (!el && it.selector) {{
                    const all = [...document.querySelectorAll(it.selector)];
                    el = all.find(isVis) || all[0] || null;
                }}
                const searchStr = clean(it.text || it.note || '');
                if (!el && searchStr) {{
                    const q = searchStr.toLowerCase();
                    const prodCands = [...document.querySelectorAll('a[href*="/vp/products/"], div.product, [class*="product-card"], [class*="ProductCard"], [class*="goods-item"], li[class*="product"], [class*="ProductUnit"], [class*="search-product"], [class*="banner"], article, button, a, [role="button"]')].filter(isVis);
                    let subHits = prodCands.filter(e => {{
                        const r = e.getBoundingClientRect();
                        return r.width <= 1100 && r.height <= 650 && clean(e.innerText || '').toLowerCase().includes(q);
                    }});
                    if (subHits.length) {{
                        subHits.sort((a, b) => (a.innerText || '').length - (b.innerText || '').length);
                        el = subHits[0];
                    }}
                    if (!el) {{
                        const toks = (q.match(/[a-z0-9가-힣]{{2,}}/g) || []).filter(t => !['추천','제품','상품','가격','가성비','최고','순위','예산','저렴','저렴한','성능','내구성','최상','높지만','믿고','쓰기','좋음','확인','선택','가장','무난','후보','부담'].includes(t));
                        if (toks.length > 0) {{
                            let best = null, bestScore = 0;
                            for (const c of prodCands) {{
                                const r = c.getBoundingClientRect();
                                if (r.width > 1100 || r.height > 650 || r.width < 30 || r.height < 20) continue;
                                const txt = clean(c.innerText || '').toLowerCase();
                                if (txt.length < 4 || txt.length > 600) continue;
                                let hits = 0;
                                for (const tk of toks) {{ if (txt.includes(tk)) hits++; }}
                                const minNeed = toks.length === 1 ? 1 : Math.max(2, Math.ceil(toks.length * 0.45));
                                if (hits >= minNeed) {{
                                    const score = hits * 100 + (hits / toks.length) * 50 - txt.length * 0.05;
                                    if (score > bestScore) {{ bestScore = score; best = c; }}
                                }}
                            }}
                            el = best;
                        }}
                    }}
                }}
                if (el && el.tagName === 'A' && (el.getAttribute('href') || '').includes('/vp/products/')) {{
                    const card = el.closest('li, [class*="ProductUnit"], [class*="product-card"], article');
                    if (card && isVis(card)) {{
                        const cr = card.getBoundingClientRect();
                        if (cr.width <= 1050 && cr.height <= 650) el = card;
                    }}
                }}
                return el;
            }};

            // Resolve targets and scroll #1 comfortably into center view
            const resolved = [];
            for (let idx = 0; idx < (cfg.items || []).length; idx++) {{
                const it = cfg.items[idx] || {{}};
                const el = findTarget(it);
                if (el) resolved.push({{ idx, it, el }});
            }}
            if (resolved.length > 0) {{
                const rInit = resolved[0].el.getBoundingClientRect();
                const targetTop = Math.max(0, (window.scrollY || 0) + rInit.top - 190);
                window.scrollTo({{ top: targetTop, behavior: 'instant' }});
            }}

            const layer = document.createElement('div');
            layer.id = 'velodesk-annot-layer';
            layer.style.cssText = 'position:absolute;left:0;top:0;width:100%;height:' + Math.max(document.documentElement.scrollHeight, window.innerHeight) + 'px;pointer-events:none;z-index:2147483645;overflow:visible;';
            document.body.appendChild(layer);

            // Shared SVG colored-pencil dry-texture filter (gives genuine waxy colored-pencil grain!)
            const svgNS = 'http://www.w3.org/2000/svg';
            const defsSvg = document.createElementNS(svgNS, 'svg');
            defsSvg.setAttribute('width', '0');
            defsSvg.setAttribute('height', '0');
            defsSvg.style.cssText = 'position:absolute;width:0;height:0;overflow:hidden;';
            defsSvg.innerHTML = `
                <defs>
                    <filter id="vd-colored-pencil" x="-8%" y="-8%" width="116%" height="116%">
                        <feTurbulence type="fractalNoise" baseFrequency="0.65" numOctaves="3" seed="7" result="noise"/>
                        <feDisplacementMap in="SourceGraphic" in2="noise" scale="2.6" xChannelSelector="R" yChannelSelector="G"/>
                    </filter>
                    <filter id="vd-pencil-text" x="-5%" y="-5%" width="110%" height="110%">
                        <feTurbulence type="fractalNoise" baseFrequency="0.9" numOctaves="2" seed="11" result="noise"/>
                        <feDisplacementMap in="SourceGraphic" in2="noise" scale="0.9" xChannelSelector="R" yChannelSelector="G"/>
                    </filter>
                </defs>
            `;
            layer.appendChild(defsSvg);

            // Helper: generate an organic hand-sketched oval loop path (slightly overlapping ends like real colored pencil!)
            const handOvalPath = (cx, cy, rx, ry, seed) => {{
                const pts = [];
                const steps = 36;
                // Start near top-right and loop slightly past 360 deg (385 deg) like a real hand circle!
                for (let i = 0; i <= steps; i++) {{
                    const frac = i / steps;
                    const ang = -0.35 + frac * (Math.PI * 2.13);
                    const wob1 = Math.sin(ang * 3 + seed) * 0.028 + Math.cos(ang * 5 - seed * 1.7) * 0.016;
                    const wob2 = Math.cos(ang * 2 + seed * 2.1) * 0.025 + Math.sin(ang * 4 + seed) * 0.014;
                    const spiral = (frac - 0.5) * 0.03;
                    const px = cx + rx * (1 + wob1 + spiral) * Math.cos(ang);
                    const py = cy + ry * (1 + wob2 - spiral * 0.6) * Math.sin(ang);
                    pts.push([px, py]);
                }}
                let d = 'M ' + pts[0][0].toFixed(1) + ' ' + pts[0][1].toFixed(1);
                for (let i = 1; i < pts.length - 1; i++) {{
                    const mx = ((pts[i][0] + pts[i + 1][0]) / 2).toFixed(1);
                    const my = ((pts[i][1] + pts[i + 1][1]) / 2).toFixed(1);
                    d += ' Q ' + pts[i][0].toFixed(1) + ' ' + pts[i][1].toFixed(1) + ' ' + mx + ' ' + my;
                }}
                const last = pts[pts.length - 1];
                d += ' L ' + last[0].toFixed(1) + ' ' + last[1].toFixed(1);
                return d;
            }};

            const marked = [];
            const sx = window.scrollX || 0;
            const sy = window.scrollY || 0;

            for (const entry of resolved) {{
                const {{ idx, it, el }} = entry;
                const r = el.getBoundingClientRect();
                const left = r.left + sx;
                const top = r.top + sy;
                const w = Math.max(36, r.width);
                const h = Math.max(30, r.height);
                const colKey = (it.color || defaultColors[idx % defaultColors.length]).toLowerCase();
                const pal = palette[colKey] || palette.red;
                const padX = Math.max(14, Math.min(24, w * 0.075));
                const padY = Math.max(12, Math.min(20, h * 0.065));
                const svgW = w + padX * 2;
                const svgH = h + padY * 2;

                // 1. Hand-drawn colored-pencil circle — COMPLETELY TRANSPARENT INSIDE (fill="none"!)
                const svg = document.createElementNS(svgNS, 'svg');
                svg.setAttribute('width', String(Math.round(svgW)));
                svg.setAttribute('height', String(Math.round(svgH)));
                svg.style.cssText = 'position:absolute;left:' + (left - padX) + 'px;top:' + (top - padY) + 'px;overflow:visible;pointer-events:none;';

                const cx = svgW / 2;
                const cy = svgH / 2;
                const rx = Math.max(20, svgW / 2 - 4);
                const ry = Math.max(20, svgH / 2 - 4);

                // Primary textured colored-pencil loop (fill: none!)
                const p1 = document.createElementNS(svgNS, 'path');
                p1.setAttribute('d', handOvalPath(cx, cy, rx, ry, idx * 2.3 + 0.7));
                p1.setAttribute('fill', 'none');
                p1.setAttribute('stroke', pal.ink);
                p1.setAttribute('stroke-width', '5.5');
                p1.setAttribute('stroke-linecap', 'round');
                p1.setAttribute('stroke-linejoin', 'round');
                p1.setAttribute('stroke-opacity', '0.88');
                p1.setAttribute('filter', 'url(#vd-colored-pencil)');
                p1.setAttribute('class', 'vd-pencil-stroke');
                svg.appendChild(p1);

                // Subtle second light colored-pencil pass slightly offset for authentic hand-sketched feel (fill: none!)
                const p2 = document.createElementNS(svgNS, 'path');
                p2.setAttribute('d', handOvalPath(cx + 2, cy - 1.5, rx - 3, ry - 2, idx * 3.1 + 4.2));
                p2.setAttribute('fill', 'none');
                p2.setAttribute('stroke', pal.soft);
                p2.setAttribute('stroke-width', '2.8');
                p2.setAttribute('stroke-linecap', 'round');
                p2.setAttribute('stroke-opacity', '0.62');
                p2.setAttribute('filter', 'url(#vd-colored-pencil)');
                p2.setAttribute('class', 'vd-pencil-stroke-2');
                svg.appendChild(p2);

                // Always show clear circled number ① ② ③ ④ ⑤ so user can say '첫 번째 거 / 두 번째 거 / 2번 담아줘'!
                const numGlyph = ['①','②','③','④','⑤','⑥','⑦','⑧'][idx] || (`${{idx+1}}번`);
                let rawBadge = clean(it.badge || '추천');
                if (!/^[①②③④⑤⑥⑦⑧]/.test(rawBadge)) {{
                    rawBadge = numGlyph + ' ' + rawBadge;
                }}
                const badgeTxt = rawBadge;
                const noteTxt = clean(it.note || '');
                const placeBelow = (top - sy) < 130;

                if (badgeTxt || noteTxt) {{
                    const arr = document.createElementNS(svgNS, 'path');
                    const ax = cx + (idx % 2 === 0 ? -18 : 18);
                    const arrD = placeBelow
                        ? `M ${{ax + 12}} ${{svgH + 28}} Q ${{ax + 24}} ${{svgH + 12}} ${{ax}} ${{svgH - 4}} M ${{ax - 7}} ${{svgH + 5}} L ${{ax}} ${{svgH - 4}} L ${{ax + 10}} ${{svgH + 2}}`
                        : `M ${{ax - 12}} ${{-30}} Q ${{ax - 22}} ${{-12}} ${{ax}} ${{4}} M ${{ax - 10}} ${{-5}} L ${{ax}} ${{4}} L ${{ax + 8}} ${{-6}}`;
                    arr.setAttribute('d', arrD);
                    arr.setAttribute('fill', 'none');
                    arr.setAttribute('stroke', pal.ink);
                    arr.setAttribute('stroke-width', '3.8');
                    arr.setAttribute('stroke-linecap', 'round');
                    arr.setAttribute('stroke-linejoin', 'round');
                    arr.setAttribute('filter', 'url(#vd-colored-pencil)');
                    arr.setAttribute('class', 'vd-pencil-stroke-2');
                    svg.appendChild(arr);

                    // 2. Lecturer-style colored-pencil handwritten text directly on the page — NO dark box!
                    const noteWrap = document.createElement('div');
                    noteWrap.className = 'vd-hand-note';
                    const noteW = Math.min(275, Math.max(200, Math.round(w + 24)));
                    const noteLeft = Math.max(12, Math.min(window.innerWidth + sx - noteW - 14, left - 8));
                    const noteTop = placeBelow ? (top + h + padY + 30) : Math.max(10, top - padY - (noteTxt ? 86 : 44));
                    noteWrap.style.cssText = (
                        'position:absolute;left:' + noteLeft + 'px;top:' + noteTop + 'px;width:' + noteW + 'px;' +
                        'pointer-events:none;z-index:2147483646;transform:rotate(' + (idx % 2 === 0 ? '-1.4deg' : '1.2deg') + ');' +
                        'font-family:"HY엽서M","Nanum Pen Script","Ink Free","Segoe Print","Malgun Gothic",cursive,sans-serif;' +
                        'color:' + pal.ink + ';line-height:1.28;word-break:keep-all;' +
                        'paint-order:stroke fill;-webkit-text-stroke:4.5px rgba(255,255,255,0.96);' +
                        'text-shadow:0 0 6px rgba(255,255,255,0.98), 0 1px 3px rgba(255,255,255,0.95);' +
                        'filter:url(#vd-pencil-text);'
                    );

                    if (badgeTxt) {{
                        const titleEl = document.createElement('div');
                        titleEl.textContent = badgeTxt;
                        titleEl.style.cssText = 'font-size:21px;font-weight:900;letter-spacing:-0.3px;margin-bottom:2px;';
                        noteWrap.appendChild(titleEl);
                        // Hand-drawn wavy colored-pencil underline under the title!
                        const ulSvg = document.createElementNS(svgNS, 'svg');
                        ulSvg.setAttribute('width', String(Math.min(noteW, badgeTxt.length * 17 + 20)));
                        ulSvg.setAttribute('height', '9');
                        ulSvg.style.cssText = 'display:block;margin:-2px 0 4px 0;overflow:visible;';
                        const ulW = Math.min(noteW - 10, badgeTxt.length * 16 + 18);
                        const ul = document.createElementNS(svgNS, 'path');
                        ul.setAttribute('d', `M 2 5 Q ${{ulW*0.25}} 2 ${{ulW*0.5}} 5 T ${{ulW}} 4`);
                        ul.setAttribute('fill', 'none');
                        ul.setAttribute('stroke', pal.ink);
                        ul.setAttribute('stroke-width', '3.2');
                        ul.setAttribute('stroke-linecap', 'round');
                        ul.setAttribute('filter', 'url(#vd-colored-pencil)');
                        ulSvg.appendChild(ul);
                        noteWrap.appendChild(ulSvg);
                    }}
                    if (noteTxt) {{
                        const subEl = document.createElement('div');
                        subEl.textContent = noteTxt;
                        subEl.style.cssText = 'font-size:16px;font-weight:800;line-height:1.32;';
                        noteWrap.appendChild(subEl);
                    }}
                    layer.appendChild(noteWrap);
                }}

                layer.appendChild(svg);
                const itemTitle = clean(el.innerText || '').slice(0, 90);
                const linkEl = el.tagName === 'A' ? el : el.querySelector('a[href]');
                const itemHref = linkEl ? (linkEl.getAttribute('href') || '') : '';
                const clickRef = (linkEl && linkEl.getAttribute('data-vd-ref')) ? Number(linkEl.getAttribute('data-vd-ref')) : it.ref;
                marked.push({{ rank: idx + 1, ref: clickRef, badge: badgeTxt, note: noteTxt, color: colKey, item_text: itemTitle, href: itemHref }});
            }}

            // Tiny unobtrusive clear pill at bottom-right ONLY (no detached side summary box!)
            if (marked.length > 0) {{
                const clr = document.createElement('button');
                clr.id = 'velodesk-annot-clear';
                clr.textContent = '연필 표시 지우기 ✕';
                clr.style.cssText = 'position:fixed;bottom:16px;right:16px;z-index:2147483647;pointer-events:auto;background:rgba(15,23,42,0.82);color:#f8fafc;border:1px solid rgba(255,255,255,0.22);border-radius:999px;padding:6px 13px;font:600 12px "Malgun Gothic",sans-serif;cursor:pointer;box-shadow:0 4px 14px rgba(0,0,0,0.3);';
                clr.onclick = () => {{
                    document.querySelectorAll('#velodesk-annot-layer, #velodesk-annot-summary, #velodesk-annot-style, #velodesk-annot-clear').forEach(e => e.remove());
                }};
                document.body.appendChild(clr);
            }}

            if (cfg.duration_ms > 0) {{
                setTimeout(() => {{
                    document.querySelectorAll('#velodesk-annot-layer, #velodesk-annot-summary, #velodesk-annot-style, #velodesk-annot-clear').forEach(e => e.remove());
                }}, cfg.duration_ms);
            }}

            const wantItems = (cfg.items || []).length;
            const okRes = wantItems > 0 ? (marked.length > 0) : false;
            return JSON.stringify({{
                ok: okRes,
                error: (!okRes && wantItems > 0) ? '요청한 항목 중 화면에서 찾은 대상이 0개입니다. 먼저 snapshot을 호출해 정확한 ref 번호로 다시 annotate하세요.' : undefined,
                marked_count: marked.length,
                requested_count: wantItems,
                marked,
                url: location.href,
                title: document.title,
            }});
        }})()"""

        with _CDPSession(pg["ws"], timeout=10.0) as cdp:
            raw = cdp.eval_js(annot_js, timeout=8.0)
            res = json.loads(raw) if isinstance(raw, str) else {"ok": False}
        if res.get("ok") and isinstance(res.get("marked"), list):
            eff_dur = max(0, int(duration_ms if duration_ms is not None else 0))
            exp_at = (time.time() + eff_dur / 1000.0) if eff_dur > 0 else 0.0
            saved_rows = []
            for m in res["marked"]:
                if isinstance(m, dict):
                    col = str(m.get("color") or "")
                    saved_rows.append({
                        **m,
                        "color_ko": _COLOR_KO.get(col, col),
                        "tab_id": pg["id"],
                        "url": str(res.get("url") or pg.get("url") or ""),
                        "expires_at": exp_at,
                    })
            with _LOCK:
                _LAST_ANNOTATED.clear()
                _LAST_ANNOTATED.extend(saved_rows)
            _save_annotated(saved_rows)
        time.sleep(0.35)
        _capture_tab_screenshot(pg, on_screenshot=on_screenshot)
        return res

    return {"ok": False, "error": f"지원하지 않는 chrome_control action: {act}"}
