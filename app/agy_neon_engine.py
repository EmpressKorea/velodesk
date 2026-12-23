"""VeloDesk Gemini 4 Neon Persistent Streaming Engine (via official Antigravity `agy` CLI).

Architecture:
  - Maintains ONE warm persistent subprocess:
      agy --model gemini-4-neon-low --disable-slash-commands --input-format stream-json --output-format stream-json
    in an isolated clean directory (zero workspace AGENTS.md / repo file bloat, 0% GPU VRAM).
  - Pre-warms asynchronously on VeloDesk startup so user turns skip cold-start latency.
  - Preserves native multi-turn conversation continuity inside Gemini 4 Neon's own context window.
  - Bridges ALL VeloDesk host tools (chrome_control with colored-pencil annotate, SPA search,
    smart_tv_control, youtube_search, desktop_act, system_hardware_info, pc_utility, recall_memory,
    workspace_lookup, remote_device_control) via a strict structured JSON tool-call protocol,
    reusing skydive_engine/velodesk_engine._execute_tool and _check_unverified_reply identically.
  - Cleanly falls back to OpenAI engine if `agy` is unavailable or hits quota.
"""
from __future__ import annotations

import atexit
import json
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

import context_memory
import fast_actions
import win_native

CREATE_NO_WINDOW = 0x08000000
DEFAULT_NEON_MODEL = os.environ.get("VELODESK_NEON_MODEL", "gemini-4-neon-low").strip() or "gemini-4-neon-low"
_MAX_SESSION_TURNS = 24
_TURN_TIMEOUT_S = 55.0
_TEACHER_LOCK = threading.Lock()
_LAST_TEACHER_ID: str = ""

_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S | re.I)


def _teacher_log_path() -> Path:
    train_root = Path(r"D:\AI\velodesk-train\data")
    if train_root.parent.exists():
        train_root.mkdir(parents=True, exist_ok=True)
        return train_root / "teacher_trajectories.jsonl"
    p = win_native.data_dir() / "teacher-trajectories.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _mark_last_teacher_corrected() -> None:
    """Quarantine the immediately preceding Gemini 4 Neon trajectory when the user corrects it."""
    global _LAST_TEACHER_ID
    with _TEACHER_LOCK:
        tid = _LAST_TEACHER_ID
        _LAST_TEACHER_ID = ""
        if not tid:
            return
        p = _teacher_log_path()
        if not p.exists():
            return
        try:
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            changed = False
            for i in range(len(lines) - 1, -1, -1):
                try:
                    obj = json.loads(lines[i])
                except Exception:
                    continue
                if obj.get("id") == tid:
                    obj["corrected"] = True
                    lines[i] = json.dumps(obj, ensure_ascii=False)
                    changed = True
                    break
            if changed:
                p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except Exception:
            pass


def _save_teacher_trajectory(
    user_text: str,
    context_block: str,
    steps: list[dict[str, Any]],
    final_answer: str,
    mode: str,
    had_error: bool,
) -> None:
    """Record a verified successful Gemini 4 Neon turn for Teacher->Student distillation into local velodesk-brain."""
    global _LAST_TEACHER_ID
    if had_error or not final_answer or not user_text:
        return
    if len(user_text.strip()) < 3 and not steps:
        return
    red = context_memory.redact_secrets
    traj_id = f"neon_{int(time.time() * 1000)}"
    msgs: list[dict[str, Any]] = []
    u_content = red(user_text.strip())[:400]
    if context_block:
        u_content = f"{red(context_block)[:600]}\n\n{u_content}"
    msgs.append({"role": "user", "content": u_content})
    used_tools: list[str] = []
    for st in steps:
        tcs_out = []
        for tc in st.get("tool_calls") or []:
            nm = str(tc.get("name") or "")
            if nm and nm not in used_tools:
                used_tools.append(nm)
            tcs_out.append({
                "type": "function",
                "function": {"name": nm, "arguments": json.loads(red(json.dumps(tc.get("arguments") or {}, ensure_ascii=False)))},
            })
        if tcs_out:
            msgs.append({"role": "assistant", "content": "", "tool_calls": tcs_out})
        for tr in st.get("tool_results") or []:
            msgs.append({
                "role": "tool",
                "name": str(tr.get("name") or ""),
                "content": red(str(tr.get("content") or ""))[:1400],
            })
    msgs.append({"role": "assistant", "content": red(final_answer.strip())[:700]})
    rec = {
        "id": traj_id,
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "teacher_model": DEFAULT_NEON_MODEL,
        "mode": mode,
        "used_tools": used_tools,
        "corrected": False,
        "messages": msgs,
    }
    with _TEACHER_LOCK:
        try:
            p = _teacher_log_path()
            with p.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            _LAST_TEACHER_ID = traj_id
        except Exception:
            pass


