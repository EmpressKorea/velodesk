"""Skydive-grade Zero-Latency Fast-Path Actions, Desktop Context Snapshot, and Barge-In Voice TTS.

Handles unmistakable single-step desktop/system/web/guide commands in 20-120 ms with 0 LLM latency,
while passing any complex or multi-step request cleanly to the quota-aware AI agent.
"""
from __future__ import annotations

import ast
import ctypes
import json
import operator
import os
import re
import subprocess
import threading
import time
import urllib.parse
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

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

# Win32 virtual keys for instant media / volume controls
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3
KEYEVENTF_KEYUP = 0x0002

# Map common Korean/English app nicknames to opensky launch targets
APP_ALIASES: dict[str, str] = {
    "크롬": "chrome",
    "크룸": "chrome",
    "구글 크롬": "chrome",
    "chrome": "chrome",
    "엣지": "msedge",
    "에지": "msedge",
    "edge": "msedge",
    "메모장": "메모장",
    "노트패드": "메모장",
    "notepad": "notepad",
    "노트패드++": "notepad++",
    "notepad++": "notepad++",
    "계산기": "계산기",
    "calculator": "calc",
    "calc": "calc",
    "탐색기": "explorer",
    "파일 탐색기": "explorer",
    "폴더": "explorer",
    "explorer": "explorer",
    "그림판": "mspaint",
    "paint": "mspaint",
    "터미널": "wt",
    "파워셸": "wt",
    "파워쉘": "wt",
    "terminal": "wt",
    "cmd": "cmd",
    "텔레그램": "telegram",
    "telegram": "telegram",
    "카카오톡": "kakaotalk",
    "카톡": "kakaotalk",
    "디스코드": "discord",
    "discord": "discord",
    "슬랙": "slack",
    "slack": "slack",
    "노션": "notion",
    "notion": "notion",
    "스포티파이": "spotify",
    "spotify": "spotify",
    "vscode": "code",
    "vs code": "code",
    "비주얼 스튜디오 코드": "code",
    "엑셀": "excel",
    "excel": "excel",
    "워드": "winword",
    "word": "winword",
    "파워포인트": "powerpnt",
    "설정": "ms-settings:",
    "윈도우 설정": "ms-settings:",
    "작업 관리자": "taskmgr",
    "작업관리자": "taskmgr",
    "캡처 도구": "snippingtool",
}

SITE_ALIASES: dict[str, tuple[str, str]] = {
    "유튜브": ("YouTube", "https://www.youtube.com"),
    "유투브": ("YouTube", "https://www.youtube.com"),
    "youtube": ("YouTube", "https://www.youtube.com"),
    "네이버": ("Naver", "https://www.naver.com"),
    "naver": ("Naver", "https://www.naver.com"),
    "구글": ("Google", "https://www.google.com"),
    "google": ("Google", "https://www.google.com"),
    "지메일": ("Gmail", "https://mail.google.com"),
    "gmail": ("Gmail", "https://mail.google.com"),
    "챗지피티": ("ChatGPT", "https://chatgpt.com"),
    "chatgpt": ("ChatGPT", "https://chatgpt.com"),
    "클로드": ("Claude", "https://claude.ai"),
    "제미나이": ("Gemini", "https://gemini.google.com"),
    "깃허브": ("GitHub", "https://github.com"),
    "깃헙": ("GitHub", "https://github.com"),
    "기터브": ("GitHub", "https://github.com"),
    "github": ("GitHub", "https://github.com"),
    "넷플릭스": ("Netflix", "https://www.netflix.com"),
    "넷플": ("Netflix", "https://www.netflix.com"),
    "netflix": ("Netflix", "https://www.netflix.com"),
    "쿠팡": ("Coupang", "https://www.coupang.com"),
    "coupang": ("Coupang", "https://www.coupang.com"),
    "네이버 쇼핑": ("Naver Shopping", "https://shopping.naver.com"),
    "네이버쇼핑": ("Naver Shopping", "https://shopping.naver.com"),
    "다나와": ("Danawa", "https://www.danawa.com"),
    "아마존": ("Amazon", "https://www.amazon.com"),
    "amazon": ("Amazon", "https://www.amazon.com"),
    "지마켓": ("Gmarket", "https://www.gmarket.co.kr"),
    "11번가": ("11st", "https://www.11st.co.kr"),
}

# Semantic qualifiers on YouTube play requests that benefit from AI curation (Skydive Turbo ~1.5s)
YT_CURATION_HINTS = (
    "최신", "최근", "오늘", "유명한", "인기", "추천", "영어로", "영어", "뉴스", "소식",
    "하나", "아무거나", "재밌는", "좋은", "latest", "recent", "popular", "famous", "trending", "recommend",
)

DOMAIN_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z]{2,12})+(?:/\S*)?$",
    re.I,
)


STOP_CONVERSATION_RE = re.compile(
    r"^(?:그만|그만해|멈춰|중지|종료|대화\s*종료|대화\s*그만|취소|꺼져|닫아|stop|cancel|bye|exit)[\s.!?]*$",
    re.I,
)

# Multi-step connectors — if present, let the full AI agent plan instead of fast-pathing!
MULTI_STEP_HINTS = (
    "하고", "해서", "한 다음", "후에", "그리고", "다음에", "찾아서", "눌러서",
    "열고", "켜고", "들어가서", "클릭", "담아", "장바구니", "결제", "주문", "구매", "찾아 보여", "열어 보여",
    "동그라미", "추천", "설명해", "글도", "글 써", "적어",
    "작성해", "보내줘", "정리해", "비교해", "분석해", "수정해", "만들어",
    "and then", "after that", "then ", "fill ", "submit ", "add to cart", "checkout",
)


def _tap_vk(vk: int, repeat: int = 1) -> None:
    u32 = ctypes.windll.user32
    for _ in range(max(1, repeat)):
        u32.keybd_event(vk, 0, 0, 0)
        u32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)


def _run_opensky_quick(args: list[str], timeout: int = 20) -> tuple[int, str, str]:
    env = os.environ.copy()
    env["VELODESK_CALLER"] = "velodesk:fast"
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


