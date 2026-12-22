"""VeloDesk / VeloDesk Multi-AI Provider Registry, Beginner Connect Helpers & Concurrent Multi-AI Router.

Supports connecting ANY AI in seconds (OpenAI, Anthropic Claude, Google Gemini, Groq, DeepSeek,
OpenRouter, Ollama Local, LM Studio Local, Custom OpenAI-Compatible) with:
  1. Auto-detection of existing environment/local keys & local Ollama/LM Studio models
  2. One-click live connection + latency tester
  3. Three Multi-AI Routing Modes:
     - 'auto'     : Smart fastest provider + automatic instant failover across all enabled AIs
     - 'race'     : Concurrent Multi-AI Race — fires all enabled AIs in parallel; first valid answer wins!
     - 'parallel' : Concurrent Multi-AI Compare — runs all enabled AIs simultaneously and returns every
                    answer with exact individual latency badges for side-by-side comparison.
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

import httpx

import realtime_voice
import win_native

PROVIDERS_FILE = win_native.data_dir() / "providers.json"

PROVIDER_CATALOG: list[dict[str, Any]] = [
    {
        "id": "openai",
        "name": "OpenAI",
        "badge": "가장 빠름 · 추천",
        "api_type": "openai",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-5.4-mini",
        "models": ["gpt-5.4-mini", "gpt-4.1-mini", "gpt-4o-mini", "gpt-5.4", "gpt-4.1"],
        "env_vars": ["OPENAI_API_KEY"],
        "needs_key": True,
        "key_url": "https://platform.openai.com/api-keys",
        "guide": "OpenAI API 키를 붙여넣으면 1초대 초고속 스트리밍 + 화면 제어 + 음성 인식이 바로 켜집니다.",
    },
    {
        "id": "gemini",
        "name": "Google Gemini",
        "badge": "무료 티어 지원",
        "api_type": "openai",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "default_model": "gemini-2.5-flash",
        "models": ["gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.0-flash"],
        "env_vars": ["GEMINI_API_KEY", "GOOGLE_API_KEY"],
        "needs_key": True,
        "key_url": "https://aistudio.google.com/apikey",
        "guide": "Google AI Studio에서 무료 API 키를 발급받아 붙여넣으세요.",
    },
    {
        "id": "anthropic",
        "name": "Anthropic Claude",
        "badge": "글쓰기·코딩 최강",
        "api_type": "anthropic",
        "base_url": "https://api.anthropic.com/v1",
        "default_model": "claude-haiku-4-5",
        "models": ["claude-haiku-4-5", "claude-sonnet-4-5", "claude-opus-4-5"],
        "env_vars": ["ANTHROPIC_API_KEY"],
        "needs_key": True,
        "key_url": "https://console.anthropic.com/settings/keys",
        "guide": "Anthropic Console API 키를 입력하면 Claude와 동시에 라우팅할 수 있습니다.",
    },
    {
        "id": "groq",
        "name": "Groq",
        "badge": "초고속 · 무료 티어",
        "api_type": "openai",
        "base_url": "https://api.groq.com/openai/v1",
        "default_model": "llama-3.3-70b-versatile",
        "models": ["llama-3.3-70b-versatile", "meta-llama/llama-4-scout-17b-16e-instruct", "qwen-qwq-32b"],
        "env_vars": ["GROQ_API_KEY"],
        "needs_key": True,
        "key_url": "https://console.groq.com/keys",
        "guide": "LPU 초고속 추론(0.3초대 응답)과 무료 티어를 제공합니다.",
    },
    {
        "id": "deepseek",
        "name": "DeepSeek",
        "badge": "초저비용 고성능",
        "api_type": "openai",
        "base_url": "https://api.deepseek.com/v1",
        "default_model": "deepseek-chat",
        "models": ["deepseek-chat", "deepseek-reasoner"],
        "env_vars": ["DEEPSEEK_API_KEY"],
        "needs_key": True,
        "key_url": "https://platform.deepseek.com/api_keys",
        "guide": "DeepSeek API 키로 초저비용 고속 응답을 연결합니다.",
    },
    {
        "id": "openrouter",
        "name": "OpenRouter",
        "badge": "300+ 모델 통합",
        "api_type": "openai",
        "base_url": "https://openrouter.ai/api/v1",
        "default_model": "openai/gpt-4.1-mini",
        "models": ["openai/gpt-4.1-mini", "google/gemini-2.5-flash", "anthropic/claude-sonnet-4", "deepseek/deepseek-chat"],
        "env_vars": ["OPENROUTER_API_KEY"],
        "needs_key": True,
        "key_url": "https://openrouter.ai/keys",
        "guide": "키 하나로 전 세계 300개 이상 AI 모델을 자유롭게 라우팅합니다.",
    },
    {
        "id": "ollama",
        "name": "Ollama (로컬 무료)",
        "badge": "키 불필요 · 100% 로컬",
        "api_type": "openai",
        "base_url": "http://127.0.0.1:11434/v1",
        "default_model": "qwen3-vl:8b-instruct",
        "models": ["qwen3-vl:8b-instruct", "qwen3-vl:8b", "llama3.2", "gemma3:4b", "qwen3:8b"],
        "env_vars": [],
        "needs_key": False,
        "key_url": "https://ollama.com/download",
        "guide": "API 키 없이 내 PC에서 100% 무료·오프라인으로 실행됩니다. '로컬 AI 찾기'를 눌러보세요.",
    },
    {
        "id": "lmstudio",
        "name": "LM Studio (로컬)",
        "badge": "키 불필요 · 로컬",
        "api_type": "openai",
        "base_url": "http://127.0.0.1:1234/v1",
        "default_model": "local-model",
        "models": ["local-model"],
        "env_vars": [],
        "needs_key": False,
        "key_url": "https://lmstudio.ai",
        "guide": "LM Studio 로컬 서버(포트 1234)와 즉시 연결됩니다.",
    },
    {
        "id": "custom",
        "name": "직접 연결 (Custom URL)",
        "badge": "OpenAI 호환 모두 지원",
        "api_type": "openai",
        "base_url": "https://api.x.ai/v1",
        "default_model": "grok-3-mini",
        "models": ["grok-3-mini", "mistral-small-latest"],
        "env_vars": [],
        "needs_key": True,
        "key_url": "https://docs.x.ai",
        "guide": "xAI Grok, Mistral, Azure, vLLM, 사내 LLM 등 OpenAI 호환 주소면 무엇이든 연결됩니다.",
    },
]

CATALOG_BY_ID: dict[str, dict[str, Any]] = {p["id"]: p for p in PROVIDER_CATALOG}

_CLIENT_LOCK = threading.Lock()
_SHARED_CLIENT: Optional[httpx.Client] = None


def _http() -> httpx.Client:
    global _SHARED_CLIENT
    with _CLIENT_LOCK:
        if _SHARED_CLIENT is None or _SHARED_CLIENT.is_closed:
            _SHARED_CLIENT = httpx.Client(
                http2=True,
                timeout=httpx.Timeout(connect=5.0, read=45.0, write=15.0, pool=5.0),
                limits=httpx.Limits(max_keepalive_connections=12, max_connections=24),
                follow_redirects=True,
            )
        return _SHARED_CLIENT


def _auto_detect_key(pid: str) -> str:
    spec = CATALOG_BY_ID.get(pid) or {}
    for ev in spec.get("env_vars") or []:
        val = os.environ.get(ev, "").strip()
        if val:
            return val
    if pid == "openai":
        return realtime_voice.load_openai_api_key() or ""
    return ""


def load_providers_config() -> dict[str, Any]:
    """Load saved provider configs merged with catalog defaults & auto-detected local keys."""
    saved: dict[str, Any] = {}
    if PROVIDERS_FILE.exists():
        try:
            raw = json.loads(PROVIDERS_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                saved = raw
        except Exception:
            pass

    route_mode = str(saved.get("route_mode") or "auto")
    if route_mode not in ("auto", "race", "parallel"):
        route_mode = "auto"

    saved_provs = saved.get("providers") if isinstance(saved.get("providers"), dict) else {}
    merged: dict[str, dict[str, Any]] = {}
    for spec in PROVIDER_CATALOG:
        pid = spec["id"]
        user_p = saved_provs.get(pid) if isinstance(saved_provs.get(pid), dict) else {}
        stored_key = str(user_p.get("api_key") or "").strip()
        detected_key = stored_key or _auto_detect_key(pid)
        default_enabled = bool(detected_key) if pid == "openai" else False
        merged[pid] = {
            "id": pid,
            "name": spec["name"],
            "api_type": spec["api_type"],
            "base_url": str(user_p.get("base_url") or spec["base_url"]).rstrip("/"),
            "model": str(user_p.get("model") or spec["default_model"]),
            "api_key": stored_key,
            "effective_key": detected_key,
            "key_source": "saved" if stored_key else ("auto" if detected_key else "none"),
            "enabled": bool(user_p.get("enabled", default_enabled)),
            "needs_key": bool(spec["needs_key"]),
            "last_latency_ms": user_p.get("last_latency_ms"),
        }

    return {"route_mode": route_mode, "providers": merged}


def save_providers_config(cfg: dict[str, Any]) -> None:
    """Persist user-configured providers cleanly (never persisting auto-detected env keys)."""
    out_provs: dict[str, dict[str, Any]] = {}
    for pid, p in (cfg.get("providers") or {}).items():
        out_provs[pid] = {
            "base_url": str(p.get("base_url") or "").rstrip("/"),
            "model": str(p.get("model") or ""),
            "api_key": str(p.get("api_key") or ""),
            "enabled": bool(p.get("enabled", False)),
            "last_latency_ms": p.get("last_latency_ms"),
        }
    payload = {
        "route_mode": str(cfg.get("route_mode") or "auto"),
        "providers": out_provs,
    }
    try:
        PROVIDERS_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def get_active_providers(cfg: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:
    """Return enabled providers that are actually ready to run (have key or don't need one)."""
    c = cfg if cfg is not None else load_providers_config()
    out: list[dict[str, Any]] = []
    for spec in PROVIDER_CATALOG:
        p = c["providers"].get(spec["id"])
        if not p or not p.get("enabled"):
            continue
        if p.get("needs_key") and not p.get("effective_key"):
            continue
        out.append(p)
    return out


def discover_local_ais() -> list[dict[str, Any]]:
    """Zero-config auto-discovery of local Ollama (11434) and LM Studio (1234) servers."""
    found: list[dict[str, Any]] = []
    client = _http()
    # 1. Ollama
    try:
        r = client.get("http://127.0.0.1:11434/api/tags", timeout=1.5)
        if r.status_code == 200:
            models = [m.get("name", "") for m in (r.json().get("models") or []) if m.get("name")]
            if models:
                found.append({"id": "ollama", "name": "Ollama", "base_url": "http://127.0.0.1:11434/v1", "models": models})
    except Exception:
        pass
    # 2. LM Studio
    try:
        r = client.get("http://127.0.0.1:1234/v1/models", timeout=1.5)
        if r.status_code == 200:
            models = [m.get("id", "") for m in (r.json().get("data") or []) if m.get("id")]
            if models:
                found.append({"id": "lmstudio", "name": "LM Studio", "base_url": "http://127.0.0.1:1234/v1", "models": models})
    except Exception:
        pass
    return found


def call_provider_chat(
    provider: dict[str, Any],
    messages: list[dict[str, Any]],
    cancel_event: Optional[threading.Event] = None,
    on_stream: Optional[Callable[[str], None]] = None,
    max_tokens: int = 800,
) -> tuple[bool, str, int]:
    """Unified fast streaming chat call for OpenAI-compatible AND native Anthropic Claude APIs.
    Returns (ok, text_or_error, latency_ms)."""
    t0 = time.perf_counter()
    api_type = provider.get("api_type", "openai")
    base_url = str(provider.get("base_url") or "").rstrip("/")
    model = str(provider.get("model") or "")
    key = str(provider.get("effective_key") or provider.get("api_key") or "")
    client = _http()

    if api_type == "anthropic":
        sys_txt = "\n\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "system")
        user_msgs = [
            {"role": m["role"], "content": str(m.get("content") or "")}
            for m in messages
            if m.get("role") in ("user", "assistant")
        ]
        payload: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "messages": user_msgs,
            "stream": True,
        }
        if sys_txt:
            payload["system"] = sys_txt
        headers = {
            "x-api-key": key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        buf = ""
        try:
            with client.stream("POST", f"{base_url}/messages", headers=headers, json=payload) as resp:
                if resp.status_code != 200:
                    err = resp.read().decode("utf-8", errors="replace")[:300]
                    return False, f"HTTP {resp.status_code}: {err}", int((time.perf_counter() - t0) * 1000)
                for line in resp.iter_lines():
                    if cancel_event and cancel_event.is_set():
                        return False, "cancelled", int((time.perf_counter() - t0) * 1000)
                    if not line or not line.startswith("data:"):
                        continue
                    try:
                        ev = json.loads(line[5:].strip())
                    except Exception:
                        continue
                    if ev.get("type") == "content_block_delta":
                        delta = (ev.get("delta") or {}).get("text") or ""
                        if delta:
                            buf += delta
                            if on_stream:
                                on_stream(buf)
            return True, buf.strip(), int((time.perf_counter() - t0) * 1000)
        except Exception as e:
            return False, str(e), int((time.perf_counter() - t0) * 1000)

    # OpenAI-compatible streaming endpoint (OpenAI, Gemini, Groq, DeepSeek, OpenRouter, Ollama, LM Studio, Custom)
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    elif provider.get("id") in ("ollama", "lmstudio"):
        headers["Authorization"] = "Bearer local"

    payload = {
        "model": model,
        "messages": messages,
        "stream": True,
    }
    if provider.get("id") == "openai":
        payload["max_completion_tokens"] = max_tokens
    else:
        payload["max_tokens"] = max_tokens
        if provider.get("id") == "ollama" and "qwen3" in model.lower():
            payload["think"] = False

    buf = ""
    try:
        with client.stream("POST", f"{base_url}/chat/completions", headers=headers, json=payload) as resp:
            if resp.status_code != 200:
                err = resp.read().decode("utf-8", errors="replace")[:300]
                return False, f"HTTP {resp.status_code}: {err}", int((time.perf_counter() - t0) * 1000)
            for line in resp.iter_lines():
                if cancel_event and cancel_event.is_set():
                    return False, "cancelled", int((time.perf_counter() - t0) * 1000)
                if not line or not line.startswith("data:"):
                    continue
                data_s = line[5:].strip()
                if data_s == "[DONE]":
                    break
                try:
                    ev = json.loads(data_s)
                except Exception:
                    continue
                ch = ev.get("choices") or []
                if not ch:
                    continue
                piece = (ch[0].get("delta") or {}).get("content") or ""
                if piece:
                    buf += piece
                    if on_stream:
                        on_stream(buf)
        return True, buf.strip(), int((time.perf_counter() - t0) * 1000)
    except Exception as e:
        return False, str(e), int((time.perf_counter() - t0) * 1000)


def test_provider(provider: dict[str, Any]) -> dict[str, Any]:
    """One-click live connection & speed check for the beginner AI Connect UI."""
    ok, txt, ms = call_provider_chat(
        provider,
        [{"role": "user", "content": "Reply OK only."}],
        max_tokens=160,
    )
    return {"ok": ok, "latency_ms": ms, "reply": txt[:120], "model": provider.get("model", "")}


@dataclass
class MultiRouteResult:
    ok: bool
    mode: str
    winner_name: str
    combined_markdown: str
    per_provider: list[dict[str, Any]]
    total_ms: int


def run_concurrent_route(
    user_text: str,
    route_mode: str,
    providers: list[dict[str, Any]],
    history: list[dict[str, str]],
    desktop_ctx: str,
    cancel_event: threading.Event,
    on_status: Callable[[str, str], None],
    on_log: Callable[[str, str], None],
    on_stream: Optional[Callable[[str], None]] = None,
) -> MultiRouteResult:
    """Execute Multi-AI Concurrent Routing:
      - 'race'    : Fires ALL providers in parallel; the FIRST valid completion wins & cancels the rest!
      - 'parallel': Fires ALL providers in parallel and returns a clean side-by-side Markdown comparison!
    """
    t0 = time.perf_counter()
    sys_msg = (
        "You are VeloDesk, a blazing-fast Windows AI desktop copilot. "
        "Reply accurately and concisely in Korean (clean Markdown)."
    )
    try:
        import workspace_memory
        wb = workspace_memory.get_brief_card(max_chars=2400)
        if wb:
            sys_msg += f"\n\nUser workspace & domain knowledge:\n{wb}"
    except Exception:
        pass
    try:
        import context_memory
        cb = context_memory.get_memory().build_context_block(desktop_ctx)
        if cb:
            sys_msg += f"\n\n{cb}"
        msgs: list[dict[str, Any]] = [{"role": "system", "content": sys_msg}]
        msgs.extend(context_memory.get_memory().build_history_messages(fallback_history=history, max_turns=20, max_chars=6000))
    except Exception:
        if desktop_ctx:
            sys_msg += f"\n\nActive desktop:\n{desktop_ctx}"
        msgs = [{"role": "system", "content": sys_msg}]
        for h in history[-5:]:
            if h.get("user"):
                msgs.append({"role": "user", "content": h["user"]})
            if h.get("assistant"):
                msgs.append({"role": "assistant", "content": h["assistant"]})
    msgs.append({"role": "user", "content": user_text})

    names = " · ".join(p["name"] for p in providers)
    if route_mode == "race":
        on_status("running", f"🏁 동시 레이스 · {names}")
        on_log("step", f"동시 레이스 시작 ({len(providers)}개 AI): {names}")

        win_event = threading.Event()
        win_lock = threading.Lock()
        winner: dict[str, Any] = {}
        results: list[dict[str, Any]] = []

        def _racer(p: dict[str, Any]) -> dict[str, Any]:
            local_cancel = threading.Event()

            def _watch():
                while not local_cancel.is_set():
                    if cancel_event.is_set() or win_event.is_set():
                        local_cancel.set()
                        return
                    time.sleep(0.02)

            threading.Thread(target=_watch, daemon=True).start()
            ok, txt, ms = call_provider_chat(p, msgs, cancel_event=local_cancel, max_tokens=900)
            local_cancel.set()
            rec = {"id": p["id"], "name": p["name"], "model": p["model"], "ok": ok, "text": txt, "ms": ms}
            if ok and txt:
                with win_lock:
                    if not win_event.is_set():
                        winner.update(rec)
                        win_event.set()
                        if on_stream:
                            on_stream(f"**🏁 {p['name']} ({p['model']}) 최속 승리 · {ms/1000:.2f}s**\n\n{txt}")
            return rec

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(providers))) as ex:
            futs = [ex.submit(_racer, p) for p in providers]
            for f in concurrent.futures.as_completed(futs):
                try:
                    results.append(f.result())
                except Exception:
                    pass

        total_ms = int((time.perf_counter() - t0) * 1000)
        if winner:
            md = f"**🏁 {winner['name']} ({winner['model']}) · {winner['ms']/1000:.2f}s**\n\n{winner['text']}"
            return MultiRouteResult(True, "race", winner["name"], md, results, total_ms)
        err = "; ".join(f"{r['name']}: {r['text'][:80]}" for r in results)
        return MultiRouteResult(False, "race", "", err or "모든 AI 응답 실패", results, total_ms)

    # 'parallel' mode: run ALL selected AIs simultaneously and compare!
    on_status("running", f"🔀 동시 비교 ({len(providers)}개 AI) · {names}")
    on_log("step", f"동시 멀티 라우팅 ({len(providers)}개 AI 병렬 실행): {names}")

    live_map: dict[str, str] = {p["id"]: "응답 생성 중..." for p in providers}
    live_ms: dict[str, Optional[int]] = {p["id"]: None for p in providers}
    live_lock = threading.Lock()

    def _render_live() -> str:
        blocks = []
        for p in providers:
            pid = p["id"]
            ms_v = live_ms.get(pid)
            tag = f"⚡ {ms_v/1000:.2f}s" if ms_v is not None else "생성 중..."
            blocks.append(f"**{p['name']}** (`{p['model']}` · {tag})\n{live_map.get(pid, '')}")
        return "\n\n---\n\n".join(blocks)

    def _worker(p: dict[str, Any]) -> dict[str, Any]:
        pid = p["id"]

        def _on_chunk(partial: str) -> None:
            with live_lock:
                live_map[pid] = partial
                snap = _render_live()
            if on_stream:
                on_stream(snap)

        ok, txt, ms = call_provider_chat(p, msgs, cancel_event=cancel_event, on_stream=_on_chunk, max_tokens=700)
        with live_lock:
            live_map[pid] = txt if ok else f"오류: {txt[:140]}"
            live_ms[pid] = ms
            snap = _render_live()
        if on_stream:
            on_stream(snap)
        return {"id": pid, "name": p["name"], "model": p["model"], "ok": ok, "text": txt, "ms": ms}

    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(providers))) as ex:
        futs = [ex.submit(_worker, p) for p in providers]
        for f in concurrent.futures.as_completed(futs):
            try:
                results.append(f.result())
            except Exception:
                pass

    total_ms = int((time.perf_counter() - t0) * 1000)
    ok_any = any(r["ok"] for r in results)
    return MultiRouteResult(ok_any, "parallel", names, _render_live(), results, total_ms)