def find_agy_exe() -> Optional[Path]:
    local = Path(os.environ.get("LOCALAPPDATA", "")) / "agy" / "bin" / "agy.exe"
    if local.exists():
        return local
    found = shutil.which("agy")
    return Path(found) if found else None


def is_available() -> bool:
    return find_agy_exe() is not None


def _get_tool_engine():
    try:
        import skydive_engine
        return skydive_engine
    except ImportError:
        import velodesk_engine
        return velodesk_engine


def _clean_cwd() -> Path:
    d = win_native.data_dir() / "agy-brain"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _build_compact_tool_catalog(mode: str) -> str:
    if mode == "guide":
        return (
            "AVAILABLE HOST TOOLS (emit JSON {\"tool_calls\":[{\"name\":\"...\",\"arguments\":{...}}]}):\n"
            "- desktop_annotate: {marks: [{kind:'circle'|'arrow'|'box'|'label', target:'<text>', x, y, text, color}], ms: 4500}\n"
            "- chrome_control: {action:'snapshot'|'annotate'|'clear_annotations', annotations:[{ref, shape:'circle', color:'rose'|'blue'|'gold'|'emerald'|'violet', badge, note}], duration_ms:0}\n"
            "- desktop_ocr: {find?: '<text>'}\n"
        )
    return (
        "AVAILABLE VELODESK HOST TOOLS (emit ONLY JSON {\"tool_calls\":[{\"name\":\"...\",\"arguments\":{...}}]} when calling tools):\n"
        "1. chrome_control: {action: 'ensure'|'open'|'search'|'compare_prices'|'snapshot'|'read_page'|'click'|'type'|'select_option'|'dismiss_popups'|'annotate'|'clear_annotations'|'scroll'|'tabs'|'switch_tab'|'close_tab'|'back'|'reload', "
        "url?, site? ('coupang'|'halfclub'|'musinsa'|'naver_shopping'|'danawa'|'ssg'|'lotteon'|'oliveyoung'|'gmarket'|'11st'|'amazon'|'google'|'current'), "
        "value? (search query or text to type), ref? (integer from snapshot/products), pick_rank? (1..N circled item), pick_color? ('빨간'|'파란'|'초록'|'주황'|'보라'), "
        "text? (button/link label e.g. '장바구니 담기','바로구매','결제하기'), submit? (bool, default true), direction? ('down'|'up'|'top'|'bottom'), amount? (px), "
        "tab_id?, new_tab?, confirm_final_pay? (true ONLY if user explicitly ordered final payment), "
        "annotations?: [{ref, text?, shape:'circle', color:'rose'|'blue'|'gold'|'emerald'|'violet', badge:'★ 1순위 추천', note:'간결한 한글 이유'}], summary_title?, summary_text?, duration_ms?: 0}\n"
        "2. smart_tv_control: {action: 'status'|'power_on'|'power_off'|'open_app'|'play_youtube'|'search'|'navigate'|'back'|'home'|'play_pause'|'volume_up'|'volume_down'|'mute'|'pair', app?, query?, keys?: ['right','ok','down','back'], device?}\n"
        "3. youtube_search: {query, lang?: 'ko'|'en', recent?: 'any'|'today'|'week'|'month'|'popular_week', auto_play?: true}\n"
        "4. web_search: {query, lang?: 'ko'|'en'} (pure factual Q&A ONLY — NEVER substitute for chrome_control when shopping/browsing!)\n"
        "5. open_url: {url}\n"
        "6. launch_app: {app}\n"
        "7. browser_tab_control: {action: 'list'|'close_youtube'|'close_matching'|'focus_matching', query?}\n"
        "8. media_volume: {action: 'volume_up'|'volume_down'|'mute'|'play_pause'|'next'|'prev', steps?: 4}\n"
        "9. desktop_act: {steps: [{action:'click'|'type'|'key'|'hotkey'|'wait', target?, text?, key?, keys?, ms?}]}\n"
        "10. desktop_script: {script}\n"
        "11. desktop_ocr: {find?}\n"
        "12. desktop_annotate: {marks: [{kind:'circle'|'arrow'|'box'|'label', target?, x?, y?, text?, color?}], ms?: 4500}\n"
        "13. system_hardware_info: {mode?: 'specs'|'live_usage'}\n"
        "14. pc_utility: {action: 'set_timer'|'list_timers'|'cancel_timer'|'open_folder'|'find_files'|'clipboard_search'|'clipboard_copy'|'grab_selection'|'briefing'|'workspace_preset', query?, seconds?, label?, folder?, open_first?}\n"
        "15. workspace_lookup: {action: 'summary'|'search'|'project_detail'|'recent_work', query?, project?}\n"
        "16. recall_memory: {action: 'search'|'recent_media'|'stats', query?, days?: 30}\n"
        "17. remote_device_control: {action: 'list'|'scan'|'control', target?, command?, query?}\n"
    )


