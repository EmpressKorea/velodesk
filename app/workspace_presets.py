"""VeloDesk Workspace Presets, Executive Morning Briefing & Saved Routines Engine.

2026 Power-User Automation Pillar:
  - Executive Briefing (`/briefing` / "아침 브리핑"): 1-command snapshot of PC health,
    active Chrome tabs, active timers, recent downloads, and clipboard vault.
  - Instant Workspace Window Presets:
      * `split` / `쇼핑 비교 모드` — snaps foreground window + Chrome cleanly side-by-side
      * `focus` / `집중 모드` — cleans clutter & shows desktop focus
      * `coding` / `코딩 모드` — brings terminal/editor + Chrome into tidy split layout
  - Custom User Routines (`routines.json`): save & replay named multi-step voice/text routines.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Optional

import win_native

ROUTINES_FILE = win_native.data_dir() / "user-routines.json"


def build_executive_briefing() -> dict[str, Any]:
    """Assemble a concise, high-signal executive briefing of the user's PC & active workflow."""
    import clipboard_vault
    import owner_chrome
    import pc_utilities
    import system_hardware

    t0 = time.perf_counter()
    hw = system_hardware.inspect_hardware()
    live = system_hardware.inspect_live_usage()
    tabs_res = owner_chrome.execute_chrome_action("tabs") if owner_chrome.is_cdp_ready(0.5) else {"tabs": []}
    timers = pc_utilities.list_timers().get("timers") or []
    downloads = pc_utilities.find_recent_files(folder="downloads", limit=3).get("files") or []
    clips = clipboard_vault.get_vault().list_items(limit=3)

    mb = hw.get("motherboard") or {}
    ram = live.get("ram") or {}
    gpu_s = ""
    if live.get("gpu"):
        g0 = live["gpu"][0]
        gpu_s = f" · GPU `{g0['temp_c']}°C` (`{g0['vram_used_gb']}/{g0['vram_total_gb']}GB`)"
    vols = " · ".join(f"{v['DeviceID']} `{v['FreeGB']}GB`" for v in (live.get("volumes") or [])[:4])

    lines = [
        f"**VeloDesk 브리핑** ({time.strftime('%m/%d %H:%M')})",
        f"- **PC 상태**: CPU `{live.get('cpu_pct')}%` · RAM `{ram.get('used_gb')}/{ram.get('total_gb')}GB ({ram.get('used_pct')}%)`{gpu_s}",
        f"- **저장 여유**: {vols} (메인보드 `{mb.get('model', '')}` · M.2 `{mb.get('m2_slots_used')}/{mb.get('m2_slots_total') or '?'}`)",
    ]
    open_tabs = tabs_res.get("tabs") or []
    if open_tabs:
        tab_titles = ", ".join(str(t.get("title") or "")[:24] for t in open_tabs[:4])
        lines.append(f"- **열린 크롬 탭 ({len(open_tabs)}개)**: {tab_titles}")
    if timers:
        tm_s = ", ".join(f"{t['remaining']}({t['label'] or '타이머'})" for t in timers[:3])
        lines.append(f"- **실행 중 타이머**: {tm_s}")
    if downloads:
        dl_s = ", ".join(f"{d['name'][:28]}" for d in downloads[:2])
        lines.append(f"- **최근 다운로드**: {dl_s}")
    if clips:
        lines.append(f"- **최근 클립보드**: `{clips[0]['preview'][:55]}` (총 {len(clipboard_vault.get_vault().list_items(limit=60))}건)")

    return {
        "ok": True,
        "elapsed_ms": int((time.perf_counter() - t0) * 1000),
        "markdown": "\n".join(lines),
        "tabs_count": len(open_tabs),
        "timers_count": len(timers),
    }


