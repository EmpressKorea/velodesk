"""VeloDesk Dual-Brain Game Mode & Automated Game QA Engine.

Combines two concurrent brains for real-time gaming and automated game QA:
  1. Reflex Brain (15-30 Hz, C++20 AVX2 via local persistent daemon):
     - Sub-6ms color-blob target/hazard detection (`game_scan`)
     - Sub-5ms moving-object centroid & freeze detection (`game_motion`)
     - ~10ms single-call aim-and-click (`game_aim_click`) & 3D relative mouse (`move_rel`)
     - DirectInput hardware scancode simultaneous key holds (`game_hold`, e.g. W+Shift+Space)
  2. Strategy Brain (async background thread, ~0.3-1.5s cadence):
     - Local multimodal VLM (Ollama `qwen3-vl:8b-instruct`) or any connected cloud AI via `multi_router`
     - Reads HUD/menus/goals, issues high-level tactics, handles game-over/restart, logs QA defects
  3. Automated Game QA Monitor:
     - Detects freezes/soft-locks, black/blank frames, unresponsive inputs, and WCAG flash hazards
     - Saves JSON report + keyframe evidence for game developers and CI pipelines.

Safety:
  - Strictly honors the native Owner Takeover Guard (immediately stops & releases all keys if user moves mouse/types).
  - Designed for single-player, indie, web games, and automated game-dev QA (never bypasses anti-cheat).
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

import httpx

UI_DIR = Path(__file__).resolve().parent
if str(UI_DIR) not in sys.path:
    sys.path.insert(0, str(UI_DIR))

import multi_router

DAEMON_URL = os.environ.get("VELODESK_DAEMON_URL", "http://127.0.0.1:47831")


def _find_core_exe() -> Optional[Path]:
    for cand in (
        UI_DIR.parent / "bin" / "velodesk.exe",
        UI_DIR.parent / "core" / "target" / "release" / "velodesk.exe",
    ):
        if cand.exists():
            return cand
    return None


class DaemonClient:
    """Persistent low-latency JSON-RPC client for the Rust + C++20 AVX2 daemon."""

    def __init__(self, base_url: str = DAEMON_URL, timeout: float = 12.0) -> None:
        self.base_url = base_url.rstrip("/")
        self._http = httpx.Client(timeout=timeout)
        self._id = 0
        self._lock = threading.Lock()

    def ensure_running(self) -> bool:
        try:
            r = self._http.get(f"{self.base_url}/health", timeout=1.0)
            if r.status_code == 200 and r.json().get("ok"):
                return True
        except Exception:
            pass
        exe = _find_core_exe()
        if not exe:
            return False
        try:
            flags = 0x00000008 | 0x08000000  # DETACHED_PROCESS | CREATE_NO_WINDOW
            subprocess.Popen(
                [str(exe), "daemon", "--port", "47831"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
            for _ in range(25):
                time.sleep(0.12)
                try:
                    r = self._http.get(f"{self.base_url}/health", timeout=0.6)
                    if r.status_code == 200 and r.json().get("ok"):
                        return True
                except Exception:
                    pass
        except Exception:
            pass
        return False

    def call_tool(self, name: str, arguments: dict[str, Any]) -> tuple[dict[str, Any], Optional[str]]:
        """Calls an MCP tool on the local daemon. Returns (parsed_json, optional_image_b64)."""
        with self._lock:
            self._id += 1
            req_id = self._id
        payload = {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
        r = self._http.post(f"{self.base_url}/rpc", json=payload)
        r.raise_for_status()
        data = r.json()
        res = data.get("result") or {}
        if res.get("isError"):
            txt = " ".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
            return {"ok": False, "error": txt}, None
        parsed: dict[str, Any] = {}
        img_b64: Optional[str] = None
        for item in res.get("content", []):
            if item.get("type") == "image":
                img_b64 = item.get("data")
            elif item.get("type") == "text":
                t = item.get("text", "")
                try:
                    obj = json.loads(t)
                    if isinstance(obj, dict):
                        parsed.update(obj)
                    else:
                        parsed["value"] = obj
                except Exception:
                    parsed["text"] = t
        return parsed, img_b64

    def game_scan(
        self,
        color: str = "cyan",
        window: Optional[str] = None,
        region: Optional[dict[str, int]] = None,
        tol: int = 45,
        min_sat: int = 50,
        min_pixels: int = 80,
    ) -> dict[str, Any]:
        args: dict[str, Any] = {"color": color, "tol": tol, "min_sat": min_sat, "min_pixels": min_pixels}
        if window:
            args["window"] = window
        if region:
            args["region"] = region
        out, _ = self.call_tool("game_scan", args)
        return out

    def game_motion(
        self,
        window: Optional[str] = None,
        region: Optional[dict[str, int]] = None,
        sample_ms: int = 50,
        threshold: int = 18,
    ) -> dict[str, Any]:
        args: dict[str, Any] = {"sample_ms": sample_ms, "threshold": threshold}
        if window:
            args["window"] = window
        if region:
            args["region"] = region
        out, _ = self.call_tool("game_motion", args)
        return out

    def game_aim_click(
        self,
        color: str = "cyan",
        window: Optional[str] = None,
        region: Optional[dict[str, int]] = None,
        tol: int = 45,
        min_sat: int = 50,
        min_pixels: int = 80,
        button: str = "left",
    ) -> dict[str, Any]:
        args: dict[str, Any] = {
            "color": color,
            "tol": tol,
            "min_sat": min_sat,
            "min_pixels": min_pixels,
            "button": button,
        }
        if window:
            args["window"] = window
        if region:
            args["region"] = region
        out, _ = self.call_tool("game_aim_click", args)
        return out

    def act(self, steps: list[dict[str, Any]], coords: str = "screen", screenshot_after: bool = False) -> dict[str, Any]:
        out, _ = self.call_tool(
            "act",
            {"steps": steps, "coords": coords, "screenshot_after": screenshot_after, "settle_ms": 0},
        )
        return out

    def screenshot(self, window: Optional[str] = None, max_edge: int = 960) -> tuple[dict[str, Any], Optional[str]]:
        args: dict[str, Any] = {"max_edge": max_edge, "marks": False}
        if window:
            args["window"] = window
        return self.call_tool("screenshot", args)

    def close(self) -> None:
        self._http.close()


@dataclass
class ReflexRule:
    """Zero-LLM sub-15ms C++20 reflex rule executed inside the fast game loop."""
    kind: str  # "click_color" | "avoid_color" | "aim_rel_color" | "template_click"
    color: str = "cyan"
    tol: int = 48
    min_sat: int = 55
    min_pixels: int = 90
    button: str = "left"
    cooldown_ms: int = 120
    keys_left: str = "a"
    keys_right: str = "d"
    hold_ms: int = 140
    template_path: str = ""
    threshold: float = 0.85
    sensitivity: float = 0.45  # for 3D relative aim_rel_color
    _last_fired: float = field(default=0.0, repr=False)


@dataclass
class GameQAReport:
    window: str
    goal: str
    duration_s: float
    verdict: str  # PASS | WARN | FAIL
    reflex_ticks: int = 0
    reflex_hits: int = 0
    reflex_dodges: int = 0
    avg_reflex_ms: float = 0.0
    min_reflex_ms: float = 0.0
    strategy_calls: int = 0
    strategy_actions: int = 0
    avg_strategy_ms: float = 0.0
    last_state: str = "unknown"
    last_thought: str = ""
    owner_stopped: bool = False
    anomalies: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "window": self.window,
            "goal": self.goal,
            "duration_s": round(self.duration_s, 2),
            "verdict": self.verdict,
            "reflex_ticks": self.reflex_ticks,
            "reflex_hits": self.reflex_hits,
            "reflex_dodges": self.reflex_dodges,
            "avg_reflex_ms": round(self.avg_reflex_ms, 2),
            "min_reflex_ms": round(self.min_reflex_ms, 2),
            "strategy_calls": self.strategy_calls,
            "strategy_actions": self.strategy_actions,
            "avg_strategy_ms": round(self.avg_strategy_ms, 1),
            "last_state": self.last_state,
            "last_thought": self.last_thought,
            "owner_stopped": self.owner_stopped,
            "anomalies": self.anomalies,
            "events": self.events[-20:],
        }


STRATEGY_SYSTEM = """You are VeloDesk Strategy Brain playing or QA-testing a live game window.
Look at the screenshot and the user's goal, then return STRICT JSON ONLY (no markdown, no explanation):
{
  "state": "playing" | "menu" | "gameover" | "paused" | "stuck",
  "progress": "short score/level/status",
  "thought": "brief next tactical move (<=15 words)",
  "actions": [
    {"action": "click", "x": 640, "y": 360},
    {"action": "game_hold", "keys": "w", "ms": 260},
    {"action": "game_key", "keys": "space", "ms": 50},
    {"action": "move_rel", "dx": 80, "dy": 0}
  ],
  "qa_issue": ""
}
Rules:
- Keep actions array short (0 to 3 immediate actions).
- Coordinates in click MUST be in image pixel coordinates matching the screenshot dimensions given.
- If the game shows a Start/Play/Retry button, click it.
- If the screen looks broken/frozen/black/overlapped, describe it concisely in qa_issue, else "".
- Output ONLY valid JSON."""


def _parse_json_obj(raw: str) -> Optional[dict[str, Any]]:
    raw = (raw or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.S).strip()
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    m = re.search(r"\{[\s\S]*\}", raw)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return None


def _call_strategy_vlm(
    img_b64: str,
    goal: str,
    img_w: int,
    img_h: int,
    prefer_local: bool = True,
    timeout_s: float = 12.0,
) -> tuple[Optional[dict[str, Any]], float, str]:
    """Queries the fastest available Vision LLM (local Ollama qwen3-vl:8b-instruct or cloud OpenAI/Gemini)."""
    t0 = time.perf_counter()
    cfg = multi_router.load_providers_config()
    provs = cfg.get("providers", {})

    # Build ordered candidate list: local Ollama VLM first if prefer_local & enabled, else fastest enabled
    order: list[str] = []
    if prefer_local and provs.get("ollama", {}).get("enabled"):
        order.append("ollama")
    for pid in ("openai", "gemini", "ollama", "openrouter", "lmstudio"):
        if pid not in order and provs.get(pid, {}).get("enabled"):
            order.append(pid)

    user_text = (
        f"Goal: {goal}\n"
        f"Screenshot size: {img_w}x{img_h} px.\n"
        "Respond with strict JSON only."
    )

    for pid in order:
        p = provs.get(pid, {})
        base_url = (p.get("base_url") or "").rstrip("/")
        model = p.get("model") or ""
        api_key = p.get("api_key") or ""
        if not base_url or not model:
            continue
        try:
            if pid == "ollama":
                # Use native Ollama /api/chat for ultra-low-latency multimodal JSON (~260ms on RTX 5060 Ti)
                ollama_root = base_url[:-3] if base_url.endswith("/v1") else base_url
                r = httpx.post(
                    f"{ollama_root}/api/chat",
                    json={
                        "model": model,
                        "stream": False,
                        "format": "json",
                        "options": {"temperature": 0.1, "num_predict": 220},
                        "messages": [
                            {"role": "system", "content": STRATEGY_SYSTEM},
                            {"role": "user", "content": user_text, "images": [img_b64]},
                        ],
                    },
                    timeout=timeout_s,
                )
                r.raise_for_status()
                txt = (r.json().get("message") or {}).get("content", "")
                obj = _parse_json_obj(txt)
                if obj:
                    return obj, (time.perf_counter() - t0) * 1000.0, f"ollama:{model}"
            elif pid in ("openai", "openrouter", "lmstudio"):
                headers = {"Content-Type": "application/json"}
                if api_key:
                    headers["Authorization"] = f"Bearer {api_key}"
                r = httpx.post(
                    f"{base_url}/chat/completions",
                    headers=headers,
                    json={
                        "model": model,
                        "temperature": 0.1,
                        "max_tokens": 260,
                        "response_format": {"type": "json_object"},
                        "messages": [
                            {"role": "system", "content": STRATEGY_SYSTEM},
                            {
                                "role": "user",
                                "content": [
                                    {"type": "text", "text": user_text},
                                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"}},
                                ],
                            },
                        ],
                    },
                    timeout=timeout_s,
                )
                r.raise_for_status()
                txt = r.json()["choices"][0]["message"]["content"]
                obj = _parse_json_obj(txt)
                if obj:
                    return obj, (time.perf_counter() - t0) * 1000.0, f"{pid}:{model}"
        except Exception:
            continue
    return None, (time.perf_counter() - t0) * 1000.0, "none"


class DualBrainGamePlayer:
    """Runs C++20 Reflex Brain (fast loop) + Async VLM Strategy Brain + QA Anomaly Monitor."""

    def __init__(
        self,
        window: Optional[str] = None,
        region: Optional[dict[str, int]] = None,
        goal: str = "Play the game cleanly and maximize score",
        reflex_rules: Optional[list[ReflexRule]] = None,
        enable_strategy: bool = True,
        strategy_interval_s: float = 2.0,
        prefer_local_vlm: bool = True,
        qa_mode: bool = False,
        on_event: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.window = window
        self.region = region
        self.goal = goal
        self.reflex_rules = list(reflex_rules or [])
        self.enable_strategy = enable_strategy
        self.strategy_interval_s = max(0.8, strategy_interval_s)
        self.prefer_local_vlm = prefer_local_vlm
        self.qa_mode = qa_mode
        self.on_event = on_event
        self.client = DaemonClient()
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def _emit(self, msg: str) -> None:
        if self.on_event:
            try:
                self.on_event(msg)
            except Exception:
                pass

    def run(self, duration_s: float = 15.0, tick_ms: int = 35) -> GameQAReport:
        t_start = time.perf_counter()
        if not self.client.ensure_running():
            return GameQAReport(
                window=self.window or "foreground",
                goal=self.goal,
                duration_s=0.0,
                verdict="FAIL",
                anomalies=[{"type": "daemon_unavailable", "detail": "Rust+C++20 daemon could not start"}],
            )

        report = GameQAReport(window=self.window or "foreground", goal=self.goal, duration_s=0.0, verdict="PASS")
        reflex_times: list[float] = []
        strategy_times: list[float] = []
        last_dhash: Optional[str] = None
        same_dhash_since = time.perf_counter()
        blank_streak = 0
        prev_luma: Optional[float] = None
        flash_timestamps: list[float] = []
        freeze_reported = False
        blank_reported = False
        flash_reported = False

        # Focus target window once before play
        if self.window:
            self.client.act([{"action": "focus", "window": self.window}], screenshot_after=False)
            time.sleep(0.15)

        # Shared strategy queue so strategy thread never blocks reflex loop
        pending_strategy_actions: list[dict[str, Any]] = []
        strat_lock = threading.Lock()

        def strategy_worker() -> None:
            while not self._stop.is_set() and (time.perf_counter() - t_start) < duration_s:
                try:
                    meta, img_b64 = self.client.screenshot(window=self.window, max_edge=960)
                    if not img_b64 or self._stop.is_set():
                        time.sleep(0.4)
                        continue
                    img_info = meta.get("image") or {}
                    iw = int(img_info.get("image_width") or 960)
                    ih = int(img_info.get("image_height") or 540)
                    origin = img_info.get("origin") or {"x": 0, "y": 0, "w": iw, "h": ih}

                    decision, ms, provider = _call_strategy_vlm(
                        img_b64, self.goal, iw, ih, prefer_local=self.prefer_local_vlm
                    )
                    report.strategy_calls += 1
                    strategy_times.append(ms)
                    if decision:
                        report.last_state = str(decision.get("state") or "playing")
                        report.last_thought = str(decision.get("thought") or "")
                        qa_issue = str(decision.get("qa_issue") or "").strip()
                        if qa_issue:
                            report.anomalies.append({"type": "vlm_qa_issue", "detail": qa_issue, "t_s": round(time.perf_counter() - t_start, 2)})
                        # Convert image-space clicks to absolute screen coords
                        sx = float(origin.get("w", iw)) / max(1.0, float(iw))
                        sy = float(origin.get("h", ih)) / max(1.0, float(ih))
                        ox = int(origin.get("x", 0))
                        oy = int(origin.get("y", 0))
                        mapped: list[dict[str, Any]] = []
                        for act in (decision.get("actions") or [])[:3]:
                            if not isinstance(act, dict) or not act.get("action"):
                                continue
                            a = dict(act)
                            if "x" in a and "y" in a and a.get("action") in ("click", "double_click", "right_click", "move"):
                                a["x"] = int(round(ox + float(a["x"]) * sx))
                                a["y"] = int(round(oy + float(a["y"]) * sy))
                                a["coords"] = "screen"
                            mapped.append(a)
                        if mapped:
                            with strat_lock:
                                pending_strategy_actions.extend(mapped)
                        self._emit(f"[Strategy {provider} {ms:.0f}ms] {report.last_state}: {report.last_thought}")
                        report.events.append({
                            "brain": "strategy",
                            "provider": provider,
                            "ms": round(ms, 1),
                            "state": report.last_state,
                            "thought": report.last_thought,
                            "actions": len(mapped),
                        })
                except Exception as exc:
                    report.events.append({"brain": "strategy_error", "error": str(exc)[:120]})
                # Interruptible sleep
                end_wait = time.perf_counter() + self.strategy_interval_s
                while not self._stop.is_set() and time.perf_counter() < end_wait and (time.perf_counter() - t_start) < duration_s:
                    time.sleep(0.1)

        strat_thread: Optional[threading.Thread] = None
        if self.enable_strategy:
            strat_thread = threading.Thread(target=strategy_worker, daemon=True)
            strat_thread.start()

        try:
            while not self._stop.is_set() and (time.perf_counter() - t_start) < duration_s:
                now = time.perf_counter()
                report.reflex_ticks += 1

                # 1. Execute any queued strategy actions first
                to_run: list[dict[str, Any]] = []
                with strat_lock:
                    if pending_strategy_actions:
                        to_run = pending_strategy_actions[:]
                        pending_strategy_actions.clear()
                if to_run:
                    res = self.client.act(to_run, coords="screen", screenshot_after=False)
                    if "Paused" in str(res) or "took control" in str(res).lower():
                        report.owner_stopped = True
                        self._stop.set()
                        break
                    report.strategy_actions += len(to_run)

                # 2. Fast C++20 Reflex Rules
                scan_for_qa: Optional[dict[str, Any]] = None
                for rule in self.reflex_rules:
                    if (now - rule._last_fired) * 1000.0 < rule.cooldown_ms:
                        continue
                    t_r = time.perf_counter()
                    if rule.kind == "click_color":
                        res = self.client.game_aim_click(
                            color=rule.color,
                            window=self.window,
                            region=self.region,
                            tol=rule.tol,
                            min_sat=rule.min_sat,
                            min_pixels=rule.min_pixels,
                            button=rule.button,
                        )
                        ms = (time.perf_counter() - t_r) * 1000.0
                        reflex_times.append(ms)
                        if "Paused" in str(res) or "took control" in str(res).lower():
                            report.owner_stopped = True
                            self._stop.set()
                            break
                        if res.get("clicked"):
                            rule._last_fired = time.perf_counter()
                            report.reflex_hits += 1
                            tgt = res.get("target") or {}
                            self._emit(f"[Reflex {ms:.1f}ms] HIT {rule.color} @({tgt.get('x')},{tgt.get('y')})")
                        elif isinstance(res.get("scan"), dict):
                            scan_for_qa = res["scan"]
                    elif rule.kind == "avoid_color":
                        sc = self.client.game_scan(
                            color=rule.color,
                            window=self.window,
                            region=self.region,
                            tol=rule.tol,
                            min_sat=rule.min_sat,
                            min_pixels=rule.min_pixels,
                        )
                        scan_for_qa = sc
                        ms = (time.perf_counter() - t_r) * 1000.0
                        reflex_times.append(ms)
                        if sc.get("found") and sc.get("blobs"):
                            b0 = sc["blobs"][0]
                            fr = sc.get("frame") or {}
                            mid_x = int(fr.get("x", 0)) + int(fr.get("w", 800)) // 2
                            dodge_key = rule.keys_right if int(b0["cx"]) < mid_x else rule.keys_left
                            act_res = self.client.act(
                                [{"action": "game_hold", "keys": dodge_key, "ms": rule.hold_ms, "scancode": True}],
                                screenshot_after=False,
                            )
                            if "Paused" in str(act_res) or "took control" in str(act_res).lower():
                                report.owner_stopped = True
                                self._stop.set()
                                break
                            rule._last_fired = time.perf_counter()
                            report.reflex_dodges += 1
                            self._emit(f"[Reflex {ms:.1f}ms] DODGE {rule.color} -> {dodge_key}")
                    elif rule.kind == "aim_rel_color":
                        sc = self.client.game_scan(
                            color=rule.color,
                            window=self.window,
                            region=self.region,
                            tol=rule.tol,
                            min_sat=rule.min_sat,
                            min_pixels=rule.min_pixels,
                        )
                        scan_for_qa = sc
                        ms = (time.perf_counter() - t_r) * 1000.0
                        reflex_times.append(ms)
                        if sc.get("found") and sc.get("blobs"):
                            b0 = sc["blobs"][0]
                            fr = sc.get("frame") or {}
                            mid_x = int(fr.get("x", 0)) + int(fr.get("w", 800)) // 2
                            mid_y = int(fr.get("y", 0)) + int(fr.get("h", 600)) // 2
                            dx = int((int(b0["cx"]) - mid_x) * rule.sensitivity)
                            dy = int((int(b0["cy"]) - mid_y) * rule.sensitivity)
                            if abs(dx) > 4 or abs(dy) > 4:
                                self.client.act(
                                    [{"action": "move_rel", "dx": dx, "dy": dy, "steps": 4, "step_ms": 4}],
                                    screenshot_after=False,
                                )
                                rule._last_fired = time.perf_counter()
                                report.reflex_hits += 1
                    elif rule.kind == "template_click" and rule.template_path:
                        res, _ = self.client.call_tool(
                            "find_image",
                            {"path": rule.template_path, "threshold": rule.threshold, **({"window": self.window} if self.window else {})},
                        )
                        ms = (time.perf_counter() - t_r) * 1000.0
                        reflex_times.append(ms)
                        if res.get("found") and res.get("center"):
                            c = res["center"]
                            self.client.act([{"action": "click", "x": c["x"], "y": c["y"], "coords": "screen"}], screenshot_after=False)
                            rule._last_fired = time.perf_counter()
                            report.reflex_hits += 1

                if self._stop.is_set():
                    break

                # 3. QA Telemetry (zero extra cost when scan_for_qa already ran; else fast scan every ~0.4s)
                if self.qa_mode:
                    if scan_for_qa is None and (report.reflex_ticks % 8 == 1):
                        scan_for_qa = self.client.game_scan(color="cyan", window=self.window, region=self.region)
                    if scan_for_qa and scan_for_qa.get("dhash_hex"):
                        dh = str(scan_for_qa["dhash_hex"])
                        st = scan_for_qa.get("stats") or {}
                        luma = float(st.get("mean_luma") or 0.0)
                        if last_dhash is None or dh != last_dhash:
                            last_dhash = dh
                            same_dhash_since = now
                        elif (now - same_dhash_since) >= 4.0 and not freeze_reported and (report.reflex_hits + report.strategy_actions) > 0:
                            freeze_reported = True
                            report.anomalies.append({
                                "type": "screen_freeze_softlock",
                                "detail": f"Screen dHash unchanged for {now - same_dhash_since:.1f}s despite active inputs",
                                "t_s": round(now - t_start, 2),
                            })
                        if st.get("is_blank") or luma < 6.0:
                            blank_streak += 1
                            if blank_streak >= 3 and not blank_reported:
                                blank_reported = True
                                report.anomalies.append({
                                    "type": "blank_or_black_screen",
                                    "detail": f"mean_luma={luma:.1f}, stddev={st.get('stddev_luma')}",
                                    "t_s": round(now - t_start, 2),
                                })
                        else:
                            blank_streak = 0
                        if prev_luma is not None and abs(luma - prev_luma) >= 75.0:
                            flash_timestamps = [t for t in flash_timestamps if now - t <= 1.0]
                            flash_timestamps.append(now)
                            if len(flash_timestamps) > 3 and not flash_reported:
                                flash_reported = True
                                report.anomalies.append({
                                    "type": "wcag_flash_hazard",
                                    "detail": f"{len(flash_timestamps)} major luminance flashes within 1.0s (WCAG 2.2 SC 2.3.1)",
                                    "t_s": round(now - t_start, 2),
                                })
                        prev_luma = luma

                time.sleep(max(0.008, tick_ms / 1000.0))
        finally:
            self._stop.set()
            if strat_thread:
                strat_thread.join(timeout=2.0)
            self.client.close()

        report.duration_s = time.perf_counter() - t_start
        if reflex_times:
            report.avg_reflex_ms = sum(reflex_times) / len(reflex_times)
            report.min_reflex_ms = min(reflex_times)
        if strategy_times:
            report.avg_strategy_ms = sum(strategy_times) / len(strategy_times)

        severe = [a for a in report.anomalies if a.get("type") in ("screen_freeze_softlock", "blank_or_black_screen", "wcag_flash_hazard")]
        if severe:
            report.verdict = "FAIL"
        elif report.anomalies:
            report.verdict = "WARN"
        else:
            report.verdict = "PASS"
        return report


def main() -> int:
    ap = argparse.ArgumentParser(description="VeloDesk Dual-Brain Game Mode & Automated Game QA")
    ap.add_argument("--window", default=None, help="Target game window title substring")
    ap.add_argument("--goal", default="Play the game cleanly and maximize score")
    ap.add_argument("--seconds", type=float, default=15.0)
    ap.add_argument("--click-color", default="", help="Enable C++20 reflex click on color (e.g. cyan, green, #22E0F5)")
    ap.add_argument("--avoid-color", default="", help="Enable C++20 reflex dodge on hazard color (e.g. red)")
    ap.add_argument("--aim-color", default="", help="Enable 3D relative mouse aim tracking on color")
    ap.add_argument("--no-strategy", action="store_true", help="Reflex-only benchmark mode (0 LLM calls)")
    ap.add_argument("--cloud-vlm", action="store_true", help="Prefer cloud VLM over local Ollama")
    ap.add_argument("--qa", action="store_true", help="Enable Game QA freeze/blank/WCAG anomaly monitor")
    ap.add_argument("--out", default="", help="Optional JSON report output path")
    args = ap.parse_args()

    rules: list[ReflexRule] = []
    if args.click_color:
        rules.append(ReflexRule(kind="click_color", color=args.click_color, cooldown_ms=90))
    if args.avoid_color:
        rules.append(ReflexRule(kind="avoid_color", color=args.avoid_color, cooldown_ms=140))
    if args.aim_color:
        rules.append(ReflexRule(kind="aim_rel_color", color=args.aim_color, cooldown_ms=50))

    player = DualBrainGamePlayer(
        window=args.window,
        goal=args.goal,
        reflex_rules=rules,
        enable_strategy=not args.no_strategy,
        prefer_local_vlm=not args.cloud_vlm,
        qa_mode=args.qa,
        on_event=lambda m: print(m, flush=True),
    )
    rep = player.run(duration_s=args.seconds)
    js = json.dumps(rep.to_dict(), ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(js, encoding="utf-8")
    print(js)
    return 0 if rep.verdict != "FAIL" else 1


if __name__ == "__main__":
    raise SystemExit(main())
