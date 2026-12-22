"""VeloDesk Structured Conversational Memory & Verified-Success Long-Term Learning Engine.

3-Tier Architecture:
  1. Short-Term Working Context (last 12 episodic turns, 30 min TTL):
     Stores exact user utterances, clean assistant replies, AND structured tool-action traces
     (device, app, media title, outcome) + 0 ms live Smart TV state.
  2. Verified-Success Long-Term Memory (local SQLite `memory.db`, 90-day retention):
     - Auto-redacts secrets/API keys/passwords/card numbers BEFORE writing to disk.
     - NEVER learns from errors or rejected actions!
       * Any failed tool execution -> `failed` (excluded from learning).
       * Any turn followed by user correction/rejection ("아니", "그거 말고", "꺼라고", "잘못", "안 나와")
         automatically downgrades the prior `pending` turn to `corrected` (excluded from learning).
       * Only problem-free turns confirmed by positive feedback, natural continuation, or 45s clean
         playback/idle are promoted to `verified_ok` and used for preference learning & recall!
  3. Fast Millisecond Recall (`recall_verified` + compact `build_learned_summary`):
     Lets both cloud AIs and local Ollama (`velodesk-brain`) recall verified past media, habits,
     and conversations ("아까 아침에 들던 클래식", "어제 TV에서 보던 영상") with zero token bloat.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import win_native

_CONTEXT_FILE = win_native.data_dir() / "session-context.json"
_MEMORY_DB_FILE = win_native.data_dir() / "memory.db"
_FOCUS_TTL_S = 21600.0  # 6 hours active session continuity (covers a full work block)
_VERIFY_DELAY_S = 45.0  # clean seconds without correction before auto-promoting pending -> verified_ok
_RETENTION_DAYS = 90
_MAX_TURNS = 60         # 60 turns in live working memory (+ unlimited 90-day SQLite long-term DB)
_MAX_ENTITIES = 20

_TV_APP_LABELS = {
    "com.google.android.youtube.tv": "YouTube",
    "com.google.android.youtube.tvmusic": "YouTube Music",
    "com.netflix.ninja": "Netflix",
    "com.disney.disneyplus": "Disney+",
    "net.cj.cjhv.gs.tving": "TVING",
    "com.coupang.mobile.play": "Coupang Play",
    "com.amazon.amazonvideo.livingroom": "Prime Video",
    "com.apple.atve.androidtv.appletv": "Apple TV",
    "com.spotify.tv.android": "Spotify",
    "tv.twitch.android.app": "Twitch",
    "com.google.android.apps.tv.launcherx": "Google TV Home",
}

_EXPLICIT_PC_SCREEN_RE = re.compile(
    r"(?:컴퓨터\s*화면|pc\s*화면|피씨\s*화면|내\s*화면|모니터|크롬|브라우저|이\s*창|현재\s*창|"
    r"스크린샷|화면\s*캡처|에러|오류|코드|메모장|엑셀|탐색기|터미널|desktop|this\s+window|screenshot)",
    re.I,
)
_GENERAL_SCREEN_RE = re.compile(
    r"(?:화면|스크린|지금\s*보|현재\s*창|이\s*창|이거|이것|여기|저기|버튼|메뉴|클릭|눌러|입력해|적어|써줘|"
    r"에러|오류|읽어|요약해|어디\s*있|표시해|안내해|창\s*보|보고\s*|screen|click|this\s+window|what(?:'s| is)\s+on)",
    re.I,
)

# Detects user corrections / complaints / rejections of the IMMEDIATELY preceding turn so mistakes are NEVER learned!
_CORRECTION_RE = re.compile(
    r"(?:^|\s)(?:아니(?:야|요|지|라고)?|그거\s*말고|이거\s*말고|컴퓨터\s*말고|pc\s*말고|피씨\s*말고|"
    r"잘못|틀렸|이상해|엉뚱한|왜\s*(?:컴퓨터|pc|피씨|크롬|티비|tv|이걸|그걸|또)|"
    r"이미\s*(?:담은|한|했|열|보낸)\s*(?:거|게)\s*아냐|담았(?:잖아|는데)|"
    r"꺼라고|끄라고|들으면\s*안\s*돼|틀면\s*안\s*돼|안\s*됐|안\s*돼|안\s*나와|안\s*켜|안\s*꺼|작동\s*안|"
    r"멈춰\s*버렸|멈췄어|못\s*알아듣|못\s*알아들|이해\s*못|다시\s*해|취소해|wrong|not\s+that|stop\s+that)",
    re.I,
)
_POSITIVE_ACK_RE = re.compile(
    r"(?:고마워|감사|좋아|완벽|잘했|맞아|응\s*됐어|오케이|굿|thanks|thank\s+you|perfect|great|nice)",
    re.I,
)

_SECRET_PATTERNS = (
    re.compile(r"(?i)(api[_-]?key|secret|token|password|passwd|pwd|authorization|bearer)\s*[:=]\s*['\"]?([^\s'\",;]{6,})"),
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{20,}|xox[baprs]-[A-Za-z0-9-]{12,})\b"),
    re.compile(r"\b(?:\d{4}[-\s]?){3}\d{4}\b"),  # 16-digit card numbers
)


def redact_secrets(text: str) -> str:
    """Mask API keys, passwords, tokens, and card numbers before persisting any conversation."""
    s = str(text or "")
    s = _SECRET_PATTERNS[0].sub(lambda m: f"{m.group(1)}=[REDACTED]", s)
    for pat in _SECRET_PATTERNS[1:]:
        s = pat.sub("[REDACTED]", s)
    return s


def _friendly_tv_app(raw_app: str) -> str:
    s = (raw_app or "").strip()
    if not s:
        return ""
    low = s.lower()
    if low in _TV_APP_LABELS:
        return _TV_APP_LABELS[low]
    if "youtube" in low:
        return "YouTube"
    if "netflix" in low:
        return "Netflix"
    if "disney" in low:
        return "Disney+"
    if "launcher" in low or low == "home":
        return "Google TV Home"
    return s


def summarize_tool_execution(fn_name: str, fn_args: dict[str, Any], result_text: str) -> dict[str, Any]:
    """Turn a raw tool call + JSON output into a compact, factual episodic action record."""
    data: dict[str, Any] = {}
    try:
        parsed = json.loads(result_text)
        if isinstance(parsed, dict):
            data = parsed
    except Exception:
        pass

    ok = bool(data.get("ok", True))
    rec: dict[str, Any] = {
        "tool": fn_name,
        "ok": ok,
        "target": "",
        "app": "",
        "entity": "",
        "summary": "",
    }

    if fn_name == "smart_tv_control":
        act = str(fn_args.get("action") or "").lower()
        dev = str(data.get("device") or "Smart TV")
        app = _friendly_tv_app(str(data.get("app") or data.get("current_app") or fn_args.get("app") or ("YouTube" if act == "play_youtube" else "")))
        title = str(data.get("title") or fn_args.get("query") or fn_args.get("text") or "").strip()
        keys = data.get("keys_sent") or fn_args.get("keys")
        rec["target"] = "" if act == "power_off" else "tv"
        rec["app"] = app or "Smart TV"
        rec["entity"] = title[:100]
        parts = [f"Smart TV({dev}) {act}"]
        if app:
            parts.append(f"app={app}")
        if title:
            parts.append(f"item='{title[:60]}'")
        elif keys:
            parts.append(f"keys={keys}")
        if not ok and data.get("error"):
            parts.append(f"ERR={str(data['error'])[:60]}")
        rec["summary"] = ", ".join(parts)
        return rec

    if fn_name == "youtube_search":
        played = data.get("played") if isinstance(data.get("played"), dict) else {}
        title = str(played.get("title") or fn_args.get("query") or "").strip()
        rec["target"] = "pc"
        rec["app"] = "PC Chrome (YouTube)"
        rec["entity"] = title[:100]
        rec["summary"] = f"PC Chrome YouTube {'play' if played else 'search'} '{title[:60]}'" + ("" if ok else " (FAILED)")
        return rec

    if fn_name == "chrome_control":
        act = str(fn_args.get("action") or "snapshot")
        title = str(data.get("title") or "")
        url = str(data.get("url") or fn_args.get("url") or "")
        clicked = str(data.get("clicked") or fn_args.get("text") or "")
        typed = str(data.get("typed") or fn_args.get("value") or "")
        rec["target"] = "pc"
        rec["app"] = "PC Chrome (9222)"
        if act == "annotate" and isinstance(data.get("marked"), list) and data["marked"]:
            bits = []
            for m in data["marked"][:4]:
                rk = m.get("rank", "")
                ref_i = m.get("ref", "")
                itxt = str(m.get("item_text") or m.get("badge") or "")[:36]
                bits.append(f"#{rk}(ref={ref_i},{m.get('color','')}) {itxt}")
            joined = " | ".join(bits)
            rec["entity"] = joined[:120]
            rec["summary"] = f"PC Chrome annotate: {joined[:140]}"
            return rec
        rec["entity"] = (clicked or typed or title or url)[:100]
        rec["url"] = url[:160]
        if data.get("cart_confirmed"):
            rec["cart_confirmed"] = True
        detail = clicked or typed or url[:60] or title[:50]
        suffix = " [cart_confirmed]" if data.get("cart_confirmed") else ""
        if not ok:
            err_s = str(data.get("error") or title or "error")[:50]
            suffix += f" (FAILED: {err_s})"
        rec["summary"] = f"PC Chrome {act}" + (f" '{detail[:60]}'" if detail else "") + suffix
        return rec

    if fn_name == "open_url":
        u = str(fn_args.get("url") or "")
        rec["target"] = "pc"
        rec["app"] = "PC Chrome"
        rec["entity"] = u[:100]
        rec["summary"] = f"PC Chrome open {u[:70]}"
        return rec

    if fn_name == "launch_app":
        app = str(fn_args.get("app") or "")
        rec["target"] = "pc"
        rec["app"] = app
        rec["entity"] = app
        rec["summary"] = f"PC launch '{app}'"
        return rec

    if fn_name in ("desktop_act", "desktop_script", "desktop_window"):
        fg = str(data.get("after_foreground") or fn_args.get("window") or "")
        rec["target"] = "pc"
        rec["app"] = fg[:60] or "PC Desktop"
        rec["summary"] = f"PC {fn_name}" + (f" ({fg[:50]})" if fg else "")
        return rec

    if fn_name == "browser_tab_control":
        act = str(fn_args.get("action") or "")
        rec["target"] = "pc"
        rec["app"] = "PC Chrome"
        rec["summary"] = f"PC Chrome tabs {act}"
        return rec

    if fn_name == "workspace_lookup":
        proj = str(fn_args.get("project") or fn_args.get("query") or "").strip()
        rec["target"] = ""  # Do NOT overwrite device focus just for a knowledge lookup
        rec["app"] = "workspace"
        rec["entity"] = proj[:80]
        rec["summary"] = f"workspace_lookup({fn_args.get('action', 'summary')}, '{proj[:50]}')"
        return rec

    if fn_name == "recall_memory":
        q = str(fn_args.get("query") or fn_args.get("action") or "")
        rec["target"] = ""
        rec["app"] = "memory"
        rec["summary"] = f"recall_memory('{q[:40]}')"
        return rec

    if fn_name == "remote_device_control":
        tgt = str(fn_args.get("target") or fn_args.get("host") or "")
        cmd = str(fn_args.get("command") or fn_args.get("action") or "")
        rec["target"] = "remote"
        rec["app"] = tgt or "Remote Device"
        rec["entity"] = cmd
        rec["summary"] = f"Remote({tgt}) {cmd}"
        return rec

    if fn_name == "media_volume":
        act = str(fn_args.get("action") or "")
        rec["target"] = "pc"
        rec["app"] = "PC Audio"
        rec["summary"] = f"PC volume/media {act}"
        return rec

    if fn_name == "web_search":
        q = str(fn_args.get("query") or "")
        rec["entity"] = q[:80]
        rec["summary"] = f"web_search '{q[:60]}'"
        return rec

    rec["summary"] = f"{fn_name}({'ok' if ok else 'err'})"
    return rec


class VerifiedMemoryStore:
    """Local-only SQLite long-term conversation & verified-success preference store.
    Only `verified_ok` rows are ever recalled or learned from; `failed` and `corrected` rows
    are strictly quarantined so mistakes NEVER poison future behavior."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self._path = Path(db_path) if db_path else _MEMORY_DB_FILE
        self._lock = threading.Lock()
        self._init_db()

    @contextmanager
    def _connect(self):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self._path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._lock:
            try:
                with self._connect() as conn:
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS episodes (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            ts REAL NOT NULL,
                            date_str TEXT NOT NULL,
                            time_str TEXT NOT NULL,
                            user_text TEXT NOT NULL,
                            assistant_text TEXT NOT NULL,
                            actions_json TEXT NOT NULL,
                            device TEXT NOT NULL DEFAULT '',
                            app TEXT NOT NULL DEFAULT '',
                            media_title TEXT NOT NULL DEFAULT '',
                            quality_status TEXT NOT NULL DEFAULT 'pending',
                            note TEXT NOT NULL DEFAULT ''
                        )
                        """
                    )
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_ep_status_ts ON episodes(quality_status, ts DESC)")
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_ep_date ON episodes(date_str)")
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_ep_device ON episodes(device)")
                    cutoff = time.time() - (_RETENTION_DAYS * 86400)
                    conn.execute("DELETE FROM episodes WHERE ts < ?", (cutoff,))
            except Exception:
                pass

    def promote_aged_pending(self, now_ts: Optional[float] = None) -> int:
        """Promote pending problem-free turns older than _VERIFY_DELAY_S to verified_ok."""
        now = now_ts if now_ts is not None else time.time()
        cutoff = now - _VERIFY_DELAY_S
        with self._lock:
            try:
                with self._connect() as conn:
                    cur = conn.execute(
                        "UPDATE episodes SET quality_status='verified_ok', note='clean_timeout_verified' "
                        "WHERE quality_status='pending' AND ts <= ?",
                        (cutoff,),
                    )
                    return int(cur.rowcount or 0)
            except Exception:
                return 0

    def handle_incoming_feedback(self, user_text: str, now_ts: Optional[float] = None) -> str:
        """Evaluate whether the user's new utterance corrects or confirms the immediately preceding
        pending turn. Returns 'corrected' | 'confirmed' | 'neutral'."""
        now = now_ts if now_ts is not None else time.time()
        txt = (user_text or "").strip()
        is_corr = bool(_CORRECTION_RE.search(txt))
        is_pos = bool(_POSITIVE_ACK_RE.search(txt)) and (not is_corr)
        with self._lock:
            try:
                with self._connect() as conn:
                    row = conn.execute(
                        "SELECT id, ts FROM episodes WHERE quality_status='pending' ORDER BY id DESC LIMIT 1"
                    ).fetchone()
                    if not row:
                        return "neutral"
                    age = now - float(row["ts"])
                    if is_corr and age <= 180.0:
                        conn.execute(
                            "UPDATE episodes SET quality_status='corrected', note=? WHERE id=?",
                            (f"user_correction: {redact_secrets(txt)[:80]}", row["id"]),
                        )
                        return "corrected"
                    if is_pos:
                        conn.execute(
                            "UPDATE episodes SET quality_status='verified_ok', note='user_confirmed' WHERE id=?",
                            (row["id"],),
                        )
                        return "confirmed"
                    conn.execute(
                        "UPDATE episodes SET quality_status='verified_ok', note='clean_progression' WHERE id=?",
                        (row["id"],),
                    )
                    return "confirmed"
            except Exception:
                return "neutral"

    def insert_episode(
        self,
        user_text: str,
        assistant_text: str,
        actions: list[dict[str, Any]],
        had_error: bool = False,
        now_ts: Optional[float] = None,
    ) -> tuple[int, str]:
        """Insert a redacted episode with strict quality gating."""
        now = now_ts if now_ts is not None else time.time()
        dt = datetime.fromtimestamp(now)
        safe_u = redact_secrets(user_text)[:500]
        safe_a = redact_secrets(assistant_text)[:700]

        any_tool_failed = had_error or any(not bool(a.get("ok", True)) for a in actions)
        hollow_err = bool(re.search(r"(?:오류|실패|찾지 못했|연결할 수 없|지원하지 않)", safe_a)) and not actions

        device = ""
        app = ""
        media = ""
        for a in reversed(actions):
            if not device and a.get("target"):
                device = str(a["target"])
            if not app and a.get("app"):
                app = str(a["app"])
            if not media and a.get("entity"):
                media = redact_secrets(str(a["entity"]))[:140]

        if any_tool_failed or hollow_err:
            status = "failed"
            note = "tool_or_exec_error"
        elif _CORRECTION_RE.search(safe_u):
            status = "pending"
            note = "repair_action_pending"
        elif _POSITIVE_ACK_RE.search(safe_u) and not actions:
            status = "verified_ok"
            note = "positive_ack"
        else:
            status = "pending"
            note = "awaiting_verification"

        safe_acts = [
            {
                "tool": str(a.get("tool") or ""),
                "ok": bool(a.get("ok", True)),
                "target": str(a.get("target") or ""),
                "app": str(a.get("app") or ""),
                "entity": redact_secrets(str(a.get("entity") or ""))[:120],
                "summary": redact_secrets(str(a.get("summary") or ""))[:180],
            }
            for a in actions[:6]
        ]

        with self._lock:
            try:
                with self._connect() as conn:
                    cur = conn.execute(
                        """
                        INSERT INTO episodes
                        (ts, date_str, time_str, user_text, assistant_text, actions_json, device, app, media_title, quality_status, note)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            now,
                            dt.strftime("%Y-%m-%d"),
                            dt.strftime("%H:%M:%S"),
                            safe_u,
                            safe_a,
                            json.dumps(safe_acts, ensure_ascii=False),
                            device,
                            app,
                            media,
                            status,
                            note,
                        ),
                    )
                    return int(cur.lastrowid or 0), status
            except Exception:
                return 0, "error"

    def recall_verified(
        self,
        action: str = "search",
        query: str = "",
        device: str = "",
        days: int = 30,
        limit: int = 8,
    ) -> dict[str, Any]:
        """Recall ONLY verified-success (`verified_ok`) history, media, or learned preferences."""
        self.promote_aged_pending()
        act = (action or "search").strip().lower()
        lim = max(1, min(20, int(limit or 8)))
        since_ts = time.time() - max(1, int(days or 30)) * 86400

        with self._lock:
            try:
                with self._connect() as conn:
                    if act == "stats":
                        rows = conn.execute(
                            "SELECT quality_status, COUNT(*) AS cnt FROM episodes GROUP BY quality_status"
                        ).fetchall()
                        counts = {str(r["quality_status"]): int(r["cnt"]) for r in rows}
                        return {
                            "ok": True,
                            "db_path": str(self._path),
                            "verified_ok": counts.get("verified_ok", 0),
                            "pending": counts.get("pending", 0),
                            "corrected_excluded": counts.get("corrected", 0),
                            "failed_excluded": counts.get("failed", 0),
                            "total": sum(counts.values()),
                        }

                    if act == "preferences":
                        devs = conn.execute(
                            "SELECT device, app, COUNT(*) AS cnt FROM episodes "
                            "WHERE quality_status='verified_ok' AND ts >= ? AND device != '' "
                            "GROUP BY device, app ORDER BY cnt DESC LIMIT 6",
                            (since_ts,),
                        ).fetchall()
                        medias = conn.execute(
                            "SELECT media_title, device, app, COUNT(*) AS cnt, MAX(date_str) AS last_date FROM episodes "
                            "WHERE quality_status='verified_ok' AND ts >= ? AND media_title != '' "
                            "GROUP BY media_title, device ORDER BY cnt DESC, MAX(ts) DESC LIMIT ?",
                            (since_ts, lim),
                        ).fetchall()
                        return {
                            "ok": True,
                            "top_devices": [dict(r) for r in devs],
                            "top_verified_media": [dict(r) for r in medias],
                        }

                    if act == "recent_media":
                        sql = (
                            "SELECT date_str, time_str, device, app, media_title, user_text FROM episodes "
                            "WHERE quality_status='verified_ok' AND ts >= ? AND media_title != '' "
                        )
                        params: list[Any] = [since_ts]
                        if device:
                            sql += "AND device = ? "
                            params.append(device.lower())
                        if query:
                            like = f"%{query.strip()}%"
                            sql += "AND (media_title LIKE ? OR user_text LIKE ? OR app LIKE ?) "
                            params.extend([like, like, like])
                        sql += "ORDER BY ts DESC LIMIT ?"
                        params.append(lim)
                        rows = conn.execute(sql, params).fetchall()
                        return {"ok": True, "count": len(rows), "items": [dict(r) for r in rows]}

                    sql = (
                        "SELECT date_str, time_str, device, app, media_title, user_text, assistant_text, actions_json "
                        "FROM episodes WHERE quality_status='verified_ok' AND ts >= ? "
                    )
                    params = [since_ts]
                    if device:
                        sql += "AND device = ? "
                        params.append(device.lower())
                    q = (query or "").strip()
                    if q:
                        tokens = [t for t in re.split(r"\s+", q) if len(t) >= 1][:5]
                        for tok in tokens:
                            like = f"%{tok}%"
                            sql += "AND (user_text LIKE ? OR assistant_text LIKE ? OR media_title LIKE ? OR app LIKE ? OR actions_json LIKE ?) "
                            params.extend([like, like, like, like, like])
                    sql += "ORDER BY ts DESC LIMIT ?"
                    params.append(lim)
                    rows = conn.execute(sql, params).fetchall()
                    out = []
                    for r in rows:
                        d = dict(r)
                        try:
                            acts = json.loads(d.pop("actions_json") or "[]")
                            d["actions"] = [a.get("summary", "") for a in acts if a.get("summary")]
                        except Exception:
                            d["actions"] = []
                        out.append(d)
                    return {"ok": True, "count": len(out), "matches": out}
            except Exception as e:
                return {"ok": False, "error": str(e)}

    def build_learned_summary(self, max_chars: int = 480) -> str:
        """Synthesize a lean, verified-only preference & recent-media card (0 failed/corrected data!)."""
        self.promote_aged_pending()
        prefs = self.recall_verified(action="preferences", days=30, limit=5)
        if not prefs.get("ok"):
            return ""
        devs = prefs.get("top_devices") or []
        medias = prefs.get("top_verified_media") or []
        if not devs and not medias:
            return ""
        lines = ["[VERIFIED LEARNED HABITS (from problem-free successful turns only)]"]
        if devs:
            dev_bits = [f"{d['device'].upper()}/{d['app']}({d['cnt']}x)" for d in devs[:4]]
            lines.append("- Preferred verified devices/apps: " + ", ".join(dev_bits))
        if medias:
            m_bits = [f"'{m['media_title'][:42]}' ({m['device'] or m['app']}, {m['last_date']})" for m in medias[:4]]
            lines.append("- Recently enjoyed verified items: " + " · ".join(m_bits))
        return "\n".join(lines)[:max_chars]

    def clear_all(self) -> None:
        with self._lock:
            try:
                with self._connect() as conn:
                    conn.execute("DELETE FROM episodes")
            except Exception:
                pass