def apply_workspace_preset(preset: str) -> dict[str, Any]:
    """Arrange windows or open curated desktop layouts cleanly in 1 step."""
    import ctypes
    import ctypes.wintypes as wt
    import owner_chrome

    p = (preset or "").strip().lower()
    u32 = ctypes.windll.user32
    sw = int(u32.GetSystemMetrics(0) or 1920)
    sh = int(u32.GetSystemMetrics(1) or 1080)
    work_h = sh - 48  # leave taskbar space

    wins = win_native.list_windows_fast(max_windows=20)
    visible = [w for w in wins if not w.get("minimized") and w.get("hwnd")]

    def _place(hwnd: int, x: int, y: int, w: int, h: int) -> None:
        u32.ShowWindow(wt.HWND(hwnd), 9)  # SW_RESTORE
        u32.MoveWindow(wt.HWND(hwnd), int(x), int(y), int(w), int(h), True)

    if p in ("split", "좌우 분할", "화면 분할", "나란히", "비교 모드"):
        if len(visible) < 2:
            return {"ok": False, "error": "나란히 배치할 열린 창이 2개 이상 필요합니다."}
        _place(int(visible[0]["hwnd"]), 0, 0, sw // 2, work_h)
        _place(int(visible[1]["hwnd"]), sw // 2, 0, sw - sw // 2, work_h)
        return {
            "ok": True,
            "preset": "split",
            "message": f"왼쪽 `{visible[0]['title'][:28]}` · 오른쪽 `{visible[1]['title'][:28]}` 창을 좌우 50:50으로 정렬했어요.",
        }

    if p in ("coding", "코딩", "코딩 모드", "개발 모드", "작업 모드"):
        code_w = next(
            (w for w in visible if any(k in (w.get("process") or "").lower() for k in ("code", "windowsterminal", "pwsh", "powershell", "cursor", "idea"))),
            None,
        )
        chrome_w = next((w for w in visible if "chrome" in (w.get("process") or "").lower()), None)
        if not chrome_w:
            owner_chrome.ensure_chrome_running(focus=False)
            wins2 = win_native.list_windows_fast(max_windows=20)
            chrome_w = next((w for w in wins2 if "chrome" in (w.get("process") or "").lower()), None)
        placed = []
        if code_w and chrome_w:
            _place(int(code_w["hwnd"]), 0, 0, int(sw * 0.56), work_h)
            _place(int(chrome_w["hwnd"]), int(sw * 0.56), 0, sw - int(sw * 0.56), work_h)
            placed = [code_w["title"][:28], chrome_w["title"][:28]]
        elif chrome_w:
            _place(int(chrome_w["hwnd"]), 0, 0, sw, work_h)
            placed = [chrome_w["title"][:28]]
        return {"ok": bool(placed), "preset": "coding", "message": f"코딩 모드로 창을 정리했어요: {', '.join(placed)}" if placed else "정리할 작업 창을 찾지 못했어요."}

    if p in ("focus", "집중", "집중 모드"):
        if not visible:
            return {"ok": False, "error": "활성 창이 없습니다."}
        main_w = next((w for w in visible if w.get("foreground")), visible[0])
        minimized = 0
        for w in visible:
            if w["hwnd"] != main_w["hwnd"]:
                u32.ShowWindow(wt.HWND(int(w["hwnd"])), 6)  # SW_MINIMIZE
                minimized += 1
        u32.ShowWindow(wt.HWND(int(main_w["hwnd"])), 3)  # SW_MAXIMIZE
        return {"ok": True, "preset": "focus", "message": f"집중 모드 켜짐 — `{main_w['title'][:32]}`만 남기고 다른 창 {minimized}개를 접었어요."}

    if p in ("shopping", "쇼핑", "쇼핑 모드", "쇼핑 비교"):
        owner_chrome.ensure_chrome_running(focus=True, url="https://www.coupang.com")
        return {"ok": True, "preset": "shopping", "message": "쇼핑 모드 준비 완료 — 내 크롬(9222)에서 쿠팡을 열었어요."}

    return {"ok": False, "error": f"지원하지 않는 프리셋: {preset} (지원: split, coding, focus, shopping)"}


def load_routines() -> dict[str, list[str]]:
    if not ROUTINES_FILE.exists():
        return {}
    try:
        data = json.loads(ROUTINES_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k): [str(s) for s in v] for k, v in data.items() if isinstance(v, list)}
    except Exception:
        pass
    return {}


def save_routine(name: str, steps: list[str]) -> dict[str, Any]:
    key = (name or "").strip()
    clean_steps = [str(s).strip() for s in (steps or []) if str(s).strip()]
    if not key or not clean_steps:
        return {"ok": False, "error": "루틴 이름과 최소 1개 이상의 단계가 필요합니다."}
    data = load_routines()
    data[key] = clean_steps
    try:
        ROUTINES_FILE.parent.mkdir(parents=True, exist_ok=True)
        ROUTINES_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"ok": True, "name": key, "steps": clean_steps, "total_routines": len(data)}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def delete_routine(name: str) -> dict[str, Any]:
    data = load_routines()
    if name in data:
        del data[name]
        ROUTINES_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"ok": True, "deleted": name}
    return {"ok": False, "error": f"'{name}' 루틴이 없습니다."}
