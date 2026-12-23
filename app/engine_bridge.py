"""VeloDesk Portable Command Runner & Multi-AI Engine Bridge (MIT License).
Connects the VeloDesk floating UI to:
  1. Zero-latency Fast-Path (20-120 ms, 0 LLM cost)
  2. Multi-AI Concurrent Router (Auto Smart Failover, Fastest Race, Parallel Compare)
  3. Direct Streaming Tool-Calling Engine (velodesk_engine.py + Rust+C++20 daemon)
  4. Native velodesk.exe CLI commands (/read, /translate, /yt, /bench, /snap, /shot, /ocr, /guide, /do, /doctor)
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
import webbrowser
from dataclasses import dataclass
from typing import Callable, Optional

import context_memory
import fast_actions
import multi_router
import velodesk_engine
import win_native

VELODESK_EXE = velodesk_engine.VELODESK_EXE
CREATE_NO_WINDOW = 0x08000000


def run_opensky(args: list[str], timeout: int = 45, caller: str = "velodesk-ui") -> tuple[int, str, str]:
    """Run velodesk.exe cleanly with UTF-8 decoding and no console window."""
    env = os.environ.copy()
    env["VELODESK_CALLER"] = caller
    env["VELODESK_FAST"] = "1"
    proc = subprocess.run(
        [str(VELODESK_EXE), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
        creationflags=CREATE_NO_WINDOW,
    )
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def get_status_snapshot() -> dict:
    dd = win_native.data_dir()
    live = {"state": "idle"}
    live_path = dd / "live-state.json"
    if live_path.exists():
        try:
            live = json.loads(live_path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"live": live, "sessions": {}, "recent": []}


def detect_backends() -> list[dict]:
    import agy_neon_engine
    cfg = multi_router.load_providers_config()
    active = multi_router.get_active_providers(cfg)
    active_names = ", ".join(p["name"] for p in active[:3]) if active else "AI 연결 탭에서 키 입력 또는 Ollama 실행"
    neon_ok = agy_neon_engine.is_available()
    return [
        {
            "id": "auto",
            "label": "Auto (Gemini 4 Neon)" if neon_ok else "Auto (VeloDesk Fast)",
            "available": True,
            "detail": (f"Gemini 4 Neon 지속 세션 · 폴백: {active_names}" if neon_ok else f"직결 스트리밍 · 활성: {active_names}"),
        },
        {
            "id": "agy_neon",
            "label": "Gemini 4 Neon",
            "available": neon_ok,
            "detail": f"Antigravity {agy_neon_engine.DEFAULT_NEON_MODEL} 지속 세션 · 문맥/추론/색연필 최상",
        },
        {
            "id": "multi_race",
            "label": "🏁 동시 레이스 (Multi-AI Race)",
            "available": len(active) >= 2,
            "detail": f"활성 {len(active)}개 AI 동시 실행 → 1등 즉시 채택",
        },
        {
            "id": "multi_parallel",
            "label": "🔀 동시 비교 (Multi-AI Compare)",
            "available": len(active) >= 2,
            "detail": f"활성 {len(active)}개 AI 답변 한 화면 비교",
        },
        {
            "id": "direct",
            "label": "직접 실행 (Native Script)",
            "available": VELODESK_EXE.exists(),
            "detail": "LLM 대기 0ms · Rust+C++20 스크립트 즉시 실행",
        },
    ]


def build_candidate_chain(requested: str, quota: Optional[dict] = None) -> list[dict]:
    return []


@dataclass
class TaskCallbacks:
    on_status: Callable[[str, str], None]
    on_log: Callable[[str, str], None]
    on_screenshot: Callable[[str], None]
    on_done: Callable[[bool, str], None]
    on_stream: Optional[Callable[[str], None]] = None


class CommandRunner:
    MAX_HISTORY = 50

    def __init__(self):
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._silent_cancel = False
        self._thread: Optional[threading.Thread] = None
        self._history: list[dict[str, str]] = []
        self._current_goal: str = ""

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def current_goal(self) -> str:
        with self._lock:
            return self._current_goal

    def clear_history(self) -> None:
        with self._lock:
            self._history.clear()
        context_memory.get_memory().clear()

    def history_snapshot(self) -> list[dict[str, str]]:
        with self._lock:
            return list(self._history)

    def _record_turn(self, user_text: str, assistant_text: str) -> None:
        u = (user_text or "").strip()
        a = (assistant_text or "").strip()
        if not u or not a:
            return
        with self._lock:
            self._history.append({"user": u[:260], "assistant": a[:360]})
            if len(self._history) > self.MAX_HISTORY:
                self._history = self._history[-self.MAX_HISTORY:]

    def stop(self, silent: bool = False) -> None:
        with self._lock:
            self._silent_cancel = silent
            self._cancel.set()

    def run(self, text: str, mode: str, backend: str, cb: TaskCallbacks) -> None:
        steer_from = ""
        if self.is_running:
            steer_from = self.current_goal
            self.stop(silent=True)
            time.sleep(0.12)
        run_cancel = threading.Event()
        with self._lock:
            self._cancel = run_cancel
            self._silent_cancel = False
            self._current_goal = text.strip()
        self._thread = threading.Thread(
            target=self._worker,
            args=(text.strip(), mode, backend, cb, run_cancel, steer_from),
            daemon=True,
        )
        self._thread.start()

    def _worker(
        self,
        text: str,
        mode: str,
        backend: str,
        cb: TaskCallbacks,
        run_cancel: threading.Event,
        steer_from: str = "",
    ) -> None:
        if not text:
            cb.on_done(True, "")
            return
        try:
            if text.startswith("/"):
                self._run_slash(text, backend, cb, run_cancel)
                return

            if mode == "direct" or backend == "direct":
                self._run_direct_script(text, cb)
                return

            if not steer_from:
                cur_target = "tv" if velodesk_engine.is_tv_context_active() else ""
                intent = fast_actions.parse_fast_intent(text, mode=mode, active_target=cur_target)
                if intent is not None:
                    if intent["kind"] == "stop_conversation":
                        cb.on_log("info", "연속 대화를 종료했습니다.")
                        cb.on_status("idle", "")
                        cb.on_done(True, "__STOP_CONVERSATION__")
                        return
                    st = "guiding" if intent["kind"] == "guide" else "running"
                    cb.on_status(st, f"즉시 실행 · {intent['label']}")
                    t0 = time.perf_counter()
                    ok, summary, log_kind = fast_actions.execute_fast_intent(
                        intent, on_screenshot=cb.on_screenshot
                    )
                    ms = int((time.perf_counter() - t0) * 1000)
                    cb.on_log(log_kind, f"{summary} ({ms}ms)")
                    if ok:
                        if intent["kind"] in ("youtube_play", "open_url", "launch_app"):
                            act_rec = {"tool": intent["kind"], "target": "pc", "app": intent.get("label", "PC"), "entity": intent.get("query") or intent.get("url") or intent.get("display", ""), "summary": f"PC {intent['label']}"}
                            context_memory.get_memory().apply_action(act_rec)
                            context_memory.get_memory().record_turn(text, summary, [act_rec])
                            self._record_turn(text, summary)
                        else:
                            context_memory.get_memory().record_turn(text, summary)
                            self._record_turn(text, summary)
                    cb.on_status("done" if ok else "error", f"{intent['label']} {'완료' if ok else '실패'}")
                    cb.on_done(ok, summary)
                    return

            self._run_ai_agent(text, mode, backend, cb, run_cancel, steer_from=steer_from)
        except Exception as e:
            if not run_cancel.is_set():
                cb.on_log("error", f"오류: {e}")
                cb.on_status("error", "실행 오류")
                cb.on_done(False, str(e))
        finally:
            with self._lock:
                if self._cancel is run_cancel:
                    self._current_goal = ""

    def _run_slash(self, text: str, backend: str, cb: TaskCallbacks, run_cancel: threading.Event) -> None:
        parts = text.split(None, 1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd == "/hw":
            import system_hardware
            cb.on_status("running", "내 PC 사양 + 실시간 리소스 분석 중...")
            sp = system_hardware.inspect_hardware()
            lv = system_hardware.inspect_live_usage()
            mb = sp.get("motherboard") or {}
            cpu = sp.get("cpu") or {}
            ram = sp.get("ram") or {}
            st = sp.get("storage") or {}
            lram = lv.get("ram") or {}
            gpu_s = ", ".join(f"{g['name']} ({g.get('vram_gb')}GB)" for g in (sp.get("gpus") or []))
            gpu_live = ""
            if lv.get("gpu"):
                g0 = lv["gpu"][0]
                gpu_live = f" · 실시간 `{g0['temp_c']}°C` / `{g0['util_pct']}%` (VRAM `{g0['vram_used_gb']}/{g0['vram_total_gb']}GB`)"
            m2_s = f"M.2 `{mb.get('m2_slots_used')}/{mb.get('m2_slots_total')}` 사용" if mb.get("m2_slots_total") else f"NVMe `{st.get('nvme_installed_count')}`개"
            msg = (
                f"**내 PC 하드웨어 & 실시간 상태**\n"
                f"- 메인보드: **{mb.get('model')}** ({m2_s} · SATA `{mb.get('sata_ports_used')}/{mb.get('sata_ports_total') or '?'}`)\n"
                f"- CPU/GPU: {cpu.get('name')} (`{lv.get('cpu_pct')}%`) · {gpu_s}{gpu_live}\n"
                f"- RAM: `{ram.get('ddr_type')} {ram.get('total_gb')}GB` (슬롯 `{ram.get('slots_used')}/{ram.get('slots_total')}` · 사용 `{lram.get('used_gb')}GB` / `{lram.get('used_pct')}%`)"
            )
            cb.on_log("ai", msg)
            cb.on_status("done", "PC 사양·상태 확인 완료")
            cb.on_done(True, msg)
            return

        if cmd == "/timer":
            import pc_utilities
            if not arg or arg.lower() in ("list", "목록", "확인"):
                res = pc_utilities.list_timers()
                tms = res.get("timers") or []
                msg = ("실행 중인 타이머가 없어요." if not tms else "**실행 중인 타이머**\n" + "\n".join(f"- `{t['remaining']}` 남음 ({t['ends_at']}) {t['label']}" for t in tms))
                cb.on_log("ai", msg)
                cb.on_status("done", "타이머 확인")
                cb.on_done(True, msg)
                return
            if arg.lower().startswith(("cancel", "stop", "취소")):
                res = pc_utilities.cancel_timer("")
                msg = f"타이머 {res['cancelled_count']}개를 취소했어요." if res.get("ok") else "취소할 타이머가 없어요."
                cb.on_log("ai", msg)
                cb.on_status("done", "타이머 취소")
                cb.on_done(True, msg)
                return
            secs = pc_utilities.parse_korean_duration(arg)
            if not secs:
                cb.on_log("error", "사용법: /timer 10분 라면  또는  /timer 30초")
                cb.on_done(False, "시간을 인식하지 못했습니다.")
                return
            lbl = re.sub(r"\d+\s*(?:시간|시|분|초|hours?|hrs?|mins?|minutes?|secs?|seconds?|[hms])|반", "", arg, flags=re.I).strip()
            res = pc_utilities.set_timer(secs, label=lbl)
            msg = f"**{res['duration']} 타이머**{(' (' + res['label'] + ')') if res.get('label') else ''} 시작 — `{res['ends_at']}`에 음성으로 알려드릴게요."
            cb.on_log("ai", msg)
            cb.on_status("done", f"타이머 {res['duration']}")
            cb.on_done(True, msg)
            return

        if cmd == "/downloads":
            import pc_utilities
            open_it = arg.lower() in ("open", "열기", "열어")
            res = pc_utilities.find_recent_files(query="" if open_it else arg, folder="downloads", limit=6, open_first=open_it)
            files = res.get("files") or []
            if not files:
                cb.on_log("ai", "다운로드 폴더에서 일치하는 파일이 없어요.")
                cb.on_done(True, "파일 없음")
                return
            lines = [f"- **{f['name']}** (`{f['size_kb']}KB` · `{f['modified']}`)" for f in files]
            msg = ("**최근 다운로드 파일 (1번 열기 완료)**\n" if open_it else "**최근 다운로드 파일**\n") + "\n".join(lines)
            cb.on_log("ai", msg)
            cb.on_status("done", f"다운로드 {len(files)}건")
            cb.on_done(True, msg)
            return

        if cmd == "/clearmarks":
            import owner_chrome
            owner_chrome.execute_chrome_action("clear_annotations")
            cb.on_log("step", "크롬 화면의 색연필 표시를 지웠어요.")
            cb.on_status("done", "표시 지우기 완료")
            cb.on_done(True, "크롬 화면의 색연필 표시를 지웠어요.")
            return

        if cmd == "/briefing":
            import workspace_presets
            cb.on_status("running", "VeloDesk 브리핑 수집 중...")
            res = workspace_presets.build_executive_briefing()
            msg = str(res.get("markdown") or "브리핑 생성 실패")
            cb.on_log("ai", msg)
            cb.on_status("done", f"브리핑 완료 ({res.get('elapsed_ms', 0)}ms)")
            cb.on_done(True, msg)
            return

        if cmd == "/layout":
            import workspace_presets
            preset = arg or "split"
            res = workspace_presets.apply_workspace_preset(preset)
            msg = str(res.get("message") or res.get("error") or "프리셋 적용 완료")
            cb.on_log("step" if res.get("ok") else "error", msg)
            cb.on_status("done" if res.get("ok") else "error", f"창 레이아웃 · {preset}")
            cb.on_done(bool(res.get("ok")), msg)
            return

        if cmd == "/clip":
            import clipboard_vault
            items = clipboard_vault.get_vault().list_items(query=arg, limit=10)
            if not items:
                cb.on_log("ai", "저장된 클립보드 기록이 없어요.")
                cb.on_done(True, "클립보드 기록 없음")
                return
            lines = [f"- `{i+1}.` [{it.get('time')}] `{it.get('kind')}` {it.get('preview', '')[:72]}" for i, it in enumerate(items)]
            msg = "**스마트 클립보드 기록**\n" + "\n".join(lines)
            cb.on_log("ai", msg)
            cb.on_status("done", f"클립보드 {len(items)}건")
            cb.on_done(True, msg)
            return

        if cmd == "/clear":
            self.clear_history()
            cb.on_log("info", "현재 대화 흐름을 초기화했습니다. (검증된 장기 기억은 유지됩니다 · 전체 삭제는 /memory clear)")
            cb.on_status("done", "새 대화 시작")
            cb.on_done(True, "새 대화를 시작했습니다.")
            return

        if cmd in ("/memory", "/mem", "/기억"):
            ok_m, msg_m = context_memory.handle_memory_slash_command(arg)
            cb.on_log("ai" if ok_m else "error", msg_m)
            cb.on_status("done" if ok_m else "error", "기억 조회 완료")
            cb.on_done(ok_m, msg_m)
            return

        if cmd in ("/bench", "/speed"):
            cb.on_status("running", "Rust + C++20 AVX2 벤치마크 실행 중...")
            code, out, err = run_opensky(["bench"], timeout=20)
            if code == 0 and out:
                try:
                    b = json.loads(out)
                    tm = b.get("timings_ms") or {}
                    res = b.get("resolution") or [0, 0]
                    msg = (
                        f"**VeloDesk Rust + C++20 SIMD 실측 벤치마크** (`{b.get('engine', '')}`)\n"
                        f"- 해상도: `{res[0]}×{res[1]}` → `{b.get('scaled_resolution', [0, 0])[0]}×{b.get('scaled_resolution', [0, 0])[1]}` · AVX2: `{b.get('avx2_cpu')}`\n"
                        f"- C++20 AVX2 프레임 Diff (`{b.get('diff_tiles')}`타일): **{tm.get('cpp20_tile_diff')} ms**\n"
                        f"- C++20 dHash64 지각 해시: **{tm.get('cpp20_dhash64')} ms**\n"
                        f"- C++20 BGRA→RGB 고속 리사이즈: **{tm.get('cpp20_resize_rgb')} ms**\n"
                        f"- C++20 48×48 템플릿 시각 매칭: **{tm.get('cpp20_template_match_48x48')} ms**\n"
                        f"- GDI 캡처: **{tm.get('gdi_capture')} ms** · UIA 트리({b.get('uia_controls')}개): **{tm.get('uia_semantic_tree')} ms**"
                    )
                    cb.on_log("ai", msg)
                    cb.on_status("done", "벤치마크 완료")
                    cb.on_done(True, msg)
                    return
                except Exception:
                    pass
            cb.on_log("error", err or out or "벤치마크 실패")
            cb.on_done(False, err or out)
            return

        if cmd in ("/device", "/devices", "/ip"):
            import remote_devices
            cb.on_status("running", f"원격 IP 기기 · {arg or '스캔'}")
            ok_d, msg_d = remote_devices.handle_device_slash_command(arg)
            cb.on_log("ai" if ok_d else "error", msg_d)
            cb.on_status("done" if ok_d else "error", "기기 완료" if ok_d else "기기 확인 필요")
            cb.on_done(ok_d, msg_d)
            return

        if cmd == "/tv":
            import tv_control
            cb.on_status("running", f"스마트 TV · {arg or '스캔'}")
            ok_tv, msg_tv = tv_control.handle_tv_slash_command(arg)
            cb.on_log("ai" if ok_tv else "error", msg_tv)
            if ok_tv:
                is_off = arg.lower().startswith(("off", "꺼"))
                app_nm = "YouTube" if ("유튜브" in msg_tv or "youtube" in arg.lower()) else "Smart TV"
                act_rec = {"tool": "smart_tv_control", "target": "" if is_off else "tv", "app": app_nm, "entity": arg[:80], "summary": f"Smart TV /tv {arg[:60]}"}
                context_memory.get_memory().apply_action(act_rec)
                context_memory.get_memory().record_turn(text, msg_tv, [act_rec])
                self._record_turn(text, msg_tv)
            cb.on_status("done" if ok_tv else "error", "TV 완료" if ok_tv else "TV 확인 필요")
            cb.on_done(ok_tv, msg_tv)
            return

        if cmd in ("/yt", "/youtube"):
            if not arg:
                cb.on_log("error", "사용법: /yt <검색어>")
                cb.on_done(False, "검색어를 입력해 주세요")
                return
            t0 = time.perf_counter()
            cb.on_status("running", f"YouTube 검색 · {arg[:28]}")
            lang = "ko" if re.search(r"[가-힣]", arg) else "en"
            vids = velodesk_engine.search_youtube(arg, recent="any", lang=lang, limit=5)
            if vids:
                top = vids[0]
                webbrowser.open_new_tab(top["url"])
                ms = int((time.perf_counter() - t0) * 1000)
                meta = " · ".join(x for x in (top.get("channel"), top.get("views"), top.get("duration")) if x)
                msg = f"**{top['title']}** ({meta}) 영상을 Chrome 새 탭에서 바로 재생했습니다. ({ms}ms)"
                cb.on_log("ai", msg)
                self._record_turn(text, msg)
                cb.on_status("done", f"YouTube 재생 ({ms}ms)")
                cb.on_done(True, msg)
            else:
                cb.on_log("error", f"'{arg}' 영상을 찾지 못했습니다.")
                cb.on_done(False, "영상 없음")
            return

        if cmd == "/read":
            cb.on_status("running", "화면 읽고 요약 중...")
            shot_file = win_native.data_dir() / "desk-preview.jpg"
            run_opensky(["screen", str(shot_file), "--max", "1280"], timeout=15)
            if shot_file.exists():
                cb.on_screenshot(str(shot_file))
            ctx = fast_actions.capture_desktop_context()
            code, out, _ = run_opensky(["ocr"], timeout=15)
            ocr_txt = ""
            if code == 0 and out:
                try:
                    ocr_txt = str(json.loads(out).get("text", "")).strip()
                except Exception:
                    ocr_txt = out.strip()
            prompt = (
                "아래 현재 PC 화면 정보와 OCR 텍스트를 한국어 2~3문장으로 명쾌하게 요약하세요.\n\n"
                f"[현재 화면]\n{ctx}\n\n[화면 텍스트]\n{ocr_txt[:3500]}"
            )
            self._run_ai_agent("현재 화면 요약", "act", backend, cb, run_cancel, prompt_override=prompt)
            return

        if cmd == "/translate":
            cb.on_status("running", "번역 대상 확인 중...")
            src = arg
            if not src:
                code, out, _ = run_opensky(["clip", "get"], timeout=10)
                if code == 0 and out.strip():
                    try:
                        src = str(json.loads(out).get("clipboard", "")).strip()
                    except Exception:
                        src = out.strip()
            if not src:
                code, out, _ = run_opensky(["ocr"], timeout=15)
                if code == 0 and out:
                    try:
                        src = str(json.loads(out).get("text", "")).strip()
                    except Exception:
                        src = out.strip()
            if not src:
                cb.on_log("error", "번역할 클립보드 또는 화면 텍스트가 없습니다.")
                cb.on_done(False, "번역 대상 없음")
                return
            prompt = (
                "아래 텍스트를 자연스러운 한국어로 정확하게 번역하세요 (한국어면 자연스러운 영어로). "
                "서론 없이 번역 결과만 출력하세요.\n\n"
                f"{src[:3500]}"
            )
            self._run_ai_agent("번역", "act", backend, cb, run_cancel, prompt_override=prompt)
            return

        if cmd in ("/shot", "/screen", "/snap"):
            cb.on_status("running", "화면 캡처 중...")
            shot_file = win_native.data_dir() / "desk-preview.jpg"
            code, out, err = run_opensky(["screen", str(shot_file), "--marks", "--max", "1400"], timeout=15)
            if code == 0 and shot_file.exists():
                cb.on_screenshot(str(shot_file))
                cb.on_log("step", "현재 화면 캡처 완료 (Set-of-Mark 컨트롤 번호 포함)")
            else:
                cb.on_log("error", err or out)
            cb.on_status("done" if code == 0 else "error", "화면 캡처 완료")
            cb.on_done(code == 0, "캡처 완료")
            return

        if cmd == "/ocr":
            cb.on_status("running", "화면 글자 읽는 중 (Windows OCR)")
            args = ["ocr", "--find", arg] if arg else ["ocr"]
            code, out, err = run_opensky(args, timeout=15)
            if code == 0:
                try:
                    data = json.loads(out)
                    cb.on_log("ai", str(data.get("text") or json.dumps(data, ensure_ascii=False))[:1200])
                except Exception:
                    cb.on_log("ai", out[:1200])
            else:
                cb.on_log("error", err or out)
            cb.on_status("done" if code == 0 else "error", "OCR 완료")
            cb.on_done(code == 0, "OCR 완료")
            return

        if cmd == "/guide":
            if not arg:
                cb.on_log("error", "사용법: /guide <화면의 버튼/글자 이름>")
                cb.on_done(False, "대상을 입력해 주세요")
                return
            marks = json.dumps([
                {"kind": "circle", "target": arg, "r": 36, "text": f"여기: {arg}", "color": "violet"},
                {"kind": "arrow", "to_target": arg, "text": "클릭 위치", "color": "sky"},
            ], ensure_ascii=False)
            code, out, err = run_opensky(["annotate", marks, "--ms", "4500"], timeout=15)
            cb.on_log("step" if code == 0 else "error", f"화면 안내 표시 완료: '{arg}'" if code == 0 else (err or out))
            cb.on_status("done" if code == 0 else "error", f"'{arg}' 안내")
            cb.on_done(code == 0, out or err)
            return

        if cmd in ("/do", "/run"):
            self._run_direct_script(arg, cb)
            return

        if cmd in ("/open", "/launch"):
            code, out, err = run_opensky(["launch", arg], timeout=15)
            cb.on_log("step" if code == 0 else "error", out or err)
            cb.on_status("done" if code == 0 else "error", f"{arg} 실행")
            cb.on_done(code == 0, out or err)
            return

        if cmd == "/doctor":
            code, out, err = run_opensky(["doctor"], timeout=15)
            cb.on_log("info", out or err)
            cb.on_status("done" if code == 0 else "error", "진단 완료")
            cb.on_done(code == 0, "진단 완료")
            return

        cb.on_log("error", f"알 수 없는 명령: {cmd}\n지원: /read, /translate, /yt, /bench, /shot, /ocr, /guide, /do, /open, /clear, /doctor")
        cb.on_done(False, f"알 수 없는 명령: {cmd}")

    def _run_direct_script(self, script: str, cb: TaskCallbacks) -> None:
        cb.on_status("running", f"직접 실행 · {script[:32]}")
        code, out, err = run_opensky(["do", script], timeout=60)
        cb.on_log("ai" if code == 0 else "error", out or err or "완료")
        cb.on_status("done" if code == 0 else "error", "스크립트 완료" if code == 0 else "실행 실패")
        cb.on_done(code == 0, out or err)

    def _run_ai_agent(
        self,
        user_text: str,
        mode: str,
        backend: str,
        cb: TaskCallbacks,
        run_cancel: threading.Event,
        steer_from: str = "",
        prompt_override: Optional[str] = None,
    ) -> None:
        t0 = time.perf_counter()
        prov_cfg = multi_router.load_providers_config()
        route_mode = prov_cfg.get("route_mode", "auto")
        active = multi_router.get_active_providers(prov_cfg)

        if not active:
            cb.on_log(
                "error",
                "연결된 AI가 없습니다. 상단 'AI 연결' 탭에서 API 키(OpenAI/Gemini/Claude/Groq 등)를 입력하거나 "
                "'로컬 AI 자동 찾기 (Ollama·LM Studio)'를 눌러 1초 만에 연결하세요!",
            )
            cb.on_status("error", "AI 연결 필요")
            cb.on_done(False, "연결된 AI 없음")
            return

        eff_mode = (
            "race" if backend == "multi_race"
            else ("parallel" if backend == "multi_parallel" else route_mode)
        )
        if not prompt_override and eff_mode in ("race", "parallel") and len(active) >= 2:
            mres = multi_router.run_concurrent_route(
                user_text=user_text,
                route_mode=eff_mode,
                providers=active,
                history=self.history_snapshot(),
                desktop_ctx=fast_actions.capture_desktop_context(),
                cancel_event=run_cancel,
                on_status=cb.on_status,
                on_log=cb.on_log,
                on_stream=cb.on_stream,
            )
            if mres.ok:
                self._record_turn(user_text, mres.combined_markdown)
                cb.on_status("done", f"{mres.winner_name} ({mres.total_ms/1000:.1f}s)")
                cb.on_done(True, mres.combined_markdown)
                return

        # Tier 0: Persistent Gemini 4 Neon Engine (Antigravity `agy` stream-json + all VeloDesk tools!)
        import agy_neon_engine
        if backend in ("auto", "agy_neon", "agy") and agy_neon_engine.is_available():
            try:
                ok_n, ans_n = agy_neon_engine.run_neon_turn(
                    user_text=user_text,
                    mode=mode,
                    history=self.history_snapshot(),
                    cancel_event=run_cancel,
                    on_status=cb.on_status,
                    on_log=cb.on_log,
                    on_stream=cb.on_stream,
                    on_screenshot=cb.on_screenshot,
                    steer_from=steer_from,
                    prompt_override=prompt_override,
                )
                if ok_n:
                    clean_hist = ans_n[len("__SILENT_PLAY__:"):].strip() if ans_n.startswith("__SILENT_PLAY__:") else ans_n
                    self._record_turn(user_text, clean_hist)
                    cb.on_status("done", f"Gemini 4 Neon ({time.perf_counter()-t0:.1f}s)")
                    cb.on_done(True, ans_n)
                    return
            except Exception as e_neon:
                if backend == "agy_neon":
                    cb.on_log("error", f"Gemini 4 Neon 오류: {e_neon}")
                    cb.on_status("error", "Gemini 4 Neon 오류")
                    cb.on_done(False, str(e_neon))
                    return
                cb.on_log("info", f"Gemini 4 Neon 자동 폴백 ({str(e_neon)[:60]})")

        # Tool-capable OpenAI fast path first if OpenAI is enabled
        openai_p = next((p for p in active if p["id"] == "openai"), None)
        if openai_p and openai_p.get("effective_key"):
            os.environ["OPENAI_API_KEY"] = openai_p["effective_key"]
            try:
                ok, answer = velodesk_engine.run_turbo_turn(
                    user_text=user_text,
                    mode=mode,
                    history=self.history_snapshot(),
                    cancel_event=run_cancel,
                    on_status=cb.on_status,
                    on_log=cb.on_log,
                    on_stream=cb.on_stream,
                    on_screenshot=cb.on_screenshot,
                    steer_from=steer_from,
                    prompt_override=prompt_override,
                )
                if ok:
                    clean_hist = answer[len("__SILENT_PLAY__:"):].strip() if answer.startswith("__SILENT_PLAY__:") else answer
                    self._record_turn(user_text, clean_hist)
                    cb.on_status("done", f"VeloDesk Fast ({time.perf_counter()-t0:.1f}s)")
                    cb.on_done(True, answer)
                    return
            except Exception as e:
                cb.on_log("info", f"OpenAI 자동 폴백 ({str(e)[:60]})")

        # Try all active providers in order with automatic failover!
        ctx = fast_actions.capture_desktop_context()
        sys_msg = "You are VeloDesk, a blazing-fast Windows AI copilot. Reply concisely in Korean."
        if ctx:
            sys_msg += f"\n\nActive desktop:\n{ctx}"
        msgs = [{"role": "system", "content": sys_msg}]
        for h in self.history_snapshot()[-5:]:
            msgs.append({"role": "user", "content": h["user"]})
            msgs.append({"role": "assistant", "content": h["assistant"]})
        msgs.append({"role": "user", "content": prompt_override or user_text})

        last_err = ""
        for p in active:
            if run_cancel.is_set():
                return
            cb.on_status("running", f"{p['name']} ({p['model']}) · 응답 중")
            ok, txt, ms = multi_router.call_provider_chat(p, msgs, cancel_event=run_cancel, on_stream=cb.on_stream)
            if ok and txt:
                self._record_turn(user_text, txt)
                cb.on_status("done", f"{p['name']} ({ms/1000:.1f}s)")
                cb.on_done(True, txt)
                return
            last_err = f"{p['name']}: {txt}"

        cb.on_log("error", last_err or "AI 응답 실패")
        cb.on_status("error", "AI 오류")
        cb.on_done(False, last_err or "AI 오류")


def transcribe_wav(wav_bytes: bytes, model_size: str = "tiny") -> str:
    import realtime_voice
    return realtime_voice.transcribe_wav_local(wav_bytes, model_size=model_size)