def _build_bootstrap_instructions(mode: str, voice_mode: bool = False) -> str:
    tools_desc = _build_compact_tool_catalog(mode)
    voice_rule = (
        "VOICE MODE: Keep final answers to 1-2 short, natural spoken Korean/English sentences (no Markdown bullets/URLs/code blocks). "
        if voice_mode
        else "Keep final answers concise, natural, and actionable in Korean (1-3 sentences) matching the user's language. "
    )
    return (
        "=== VELODESK HOST PROTOCOL (READ CAREFULLY) ===\n"
        "You are VeloDesk powered by Gemini 4 Neon, running as a live Windows desktop & Smart TV AI assistant.\n"
        "CRITICAL PROTOCOL RULES:\n"
        "1. NEVER invoke Antigravity's built-in IDE tools (run_command, read_file, write_file, edit_file, search_web, invoke_subagent, etc.)!\n"
        "2. To act on the user's PC, Chrome, Smart TV, YouTube, hardware, or memory, output ONLY a single raw JSON object with NO other text:\n"
        "   {\"tool_calls\": [{\"name\": \"<tool_name>\", \"arguments\": { ... }}]}\n"
        "   The VeloDesk Python host executes your tool calls immediately and returns [TOOL_RESULTS] in the next turn.\n"
        "3. When all requested actions are VERIFIED complete (or when no tool is needed), output ONLY your natural final answer in plain text (NO JSON, NO '[Executed: ...]').\n"
        "4. SHOPPING & COLORED-PENCIL END-TO-END RULE (HIGHEST QUALITY BAR):\n"
        "   - Complete the ENTIRE user request in ONE turn — NEVER stop halfway saying '원하시면 골라드릴게요 / 추려드릴게요'!\n"
        "   - STRICTLY obey exclusions & constraints (e.g. '하프클럽 말고' = NEVER search or recommend Halfclub; '10~15만원 좋은 브랜드 솜 말고 다운/구스' = filter out 10,900원 synthetic/솜 products and pick genuine branded down/goose jackets in 100,000~150,000 KRW!).\n"
        "   - Carry forward active shopping criteria (size 105/XL, budget, material, gender) across follow-up turns naturally.\n"
        "   - Whenever recommending products on a webpage, ALWAYS call chrome_control(action='annotate', annotations=[...], duration_ms=0) using the exact product `ref` IDs from the current page BEFORE your final answer so the user sees colored-pencil circles & Korean notes live on Chrome!\n"
        "   - For cart/payment: NEVER claim '담았습니다' unless chrome_control(action='click', text='장바구니 담기') succeeded with cart_confirmed in this turn.\n"
        "5. SMART TV CONTINUITY: If active focus is Smart TV, keep media/navigation/volume follow-ups on smart_tv_control.\n"
        f"6. {voice_rule}\n\n"
        f"{tools_desc}"
    )