def is_stop_phrase(text: str) -> bool:
    return bool(STOP_CONVERSATION_RE.match((text or "").strip()))


def _safe_calc(expr: str) -> Optional[str]:
    """Safe AST arithmetic evaluator for instant calculator queries (0 ms)."""
    s = (expr or "").strip().replace(",", "").replace("×", "*").replace("÷", "/").replace("^", "**")
    if not s or len(s) > 64 or not re.fullmatch(r"[\d\s+\-*/().%]+", s):
        return None
    ops = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
        ast.Mod: operator.mod,
        ast.Pow: operator.pow,
        ast.USub: operator.neg,
        ast.UAdd: operator.pos,
    }

    def _eval(node: ast.AST) -> float:
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.BinOp) and type(node.op) in ops:
            if isinstance(node.op, ast.Pow):
                right = _eval(node.right)
                if abs(right) > 100:
                    raise ValueError("exponent too large")
                return ops[type(node.op)](_eval(node.left), right)
            return ops[type(node.op)](_eval(node.left), _eval(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in ops:
            return ops[type(node.op)](_eval(node.operand))
        raise ValueError("unsupported")

    try:
        tree = ast.parse(s, mode="eval")
        val = _eval(tree.body)
        if val == int(val) and abs(val) < 1e15:
            return f"{int(val):,}"
        return f"{val:,.4f}".rstrip("0").rstrip(".")
    except Exception:
        return None


def capture_desktop_context(max_windows: int = 6) -> str:
    """Ultra-fast (~2 ms) active-window & desktop context via Win32 ctypes (falls back to opensky.exe)."""
    try:
        wins = win_native.list_windows_fast(max_windows=max_windows + 2)
        if not wins:
            rc, out, _ = _run_opensky_quick(["windows"], timeout=5)
            if rc == 0 and out:
                wins = json.loads(out)
        if not isinstance(wins, list) or not wins:
            return ""
        fg = next((w for w in wins if w.get("foreground")), None)
        others = [
            f"{w.get('title', '')} ({w.get('process', '')})"
            for w in wins
            if not w.get("foreground") and not w.get("minimized") and w.get("title")
        ][:max_windows]
        lines = []
        if fg:
            lines.append(f"현재 활성 창: {fg.get('title', '')} [{fg.get('process', '')}]")
        if others:
            lines.append("열린 창: " + " | ".join(others))
        return "\n".join(lines)
    except Exception:
        return ""


def normalize_github_stt(text: str) -> str:
    """Fix common Korean phonetic STT mishearings of '깃허브' (GitHub) without touching guitar music."""
    s = text or ""
    if re.search(r"(?:기타\s*(?:음악|연주|곡|노래|솔로|코드|치|학원|클래식|어쿠스틱))", s):
        return s
    s = re.sub(r"(?:기터브|기터부|깃허부|깃합|깃탑|기탑이|기탑|기타포|기타부|기허브|히합부)", "깃허브", s)
    s = re.sub(
        r"(?:^|\s)(?:밑\s*허브|이\s*터브|이터브|밑허브)(?=\s|$|[가-힣])",
        lambda m: (" " if m.group(0).startswith(" ") else "") + "깃허브",
        s,
    )
    s = re.sub(r"우리\s*기타\s*(?:사이트|페이지|웹|홈페이지|열어)", lambda m: m.group(0).replace("기타", "깃허브"), s)
    return s


def parse_fast_intent(text: str, mode: str = "act", active_target: str = "") -> Optional[dict]:
    """Pure, testable intent parser. Returns a structured fast action dict or None (defer to AI).
    When active_target == 'tv', NEVER hijack media/YouTube/volume/directional commands to PC!"""
    raw = normalize_github_stt((text or "").strip())
    if not raw or len(raw) > 85:
        return None
    clean = re.sub(r"[.!?~]+$", "", raw).strip()
    low = clean.lower()

    if is_stop_phrase(clean):
        return {"kind": "stop_conversation", "label": "대화 종료"}

    # Instant clear colored-pencil annotations & duplicate tab cleanup on Chrome (0 ms LLM!)
    if re.search(r"^(?:(?:연필|색연필|동그라미|화면)\s*)?(?:표시|동그라미|낙서|판서|글씨)\s*(?:다\s*)?(?:지워줘|지워|없애줘|없애|치워줘|삭제해줘)$", clean, re.I):
        return {"kind": "chrome_clear_marks", "label": "화면 색연필 표시 지우기"}
    if re.search(r"^(?:중복\s*탭|겹친\s*탭)\s*(?:정리해줘|정리|닫아줘|닫아|없애줘)$", clean, re.I):
        return {"kind": "chrome_close_dups", "label": "중복 탭 정리"}

    # Never hijack Smart TV / Remote PC / explicit IPv4 requests into local PC fast_actions!
    if re.search(r"(?:티비|티브이|티뷔|텔레비전|거실|안방|구글\s*티비|애플\s*티비|스마트\s*티비|리모컨|\btv\b|google\s*tv|apple\s*tv|(?:키비|삐삐|기비|티피|띠비|다비|디비|팁이)\s*(?:에서|에|로|가|는)?\s*(?:유튜브|유투브|넷플릭스|넷플|디즈니|티빙|쿠팡|소리|볼륨|꺼|켜|틀어|바꿔|앞으로|뒤로|이전|홈)|원격|서브\s*컴|다른\s*(?:컴|피씨|기기|ip)|홈\s*어시스턴트|\b\d{1,3}(?:\.\d{1,3}){3}\b)", clean, re.I):
        return None

    explicit_pc = bool(re.search(r"(?:컴퓨터|컴에서|컴으로|피씨|\bpc\b|크롬|브라우저|노트북|데스크탑|데스크톱|윈도우)", clean, re.I))
    tv_sticky = (active_target == "tv") and (not explicit_pc)

    if not tv_sticky:
        if re.search(r"^(?:이전|앞|먼저|전에|중복|겹친|두\s*개).*(?:유튜브|유투브|곡|노래|음악|영상|거|탭).*(?:닫아|꺼|끄|종료|없애)", clean) or re.search(
            r"^(?:이전\s*거|이전거|이전\s*탭|앞에\s*거)\s*(?:닫아줘|닫아|꺼줘|꺼|종료해줘|끄기|끄자)[\s.!?]*$", clean
        ):
            return {"kind": "youtube_close_prev", "label": "이전 유튜브 탭 닫기"}
        if re.search(r"^(?:(?:컴퓨터|컴|피씨|pc|크롬)\s*(?:에서|에|의)?\s*)?(?:유튜브|유투브|음악|노래|배경음악|bgm)(?:는|은|를|도)?\s*(?:다\s*|전부\s*)?(?:꺼줘|꺼|꺼놔|꺼놓고|끄라고|닫아줘|닫아|종료해줘|종료|멈춰줘)[\s.!?]*$", clean, re.I) or re.search(
            r"^(?:컴퓨터|컴|피씨|pc)(?:에서|에)\s*(?:들으면|틀면|재생하면)\s*안\s*돼[\s.!?]*$", clean, re.I
        ):
            return {"kind": "youtube_close_all", "label": "PC 유튜브 탭 닫기"}
    elif explicit_pc and re.search(r"(?:유튜브|유투브|음악|노래|bgm).*(?:꺼|닫아|종료|멈춰)", clean, re.I):
        return {"kind": "youtube_close_all", "label": "PC 유튜브 탭 닫기"}

    # Never hijack compound multi-step instructions
    if any(h in low for h in MULTI_STEP_HINTS):
        return None

    # 1. Instant Guide ("X 어디 있어", "X 표시해줘", "where is X")
    m = re.match(r"^(.+?)\s*(?:어디\s*있(?:어|나요|니)?|어딨어|위치\s*(?:알려|보여)줘?|표시해\s*줘?|가르쳐\s*줘?)$", clean)
    if m:
        target = re.sub(r"(?:버튼|아이콘|메뉴|이|가|은|는)$", "", m.group(1).strip()).strip()
        if 1 <= len(target) <= 30:
            return {"kind": "guide", "target": target, "label": f"화면 안내 · {target}"}

    # 2. Instant Volume / Media controls (defer to TV agent when Smart TV is active!)
    if not tv_sticky:
        if re.search(r"^(?:소리|볼륨|음량)\s*(?:키워|올려|크게|높여)(?:\s*(?:해줘|줘|주세요))?$|^volume\s*up$", low):
            return {"kind": "volume", "dir": "up", "steps": 5, "label": "볼륨 올리기"}
        if re.search(r"^(?:소리|볼륨|음량)\s*(?:줄여|낮춰|작게|내려)(?:\s*(?:해줘|줘|주세요))?$|^volume\s*down$", low):
            return {"kind": "volume", "dir": "down", "steps": 5, "label": "볼륨 줄이기"}
        if re.search(r"^(?:음소거|소리\s*꺼|볼륨\s*꺼|조용히|mute|unmute)(?:\s*(?:해줘|해|줘|주세요))?$", low):
            return {"kind": "volume", "dir": "mute", "steps": 1, "label": "음소거 전환"}
        if re.search(r"^(?:음악|영상|재생)\s*(?:멈춰|정지|일시정지|재생|틀어)(?:\s*(?:해줘|줘|주세요))?$|^(?:play|pause)\b$", low):
            return {"kind": "media", "action": "play_pause", "label": "재생 / 일시정지"}
        if re.search(r"^(?:다음\s*곡|다음\s*노래|next\s*track)(?:\s*(?:틀어줘|틀어|줘|주세요))?$", low):
            return {"kind": "media", "action": "next", "label": "다음 곡"}
        if re.search(r"^(?:이전\s*곡|이전\s*노래|prev(?:ious)?\s*track)(?:\s*(?:틀어줘|틀어|줘|주세요))?$", low):
            return {"kind": "media", "action": "prev", "label": "이전 곡"}

    # 3. Instant Window Controls & Tiling (require explicit window/tile terms so bare '오른쪽으로/내려/크게' NEVER hijack TV D-pad or volume!)
    if re.search(r"^(?:(?:이\s*창|현재\s*창|창)\s*(?:최대화|크게)|최대화)(?:\s*(?:해줘|해|줘|주세요))?$|^maximize(?:\s+window)?$", low):
        return {"kind": "window", "op": "maximize", "label": "창 최대화"}
    if re.search(r"^(?:(?:이\s*창|현재\s*창|창)\s*(?:최소화|내려)|최소화)(?:\s*(?:해줘|해|줘|주세요))?$|^minimize(?:\s+window)?$", low):
        return {"kind": "window", "op": "minimize", "label": "창 최소화"}
    if re.search(r"^(?:(?:이\s*창|현재\s*창|창)\s*(?:복원|원래대로)|창\s*복원)(?:\s*(?:해줘|해|줘|주세요))?$|^restore(?:\s+window)?$", low):
        return {"kind": "window", "op": "restore", "label": "창 복원"}
    if re.search(r"^(?:(?:이\s*창|현재\s*창|창)\s*(?:왼쪽으로|왼쪽\s*반|좌측\s*정렬)|왼쪽\s*반|좌측\s*정렬)(?:\s*(?:해줘|해|줘|주세요))?$|^snap\s+left$", low):
        return {"kind": "hotkey", "key": "win+left", "label": "창 왼쪽 정렬"}
    if re.search(r"^(?:(?:이\s*창|현재\s*창|창)\s*(?:오른쪽으로|오른쪽\s*반|우측\s*정렬)|오른쪽\s*반|우측\s*정렬)(?:\s*(?:해줘|해|줘|주세요))?$|^snap\s+right$", low):
        return {"kind": "hotkey", "key": "win+right", "label": "창 오른쪽 정렬"}
    if re.search(r"^(?:이전\s*창|창\s*전환|다음\s*창)(?:\s*(?:해줘|해|줘|주세요))?$|^switch\s+window$", low):
        return {"kind": "hotkey", "key": "alt+tab", "label": "창 전환"}
    if re.search(r"^(?:이\s*창|현재\s*창|창)\s*(?:닫아|꺼)(?:\s*(?:줘|주세요))?$|^close\s+window$", low):
        return {"kind": "window", "op": "close", "label": "창 닫기"}
    if re.search(r"^(?:바탕화면|바탕\s*화면)(?:\s*(?:보여줘|가줘|열어줘|보기))?$|^show\s+desktop$", low):
        return {"kind": "hotkey", "key": "win+d", "label": "바탕화면 보기"}
    if re.search(r"^(?:화면\s*잠금|컴퓨터\s*잠금|잠금\s*화면|pc\s*잠가)(?:\s*(?:해줘|줘|주세요))?$|^lock\s*(?:screen|pc)?$", low):
        return {"kind": "lock_pc", "label": "화면 잠금"}

    # 3b. Instant Local Utilities (Clock / Date / Calculator / Timers / Folders / Browser Convenience / Direct Domain URL)
    if re.search(r"^(?:지금\s*몇\s*시|현재\s*시간|몇\s*시야|시간\s*알려줘|what\s+time)", low):
        return {"kind": "clock", "label": "현재 시각"}
    if re.search(r"^(?:오늘\s*며칠|오늘\s*날짜|며칠이야|날짜\s*알려줘|what(?:'s| is)\s+the\s+date)", low):
        return {"kind": "date", "label": "오늘 날짜"}

    # Instant Voice Timers ("10분 타이머 맞춰줘", "3분 뒤에 라면 알려줘", "타이머 취소", "타이머 남은 시간")
    if re.search(r"(?:타이머|알람).*(?:취소|꺼|삭제|멈춰)", clean, re.I):
        return {"kind": "timer_cancel", "query": "", "label": "타이머 취소"}
    if re.search(r"^(?:타이머|남은\s*시간)(?:\s*(?:알려줘|확인|목록|보여줘))?$", clean, re.I):
        return {"kind": "timer_list", "label": "타이머 확인"}
    m_tm = re.match(
        r"^((?:\d+\s*(?:시간|시|분|초|hours?|hrs?|mins?|minutes?|secs?|seconds?|[hms])\s*(?:반\s*)?)+)"
        r"(?:(?:뒤에|후에)\s*)?(.*?)\s*(?:타이머(?:\s*(?:맞춰|설정|켜|시작))?|알려)(?:해줘|줘|주세요)?$",
        clean,
        re.I,
    )
    if m_tm and ("타이머" in clean or "뒤에" in clean or "후에" in clean):
        import pc_utilities
        secs = pc_utilities.parse_korean_duration(m_tm.group(1))
        if secs:
            lbl = (m_tm.group(2) or "").strip()
            return {"kind": "timer_set", "seconds": secs, "note": lbl, "label": f"타이머 · {pc_utilities.format_duration_ko(secs)}"}

    # Instant Downloads / Recent Files / User Folders
    if re.search(r"^(?:방금|최근|마지막|제일\s*최근)\s*(?:다운(?:로드)?(?:\s*(?:받은|받아둔|한))?|받은|받아둔)\s*(?:파일|거|것)?\s*(?:열어줘|열어|실행해줘|실행)$", clean, re.I):
        return {"kind": "open_latest_download", "label": "최근 다운로드 열기"}
    m_fld = re.match(r"^(다운로드|내\s*문서|문서|사진|동영상|바탕화면\s*폴더|downloads|documents|pictures|videos)\s*(?:폴더)?\s*(?:열어줘|열어|보여줘)$", clean, re.I)
    if m_fld:
        return {"kind": "open_folder", "folder": m_fld.group(1).strip(), "label": f"{m_fld.group(1).strip()} 폴더 열기"}

    # Instant Chrome Tab / Zoom / Copy-URL / Refresh Convenience (PC only — skip when TV sticky!)
    if not tv_sticky:
        if re.search(r"^(?:이\s*페이지|현재\s*페이지|지금|현재)\s*(?:링크|주소|url)\s*(?:복사해줘|복사해|복사)$", low):
            return {"kind": "chrome_copy_url", "label": "현재 페이지 주소 복사"}
        if re.search(r"^(?:중복\s*탭|겹친\s*탭)\s*(?:정리해줘|정리|닫아줘|닫아|없애줘)$", clean, re.I):
            return {"kind": "chrome_close_dups", "label": "중복 탭 정리"}
        if re.search(r"^(?:방금\s*닫은\s*탭|닫은\s*탭)\s*(?:다시\s*)?(?:열어줘|열어|복구해줘|복구)$", clean, re.I):
            return {"kind": "hotkey", "key": "ctrl+shift+t", "label": "닫은 탭 다시 열기"}
        if re.search(r"^(?:새\s*탭|빈\s*탭)\s*(?:열어줘|열어|띄워줘)$", clean, re.I):
            return {"kind": "hotkey", "key": "ctrl+t", "label": "새 탭 열기"}
        if re.search(r"^(?:현재\s*탭|이\s*탭)\s*(?:닫아줘|닫아|꺼줘)$", clean, re.I):
            return {"kind": "chrome_close_active", "label": "현재 탭 닫기"}
        if re.search(r"^(?:새로고침|새로\s*고침|리로드|refresh|reload)(?:\s*(?:해줘|해|줘))?$", low):
            return {"kind": "hotkey", "key": "f5", "label": "새로고침"}
        if re.search(r"^(?:화면|글자|페이지)\s*(?:확대|키워|크게)(?:\s*(?:해줘|해|줘))?$", clean, re.I):
            return {"kind": "hotkey", "key": "ctrl+=", "label": "화면 확대"}
        if re.search(r"^(?:화면|글자|페이지)\s*(?:축소|줄여|작게)(?:\s*(?:해줘|해|줘))?$", clean, re.I):
            return {"kind": "hotkey", "key": "ctrl+-", "label": "화면 축소"}
        if re.search(r"^(?:화면|글자|배율)\s*(?:원래대로|원래\s*크기(?:로)?|초기화)(?:\s*(?:해줘|해|줘))?$", clean, re.I):
            return {"kind": "hotkey", "key": "ctrl+0", "label": "화면 원래 크기"}

    # Instant PC Live Health Check, Morning Briefing & Workspace Layouts
    if re.search(r"^(?:컴퓨터|pc|피씨|시스템)\s*(?:상태|리소스|온도|속도|메모리|cpu)\s*(?:확인|체크|보여|알려)(?:해줘|줘|주세요)?$", low):
        return {"kind": "pc_health", "label": "PC 실시간 상태 확인"}
    if re.search(r"^(?:아침\s*브리핑|오늘\s*브리핑|업무\s*브리핑|브리핑)(?:\s*(?:해줘|보여줘|알려줘))?$", clean, re.I):
        return {"kind": "briefing", "label": "VeloDesk 브리핑"}
    if re.search(r"^(?:창\s*)?(?:좌우\s*분할|화면\s*분할|창\s*나란히)(?:\s*(?:해줘|해|줘))?$", clean, re.I):
        return {"kind": "workspace_preset", "preset": "split", "label": "창 좌우 분할"}
    if re.search(r"^(?:코딩\s*모드|개발\s*모드|작업\s*모드)(?:\s*(?:켜줘|해줘|전환|실행))?$", clean, re.I):
        return {"kind": "workspace_preset", "preset": "coding", "label": "코딩 모드"}
    if re.search(r"^(?:집중\s*모드)(?:\s*(?:켜줘|해줘|전환|실행))?$", clean, re.I):
        return {"kind": "workspace_preset", "preset": "focus", "label": "집중 모드"}
    if re.search(r"^(?:클립보드\s*기록|복사\s*기록)(?:\s*(?:보여줘|열어줘|알려줘))?$", clean, re.I):
        return {"kind": "clip_history", "label": "클립보드 기록"}
    m_calc = re.match(r"^(?:=|계산(?:\s*해줘)?\s+)(.+)$", clean, re.I)
    if m_calc:
        expr = m_calc.group(1).strip()
        if _safe_calc(expr) is not None:
            return {"kind": "calc", "expr": expr, "label": f"계산 · {expr}"}
    elif re.fullmatch(r"[\d,.]+\s*[+\-*/×÷^%]\s*[\d,.\s+\-*/×÷^%()]+", clean) and _safe_calc(clean) is not None:
        return {"kind": "calc", "expr": clean, "label": f"계산 · {clean}"}
    if DOMAIN_RE.match(clean) and " " not in clean:
        full_url = clean if clean.lower().startswith(("http://", "https://")) else f"https://{clean}"
        return {"kind": "open_url", "url": full_url, "use_mesh": (mode == "mesh"), "label": f"열기 · {clean}"}

    # 4. Instant Screenshot / OCR / Clipboard
    if re.search(r"^(?:화면\s*캡처|스크린샷|화면\s*찍어|캡처)(?:\s*(?:해줘|찍어줘|해|줘|주세요))?$|^screenshot$", low):
        return {"kind": "screenshot", "label": "화면 캡처"}
    if re.search(r"^(?:화면\s*글자|화면\s*텍스트|화면)\s*(?:읽어|추출)(?:\s*(?:해줘|줘|주세요))?$|^ocr$", low):
        return {"kind": "ocr", "label": "화면 글자 읽기"}
    if re.search(r"^(?:클립보드|복사한\s*(?:거|것|내용))\s*(?:읽어|보여|알려)(?:\s*(?:줘|주세요))?$", low):
        return {"kind": "clipboard_get", "label": "클립보드 읽기"}


    # 6. Instant Web Search ("구글에서 X 검색해줘", "네이버에서 X 검색", "유튜브에서 X 찾아줘")
    # When Smart TV is active, YouTube search MUST defer to Smart TV — NEVER open PC Chrome!
    m = re.match(r"^(구글|네이버|유튜브|유투브|google|naver|youtube)(?:에서|에)?\s+(.+?)\s*(?:검색해줘|검색해|검색|찾아줘|찾아|search)$", clean, re.I)
    if m:
        eng, q = m.group(1).lower(), m.group(2).strip()
        if q:
            if tv_sticky and eng in ("유튜브", "유투브", "youtube"):
                return None
            enc = urllib.parse.quote_plus(q)
            if eng in ("네이버", "naver"):
                url = f"https://search.naver.com/search.naver?query={enc}"
            elif eng in ("유튜브", "유투브", "youtube"):
                url = f"https://www.youtube.com/results?search_query={enc}"
            else:
                url = f"https://www.google.com/search?q={enc}"
            return {"kind": "open_url", "url": url, "use_mesh": (mode == "mesh"), "label": f"{m.group(1)} 검색 · {q}"}

    # 6b. Instant Direct YouTube Play for specific song/video titles ("유튜브에서 아이유 밤편지 틀어줘")
    # When Smart TV is active (and user didn't say PC/Chrome), defer to Smart TV instead of opening PC Chrome!
    if not tv_sticky:
        m_yt = re.match(
            r"^(?:(?:컴퓨터|컴|피씨|pc|크롬|브라우저)(?:에서|에|로)?\s*)?(?:유튜브|유투브|youtube)(?:에서|에)?\s+(.+?)\s*(?:틀어줘|틀어|재생해줘|재생해|재생|켜줘)$",
            clean,
            re.I,
        )
        if m_yt:
            q = m_yt.group(1).strip()
            if q and not any(h in q.lower() for h in YT_CURATION_HINTS):
                return {"kind": "youtube_play", "query": q, "label": f"PC YouTube 재생 · {q}"}

    # 7. Instant Site or App Open ("크롬 열어줘", "메모장 켜줘", "깃허브 사이트 열어달라고", "open notepad")
    m = re.match(r"^(?:open|launch|start)\s+(.+?)(?:\s+please)?$", low)
    if not m:
        m = re.match(
            r"^(?:(?:컴퓨터|컴|피씨|pc)(?:에서|에|로)?\s+)?(.+?)\s*"
            r"(?:열어\s*달라고|열어\s*달라|열어\s*줄라고|열어\s*주세요|열어\s*줘요|열어\s*줘|열어\s*봐|열어\s*라|열어|"
            r"켜\s*달라고|켜\s*주세요|켜\s*줘|켜|"
            r"실행해\s*줘|실행해|실행|"
            r"띄워\s*달라고|띄워\s*줘|띄워|"
            r"들어가\s*줘|들어가)$",
            low,
        )
    if m:
        target = m.group(1).strip()
        for _ in range(3):
            nt = re.sub(r"\s*(?:좀|을|를|이|가|은|는|앱|프로그램|창|사이트|페이지|웹사이트|웹|홈페이지|레포|리포지토리|주소)$", "", target).strip()
            if nt == target:
                break
            target = nt
        if tv_sticky and target in ("유튜브", "유투브", "youtube", "넷플릭스", "넷플", "netflix"):
            return None
        if target in SITE_ALIASES:
            name, url = SITE_ALIASES[target]
            return {"kind": "open_url", "url": url, "use_mesh": (mode == "mesh"), "label": f"{name} 열기"}
        if target in APP_ALIASES:
            return {"kind": "launch_app", "app": APP_ALIASES[target], "display": target, "label": f"{target} 실행"}

    return None


def execute_fast_intent(intent: dict, on_screenshot: Optional[Callable[[str], None]] = None) -> tuple[bool, str, str]:
    """Execute a parsed fast intent in ~20-120 ms. Returns (ok, summary_korean, log_kind)."""
    kind = intent["kind"]

    if kind == "stop_conversation":
        return True, "연속 대화를 종료했습니다.", "info"

    if kind == "volume":
        d = intent["dir"]
        if d == "up":
            _tap_vk(VK_VOLUME_UP, intent.get("steps", 5))
            return True, "볼륨을 올렸습니다.", "step"
        if d == "down":
            _tap_vk(VK_VOLUME_DOWN, intent.get("steps", 5))
            return True, "볼륨을 줄였습니다.", "step"
        _tap_vk(VK_VOLUME_MUTE, 1)
        return True, "음소거를 전환했습니다.", "step"

    if kind == "media":
        vk = {"play_pause": VK_MEDIA_PLAY_PAUSE, "next": VK_MEDIA_NEXT_TRACK, "prev": VK_MEDIA_PREV_TRACK}[intent["action"]]
        _tap_vk(vk, 1)
        return True, f"{intent['label']} 완료.", "step"

    if kind == "hotkey":
        rc, out, err = _run_opensky_quick(["do", f"press {intent['key']}"])
        return rc == 0, (f"{intent['label']} 완료." if rc == 0 else (err or out)), "step"

    if kind == "window":
        rc, out, err = _run_opensky_quick(["window", intent["op"]])
        return rc == 0, (f"{intent['label']} 완료." if rc == 0 else (err or out)), "step"

    if kind == "launch_app":
        app = intent["app"]
        if app.endswith(":"):
            os.startfile(app)  # Windows URI like ms-settings:
            return True, f"{intent['display']}을(를) 열었습니다.", "step"
        if app.lower() in ("chrome", "chrome.exe"):
            import owner_chrome
            res = owner_chrome.ensure_chrome_running(focus=True)
            if res.get("ok"):
                how = "디버그 모드(9222)로 실행" if res.get("launched") else "열려 있는 내 크롬(9222)을 앞으로 가져왔습니다"
                return True, f"내 크롬을 {how}.", "step"
        rc, out, err = _run_opensky_quick(["launch", app], timeout=15)
        if rc == 0:
            return True, f"{intent['display']}을(를) 실행했습니다.", "step"
        return False, err or out or f"{app} 실행 실패", "error"

    if kind == "open_url":
        url = intent["url"]
        if intent.get("use_mesh"):
            rc, out, err = _run_opensky_quick(["browser", "desk", "open", url], timeout=45)
            return rc == 0, (f"Browser Mesh에서 열었습니다: {intent['label']}" if rc == 0 else (err or out)), "mesh"
        import owner_chrome
        res = owner_chrome.ensure_chrome_running(focus=True, url=url)
        if res.get("ok"):
            return True, f"내 크롬에서 {intent['label']} 페이지를 열었습니다.", "step"
        webbrowser.open(url)
        return True, f"{intent['label']} 페이지를 열었습니다.", "step"

    if kind == "guide":
        target = intent["target"]
        marks = json.dumps([
            {"kind": "circle", "target": target, "r": 36, "text": f"여기: {target}", "color": "violet"},
            {"kind": "arrow", "to_target": target, "text": "위치", "color": "sky"},
        ], ensure_ascii=False)
        rc, out, err = _run_opensky_quick(["annotate", marks, "--ms", "4500"], timeout=15)
        return rc == 0, (f"화면에 '{target}' 위치를 표시했습니다." if rc == 0 else f"화면에서 '{target}'을(를) 찾지 못했습니다."), "step"

    if kind == "screenshot":
        shot_file = win_native.data_dir() / "desk-preview.jpg"
        rc, out, err = _run_opensky_quick(["screen", str(shot_file), "--marks", "--max", "1400"], timeout=15)
        if rc == 0 and shot_file.exists():
            if on_screenshot:
                on_screenshot(str(shot_file))
            return True, "현재 화면을 캡처했습니다.", "step"
        return False, err or out, "error"

    if kind == "ocr":
        rc, out, err = _run_opensky_quick(["ocr"], timeout=15)
        if rc == 0:
            try:
                txt = str(json.loads(out).get("text", "")).strip()
            except Exception:
                txt = out
            return True, (txt[:700] if txt else "화면에서 인식된 글자가 없습니다."), "ai"
        return False, err or out, "error"

    if kind == "clipboard_get":
        rc, out, err = _run_opensky_quick(["clip", "get"], timeout=10)
        return rc == 0, (out[:600] if out else "클립보드가 비어 있습니다."), "ai"

    if kind == "lock_pc":
        ctypes.windll.user32.LockWorkStation()
        return True, "화면을 잠갔습니다.", "step"

    if kind == "clock":
        now = datetime.now()
        return True, f"현재 시각은 **{now.strftime('%H시 %M분 %S초')}**입니다.", "ai"

    if kind == "date":
        now = datetime.now()
        days = ["월", "화", "수", "목", "금", "토", "일"]
        return True, f"오늘은 **{now.year}년 {now.month}월 {now.day}일 ({days[now.weekday()]}요일)**입니다.", "ai"

    if kind == "calc":
        ans = _safe_calc(intent["expr"])
        if ans is not None:
            return True, f"`{intent['expr']}` = **{ans}**", "ai"
        return False, "수식을 계산할 수 없습니다.", "error"

    if kind == "youtube_close_prev":
        import browser_tabs
        res = browser_tabs.close_youtube_tabs(mode="previous")
        if res["closed_count"] > 0:
            return True, f"이전 유튜브 탭({', '.join(res['closed_titles'][:2])[:45]})을 닫고 현재 곡만 남겼어요.", "ai"
        return True, "닫을 이전 유튜브 탭이 없어요.", "ai"

    if kind == "youtube_close_all":
        import browser_tabs
        res = browser_tabs.close_youtube_tabs(mode="all")
        if res["closed_count"] > 0:
            return True, f"열려 있던 유튜브 음악 탭 {res['closed_count']}개를 모두 닫았어요.", "ai"
        return True, "열려 있는 유튜브 탭이 없어요.", "ai"

    if kind == "chrome_clear_marks":
        import owner_chrome
        res = owner_chrome.execute_chrome_action("clear_annotations")
        return bool(res.get("ok")), ("화면의 색연필 표시를 깔끔하게 지웠어요." if res.get("ok") else str(res.get("error") or "지우기 실패")), "step"

    if kind == "chrome_copy_url":
        import owner_chrome
        res = owner_chrome.execute_chrome_action("copy_url")
        if res.get("ok"):
            return True, f"현재 페이지 주소를 클립보드에 복사했어요: `{res.get('url', '')[:80]}`", "ai"
        return False, str(res.get("error") or "주소 복사 실패"), "error"

    if kind == "chrome_close_dups":
        import owner_chrome
        res = owner_chrome.execute_chrome_action("close_duplicates")
        cnt = int(res.get("closed_count") or 0)
        return True, (f"중복 탭 {cnt}개를 깔끔하게 정리했어요. (남은 탭 {res.get('remaining_tabs', 0)}개)" if cnt else "열려 있는 중복 탭이 없어요."), "ai"

    if kind == "chrome_close_active":
        import owner_chrome
        res = owner_chrome.execute_chrome_action("close_tab")
        if res.get("ok"):
            return True, f"'{str(res.get('closed_title') or '')[:40]}' 탭을 닫았어요.", "step"
        return False, str(res.get("error") or "탭 닫기 실패"), "error"

    if kind == "timer_set":
        import pc_utilities
        res = pc_utilities.set_timer(int(intent["seconds"]), label=str(intent.get("note") or ""))
        lbl_part = f" ({res['label']})" if res.get("label") else ""
        return True, f"**{res['duration']} 타이머**{lbl_part} 맞췄어요. `{res['ends_at']}`에 음성으로 알려드릴게요.", "ai"

    if kind == "timer_list":
        import pc_utilities
        res = pc_utilities.list_timers()
        tms = res.get("timers") or []
        if not tms:
            return True, "현재 실행 중인 타이머가 없어요.", "ai"
        lines = [f"- `{t['remaining']}` 남음 ({t['ends_at']})" + (f" · {t['label']}" if t.get("label") else "") for t in tms]
        return True, "**실행 중인 타이머**\n" + "\n".join(lines), "ai"

    if kind == "timer_cancel":
        import pc_utilities
        res = pc_utilities.cancel_timer(str(intent.get("query") or ""))
        return True, (f"타이머 {res['cancelled_count']}개를 취소했어요." if res.get("ok") else "취소할 실행 중인 타이머가 없어요."), "ai"

    if kind == "open_folder":
        import pc_utilities
        res = pc_utilities.open_user_folder(str(intent.get("folder") or ""))
        return bool(res.get("ok")), (f"{res['folder']}을(를) 열었어요." if res.get("ok") else str(res.get("error") or "폴더 열기 실패")), "step"

    if kind == "open_latest_download":
        import pc_utilities
        res = pc_utilities.find_recent_files(folder="downloads", limit=3, open_first=True)
        if res.get("ok") and res.get("files"):
            f0 = res["files"][0]
            return True, f"가장 최근 다운로드 파일 **{f0['name']}** ({f0['modified']})을(를) 열었어요.", "step"
        return False, "다운로드 폴더에 최근 파일이 없어요.", "error"

    if kind == "briefing":
        import workspace_presets
        res = workspace_presets.build_executive_briefing()
        return True, str(res.get("markdown") or "브리핑 완료"), "ai"

    if kind == "workspace_preset":
        import workspace_presets
        res = workspace_presets.apply_workspace_preset(str(intent.get("preset") or "split"))
        return bool(res.get("ok")), str(res.get("message") or res.get("error") or "완료"), "step"

    if kind == "clip_history":
        import clipboard_vault
        items = clipboard_vault.get_vault().list_items(limit=8)
        if not items:
            return True, "저장된 클립보드 기록이 없어요.", "ai"
        lines = [f"- `{i+1}.` [{it.get('time')}] {it.get('preview', '')[:70]}" for i, it in enumerate(items)]
        return True, "**스마트 클립보드 기록**\n" + "\n".join(lines), "ai"

    if kind == "pc_health":
        import system_hardware
        res = system_hardware.inspect_live_usage()
        if not res.get("ok"):
            return False, str(res.get("error") or "상태 조회 실패"), "error"
        ram = res.get("ram") or {}
        gpu_txt = ""
        if res.get("gpu"):
            g0 = res["gpu"][0]
            gpu_txt = f" · GPU `{g0['temp_c']}°C` / `{g0['util_pct']}%` (VRAM `{g0['vram_used_gb']}/{g0['vram_total_gb']}GB`)"
        top = res.get("top_memory_processes") or []
        top_str = ", ".join(f"{p['Name']}({p['MB']}MB)" for p in top[:3])
        vols = " · ".join(f"{v['DeviceID']} `{v['FreeGB']}GB` 여유" for v in (res.get("volumes") or [])[:4])
        msg = (
            f"**내 PC 실시간 상태**\n"
            f"- CPU `{res.get('cpu_pct')}%` · RAM `{ram.get('used_gb')}/{ram.get('total_gb')}GB ({ram.get('used_pct')}%)`{gpu_txt}\n"
            f"- 메모리 상위: {top_str}\n"
            f"- 디스크: {vols}"
        )
        return True, msg, "ai"

    if kind == "youtube_play":
        import browser_tabs
        import velodesk_engine
        q = intent["query"]
        lang = "ko" if re.search(r"[가-힣]", q) else "en"
        vids = velodesk_engine.search_youtube(q, recent="any", lang=lang, limit=5)
        if vids:
            top = vids[0]
            browser_tabs.replace_or_open_youtube(top["url"])
            meta = " · ".join(x for x in (top.get("channel"), top.get("views"), top.get("duration")) if x)
            return True, f"**{top['title']}** ({meta}) 기존 유튜브 탭에서 바로 교체 재생했습니다.", "ai"
        enc = urllib.parse.quote_plus(q)
        browser_tabs.replace_or_open_youtube(f"https://www.youtube.com/results?search_query={enc}")
        return True, f"YouTube에서 '{q}' 검색 결과를 열었습니다.", "step"

    return False, "지원하지 않는 즉시 동작", "error"


class VoiceSpeaker:
    """Studio-quality Korean/English spoken voice reply with instant barge-in cancel.

    Pipeline:
      1. Primary: OpenAI Neural TTS (`gpt-4o-mini-tts`, voice `coral`, 24kHz WAV in RAM via winsound)
         when the user has connected an OpenAI API key.
      2. Offline Fallback: Windows SAPI5 with Base64-encoded UTF-8 transfer (100% immune to Windows
         PowerShell CP949/EUC-KR mojibake) at natural Rate=0.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._cancel: Optional[threading.Event] = None
        self._http = None

    def stop(self) -> None:
        with self._lock:
            p = self._proc
            self._proc = None
            ev = self._cancel
            self._cancel = None
        if ev is not None:
            ev.set()
        try:
            import winsound
            winsound.PlaySound(None, 0)
        except Exception:
            pass
        if p and p.poll() is None:
            try:
                p.kill()
            except Exception:
                pass

    def _get_openai_key(self) -> str:
        try:
            import multi_router
            cfg = multi_router.load_providers_config()
            p = (cfg.get("providers") or {}).get("openai") or {}
            k = str(p.get("api_key") or "").strip()
            if k:
                return k
        except Exception:
            pass
        return os.environ.get("OPENAI_API_KEY", "").strip()

    def _speak_openai_neural(self, clean: str, cancel_ev: threading.Event) -> bool:
        api_key = self._get_openai_key()
        if not api_key:
            return False
        try:
            import io
            import wave
            import winsound
            import httpx

            if self._http is None or self._http.is_closed:
                self._http = httpx.Client(http2=True, timeout=10.0)
            r = self._http.post(
                "https://api.openai.com/v1/audio/speech",
                headers={"Authorization": f"Bearer {api_key}"},
                json={
                    "model": "gpt-4o-mini-tts",
                    "voice": "coral",
                    "input": clean,
                    "response_format": "wav",
                    "instructions": "Speak naturally, warmly, and clearly in the text's language at a normal conversational pace.",
                },
            )
            if r.status_code != 200 or len(r.content) < 200 or cancel_ev.is_set():
                return False
            wav_bytes = r.content
            dur_s = 3.0
            try:
                with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
                    dur_s = wf.getnframes() / float(max(1, wf.getframerate()))
            except Exception:
                pass
            if cancel_ev.is_set():
                return True
            winsound.PlaySound(wav_bytes, winsound.SND_MEMORY | winsound.SND_ASYNC)
            end_at = time.monotonic() + min(30.0, dur_s + 0.15)
            while time.monotonic() < end_at:
                if cancel_ev.wait(0.05):
                    try:
                        winsound.PlaySound(None, 0)
                    except Exception:
                        pass
                    break
            return True
        except Exception:
            return False

    def _speak_sapi_utf8(self, clean: str, cancel_ev: threading.Event) -> None:
        import base64

        b64 = base64.b64encode(clean.encode("utf-8")).decode("ascii")
        has_ko = bool(re.search(r"[가-힣]", clean))
        voice_filter = "ko*" if has_ko else "en*"
        ps = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            f"$v = $s.GetInstalledVoices() | Where-Object {{ $_.VoiceInfo.Culture.Name -like '{voice_filter}' }} | Select-Object -First 1; "
            "if ($v) { $s.SelectVoice($v.VoiceInfo.Name) }; "
            "$s.Rate = 0; "
            f"$txt = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String('{b64}')); "
            "if ($txt) { $s.Speak($txt) }; "
            "$s.Dispose();"
        )
        if cancel_ev.is_set():
            return
        try:
            proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-Command", ps],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
            )
            with self._lock:
                self._proc = proc
            proc.wait(timeout=25)
        except Exception:
            pass
        finally:
            with self._lock:
                self._proc = None

    def speak(self, text: str, on_done: Optional[Callable[[], None]] = None) -> None:
        self.stop()
        clean = self._clean_for_speech(text)
        if not clean:
            if on_done:
                on_done()
            return
        cancel_ev = threading.Event()
        with self._lock:
            self._cancel = cancel_ev

        def _worker() -> None:
            try:
                if not self._speak_openai_neural(clean, cancel_ev):
                    if not cancel_ev.is_set():
                        self._speak_sapi_utf8(clean, cancel_ev)
            finally:
                with self._lock:
                    if self._cancel is cancel_ev:
                        self._cancel = None
                if on_done:
                    try:
                        on_done()
                    except Exception:
                        pass

        threading.Thread(target=_worker, name="velodesk-tts", daemon=True).start()

    @staticmethod
    def _clean_for_speech(text: str) -> str:
        t = re.sub(r"```[\s\S]*?```", " ", text or "")
        t = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", t)
        t = re.sub(r"https?://\S+", "", t)
        t = re.sub(r"⚡\s*[\d.]+s", "", t)
        t = re.sub(r"[`*_#>\[\]()•·|]", " ", t)
        t = re.sub(r"\s+", " ", t).strip()
        if len(t) > 220:
            parts = re.split(r"(?<=[.!?다요])\s+", t)
            acc = ""
            for p in parts:
                if len(acc) + len(p) <= 220:
                    acc = (acc + " " + p).strip()
                else:
                    break
            t = acc or t[:220]
        return t
