"""Portable unit tests for VeloDesk Python components (CI-safe, no GUI display required)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import fast_actions
import multi_router


def test_fast_actions_parser() -> None:
    cases = [
        ("크롬 열어줘", "launch_app"),
        ("open notepad", "launch_app"),
        ("유튜브 열어줘", "open_url"),
        ("구글에서 Rust SIMD 검색해줘", "open_url"),
        ("유투브에서 아이유 밤편지 틀어줘", "youtube_play"),
        ("소리 키워줘", "volume"),
        ("음소거 해줘", "volume"),
        ("다음 곡 틀어줘", "media"),
        ("창 왼쪽으로", "hotkey"),
        ("창 오른쪽으로", "hotkey"),
        ("창 최대화", "window"),
        ("바탕화면 보여줘", "hotkey"),
        ("지금 몇 시야?", "clock"),
        ("오늘 날짜 알려줘", "date"),
        ("= 12500 * 1.1", "calc"),
        ("github.com", "open_url"),
        ("저장 버튼 어디 있어?", "guide"),
        ("그만", "stop_conversation"),
    ]
    for text, expected_kind in cases:
        res = fast_actions.parse_fast_intent(text)
        assert res is not None and res["kind"] == expected_kind, f"{text!r} -> {res}"

    # Multi-step and curated semantic requests must defer to the AI router
    for complex_q in [
        "유투브에 최신 ai소식 영어로 된거 유명한거 하나 틀어줘",
        "크롬 열어서 네이버 뉴스 요약해줘",
        "Open Chrome and then fill out the form",
    ]:
        assert fast_actions.parse_fast_intent(complex_q) is None, f"Should defer: {complex_q!r}"

    # Calculator accuracy
    ok, msg, _ = fast_actions.execute_fast_intent({"kind": "calc", "expr": "(100 + 25) * 4", "label": "calc"})
    assert ok and "500" in msg, (ok, msg)
    print(f"PASS test_fast_actions_parser ({len(cases)} cases)")


def test_multi_router_catalog_and_config() -> None:
    ids = {p["id"] for p in multi_router.PROVIDER_CATALOG}
    for required in ("openai", "gemini", "anthropic", "groq", "deepseek", "openrouter", "ollama", "lmstudio", "custom"):
        assert required in ids, f"Missing provider {required}"
    cfg = multi_router.load_providers_config()
    assert cfg["route_mode"] in ("auto", "race", "parallel")
    assert len(cfg["providers"]) == len(multi_router.PROVIDER_CATALOG)
    print(f"PASS test_multi_router_catalog_and_config ({len(ids)} providers)")


def test_flow_json_schema() -> None:
    flow_path = ROOT / "flows" / "demo_notepad.veloflow.json"
    data = json.loads(flow_path.read_text(encoding="utf-8"))
    assert data.get("name") and isinstance(data.get("steps"), list) and len(data["steps"]) >= 1
    print("PASS test_flow_json_schema")


def test_tv_control_parser() -> None:
    import tv_control
    assert tv_control._parse_key_sequence("오른쪽 3번, 아래 2번, 확인") == ["right", "right", "right", "down", "down", "ok"]
    assert tv_control._parse_key_sequence([{"key": "left", "count": 2}, {"key": "play"}]) == ["left", "left", "play"]
    assert tv_control._resolve_app("넷플릭스")[0] == "netflix"
    assert tv_control._resolve_app("유튜브")[0] == "youtube"
    assert tv_control._resolve_app("디즈니플러스")[0] == "disney"
    # TV requests must NEVER be hijacked by PC fast_actions
    for tv_q in ("티비 유튜브에서 아이유 틀어줘", "거실 티비 켜줘", "TV 넷플릭스 켜줘"):
        assert fast_actions.parse_fast_intent(tv_q) is None, f"TV hijacked: {tv_q}"
    assert fast_actions.parse_fast_intent("컴퓨터 유튜브에서 아이유 틀어줘")["kind"] == "youtube_play"
    print("PASS test_tv_control_parser")


def test_speech_filter_and_wake_word() -> None:
    import speech_filter as sf
    # External human-to-human speech & TV hallucinations blocked at 0ms
    for blocked in ("시청해주셔서 감사합니다.", "여보세요 엄마 나 지금 집이야", "밥 먹었어?", "커피 마실래?", "음..."):
        assert not sf.evaluate_addressed_speech(blocked, allow_local_llm=False).allow, blocked
    # Direct commands & wake words pass cleanly
    d = sf.evaluate_addressed_speech("헤이 벨로 유튜브 틀어줘", allow_local_llm=False)
    assert d.allow and d.cleaned_text == "유튜브 틀어줘", d
    # Wake word extraction ("헤이 벨로" / "Hey Vello")
    assert sf.extract_wake_command("헤이 벨로") == ""
    assert sf.extract_wake_command("Hey Vello") == ""
    assert sf.extract_wake_command("헤이 벨로 거실 티비 켜줘") == "거실 티비 켜줘"
    assert sf.extract_wake_command("그냥 옆 사람이랑 얘기 중") is None
    print("PASS test_speech_filter_and_wake_word")


def test_remote_devices_and_auth() -> None:
    import remote_devices
    # Explicit IP / remote PC queries must never be hijacked by local PC fast_actions
    for rq in ("192.168.1.50에서 유튜브 틀어줘", "서브컴에서 크롬 열어줘", "홈어시스턴트 거실 불 켜줘"):
        assert fast_actions.parse_fast_intent(rq) is None, rq
    # Verify token-protected remote agent rejects unauthenticated RPC with 401
    import httpx
    info = remote_devices._AGENT.start(port=47849)
    try:
        assert info["ok"] and len(info["token"]) >= 16
        assert httpx.post("http://127.0.0.1:47849/rpc", json={"command": "ocr", "payload": {}}, timeout=3.0).status_code == 401
        assert httpx.get("http://127.0.0.1:47849/health", timeout=3.0).status_code == 200
    finally:
        remote_devices._AGENT.stop()
    print("PASS test_remote_devices_and_auth")


def test_always_on_voice_watchdog_and_ring_buffer() -> None:
    import realtime_voice as rv
    import speech_filter as sf

    # Wake phrases must match both Korean spellings and English
    for phrase in ("헤이 벨로", "헤이 밸로", "헤이 밸로 오늘 날씨 알려줘", "Hey Velo", "Hey Vello"):
        assert sf.extract_wake_command(phrase) is not None, f"Failed wake phrase: {phrase}"

    # RealtimeVoiceSession must cap rolling PCM buffer at 18s (864 KB) and skip CPU Whisper on idle disconnect
    emitted: list[tuple[str, str]] = []
    rt = rv.RealtimeVoiceSession(on_partial=lambda _s: None, on_final=lambda t, e: emitted.append((t, e)))
    chunk = b"\x00\x00" * 1200  # 50 ms @ 24 kHz PCM16
    for _ in range(1200):  # 60 seconds worth of audio
        rt.feed_pcm(chunk)
    assert rt._pcm_bytes <= rt._max_pcm_bytes, (rt._pcm_bytes, rt._max_pcm_bytes)
    rt._connected = True
    rt._speech_started = False
    rt._committed = False
    rt._fallback_local_decode()
    assert emitted == [("", "idle_disconnect")], emitted
    print("PASS test_always_on_voice_watchdog_and_ring_buffer")


def test_korean_stt_homophones_and_sticky_tv_context() -> None:
    import speech_filter as sf
    import tv_control
    import velodesk_engine as ve

    # 1. '이전으로' must map to 'back', NOT 'rewind'
    assert tv_control.KEY_ALIASES["이전으로"] == "back", tv_control.KEY_ALIASES["이전으로"]

    # 2. Loud/direct AI corrections and Korean STT homophones must pass Layer 2 immediately
    for phrase in (
        "키비 유튜브 앞으로 돌려줘.",
        "삐삐 유튜브가 지금 작동을 안 하네. 앞으로 돌려줘.",
        "컴퓨터에서 들으면 안 돼.",
        "컴퓨터 꺼놓고",
        "지금 선택돼 있는 거 풀어줘.",
        "바로 오른쪽 거 틀어봐.",
    ):
        d = sf.evaluate_addressed_speech(phrase, peak_level=0.05, is_continuous=True, allow_local_llm=False)
        assert d.allow, f"Falsely blocked: {phrase!r} -> {d}"

    # 3. Korean STT typos normalize to TV & playback verbs
    assert ve._normalize_voice_stt("키비 유튜브 앞으로 돌려줘") == "TV 유튜브 앞으로 돌려줘"
    assert ve._normalize_voice_stt("삐삐 유튜브가 지금 작동을 안 하네") == "TV 유튜브가 지금 작동을 안 하네"
    assert ve._normalize_voice_stt("지금 선택돼 있는 거 풀어줘") == "지금 선택돼 있는 거 틀어줘"

    # 4. Sticky TV context hides ALL PC Chrome / YouTube / volume / desktop tools AND blocks fast_actions hijacking!
    fake_tools = [
        {"function": {"name": "smart_tv_control"}},
        {"function": {"name": "youtube_search"}},
        {"function": {"name": "open_url"}},
        {"function": {"name": "launch_app"}},
        {"function": {"name": "desktop_act"}},
        {"function": {"name": "browser_tab_control"}},
        {"function": {"name": "media_volume"}},
    ]
    ve.set_active_target("tv", app="youtube", detail="AI 뉴스")
    try:
        for followup in (
            "바로 오른쪽 거 GPT 라이브 1.2 출시라는 것 좀 틀어봐",
            "이전 화면으로 바꿔 줘",
            "아래로 이동해봐",
            "지금 선택돼 있는 거 풀어줘",
            "유튜브 들어가야지",
            "유튜브에서 조코딩 틀어줘",
            "유튜브에서 클래식 찾아줘",
            "유튜브 열어줘",
            "넷플릭스 틀어줘",
            "조코딩 AI 뉴스 찾아줘",
            "비발디 사계",
            "피아노 말고 바이올린으로 바꿔줘",
            "자막 켜줘",
            "광고 건너뛰어줘",
            "볼륨 좀 올려줘",
            "오른쪽으로",
            "내려",
        ):
            # fast_actions MUST NOT hijack any of these to PC Chrome / PC volume / PC window tiling!
            fi = fast_actions.parse_fast_intent(followup, active_target="tv")
            assert fi is None, f"fast_actions hijacked TV follow-up to PC: {followup!r} -> {fi}"
            ft, tagged, is_tv = ve._filter_tools_for_request(fake_tools, followup)
            names = {t["function"]["name"] for t in ft}
            assert is_tv and "smart_tv_control" in names, (followup, is_tv, names)
            for forbidden in ("youtube_search", "open_url", "launch_app", "desktop_act", "media_volume"):
                assert forbidden not in names, f"{forbidden} leaked during TV session for {followup!r}"

        # Explicit PC switch MUST immediately allow PC Chrome / closing PC YouTube tab!
        assert fast_actions.parse_fast_intent("컴퓨터에서 들으면 안 돼.", active_target="tv")["kind"] == "youtube_close_all"
        assert fast_actions.parse_fast_intent("컴퓨터 유튜브는 끄라고.", active_target="tv")["kind"] == "youtube_close_all"
        assert fast_actions.parse_fast_intent("컴퓨터 유튜브에서 아이유 밤편지 틀어줘", active_target="tv")["kind"] == "youtube_play"
        ft_pc, _, is_tv_pc = ve._filter_tools_for_request(fake_tools, "컴퓨터 크롬에서 네이버 열어줘")
        assert (not is_tv_pc) and "smart_tv_control" not in {t["function"]["name"] for t in ft_pc}
    finally:
        ve.set_active_target("")
    print("PASS test_korean_stt_homophones_and_sticky_tv_context")


def test_workspace_memory_indexing_and_redaction() -> None:
    import tempfile
    import workspace_memory as wm

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        proj = tmp / "DemoGame"
        proj.mkdir()
        (proj / "workbench.md").write_text("# DemoGame\nLatest build 1.2\napi_key=sk-secret1234567890123456\n", encoding="utf-8")
        (proj / ".env").write_text("SECRET=should_never_be_read", encoding="utf-8")
        items = wm._scan_roots([str(tmp)])
        assert len(items) == 1 and items[0]["name"] == "DemoGame" and items[0]["kind"] == "game", items
        redacted = wm._read_safe_doc(proj / "workbench.md")
        assert "[REDACTED]" in redacted and "sk-secret1234567890123456" not in redacted, redacted
        assert wm._read_safe_doc(proj / ".env") == ""
    print("PASS test_workspace_memory_indexing_and_redaction")


if __name__ == "__main__":
    test_fast_actions_parser()
    test_multi_router_catalog_and_config()
    test_flow_json_schema()
    test_tv_control_parser()
    test_speech_filter_and_wake_word()
    test_remote_devices_and_auth()
    test_always_on_voice_watchdog_and_ring_buffer()
    test_korean_stt_homophones_and_sticky_tv_context()
    test_workspace_memory_indexing_and_redaction()
    print("ALL VELODESK TESTS PASSED")