def extract_tool_calls(text: str) -> Optional[list[dict[str, Any]]]:
    """Parse structured {"tool_calls": [...]} JSON from Gemini 4 Neon output.
    Returns list of {name, arguments} dicts, or None if text is a normal final answer."""
    raw = (text or "").strip()
    if not raw:
        return None
    candidates: list[str] = []
    if raw.startswith("{") and raw.endswith("}"):
        candidates.append(raw)
    for m in _FENCED_JSON_RE.finditer(raw):
        candidates.append(m.group(1).strip())
    if not candidates and '"tool_calls"' in raw:
        i = raw.find("{")
        j = raw.rfind("}")
        if 0 <= i < j:
            candidates.append(raw[i : j + 1])

    for cand in candidates:
        try:
            obj = json.loads(cand)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        tcs = obj.get("tool_calls")
        if isinstance(tcs, list) and tcs:
            parsed: list[dict[str, Any]] = []
            for tc in tcs:
                if not isinstance(tc, dict):
                    continue
                nm = str(tc.get("name") or tc.get("tool") or "").strip()
                args = tc.get("arguments") if isinstance(tc.get("arguments"), dict) else (
                    tc.get("args") if isinstance(tc.get("args"), dict) else {}
                )
                if nm:
                    parsed.append({"name": nm, "arguments": args})
            if parsed:
                return parsed
        nm1 = str(obj.get("name") or obj.get("tool") or "").strip()
        if nm1 and any(k in obj for k in ("arguments", "args")):
            args1 = obj.get("arguments") if isinstance(obj.get("arguments"), dict) else (
                obj.get("args") if isinstance(obj.get("args"), dict) else {}
            )
            return [{"name": nm1, "arguments": args1}]
    return None


class _PersistentNeonProcess:
    """Thread-safe persistent `agy --input-format stream-json --output-format stream-json` process."""

    def __init__(self, model: str = DEFAULT_NEON_MODEL) -> None:
        self.model = model
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._reader_thread: Optional[threading.Thread] = None
        self._line_q: "queue.Queue[Optional[str]]" = queue.Queue()
        self._bootstrapped = False
        self._turn_count = 0
        self._mode_tag = ""

    def _spawn_locked(self) -> None:
        self._kill_locked()
        exe = find_agy_exe()
        if not exe:
            raise RuntimeError("agy.exe not found")
        env = os.environ.copy()
        for k in (
            "CLAUDECODE", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_SESSION_ID",
            "CLAUDE_PID", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ATTENDED",
        ):
            env.pop(k, None)
        cmd = [
            str(exe),
            "--model", self.model,
            "--disable-slash-commands",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
        ]
        self._line_q = queue.Queue()
        self._proc = subprocess.Popen(
            cmd,
            cwd=str(_clean_cwd()),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
            creationflags=CREATE_NO_WINDOW,
        )
        self._bootstrapped = False
        self._turn_count = 0
        proc_ref = self._proc
        q_ref = self._line_q

        def _pump() -> None:
            try:
                assert proc_ref.stdout is not None
                for ln in proc_ref.stdout:
                    q_ref.put(ln)
            except Exception:
                pass
            finally:
                q_ref.put(None)

        self._reader_thread = threading.Thread(target=_pump, name="velodesk-neon-stdout", daemon=True)
        self._reader_thread.start()

    def _kill_locked(self) -> None:
        p = self._proc
        self._proc = None
        self._bootstrapped = False
        self._turn_count = 0
        if p is not None:
            try:
                if p.stdin:
                    p.stdin.close()
            except Exception:
                pass
            try:
                p.terminate()
                p.wait(timeout=1.5)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass

    def reset(self) -> None:
        with self._lock:
            self._kill_locked()

    def shutdown(self) -> None:
        self.reset()

    def ensure_alive(self) -> None:
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                self._spawn_locked()

    def send_and_collect(
        self,
        content: str,
        *,
        mode: str = "act",
        voice_mode: bool = False,
        cancel_event: Optional[threading.Event] = None,
        on_stream: Optional[Callable[[str], None]] = None,
        timeout_s: float = _TURN_TIMEOUT_S,
    ) -> tuple[str, bool]:
        """Send one message to persistent Gemini 4 Neon process and stream back its response.
        Returns (response_text, streamed_any)."""
        with self._lock:
            mode_key = f"{mode}:{int(voice_mode)}"
            if (
                self._proc is None
                or self._proc.poll() is not None
                or self._turn_count >= _MAX_SESSION_TURNS
                or (self._bootstrapped and self._mode_tag != mode_key)
            ):
                self._spawn_locked()
            assert self._proc is not None and self._proc.stdin is not None

            while not self._line_q.empty():
                try:
                    self._line_q.get_nowait()
                except queue.Empty:
                    break

            payload_text = content
            if not self._bootstrapped:
                payload_text = _build_bootstrap_instructions(mode, voice_mode=voice_mode) + "\n\n" + content
                self._bootstrapped = True
                self._mode_tag = mode_key

            line_out = json.dumps({"event": "user", "message": {"content": payload_text}}, ensure_ascii=False)
            try:
                self._proc.stdin.write(line_out + "\n")
                self._proc.stdin.flush()
            except Exception as e:
                self._kill_locked()
                raise RuntimeError(f"agy stdin write failed: {e}") from e

            deadline = time.monotonic() + timeout_s
            text_buf = ""
            final_resp = ""
            streamed_any = False
            suppress_stream = False
            decided_stream = False

            while True:
                if cancel_event and cancel_event.is_set():
                    self._kill_locked()
                    return "", False
                rem = deadline - time.monotonic()
                if rem <= 0:
                    self._kill_locked()
                    raise RuntimeError(f"Gemini 4 Neon 응답 시간 초과 ({timeout_s:.0f}s)")
                try:
                    raw_ln = self._line_q.get(timeout=min(0.25, rem))
                except queue.Empty:
                    if self._proc is None or self._proc.poll() is not None:
                        self._kill_locked()
                        raise RuntimeError("agy 프로세스가 예기치 않게 종료되었습니다.")
                    continue
                if raw_ln is None:
                    self._kill_locked()
                    raise RuntimeError("agy 스트림이 예기치 않게 종료되었습니다.")
                s = raw_ln.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                except Exception:
                    continue
                ev = obj.get("event")
                if ev == "step_update":
                    su = obj.get("step_update") or {}
                    delta = su.get("text_delta")
                    if delta:
                        text_buf += str(delta)
                        stripped = text_buf.lstrip()
                        if not decided_stream and stripped:
                            if stripped.startswith("{") or stripped.startswith("```"):
                                suppress_stream = True
                            decided_stream = True
                        if decided_stream and not suppress_stream and on_stream:
                            streamed_any = True
                            on_stream(text_buf)
                elif ev == "result":
                    res_obj = obj.get("result") or {}
                    status = str(res_obj.get("status") or "").upper()
                    if status and status not in ("SUCCESS", "OK"):
                        err_msg = str(res_obj.get("error") or res_obj.get("response") or status)
                        self._kill_locked()
                        raise RuntimeError(f"Gemini 4 Neon 오류: {err_msg[:200]}")
                    final_resp = str(res_obj.get("response") or text_buf).strip()
                    self._turn_count += 1
                    return final_resp, streamed_any
                elif ev == "error":
                    err_msg = str(obj.get("error") or obj.get("message") or "unknown agy error")
                    self._kill_locked()
                    raise RuntimeError(f"Gemini 4 Neon 오류: {err_msg[:200]}")


