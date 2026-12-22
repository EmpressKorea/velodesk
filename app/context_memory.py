"""VeloDesk Structured Conversational & Environment Context Engine.

Replaces brittle keyword/regex routing with genuine multi-turn discourse memory:
  - Episodic turn memory (last 12 turns) storing user utterance, clean assistant reply,
    AND exact structured tool-action traces (device, app, query/title, outcome).
  - Derived live focus state (focus_device, focus_app, focus_media, focus_project, recent_entities)
    updated strictly from real executed actions + 0 ms cached live Smart TV state.
  - Lightweight JSON persistence (30 min TTL) so restarts never cause conversational amnesia.
  - Context-aware PC screen pre-capture guard so generic pronouns ('이거/저기/화면/눌러')
    never inject a misleading PC Chrome screenshot when the user is conversing about another device.
"""
from __future__ import annotations

import json
import re
import threading
import time
from typing import Any, Optional

import win_native

_CONTEXT_FILE = win_native.data_dir() / "session-context.json"
_FOCUS_TTL_S = 1800.0  # 30 minutes
_MAX_TURNS = 12
_MAX_ENTITIES = 8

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


class ConversationMemory:
    """Thread-safe episodic conversation & environment state shared across all AI engines."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._turns: list[dict[str, Any]] = []
        self._focus_device: str = ""   # "tv" | "pc" | "remote" | ""
        self._focus_app: str = ""
        self._focus_media: str = ""
        self._focus_project: str = ""
        self._focus_wall_ts: float = 0.0
        self._recent_entities: list[str] = []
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
        with self._lock:
            self._turns.clear()
            self._focus_device = ""
            self._focus_app = ""
            self._focus_media = ""
            self._focus_project = ""
            self._focus_wall_ts = 0.0
            self._recent_entities.clear()
            self._persist_locked()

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
        if not e:
            return
        self._recent_entities = [x for x in self._recent_entities if x.lower() != e.lower()]
        self._recent_entities.append(e)
        if len(self._recent_entities) > _MAX_ENTITIES:
            self._recent_entities = self._recent_entities[-_MAX_ENTITIES:]

    def apply_action(self, rec: dict[str, Any]) -> None:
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
                if ent and tool in ("youtube_search", "open_url"):
                    self._focus_media = ent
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
    ) -> None:
        u = (user_text or "").strip()
        a = (assistant_text or "").strip()
        if a.startswith("__SILENT_PLAY__:"):
            a = a[len("__SILENT_PLAY__:"):].strip()
        if not u and not a:
            return
        act_list = list(actions or [])
        with self._lock:
            self._turns.append({
                "ts": time.strftime("%H:%M:%S"),
                "user": u[:360],
                "assistant": a[:480],
                "actions": [
                    {
                        "tool": str(x.get("tool") or ""),
                        "target": str(x.get("target") or ""),
                        "app": str(x.get("app") or ""),
                        "summary": str(x.get("summary") or "")[:160],
                    }
                    for x in act_list[:6]
                ],
            })
            if len(self._turns) > _MAX_TURNS:
                self._turns = self._turns[-_MAX_TURNS:]
            self._persist_locked()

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
        """Only auto-attach a PC screenshot when the user is actually referring to the PC screen.
        When conversation focus is Smart TV, generic words like '이거/저기/화면/눌러' refer to the TV,
        NOT PC Chrome — unless the user explicitly mentions the PC/computer screen/window."""
        if mode == "guide":
            return True
        if self.is_tv_focus():
            return bool(_EXPLICIT_PC_SCREEN_RE.search(user_text or ""))
        return bool(_GENERAL_SCREEN_RE.search(user_text or ""))

    def build_history_messages(
        self,
        fallback_history: Optional[list[dict[str, str]]] = None,
        max_turns: int = 10,
    ) -> list[dict[str, str]]:
        """Build rich multi-turn LLM messages that include factual [Executed: ...] traces
        so the AI genuinely remembers what device, app, video, or project each turn acted on."""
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

        msgs = []
        for t in turns:
            if t.get("user"):
                msgs.append({"role": "user", "content": t["user"]})
            acts = [a["summary"] for a in (t.get("actions") or []) if a.get("summary")]
            asst = t.get("assistant") or ""
            if acts:
                asst = f"[Executed: {' ; '.join(acts)}]\n{asst}".strip()
            if asst:
                msgs.append({"role": "assistant", "content": asst})
        return msgs

    def build_context_block(self, desktop_ctx: str = "") -> str:
        """Build a live, non-hardcoded conversational & environment state block for the system prompt."""
        st = self.get_state()
        lines = ["[CONVERSATION & ENVIRONMENT STATE]"]

        # 1. Active conversational focus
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

        # 2. Live Smart TV state (0 ms non-blocking RAM check of active socket)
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

        if st["focus_project"]:
            lines.append(f"- Last discussed workspace project: {st['focus_project']}")
        if st["recent_entities"]:
            lines.append("- Recently mentioned items/topics: " + " · ".join(st["recent_entities"][-6:]))

        # 3. PC desktop window state (clearly labeled as PC so LLM never conflates PC Chrome with TV!)
        if desktop_ctx:
            compact_pc = " / ".join(ln.strip() for ln in desktop_ctx.splitlines() if ln.strip())
            lines.append(f"- PC Desktop windows (separate from Smart TV): {compact_pc[:360]}")

        return "\n".join(lines)


_MEMORY = ConversationMemory()


def get_memory() -> ConversationMemory:
    return _MEMORY