class ConversationMemory:
    """Thread-safe episodic conversation & environment state + verified-success long-term memory."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self._lock = threading.Lock()
        self._turns: list[dict[str, Any]] = []
        self._focus_device: str = ""   # "tv" | "pc" | "remote" | ""
        self._focus_app: str = ""
        self._focus_media: str = ""
        self._focus_project: str = ""
        self._focus_wall_ts: float = 0.0
        self._recent_entities: list[str] = []
        self.store = VerifiedMemoryStore(db_path=db_path)
        self._load_persisted()

    def _load_persisted(self) -> None:
        if not _CONTEXT_FILE.exists():
            return
        try:
            raw = json.loads(_CONTEXT_FILE.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return
            saved_at = float(raw.get("saved_at") or 0.0)
            if (time.time() - saved_at) > _FOCUS_TTL_S:
                return
            self._turns = list(raw.get("turns") or [])[-_MAX_TURNS:]
            self._focus_device = str(raw.get("focus_device") or "")
            self._focus_app = str(raw.get("focus_app") or "")
            self._focus_media = str(raw.get("focus_media") or "")
            self._focus_project = str(raw.get("focus_project") or "")
            self._focus_wall_ts = float(raw.get("focus_wall_ts") or 0.0)
            self._recent_entities = list(raw.get("recent_entities") or [])[-_MAX_ENTITIES:]
        except Exception:
            pass

    def _persist_locked(self) -> None:
        try:
            payload = {
                "saved_at": time.time(),
                "focus_device": self._focus_device,
                "focus_app": self._focus_app,
                "focus_media": self._focus_media,
                "focus_project": self._focus_project,
                "focus_wall_ts": self._focus_wall_ts,
                "recent_entities": self._recent_entities[-_MAX_ENTITIES:],
                "turns": self._turns[-_MAX_TURNS:],
            }
            _CONTEXT_FILE.parent.mkdir(parents=True, exist_ok=True)
            _CONTEXT_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def clear(self) -> None:
        """Clear short-term working session ONLY (long-term verified memory is preserved)."""
        with self._lock:
            self._turns.clear()
            self._focus_device = ""
            self._focus_app = ""
            self._focus_media = ""
            self._focus_project = ""
            self._focus_wall_ts = 0.0
            self._recent_entities.clear()
            self._persist_locked()

    def clear_long_term(self) -> None:
        self.clear()
        self.store.clear_all()

    def set_focus(self, device: str, app: str = "", media: str = "") -> None:
        with self._lock:
            self._focus_device = device
            if app:
                self._focus_app = app
            elif not device:
                self._focus_app = ""
            if media:
                self._focus_media = media[:120]
                self._push_entity_locked(media[:80])
            elif not device:
                self._focus_media = ""
            self._focus_wall_ts = time.time() if device else 0.0
            self._persist_locked()

    def _push_entity_locked(self, entity: str) -> None:
        e = (entity or "").strip()
        if not e or len(e) < 2 or len(e) > 90:
            return
        if e.startswith(("#1(", "http://", "https://")) or re.search(
            r"^(?:검색|확인|닫기|장바구니\s*가기|장바구니\s*담기|301\s+moved|404\s+not|403\s+forbid|failed:)",
            e,
            re.I,
        ):
            return
        self._recent_entities = [x for x in self._recent_entities if x.lower() != e.lower()]
        self._recent_entities.append(e)
        if len(self._recent_entities) > 6:
            self._recent_entities = self._recent_entities[-6:]

    def apply_action(self, rec: dict[str, Any]) -> None:
        if not bool(rec.get("ok", True)):
            return
        with self._lock:
            tool = str(rec.get("tool") or "")
            tgt = str(rec.get("target") or "")
            app = str(rec.get("app") or "")
            ent = str(rec.get("entity") or "")
            if tool == "smart_tv_control":
                if not tgt:  # power_off
                    self._focus_device = ""
                    self._focus_app = ""
                    self._focus_media = ""
                    self._focus_wall_ts = 0.0
                else:
                    self._focus_device = "tv"
                    if app:
                        self._focus_app = app
                    if ent:
                        self._focus_media = ent
                    self._focus_wall_ts = time.time()
            elif tgt in ("pc", "remote"):
                self._focus_device = tgt
                if app:
                    self._focus_app = app
                if tool in ("youtube_search", "open_url", "chrome_control"):
                    media_val = ent or str(rec.get("url") or "")
                    if media_val:
                        self._focus_media = media_val[:120]
                self._focus_wall_ts = time.time()
            if tool == "workspace_lookup" and ent:
                self._focus_project = ent
            if ent:
                self._push_entity_locked(ent)
            self._persist_locked()

    def record_turn(
        self,
        user_text: str,
        assistant_text: str,
        actions: Optional[list[dict[str, Any]]] = None,
        had_error: bool = False,
        now_ts: Optional[float] = None,
    ) -> str:
        """Record turn in short-term working memory AND verified-success long-term SQLite store.
        Returns the quality_status assigned ('pending' | 'verified_ok' | 'failed')."""
        u = (user_text or "").strip()
        a = (assistant_text or "").strip()
        if a.startswith("__SILENT_PLAY__:"):
            a = a[len("__SILENT_PLAY__:"):].strip()
        if not u and not a:
            return "ignored"
        act_list = list(actions or [])

        self.store.handle_incoming_feedback(u, now_ts=now_ts)
        _ep_id, status = self.store.insert_episode(u, a, act_list, had_error=had_error, now_ts=now_ts)

        clean_asst = re.sub(r"^\s*\[Executed:[^\]]*\]\s*", "", a).strip()
        ts_val = float(now_ts) if now_ts is not None else time.time()
        with self._lock:
            self._turns.append({
                "ts": time.strftime("%H:%M:%S", time.localtime(ts_val)),
                "wall_ts": ts_val,
                "user": redact_secrets(u)[:360],
                "assistant": redact_secrets(clean_asst)[:480],
                "actions": [
                    {
                        "tool": str(x.get("tool") or ""),
                        "target": str(x.get("target") or ""),
                        "app": str(x.get("app") or ""),
                        "summary": redact_secrets(str(x.get("summary") or ""))[:160],
                    }
                    for x in act_list[:6]
                ],
            })
            if len(self._turns) > _MAX_TURNS:
                self._turns = self._turns[-_MAX_TURNS:]
            self._persist_locked()
        return status

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            age = (time.time() - self._focus_wall_ts) if self._focus_wall_ts else 1e9
            active = self._focus_device if age <= _FOCUS_TTL_S else ""
            return {
                "focus_device": active,
                "focus_app": self._focus_app if active else "",
                "focus_media": self._focus_media if active else "",
                "focus_project": self._focus_project,
                "focus_age_s": round(age, 1) if self._focus_wall_ts else None,
                "recent_entities": list(self._recent_entities),
                "turn_count": len(self._turns),
            }

    def is_tv_focus(self) -> bool:
        return self.get_state()["focus_device"] == "tv"

    def should_auto_capture_pc_screen(self, user_text: str, mode: str = "act") -> bool:
        if mode == "guide":
            return True
        if self.is_tv_focus():
            return bool(_EXPLICIT_PC_SCREEN_RE.search(user_text or ""))
        return bool(_GENERAL_SCREEN_RE.search(user_text or ""))

    def build_history_messages(
        self,
        fallback_history: Optional[list[dict[str, str]]] = None,
        max_turns: int = 10,
        max_chars: int = 4500,
        max_gap_s: float = 1200.0,
    ) -> list[dict[str, str]]:
        with self._lock:
            turns = list(self._turns[-max_turns:])

        if not turns and fallback_history:
            msgs: list[dict[str, str]] = []
            for h in fallback_history[-max_turns:]:
                if h.get("user"):
                    msgs.append({"role": "user", "content": h["user"]})
                if h.get("assistant"):
                    msgs.append({"role": "assistant", "content": h["assistant"]})
            return msgs

        def _turn_ts(t: dict[str, Any]) -> Optional[float]:
            if t.get("wall_ts"):
                return float(t["wall_ts"])
            s = str(t.get("ts") or "")
            if len(s) == 8 and s[2] == ":" and s[5] == ":":
                try:
                    hh, mm, ss = int(s[:2]), int(s[3:5]), int(s[6:8])
                    return float(hh * 3600 + mm * 60 + ss)
                except Exception:
                    return None
            return None

        pairs: list[list[dict[str, str]]] = []
        used = 0
        prev_ts: Optional[float] = None
        for t in reversed(turns):
            cur_ts = _turn_ts(t)
            if pairs and prev_ts is not None and cur_ts is not None:
                gap = prev_ts - cur_ts
                if gap < 0:
                    gap += 86400.0
                if gap > max_gap_s:
                    break
            prev_ts = cur_ts
            pair: list[dict[str, str]] = []
            u = t.get("user") or ""
            acts = [a["summary"] for a in (t.get("actions") or []) if a.get("summary")]
            asst = re.sub(r"^\s*\[Executed:[^\]]*\]\s*", "", str(t.get("assistant") or "")).strip()
            if acts:
                asst = f"[Executed: {' ; '.join(acts)}]\n{asst}".strip()
            cost = len(u) + len(asst)
            if pairs and (used + cost) > max_chars:
                break
            if u:
                pair.append({"role": "user", "content": u})
            if asst:
                pair.append({"role": "assistant", "content": asst})
            if pair:
                pairs.append(pair)
                used += cost
        msgs = []
        for pair in reversed(pairs):
            msgs.extend(pair)
        return msgs

    def build_learned_summary(self, max_chars: int = 480) -> str:
        return self.store.build_learned_summary(max_chars=max_chars)

    def build_context_block(self, desktop_ctx: str = "") -> str:
        st = self.get_state()
        lines = ["[CONVERSATION & ENVIRONMENT STATE]"]

        fdev = st["focus_device"]
        if fdev == "tv":
            age_s = int(st["focus_age_s"] or 0)
            desc = f"Smart TV (active {age_s}s ago"
            if st["focus_app"]:
                desc += f", app: {st['focus_app']}"
            if st["focus_media"]:
                desc += f", last item: '{st['focus_media']}'"
            desc += ")"
            lines.append(f"- Current conversation focus: {desc}")
        elif fdev == "pc":
            age_s = int(st["focus_age_s"] or 0)
            desc = f"PC Desktop (active {age_s}s ago"
            if st["focus_app"]:
                desc += f", app: {st['focus_app']}"
            if st["focus_media"]:
                desc += f", last item: '{st['focus_media']}'"
            desc += ")"
            lines.append(f"- Current conversation focus: {desc}")
        elif fdev == "remote":
            lines.append(f"- Current conversation focus: Remote device ({st['focus_app']})")
        else:
            lines.append("- Current conversation focus: None yet (fresh topic)")

        try:
            import tv_control
            snap = tv_control.get_live_tv_snapshot()
            if snap:
                tv_parts = []
                for d in snap:
                    pwr = "ON" if d.get("is_on") is True else ("OFF" if d.get("is_on") is False else "connected")
                    app_name = _friendly_tv_app(str(d.get("current_app") or ""))
                    tv_parts.append(f"{d.get('name', 'TV')}: {pwr}" + (f", running={app_name}" if app_name else ""))
                if tv_parts:
                    lines.append("- Smart TV live hardware state: " + " | ".join(tv_parts))
        except Exception:
            pass

        fresh_ctx = (st["focus_age_s"] is not None) and (st["focus_age_s"] <= 900.0)
        if st["focus_project"] and fresh_ctx and st["focus_app"] == "workspace":
            lines.append(f"- Last discussed workspace project: {st['focus_project']}")
        if st["recent_entities"] and fresh_ctx:
            lines.append("- Recently mentioned items/topics: " + " · ".join(st["recent_entities"][-4:]))

        if desktop_ctx:
            compact_pc = " / ".join(ln.strip() for ln in desktop_ctx.splitlines() if ln.strip())
            lines.append(f"- PC Desktop windows (separate from Smart TV): {compact_pc[:360]}")

        try:
            import owner_chrome
            cur_pg = owner_chrome._resolve_page() if owner_chrome.is_cdp_ready(timeout=0.3) else None
            cur_tid = str((cur_pg or {}).get("id") or "")
            ann_items = (
                owner_chrome.get_annotated_items(tab_id=cur_tid)
                if (cur_tid and owner_chrome.is_annotation_visible(cur_tid))
                else []
            )
            if ann_items:
                lines.append("- Currently circled items on Chrome (for '첫 번째 거/두 번째 거/N번/색깔 담아줘·결제해줘'):")
                for a in ann_items[:6]:
                    lines.append(
                        f"  * {a.get('rank')}번 ({a.get('color_ko') or a.get('color')}, ref={a.get('ref')}): "
                        f"{a.get('badge', '')} — {str(a.get('item_text', ''))[:65]}"
                    )
        except Exception:
            pass

        learned = self.store.build_learned_summary(max_chars=420)
        if learned:
            lines.append("")
            lines.append(learned)

        return "\n".join(lines)


def handle_memory_slash_command(arg_str: str) -> tuple[bool, str]:
    """Handle `/memory [status|recent|search <q>|clear]` slash commands."""
    raw = (arg_str or "").strip()
    mem = get_memory()
    if not raw or raw.lower() in ("status", "stats", "상태"):
        st = mem.store.recall_verified(action="stats")
        if not st.get("ok"):
            return False, str(st.get("error") or "기억 조회 실패")
        return True, (
            f"**VeloDesk 검증 성공 기억(Verified Memory) 상태**\n"
            f"- 학습 완료(`verified_ok`): **{st['verified_ok']}건** · 검증 대기(`pending`): `{st['pending']}건`\n"
            f"- 자동 제외됨 — 사용자 수정(`corrected`): `{st['corrected_excluded']}건` · 실패(`failed`): `{st['failed_excluded']}건`\n"
            f"- 저장 위치: `{st['db_path']}` (로컬 전용 · 민감정보 자동 마스킹 · 90일 보관)"
        )
    parts = raw.split(None, 1)
    sub = parts[0].lower()
    rest = parts[1].strip() if len(parts) > 1 else ""
    if sub in ("clear", "reset", "삭제", "초기화"):
        mem.clear_long_term()
        return True, "장기 대화 기록과 학습된 선호도를 모두 초기화했습니다."
    if sub in ("recent", "media", "최근"):
        res = mem.store.recall_verified(action="recent_media", query=rest, days=30, limit=8)
        items = res.get("items") or []
        if not items:
            return True, "아직 검증된 미디어/재생 기록이 없습니다."
        lines = ["**최근 검증된 성공 재생 기록:**"]
        for it in items:
            lines.append(f"- `{it['date_str']} {it['time_str']}` [{it['device'] or it['app']}] **{it['media_title']}**")
        return True, "\n".join(lines)
    q = rest if sub in ("search", "검색", "find") else raw
    res = mem.store.recall_verified(action="search", query=q, days=90, limit=8)
    matches = res.get("matches") or []
    if not matches:
        return True, f"검증된 대화 기록에서 '{q}' 관련 항목을 찾지 못했습니다."
    lines = [f"**'{q}' 검증된 과거 대화 검색 결과 ({len(matches)}건):**"]
    for m in matches:
        act_str = f" · {', '.join(m['actions'][:2])}" if m.get("actions") else ""
        lines.append(f"- `{m['date_str']} {m['time_str']}` {m['user_text'][:70]}{act_str}")
    return True, "\n".join(lines)


_MEMORY = ConversationMemory()


def get_memory() -> ConversationMemory:
    return _MEMORY