_SESSION = _PersistentNeonProcess()
_WARMED = False
atexit.register(_SESSION.shutdown)


def reset_session() -> None:
    _SESSION.reset()


def shutdown() -> None:
    _SESSION.shutdown()


def warmup_async() -> None:
    """Pre-boot persistent Gemini 4 Neon `agy` process in background on VeloDesk startup (0% GPU)."""
    global _WARMED
    if _WARMED or not is_available():
        return
    _WARMED = True

    def _run() -> None:
        try:
            _SESSION.send_and_collect(
                "시스템 워밍업 확인입니다. 도구를 부르지 말고 정확히 OK 두 글자만 답하세요.",
                mode="act",
                voice_mode=False,
                timeout_s=35.0,
            )
        except Exception:
            pass

    threading.Thread(target=_run, name="velodesk-neon-warmup", daemon=True).start()


def run_neon_turn(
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
    max_turns: int = 10,
    voice_mode: bool = False,
) -> tuple[bool, str]:
    """Run one complete VeloDesk turn powered by persistent Gemini 4 Neon (`agy`) + all VeloDesk tools."""
    if not is_available():
        raise RuntimeError("agy.exe not installed")

    eng = _get_tool_engine()
    t_start = time.perf_counter()
    state_name = "guiding" if mode == "guide" else "running"
    desktop_ctx = fast_actions.capture_desktop_context()
    mem = context_memory.get_memory()
    effective_user = prompt_override or eng._normalize_voice_stt(user_text)
    if not prompt_override and context_memory._CORRECTION_RE.search(effective_user or ""):
        _mark_last_teacher_corrected()

    ctx_block = mem.build_context_block(desktop_ctx)
    now_str = time.strftime("%Y-%m-%d %H:%M")

    hist_snippet = ""
    if not _SESSION._bootstrapped and not prompt_override:
        h_msgs = mem.build_history_messages(fallback_history=history, max_turns=6, max_chars=2400)
        if h_msgs:
            lines = [f"{'User' if m['role']=='user' else 'VeloDesk'}: {m['content'][:260]}" for m in h_msgs[-6:]]
            hist_snippet = "[RECENT PRIOR TURNS]\n" + "\n".join(lines) + "\n\n"

    ws_snippet = ""
    if not _SESSION._bootstrapped:
        try:
            import workspace_memory
            wb = workspace_memory.get_brief_card(max_chars=1200)
            if wb:
                ws_snippet = "[OWNER WORKSPACE BRIEF]\n" + wb + "\n\n"
        except Exception:
            pass

    steer_note = f"\n[MID-TASK USER PIVOT]: Previously doing '{steer_from}'. Pivot immediately.\n" if steer_from else ""
    next_prompt = (
        f"[TIME: {now_str}]\n"
        f"{ws_snippet}{hist_snippet}{ctx_block}{steer_note}\n\n"
        f"[USER REQUEST]\n{effective_user}"
    )

    step_num = 0
    silent_playback = False
    turn_actions: list[dict[str, Any]] = []
    teacher_steps: list[dict[str, Any]] = []
    guard_retries = 0
    final_answer = ""

    for turn in range(max_turns):
        if cancel_event.is_set():
            return False, "중지됨"

        on_status(state_name, "Gemini 4 Neon · 생각하는 중")
        resp_text, streamed_any = _SESSION.send_and_collect(
            next_prompt,
            mode=mode,
            voice_mode=voice_mode,
            cancel_event=cancel_event,
            on_stream=on_stream,
        )
        if cancel_event.is_set():
            return False, "중지됨"

        tool_calls = None if prompt_override else extract_tool_calls(resp_text)
        if not tool_calls:
            final_answer = (resp_text or "").strip()
            guard_msg = (
                eng._check_unverified_reply(final_answer, turn_actions, turn, step_num, guard_retries)
                if not prompt_override
                else None
            )
            if guard_msg:
                guard_retries += 1
                if streamed_any and on_stream:
                    on_stream("")
                next_prompt = f"[VERIFICATION GUARD]\n{guard_msg}"
                continue
            elapsed = time.perf_counter() - t_start
            if not streamed_any and final_answer:
                on_log("ai", final_answer)
            out_txt = final_answer or f"완료 ({elapsed:.1f}s)"
            if not prompt_override:
                any_err = any(not bool(a.get("ok", True)) for a in turn_actions)
                mem.record_turn(effective_user, out_txt, turn_actions, had_error=any_err)
                _save_teacher_trajectory(
                    user_text=effective_user,
                    context_block=ctx_block,
                    steps=teacher_steps,
                    final_answer=out_txt,
                    mode=mode,
                    had_error=any_err,
                )
            return True, (f"__SILENT_PLAY__:{out_txt}" if silent_playback else out_txt)

        result_blocks: list[str] = []
        step_results_log: list[dict[str, str]] = []
        for tc in tool_calls[:6]:
            if cancel_event.is_set():
                return False, "중지됨"
            fn_name = tc["name"]
            fn_args = tc["arguments"]
            step_num += 1
            friendly = eng._friendly_step_label(fn_name, fn_args)
            on_status(state_name, f"Gemini 4 Neon · {friendly}")
            t_tool = time.perf_counter()
            res_text, _img_b64 = eng._execute_tool(fn_name, fn_args, on_screenshot=on_screenshot)
            tool_ms = int((time.perf_counter() - t_tool) * 1000)
            on_log("step", f"{friendly} ({tool_ms}ms)")
            act_rec = context_memory.summarize_tool_execution(fn_name, fn_args, res_text)
            turn_actions.append(act_rec)
            mem.apply_action(act_rec)
            if eng._is_playback_tool_success(fn_name, fn_args, res_text):
                silent_playback = True
                on_status("silent_play", f"{friendly} · 재생 시작")
            result_blocks.append(f"Tool `{fn_name}` result:\n{res_text[:3400]}")
            step_results_log.append({"name": fn_name, "content": res_text[:1400]})
        teacher_steps.append({"tool_calls": tool_calls[:6], "tool_results": step_results_log})

        next_prompt = (
            "[TOOL_RESULTS]\n"
            + "\n\n".join(result_blocks)
            + "\n\nIf more steps are needed (e.g. call chrome_control(action='annotate', annotations=[...], duration_ms=0) "
            "to draw colored-pencil circles on the recommended products, or click/add to cart), emit the next JSON {\"tool_calls\": [...]}. "
            "Otherwise, reply with your concise final Korean/English answer in plain text (NO JSON)."
        )

    return True, final_answer or "요청 처리를 완료했습니다."
