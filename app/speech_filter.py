"""VeloDesk 3-Layer External / Background Speech Filter.

Filters out speech NOT addressed to the AI assistant (TV dialogue, YouTube audio,
phone calls, nearby human-to-human conversation, Whisper silence hallucinations)
before it ever reaches the cloud LLM or triggers a spoken reply.

Architecture:
  - Layer 1 (0 ms, deterministic): Whisper/TV hallucinations, 1-syllable fillers,
    far-field low-energy background chatter, and explicit phone/human-to-human phrases.
  - Optional Strict Wake-Word Mode: Only passes when addressed with a wake word
    ("벨로야", "비서야", "hey velo", etc.), stop command, or direct answer to an AI prompt.
  - Layer 2 (0 ms, deterministic): Clear AI wake words, commands, navigation, TV/PC
    actions, stop phrases, and direct answers to a pending AI question (e.g. TV PIN).
  - Layer 3 (~180 ms, FREE Local Ollama LLM): Semantic addressed-speech gate for
    ambiguous Korean/English utterances using the last AI message as context.
    Gracefully fails open if Ollama is unavailable so users without local LLMs are unaffected.
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from typing import Optional

# Wake words that explicitly address the AI assistant (stripped from start of command)
# Includes natural Korean/English STT spellings of "헤이 vello" / "Hey Vello" / "헤이 벨로"
WAKE_WORD_RE = re.compile(
    r"^(?:(?:헤이|에이|야|어이|저기|이봐|hey|hi|ok|okay)\s*)?"
    r"(?:벨로\s*데스크|밸로\s*데스크|벨로야|밸로야|벨로우|밸로우|벨로|밸로|멜로|펠로|펠로우|베로|발로|"
    r"오픈\s*스카이|비서야|비서님|비서|에이아이야|에이아이|velodesk|vello|velo|bello|bellow|fellow|mellow)\s*[,!?.~]?\s*",
    re.I,
)

# Strict wake-word trigger for hands-free background "Hey Vello" activation.
# Deliberately excludes standalone "비서야", "Velo, Velo", and "에이 별로" which Whisper
# hallucinates on quiet TV/room speech and normal Korean conversation.
WAKE_TRIGGER_RE = re.compile(
    r"(?:"
    r"(?:헤이|해이|에이|hey|hi|ok|okay)\s*(?:벨로\s*데스크|밸로\s*데스크|벨로우|밸로우|벨로야|밸로야|벨로|밸로|벨라|밸라|멜로|펠로|펠로우|베로|발로|밴드|벨트|velodesk|vello|velo|bello|bellow|fellow|mellow|vero)|"
    r"벨로\s*데스크|밸로\s*데스크|벨로야|밸로야|벨로님|벨로씨|velodesk"
    r")",
    re.I,
)

# Clean standalone wake utterance when VAD clips soft "헤이" before "벨로" (e.g. "벨로", "벨로, 어?", "벨로, 벨로")
# Intentionally does NOT match Korean "별로" or mid-sentence mentions!
_STANDALONE_WAKE_RE = re.compile(
    r"^(?:(?:벨로|밸로|벨로우|밸로우|velo|vello)[\s,!?~]*)+(?:어|응|야|있어|있니|있나요)?[\s,!?~]*$",
    re.I,
)

WAKE_ANYWHERE_RE = WAKE_TRIGGER_RE

# Explicit dismissal / return-to-standby phrases -> immediately sleep continuous listening
# back to '헤이 벨로' wake-word-only mode instead of staying open during human conversation.
DISMISS_SLEEP_RE = re.compile(
    r"(?:"
    r"너한테\s*말한\s*게\s*아니|너한테\s*한\s*말\s*아니|네가\s*아니|너\s*부른\s*(?:게|거)\s*아니|"
    r"부른\s*(?:게|거)\s*아니|너한테\s*말하는\s*거\s*아니|끼어들지\s*마|말하지\s*마|"
    r"조용히\s*(?:해|있어)|잠시\s*대기|대기\s*모드|대기해|쉬고\s*있어|가만히\s*있어|그만\s*말해|"
    r"not\s+talking\s+to\s+you|wasn't\s+talking\s+to\s+you|didn't\s+call\s+you|be\s+quiet|go\s+to\s+sleep"
    r")",
    re.I,
)

# Whisper / STT hallucinations commonly produced from TV audio, music, or silence
STT_HALLUCINATION_RE = re.compile(
    r"^(?:"
    r"시청\s*해\s*주셔서\s*감사합니다|구독과\s*좋아요|좋아요와\s*구독|알림\s*설정|"
    r"mbc\s*뉴스|kbs\s*뉴스|sbs\s*뉴스|ytn\s*뉴스|자막\s*제공|번역\s*제공|한글\s*자막|"
    r"thank\s+you\s+for\s+watching|thanks\s+for\s+watching|please\s+subscribe|subtitles\s+by|"
    r"amara\.org|♪+|♫+|\[음악\]|\(음악\)|\[박수\]|\(웃음\)|\.+|…+"
    r")[\s.!?~]*$",
    re.I,
)

# Ultra-short filler vocalizations / accidental mic noise (not a real command)
FILLER_ONLY_RE = re.compile(
    r"^(?:음+|어+|아+|으+|응|어어|아아|음음|네+|예+|글쎄|저기|잠깐|잠시|에이|에휴|휴|하+|크+|콜록|uh+|um+|hmm+|ah+|oh+|huh|yeah|yep|ok)[\s.!?~]*$",
    re.I,
)

# Clearly human-to-human / phone call phrases NOT directed at an AI desktop assistant
EXTERNAL_HUMAN_RE = re.compile(
    r"(?:"
    r"^(?:여보세요|여보세|어\s*(?:엄마|아빠|형|누나|언니|오빠|자기|여보|그래|응|왜|어디야)|"
    r"네\s*여보세요|전화\s*왔어|이따\s*전화할게|나중에\s*전화할게|끊을게|들어가\s*볼게|"
    r"밥\s*먹었(?:어|니|나요)|식사\s*하셨|지금\s*어디(?:야|에요|세요)|언제\s*와|몇\s*시에\s*와|"
    r"집에\s*가는\s*길|다녀왔습니다|다녀올게|잘\s*자|잘\s*잤어|고생했어|수고했어|맛있게\s*먹어|"
    r"이거\s*봐(?:봐)?|잠깐만(?:요)?|잠시만(?:요)?|저기요|같이\s*가(?:자|요)?|먼저\s*가(?:요)?|"
    r"이따\s*봐|내일\s*봐|알았어\s*갈게|문\s*(?:열어|앞에)|물\s*좀|커피\s*(?:마실래|한잔)|"
    r"뭐\s*먹을(?:래|까)|배고파|안녕히\s*(?:가세요|계세요)|감사합니다|죄송합니다|미안해|"
    r"hello\?\s*who\s+is\s+this|call\s+you\s+back|i'll\s+call\s+you|did\s+you\s+eat)"
    r")",
    re.I,
)

# Stop / cancel phrases must always pass immediately
STOP_CMD_RE = re.compile(
    r"^(?:그만|그만해|멈춰|중지|종료|대화\s*종료|대화\s*그만|취소|꺼져|닫아|stop|cancel|bye|exit)[\s.!?]*$",
    re.I,
)

# Clear direct commands / requests aimed at a desktop & TV assistant (0ms instant pass)
DIRECT_COMMAND_RE = re.compile(
    r"(?:"
    r"틀어\s*줘|틀어\s*져|틀어\s*봐|틀어|풀어\s*줘|열어\s*줘|열어\s*달라|열어\s*줄라|열어\s*봐|열어|켜\s*줘|켜\s*달라|꺼\s*줘|꺼\s*놔|꺼\s*놓고|끄라고|끄고|닫아\s*줘|찾아\s*줘|검색해\s*줘|검색해|"
    r"알려\s*줘|보여\s*줘|해\s*줘|바꿔\s*줘|바꿔|옮겨\s*줘|올려\s*줘|내려\s*줘|줄여\s*줘|키워\s*줘|돌려\s*줘|이동해|이동|"
    r"읽어\s*줘|요약해\s*줘|번역해\s*줘|설명해\s*줘|정리해\s*줘|저장해\s*줘|복사해\s*줘|적어\s*줘|"
    r"재생해\s*줘|멈춰\s*줘|지워\s*줘|만들어\s*줘|고쳐\s*줘|확인해\s*줘|분석해\s*줘|비교해\s*줘|들어가|"
    r"유튜브|유투브|넷플릭스|넷플|디즈니|티빙|쿠팡플레이|웨이브|크롬|메모장|계산기|깃허브|깃헙|기터브|깃탑|사이트|홈페이지|레포|컴퓨터|피씨|노트북|"
    r"구글\s*티비|애플\s*티비|거실\s*티비|티비|키비|삐삐|기비|다비|디비|텔레비전|페어링|핀\s*코드|리모컨|"
    r"오른쪽|왼쪽|위로|아래로|밑으로|뒤로|앞으로|돌아가|이전으로|기존으로|기전으로|이전\s*화면|홈으로|일시정지|음소거|볼륨|다음\s*곡|이전\s*곡|스크린샷|캡처|화면|선택|"
    r"첫\s*번째|두\s*번째|세\s*번째|네\s*번째|다섯\s*번째|처음\s*거|말고|들어\s*줘|다른\s*거|다른\s*걸로|자막|현악기|클래식|노래|음악|영상|크게|작게|"
    r"안\s*돼|작동.*안|못\s*알아|"
    r"\b(?:open|play|search|close|pause|mute|volume|click|scroll|translate|summarize|youtube|netflix|github|tv)\b"
    r")",
    re.I,
)

# Clear assistant-style questions (not human personal small-talk)
DIRECT_QUESTION_RE = re.compile(
    r"(?:"
    r"몇\s*시|오늘\s*(?:날짜|며칠|날씨)|내일\s*날씨|날씨\s*(?:어때|알려)|"
    r"무슨\s*뜻|어떻게\s*(?:해|하|돼|되)|왜\s*(?:그래|안\s*돼|이래)|"
    r"뭐가\s*(?:좋아|문제|달라)|추천해|계산|얼마야|알아\?|있어\?|가능해\?"
    r")",
    re.I,
)

_OLLAMA_BASE = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
_PREFERRED_MODELS = ("qwen3-vl:8b-instruct", "qwen3-vl:8b", "qwen3:8b", "qwen2.5:7b", "llama3.2:3b")
_CACHED_MODEL: Optional[str] = None
_CACHED_MODEL_TS: float = 0.0
_WARMED_TS: float = 0.0


def warmup_async() -> None:
    """Keep local Ollama classifier warm in background during voice sessions (0ms UI block)."""
    global _WARMED_TS
    now = time.monotonic()
    if now - _WARMED_TS < 300.0:
        return
    _WARMED_TS = now
    import threading

    def _bg() -> None:
        m = _pick_local_ollama_model()
        if not m:
            return
        try:
            import httpx
            httpx.post(
                f"{_OLLAMA_BASE}/api/chat",
                json={"model": m, "messages": [], "keep_alive": "15m"},
                timeout=12.0,
            )
        except Exception:
            pass

    threading.Thread(target=_bg, name="velodesk-speech-filter-warm", daemon=True).start()


@dataclass
class FilterDecision:
    allow: bool
    cleaned_text: str
    reason: str
    layer: str  # "bypass" | "layer1_noise" | "layer1_distance" | "layer1_human" | "wake_gate" | "layer2_direct" | "layer3_local_ai"
    latency_ms: int = 0


def _pick_local_ollama_model() -> Optional[str]:
    global _CACHED_MODEL, _CACHED_MODEL_TS
    now = time.monotonic()
    if _CACHED_MODEL is not None and (now - _CACHED_MODEL_TS) < 120.0:
        return _CACHED_MODEL or None
    try:
        import httpx
        r = httpx.get(f"{_OLLAMA_BASE}/api/tags", timeout=0.6)
        if r.status_code != 200:
            _CACHED_MODEL, _CACHED_MODEL_TS = "", now
            return None
        names = [str(m.get("name") or "") for m in (r.json().get("models") or []) if m.get("name")]
        chosen = ""
        for pref in _PREFERRED_MODELS:
            if pref in names:
                chosen = pref
                break
        if not chosen:
            # Avoid embedding-only models
            non_embed = [n for n in names if "embed" not in n.lower()]
            chosen = non_embed[0] if non_embed else ""
        _CACHED_MODEL, _CACHED_MODEL_TS = chosen, now
        return chosen or None
    except Exception:
        _CACHED_MODEL, _CACHED_MODEL_TS = "", now
        return None


def _ask_local_ai_addressed(text: str, last_ai_text: str = "") -> Optional[bool]:
    """Use FREE local Ollama LLM (~150-250ms) to judge if ambiguous speech is directed at the AI.
    Returns True (addressed to AI), False (external/background speech), or None (Ollama unavailable)."""
    model = _pick_local_ollama_model()
    if not model:
        return None
    ctx = (last_ai_text or "").strip()[-200:]
    ws_hint = ""
    try:
        import workspace_memory
        wb = workspace_memory.get_brief_card(max_chars=480)
        if wb:
            ws_hint = f"\nUser's workspace/business context: {wb}\n"
    except Exception:
        pass
    sys_prompt = (
        "You are a speech-addressing classifier for a desktop & smart-TV voice AI assistant named VeloDesk.\n"
        "Decide if the transcribed microphone utterance is DIRECTED AT THE AI ASSISTANT (YES), "
        "or is EXTERNAL/BACKGROUND SPEECH such as talking to another person in the room, family/colleagues, "
        "a phone call, or TV/YouTube dialogue (NO).\n"
        f"{ws_hint}"
        "IMPORTANT:\n"
        "- Corrections, cancellations, or follow-ups about the computer, TV, YouTube, browser, or what the AI just did "
        "(e.g., '컴퓨터에서 들으면 안 돼', '컴퓨터 꺼놓고', '그거 말고', '지금 선택돼 있는 거 풀어줘', '작동을 안 하네') are YES.\n"
        "- Any explicit mention of the user's apps, games, stores, engines, builds, or coding/work tasks is YES.\n"
        "- Side conversation between family/people in the room, complaining about someone/something in general "
        "(e.g., '똑같은 얘기를 계속...', '너한테 말한 게 아니야', casual commentary, fragments in another language, TV dialogue) is ALWAYS NO.\n"
        "- When genuinely ambiguous in continuous room listening, prefer NO so you do not interrupt human conversations.\n"
        "Output ONLY a single word: YES or NO."
    )
    user_msg = (
        f"Assistant's previous message: {ctx or '(none)'}\n"
        f"Microphone heard: {text}\n"
        "Is the user talking to the AI assistant? Reply ONLY YES or NO:"
    )
    try:
        import httpx
        r = httpx.post(
            f"{_OLLAMA_BASE}/api/chat",
            json={
                "model": model,
                "stream": False,
                "think": False,
                "keep_alive": "15m",
                "messages": [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_msg},
                ],
                "options": {"temperature": 0.0, "num_predict": 8},
            },
            timeout=5.5,
        )
        if r.status_code != 200:
            return None
        ans = str(((r.json().get("message") or {}).get("content") or "")).strip().upper()
        if "NO" in ans and "YES" not in ans:
            return False
        if "YES" in ans:
            return True
        return None
    except Exception:
        return None


def extract_wake_command(text: str) -> Optional[str]:
    """Check if background audio contains the wake phrase ('헤이 벨로' / 'Hey Vello' / '벨로야' / standalone '벨로').
    Returns:
      - None if wake phrase is NOT present.
      - '' (empty string) if ONLY the wake phrase (even repeated) was spoken (wake up and listen!).
      - '<command>' if user immediately gave a command after the wake phrase.
    """
    raw = (text or "").strip()
    if not raw:
        return None
    m = WAKE_TRIGGER_RE.search(raw)
    if m:
        after = raw[m.end():].strip(" ,.!?~")
        # Strip repeated wake words like "벨로, 벨로, 벨로데스크, 벨로데스크" so they never fire as a chat turn!
        while after:
            m2 = WAKE_WORD_RE.match(after)
            if m2 and m2.end() > 0:
                after = after[m2.end():].strip(" ,.!?~")
                continue
            m3 = WAKE_TRIGGER_RE.match(after)
            if m3 and m3.end() > 0:
                after = after[m3.end():].strip(" ,.!?~")
                continue
            break
        return after
    if _STANDALONE_WAKE_RE.match(raw):
        return ""
    return None


def _looks_like_tts_echo(raw: str, last_ai_text: str) -> bool:
    """Detect when the mic picked up VeloDesk's own spoken TTS reply right after finishing."""
    if not raw or not last_ai_text:
        return False
    norm_r = re.sub(r"[^0-9A-Za-z가-힣]+", "", raw.lower())
    norm_a = re.sub(r"[^0-9A-Za-z가-힣]+", "", last_ai_text.lower())
    if len(norm_r) < 8 or len(norm_a) < 8:
        return False
    if norm_r in norm_a:
        return True
    shingles_r = {norm_r[i:i + 3] for i in range(len(norm_r) - 2)}
    shingles_a = {norm_a[i:i + 3] for i in range(len(norm_a) - 2)}
    if not shingles_r:
        return False
    overlap = len(shingles_r & shingles_a) / float(len(shingles_r))
    return overlap >= 0.42


def _looks_like_pending_pin(text: str, last_ai_text: str) -> bool:
    if not last_ai_text:
        return False
    if not re.search(r"(?:핀|코드|페어링|PIN|6자리|4자리)", last_ai_text, re.I):
        return False
    compact = re.sub(r"[\s\-]+", "", text)
    return bool(re.fullmatch(r"[A-Za-z0-9]{4,8}", compact))


def _looks_like_pending_clarification_answer(text: str, last_ai_text: str) -> bool:
    """When the assistant JUST asked a clarifying question, allow a concise reply immediately."""
    if not last_ai_text or not text or len(text) > 40:
        return False
    return bool(
        last_ai_text.strip().endswith("?")
        or re.search(r"(?:알려\s*주시면|말씀해\s*주세요|말해주시면|어떤\s*걸|어느\s*사이트|인가요|걸까요|맞나요)", last_ai_text)
    )


_FOREIGN_NOISE_RE = re.compile(r"^[\u3040-\u30ff\u4e00-\u9fff\u3000-\u303f\s.,!?~]+$")


def evaluate_addressed_speech(
    text: str,
    *,
    last_ai_text: str = "",
    peak_level: float = 1.0,
    is_continuous: bool = True,
    smart_filter: bool = True,
    wake_word_only: bool = False,
    allow_local_llm: bool = True,
) -> FilterDecision:
    """Evaluate whether transcribed microphone speech is directed at the AI assistant."""
    t0 = time.perf_counter()
    raw = (text or "").strip()
    if not raw:
        return FilterDecision(False, "", "빈 음성", "layer1_noise", 0)

    # Explicit dismissal ("너한테 말한 게 아니야", "조용히 해", "대기해") immediately sleeps continuous mode
    if DISMISS_SLEEP_RE.search(raw):
        return FilterDecision(False, "", "대기 모드로 복귀", "layer1_sleep", 0)

    # Stop phrase ALWAYS passes immediately so user can halt anytime
    if STOP_CMD_RE.match(raw):
        return FilterDecision(True, raw, "종료 명령", "layer2_direct", 0)

    # Guard against STT silence hallucinations, prompt echoes, foreign static, and own TTS echo
    if STT_HALLUCINATION_RE.match(raw) or raw.count(",") >= 6 or _FOREIGN_NOISE_RE.match(raw):
        return FilterDecision(False, "", "TV/자막/잡음 오인식 차단", "layer1_noise", 0)
    try:
        import realtime_voice
        if realtime_voice.is_prompt_echo_hallucination(raw):
            return FilterDecision(False, "", "STT 프롬프트 오인식 차단", "layer1_noise", 0)
    except Exception:
        pass

    if _looks_like_tts_echo(raw, last_ai_text):
        return FilterDecision(False, "", "자체 음성 에코 차단", "layer1_echo", 0)

    # Check wake word (and strip prefix if present)
    has_wake = bool(WAKE_WORD_RE.match(raw) or WAKE_ANYWHERE_RE.search(raw))
    cleaned = WAKE_WORD_RE.sub("", raw).strip() if WAKE_WORD_RE.match(raw) else raw

    # Strict Wake-Word Mode (for very noisy rooms / families / offices)
    if wake_word_only:
        if has_wake:
            if not cleaned:
                # User just said "벨로야" -> respond cleanly
                return FilterDecision(True, "네, 부르셨나요?", "호출어 감지", "wake_gate", 0)
            return FilterDecision(True, cleaned, "호출어 확인", "wake_gate", 0)
        if _looks_like_pending_pin(raw, last_ai_text):
            return FilterDecision(True, raw, "페어링 코드 응답", "wake_gate", 0)
        return FilterDecision(False, "", "호출어('벨로야'/'헤이 벨로') 없음", "wake_gate", 0)

    if not smart_filter:
        return FilterDecision(True, cleaned or raw, "필터 꺼짐", "bypass", 0)

    if not has_wake and FILLER_ONLY_RE.match(raw):
        return FilterDecision(False, "", "짧은 추임새/잡음 무시", "layer1_noise", 0)

    # Very quiet ambient / silence hallucination during continuous background listening
    if is_continuous and not has_wake and 0.0 < peak_level < 0.028:
        return FilterDecision(False, "", f"무음/배경 잡음 무시 (level={peak_level:.2f})", "layer1_distance", 0)

    # Explicit phone call / human-to-human greeting
    if not has_wake and EXTERNAL_HUMAN_RE.search(raw):
        return FilterDecision(False, "", "외부 통화/대화 차단", "layer1_human", 0)

    # ---------------- Layer 2: 0 ms Direct AI Command / Question / Pending Context ----------------
    if has_wake:
        return FilterDecision(True, cleaned or raw, "호출어 인식", "layer2_direct", 0)

    if _looks_like_pending_pin(raw, last_ai_text):
        return FilterDecision(True, raw, "TV 페어링 코드 응답", "layer2_direct", 0)

    if _looks_like_pending_clarification_answer(raw, last_ai_text):
        return FilterDecision(True, raw, "AI 확인 질문 응답", "layer2_direct", 0)

    if DIRECT_COMMAND_RE.search(raw):
        return FilterDecision(True, raw, "직접 명령 인식", "layer2_direct", 0)

    if DIRECT_QUESTION_RE.search(raw):
        return FilterDecision(True, raw, "AI 질문 인식", "layer2_direct", 0)

    # Dynamic workspace vocabulary (0 ms): mentioning any of the user's apps/games/sites/engines passes immediately!
    try:
        import workspace_memory
        raw_low = raw.lower()
        raw_compact = re.sub(r"\s+", "", raw_low)
        for term in workspace_memory.get_domain_terms():
            if len(term) >= 2 and (term in raw_low or term in raw_compact):
                return FilterDecision(True, raw, f"업무/프로젝트 키워드 인식 ({term})", "layer2_direct", 0)
    except Exception:
        pass

    # ---------------- Layer 3: ~180 ms FREE Local Ollama Semantic Gate ----------------
    # Only runs on ambiguous utterances (e.g. "오늘 저녁 뭐 먹지", "그 사람 참 이상하네", "응 좋아", "더 자세히")
    if allow_local_llm:
        judged = _ask_local_ai_addressed(raw, last_ai_text=last_ai_text)
        ms = int((time.perf_counter() - t0) * 1000)
        if judged is False:
            return FilterDecision(False, "", "외부 대화로 판정 (로컬 AI)", "layer3_local_ai", ms)
        if judged is True:
            return FilterDecision(True, raw, "AI 대화로 판정 (로컬 AI)", "layer3_local_ai", ms)

    ms = int((time.perf_counter() - t0) * 1000)
    return FilterDecision(True, raw, "기본 통과", "layer2_direct", ms)
