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
    assert ve._normalize_voice_stt("컴퓨터 루트부 좀 꺼라") == "컴퓨터 유튜브 좀 꺼라"
    assert ve._normalize_voice_stt("지금 선택돼 있는 거 풀어줘") == "지금 선택돼 있는 거 틀어줘"

    # 4. Episodic ConversationMemory (zero hardcoded tool blocking!) tracks device/app/media focus,
    #    prevents PC screenshot hijacking on TV pronouns, and builds rich [Executed: ...] history!
    import context_memory as cm
    mem = cm.ConversationMemory()
    mem.clear()
    act1 = cm.summarize_tool_execution(
        "smart_tv_control",
        {"action": "play_youtube", "query": "AI news English"},
        json.dumps({"ok": True, "device": "거실 TV", "app": "YouTube", "title": "Latest AI News 2026"}),
    )
    mem.apply_action(act1)
    mem.record_turn("티비 유튜브에서 AI 뉴스 영어로 틀어줘", "거실 TV 유튜브에서 틀어드렸어요.", [act1])
    st = mem.get_state()
    assert st["focus_device"] == "tv" and st["focus_app"] == "YouTube" and "AI News" in st["focus_media"], st

    # Generic pronouns ('이거/저기/화면/눌러') during TV focus must NOT auto-capture PC Chrome screen!
    assert not mem.should_auto_capture_pc_screen("이거 말고 오른쪽 거 눌러봐")
    assert not mem.should_auto_capture_pc_screen("이전 화면으로 바꿔줘")
    # Explicit PC screen mention still triggers PC capture cleanly
    assert mem.should_auto_capture_pc_screen("컴퓨터 화면에 에러 읽어줘")

    # History messages preserve factual [Executed: ...] tool trace so LLM understands multi-turn discourse
    hist_msgs = mem.build_history_messages()
    assert len(hist_msgs) == 2 and "Smart TV(거실 TV) play_youtube" in hist_msgs[1]["content"], hist_msgs
    ctx_block = mem.build_context_block("현재 활성 창: Chrome [chrome.exe]")
    assert "Current conversation focus: Smart TV" in ctx_block and "separate from Smart TV" in ctx_block, ctx_block

    # fast_actions respects active TV focus so it defers context-dependent commands to the LLM
    for followup in (
        "유튜브에서 조코딩 틀어줘",
        "유튜브 열어줘",
        "넷플릭스 틀어줘",
        "볼륨 좀 올려줘",
        "오른쪽으로",
        "내려",
    ):
        assert fast_actions.parse_fast_intent(followup, active_target="tv") is None, followup

    # Explicit PC commands still fast-path cleanly even while TV focus is active
    assert fast_actions.parse_fast_intent("컴퓨터에서 들으면 안 돼.", active_target="tv")["kind"] == "youtube_close_all"
    assert fast_actions.parse_fast_intent("컴퓨터 유튜브에서 아이유 밤편지 틀어줘", active_target="tv")["kind"] == "youtube_play"
    mem.clear()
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


def test_verified_success_only_learning() -> None:
    import tempfile
    import time as _t
    import context_memory as cm

    with tempfile.TemporaryDirectory() as td:
        db_file = Path(td) / "test_memory.db"
        mem = cm.ConversationMemory(db_path=db_file)
        t0 = _t.time() - 200.0

        # 1. Failed action -> marked 'failed', MUST NEVER be learned or recalled!
        bad_act = cm.summarize_tool_execution("smart_tv_control", {"action": "play_youtube", "query": "broken_vid"}, json.dumps({"ok": False, "error": "timeout"}))
        st_fail = mem.record_turn("티비에 고장난 영상 틀어줘", "연결 실패", [bad_act], had_error=True, now_ts=t0)
        assert st_fail == "failed", st_fail

        # 2. Mistaken action followed by user correction -> prior pending downgraded to 'corrected', NEVER learned!
        wrong_act = cm.summarize_tool_execution("youtube_search", {"query": "wrong_pc_song"}, json.dumps({"ok": True, "played": {"title": "Wrong PC Song"}}))
        st_wrong = mem.record_turn("유튜브 틀어줘", "PC 크롬에서 틀었어요", [wrong_act], now_ts=t0 + 10)
        assert st_wrong == "pending", st_wrong
        repair_act = cm.summarize_tool_execution("smart_tv_control", {"action": "play_youtube", "query": "바이올린 클래식"}, json.dumps({"ok": True, "device": "거실 TV", "app": "YouTube", "title": "Vivaldi Violin Classics"}))
        mem.record_turn("아니 컴퓨터 말고 티비에서 바이올린 클래식 틀어줘", "거실 TV에서 틀어드렸어요", [repair_act], now_ts=t0 + 20)

        # 3. User confirms with positive feedback -> promoted to 'verified_ok' + secrets redacted!
        mem.record_turn("고마워 딱 좋아 api_key=sk-secret9999999999999999", "천만에요!", [], now_ts=t0 + 35)

        stats = mem.store.recall_verified(action="stats")
        assert stats["failed_excluded"] == 1, stats
        assert stats["corrected_excluded"] == 1, stats
        assert stats["verified_ok"] >= 2, stats

        # Recall MUST return ONLY 'Vivaldi Violin Classics', NEVER 'broken_vid' or 'Wrong PC Song'!
        rec = mem.store.recall_verified(action="recent_media", days=30, limit=10)
        titles = [it["media_title"] for it in rec["items"]]
        assert "Vivaldi Violin Classics" in titles, titles
        assert "Wrong PC Song" not in titles and "broken_vid" not in titles, titles

        summary = mem.build_learned_summary()
        assert "Vivaldi Violin Classics" in summary and "Wrong PC Song" not in summary, summary
        all_hits = mem.store.recall_verified(action="search", query="고마워", days=30)
        assert all_hits["count"] == 1 and "sk-secret9999999999999999" not in all_hits["matches"][0]["user_text"]
        assert "[REDACTED]" in all_hits["matches"][0]["user_text"]
    print("PASS test_verified_success_only_learning")


def test_desk_agc_github_stt_and_prompt_echo_guard() -> None:
    import numpy as np
    import realtime_voice as rv
    import speech_filter as sf

    # 1. Soft-AGC lifts quiet desk-distance speech without amplifying room silence
    rng = np.random.default_rng(7)
    sess = rv.RealtimeVoiceSession(on_partial=lambda _s: None, on_final=lambda _t, _e: None)
    sil = (rng.normal(0.0, 0.0012, size=1200) * 32767).astype(np.int16).tobytes()
    for _ in range(5):
        sess._apply_desk_agc(sil)
    assert sess._agc_gain <= 1.05, sess._agc_gain
    quiet = (np.sin(np.linspace(0, 20, 1200)) * 0.015 * 32767).astype(np.int16).tobytes()
    out = quiet
    for _ in range(5):
        out = sess._apply_desk_agc(quiet)
    in_rms = float(np.sqrt(np.mean((np.frombuffer(quiet, dtype=np.int16).astype(np.float32) / 32768.0) ** 2)))
    out_rms = float(np.sqrt(np.mean((np.frombuffer(out, dtype=np.int16).astype(np.float32) / 32768.0) ** 2)))
    assert out_rms > in_rms * 2.5, (in_rms, out_rms)

    # 2. GitHub voice phrases & phonetic STT mishearings open GitHub without touching guitar music
    for phrase in (
        "깃허브 열어줘",
        "깃허브 사이트 열어달라고",
        "기터브 좀 열어줘",
        "이 터브 좀 열어달라고.",
        "밑 허브 사이트 열어줄라고.",
        "Open GitHub please",
    ):
        res = fast_actions.parse_fast_intent(phrase)
        assert res is not None and res["kind"] == "open_url" and "github.com" in res["url"], (phrase, res)
    assert fast_actions.normalize_github_stt("기타 음악 틀어줘") == "기타 음악 틀어줘"

    # 3. Prompt echo & foreign static blocked; pending clarification reply allowed
    assert not sf.evaluate_addressed_speech("주요 단어: 깃허브, GitHub, 벨로데스크, 유튜브, 크롬, 티비", allow_local_llm=False).allow
    assert not sf.evaluate_addressed_speech("何なのか。", allow_local_llm=False).allow
    assert sf.evaluate_addressed_speech(
        "기타포",
        last_ai_text="정확한 이름을 알려주시면 바로 열어드릴게요.",
        peak_level=0.05,
        allow_local_llm=False,
    ).allow
    print("PASS test_desk_agc_github_stt_and_prompt_echo_guard")


def test_owner_chrome_shopping_routing_and_payment_guard():
    import fast_actions
    import owner_chrome
    import velodesk_engine

    # Multi-step shopping / browsing / checkout instructions must defer to AI chrome_control (never truncated to bare launch)
    for phrase in (
        "쿠팡에서 nvme 1테라 싸고 쓸만 한거 찾아줘",
        "크롬 열고 쿠팡에서 1테라 nvme 찾아줘",
        "여기서 찾아 보여줘",
        "쿠팡 들어가서 장바구니 담고 결제까지 보여줘",
        "이거 장바구니 담아줘",
        "1번 장바구니 담아줘",
        "두 번째 거 담아줘",
        "세 번째 거 장바구니 넣어줘",
        "결제해줘",
        "결제까지 해줘",
        "어느 거 추천하는지 화면에 동그라미 그려가면서 설명해줘",
        "이거를 우리 시스템에 달수 있을까",
    ):
        assert fast_actions.parse_fast_intent(phrase) is None, f"Should defer to AI: {phrase}"

    # Single-step '크롬 열어줘' and '쿠팡 열어줘' still fast-path (and execute via owner_chrome 9222)
    ch = fast_actions.parse_fast_intent("크롬 열어줘")
    assert ch and ch["kind"] == "launch_app" and ch["app"] == "chrome"
    cp = fast_actions.parse_fast_intent("쿠팡 열어줘")
    assert cp and cp["kind"] == "open_url" and "coupang.com" in cp["url"]

    # chrome_control and system_hardware_info tools are registered in act mode
    tool_names = [t["function"]["name"] for t in velodesk_engine._build_tools("act")]
    assert "chrome_control" in tool_names
    assert "system_hardware_info" in tool_names

    import system_hardware
    hw = system_hardware.inspect_hardware()
    assert hw.get("ok") and hw["motherboard"]["model"] and hw["storage"]["disks"]
    lv = system_hardware.inspect_live_usage()
    assert lv.get("ok") and lv["ram"]["total_gb"] > 0

    import pc_utilities
    assert pc_utilities.parse_korean_duration("10분") == 600
    assert pc_utilities.parse_korean_duration("1시간 반") == 5400
    assert pc_utilities.parse_korean_duration("45초") == 45
    t_res = pc_utilities.set_timer(300, label="테스트")
    assert t_res["ok"] and len(pc_utilities.list_timers()["timers"]) >= 1
    assert pc_utilities.cancel_timer("테스트")["ok"]

    assert fast_actions.parse_fast_intent("연필 표시 지워줘")["kind"] == "chrome_clear_marks"
    assert fast_actions.parse_fast_intent("동그라미 지워줘")["kind"] == "chrome_clear_marks"
    assert fast_actions.parse_fast_intent("이 페이지 링크 복사해줘")["kind"] == "chrome_copy_url"
    assert fast_actions.parse_fast_intent("중복 탭 정리해줘")["kind"] == "chrome_close_dups"
    assert fast_actions.parse_fast_intent("방금 닫은 탭 다시 열어줘")["key"] == "ctrl+shift+t"
    assert fast_actions.parse_fast_intent("글자 키워줘")["key"] == "ctrl+="
    assert fast_actions.parse_fast_intent("10분 뒤에 라면 알려줘")["kind"] == "timer_set"
    assert fast_actions.parse_fast_intent("방금 다운받은 파일 열어줘")["kind"] == "open_latest_download"
    assert fast_actions.parse_fast_intent("다운로드 폴더 열어줘")["kind"] == "open_folder"
    assert fast_actions.parse_fast_intent("컴퓨터 상태 확인해줘")["kind"] == "pc_health"
    assert owner_chrome._match_color_family("빨간 동그라미", "red")
    assert owner_chrome._match_color_family("파란색", "blue")
    assert owner_chrome._match_color_family("주황", "amber")
    assert "pc_utility" in tool_names

    # Payment safety regex blocks final charge on checkout URLs while allowing '장바구니 담기' / '바로구매' on product pages
    assert owner_chrome._CHECKOUT_URL_RE.search("https://checkout.coupang.com/checkout")
    assert owner_chrome._FINAL_PAY_BTN_RE.search("208,500원 결제하기")
    assert not owner_chrome._CHECKOUT_URL_RE.search("https://www.coupang.com/vp/products/9055633277")
    print("PASS test_owner_chrome_shopping_routing_and_payment_guard")


def test_v3_redesign_clipboard_presets_and_compare():
    import tempfile
    import clipboard_vault
    import fast_actions
    import velodesk_engine
    import workspace_presets

    # 1. Persistent Smart Clipboard Vault: record, classify, block pure secrets, redact embedded secrets, pin, search, clear_unpinned
    with tempfile.TemporaryDirectory() as td:
        vault = clipboard_vault.ClipboardVault(path=Path(td) / "vault.json")
        vault.record("https://www.coupang.com/np/search?q=nvme")
        vault.record("Traceback (most recent call last):\n  ValueError: bad input")
        # Pure secret token is rejected completely (returns None)
        assert vault.record("api_key=sk-secret12345678901234567890") is None
        # Longer note with embedded secret is stored with [REDACTED]
        vault.record("Meeting notes for backend deployment config: api_key=sk-secret98765432109876543210 please rotate")
        vault.record("def hello():\n    return 42")
        items = vault.list_items(limit=10)
        assert len(items) == 4, items
        kinds = {it["kind"] for it in items}
        assert {"url", "error", "code"}.issubset(kinds), kinds
        # Secrets must NEVER be stored in plaintext
        joined = "\n".join(it["text"] for it in items)
        assert "sk-secret12345678901234567890" not in joined
        assert "sk-secret98765432109876543210" not in joined and "[REDACTED]" in joined, joined
        # Pinning preserves item across clear_unpinned
        pin_id = items[0]["id"]
        pin_res = vault.toggle_pin(pin_id)
        assert pin_res.get("ok") and pin_res.get("pinned") is True, pin_res
        vault.clear_unpinned()
        rem = vault.list_items(limit=10)
        assert len(rem) == 1 and rem[0]["id"] == pin_id, rem
        # Search matches remaining item
        assert len(vault.list_items(query="hello", limit=10)) == 1

    # 2. Workspace presets, routines & executive briefing
    orig_routines_file = workspace_presets.ROUTINES_FILE
    with tempfile.TemporaryDirectory() as td:
        workspace_presets.ROUTINES_FILE = Path(td) / "routines.json"
        try:
            sv = workspace_presets.save_routine("모닝 루틴", ["/briefing", "/layout coding"])
            assert sv["ok"] and sv["total_routines"] == 1, sv
            loaded = workspace_presets.load_routines()
            assert "모닝 루틴" in loaded and loaded["모닝 루틴"] == ["/briefing", "/layout coding"], loaded
            dl = workspace_presets.delete_routine("모닝 루틴")
            assert dl["ok"] and dl["deleted"] == "모닝 루틴", dl
            assert "모닝 루틴" not in workspace_presets.load_routines()
        finally:
            workspace_presets.ROUTINES_FILE = orig_routines_file

    brief = workspace_presets.build_executive_briefing()
    assert brief.get("ok") and "브리핑" in brief.get("markdown", ""), brief

    # 3. v3.0 0ms fast_actions intents
    assert fast_actions.parse_fast_intent("아침 브리핑 해줘")["kind"] == "briefing"
    assert fast_actions.parse_fast_intent("창 좌우 분할해줘") == {"kind": "workspace_preset", "preset": "split", "label": "창 좌우 분할"}
    assert fast_actions.parse_fast_intent("코딩 모드 켜줘")["preset"] == "coding"
    assert fast_actions.parse_fast_intent("집중 모드 해줘")["preset"] == "focus"
    assert fast_actions.parse_fast_intent("클립보드 기록 보여줘")["kind"] == "clip_history"

    # 4. v3.0 tool schemas expose compare_prices, select_option, dismiss_popups, briefing, clipboard & workspace_preset
    tools = {t["function"]["name"]: t["function"]["parameters"]["properties"] for t in velodesk_engine._build_tools("act")}
    chrome_enum = set(tools["chrome_control"]["action"]["enum"])
    assert {"compare_prices", "select_option", "dismiss_popups"}.issubset(chrome_enum), chrome_enum
    pc_enum = set(tools["pc_utility"]["action"]["enum"])
    assert {"clipboard_list", "clipboard_search", "clipboard_copy", "grab_selection", "briefing", "workspace_preset", "save_routine", "list_routines"}.issubset(pc_enum), pc_enum
    print("PASS test_v3_redesign_clipboard_presets_and_compare")


def test_chrome_cart_guard_error_pages_and_context_sync() -> None:
    import tempfile
    import time as _t
    import context_memory as cm
    import owner_chrome
    import velodesk_engine as ve

    # 1. Coupang broken cart URLs auto-normalize to real cartView.pang
    for bad in (
        "https://www.coupang.com/vp/cart/view",
        "https://www.coupang.com/vp/cart",
        "https://coupang.com/cart",
        "https://m.coupang.com/cart/view?foo=1",
    ):
        assert owner_chrome._normalize_known_url(bad) == "https://cart.coupang.com/cartView.pang", bad
    assert owner_chrome._normalize_known_url("https://www.coupang.com/vp/products/123") == "https://www.coupang.com/vp/products/123"

    # 2. HTTP 301/404/403 error stub pages are detected and rejected (ok=False)
    assert owner_chrome._detect_http_error_page("301 Moved Permanently", "301 Moved Permanently nginx")
    assert owner_chrome._detect_http_error_page("404 Not Found", "")
    assert not owner_chrome._detect_http_error_page("쿠팡! | 장바구니", "주문 예상 금액 198,310원")

    # 3. Unverified reply guard blocks hallucinated '담았습니다' & mid-turn hollow promises
    fake_cart_actions = [
        {"tool": "chrome_control", "ok": True, "entity": "장바구니 가기", "summary": "PC Chrome click '장바구니 가기'"},
        {"tool": "chrome_control", "ok": True, "entity": "PCIe 어댑터", "summary": "PC Chrome search 'PCIe 어댑터'"},
    ]
    g_fake = ve._check_unverified_reply("담았습니다. 원하시면 다음엔 장바구니 확인해드릴게요.", fake_cart_actions, turn=2, step_num=2, retries_used=0)
    assert g_fake is not None and "VERIFICATION FAILED" in g_fake, g_fake

    real_cart_actions = [
        {"tool": "chrome_control", "ok": True, "cart_confirmed": True, "entity": "장바구니 담기", "summary": "PC Chrome click '장바구니 담기' [cart_confirmed]"},
    ]
    assert ve._check_unverified_reply("네, 담았어요. 원하시면 바로 장바구니로 이동해서 어댑터도 담아드릴게요.", real_cart_actions, turn=1, step_num=1, retries_used=0) is None

    # Mid-turn hollow promise ("바로 바로잡아서 확인해드릴게요") is caught, while optional offer is allowed
    g_mid = ve._check_unverified_reply(
        "맞아요. 301 리다이렉트 페이지였어요. 바로 바로잡아서 장바구니를 다시 확인하고, 담긴 항목을 정확히 체크해드릴게요.",
        [{"tool": "chrome_control", "ok": False, "summary": "PC Chrome open (FAILED: 301)"}],
        turn=2,
        step_num=2,
        retries_used=0,
    )
    assert g_mid is not None and "RIGHT NOW" in g_mid, g_mid
    assert ve._check_unverified_reply(
        "네, 이미 둘 다 장바구니에 들어가 있습니다. 현재 장바구니에 넥시와 마이크론이 담겨 있어요.",
        [{"tool": "chrome_control", "ok": True, "summary": "PC Chrome click '장바구니 가기'"}],
        turn=2,
        step_num=4,
        retries_used=0,
    ) is None
    # Retry cap respected
    assert ve._check_unverified_reply("담았습니다.", fake_cart_actions, turn=2, step_num=2, retries_used=2) is None

    # 4. context_memory updates focus_media on chrome_control & catches '이미 담은거 아냐' as correction
    orig_ctx_file = cm._CONTEXT_FILE
    with tempfile.TemporaryDirectory() as td:
        cm._CONTEXT_FILE = Path(td) / "session-context.json"
        try:
            mem = cm.ConversationMemory(db_path=Path(td) / "mem.db")
            mem.clear()
            t0 = _t.time() - 60.0
            a1 = cm.summarize_tool_execution("open_url", {"url": "https://github.com/EmpressKorea"}, json.dumps({"ok": True}))
            mem.apply_action(a1)
            assert "github.com" in mem.get_state()["focus_media"]
            a2 = cm.summarize_tool_execution(
                "chrome_control",
                {"action": "click", "text": "장바구니 담기"},
                json.dumps({"ok": True, "clicked": "장바구니 담기", "url": "https://www.coupang.com/vp/products/1", "cart_confirmed": True}),
            )
            assert a2.get("cart_confirmed") is True and "[cart_confirmed]" in a2["summary"], a2
            mem.apply_action(a2)
            assert mem.get_state()["focus_media"] == "장바구니 담기", mem.get_state()

            a_bad = cm.summarize_tool_execution(
                "chrome_control",
                {"action": "open", "url": "https://www.coupang.com/vp/cart/view"},
                json.dumps({"ok": False, "title": "301 Moved Permanently", "error": "301 Moved Permanently"}),
            )
            assert "FAILED" in a_bad["summary"], a_bad

            mem.record_turn("응", "어댑터를 다시 추천해드릴게요.", [a2], now_ts=t0)
            mem.record_turn("이미 담은거 아냐", "확인해보니 장바구니에 있습니다.", [], now_ts=t0 + 10)
            stats = mem.store.recall_verified(action="stats")
            assert stats["corrected_excluded"] == 1, stats
            mem.clear()
        finally:
            cm._CONTEXT_FILE = orig_ctx_file

    # 5. Halfclub & arbitrary site search NEVER silently hijacks to Coupang; direct path URL + in-page search work!
    m1, t1, q1 = owner_chrome._resolve_search_target("halfclub", "남성 패딩 105", current_url="https://www.coupang.com/")
    assert m1 == "url" and t1 == "https://www.halfclub.com/search/%EB%82%A8%EC%84%B1%20%ED%8C%A8%EB%94%A9%20105" and q1 == "남성 패딩 105", (m1, t1, q1)
    m2, t2, q2 = owner_chrome._resolve_search_target("", "site:halfclub.com 남성 패딩 XL", current_url="https://www.halfclub.com/home")
    assert m2 == "url" and "halfclub.com/search/" in t2 and "site:" not in q2, (m2, t2, q2)
    m3, t3, q3 = owner_chrome._resolve_search_target("", "남성 패딩 105", current_url="https://www.unknownshop.co.kr/home")
    assert m3 == "in_page" and "unknownshop.co.kr" in t3, (m3, t3, q3)
    m4, t4, _ = owner_chrome._resolve_search_target("unknown_mall_xyz", "패딩", current_url="https://www.coupang.com/")
    assert m4 == "error" and "쿠팡" in t4, (m4, t4)

    # 6. Fake '[Executed: ...]' plain text & expanded hollow promises blocked + STT normalizer + 20-min history gap cutoff
    assert ve._check_unverified_reply("[Executed: PC Chrome snapshot]\n네 보고 있어요.", [], 0, 0, 0) is not None
    assert ve._check_unverified_reply("알겠습니다. 앞으로는 하프클럽 사이트를 직접 열어서 보여드릴게요.", [], 0, 0, 0) is not None
    assert ve._check_unverified_reply("지금은 좁혀보는 중입니다.", [{"tool": "chrome_control", "ok": True}], 1, 1, 0) is not None
    assert ve._check_unverified_reply(
        "하프클럽 안에서 바로 찾고 있는데, 지금은 기획전 페이지예요. 제가 바로 하프클럽 내부에서 남성 패딩 105 검색 결과 화면으로 다시 들어가서, 입기 좋은 것부터 골라 보여드릴게요.",
        [{"tool": "chrome_control", "ok": True}],
        3,
        4,
        0,
    ) is not None
    assert ve._check_unverified_reply(
        "하프클럽에서 105 사이즈 겨울 패딩 3개를 표시해드렸어요. 원하시면 다른 브랜드도 골라 보여드릴게요.",
        [{"tool": "chrome_control", "ok": True}],
        2,
        2,
        0,
    ) is None
    # 7. Unverified colored-pencil claim without annotate tool call is blocked + tab-scoped/expiry get_annotated_items
    assert ve._check_unverified_reply(
        "지금 보이는 추천은 1번(빨간색) 웨스트우드이고 2번(파란색) 지오지아예요.",
        [{"tool": "chrome_control", "ok": True, "summary": "PC Chrome search '170057'"}],
        1,
        2,
        0,
    ) is not None
    assert ve._check_unverified_reply(
        "색연필 동그라미로 표시해뒀어요. 1번(빨간색) 웨스트우드, 2번(파란색) 지오지아입니다.",
        [{"tool": "chrome_control", "ok": True, "summary": "PC Chrome annotate: #1(ref=8,rose) 웨스트우드"}],
        2,
        2,
        0,
    ) is None
    # 8. Half-finished '원하시면 제가 바로 골라서 추려드릴게요' blocked + 아쿠클럽 STT + wake sensitivity + clean entities
    assert ve._check_unverified_reply(
        "원하시면 제가 바로 브랜드별로 할인 큰 순으로 3~5개만 골라서 깔끔하게 추려드릴게요.",
        [{"tool": "chrome_control", "ok": True, "summary": "PC Chrome search '남성 패딩'"}],
        2,
        2,
        0,
    ) is not None
    assert ve._normalize_voice_stt("아쿠클럽 말고 다른 데서 찾아봐") == "하프클럽 말고 다른 데서 찾아봐"
    import speech_filter as sf
    assert sf.extract_wake_command("벨로") == ""
    assert sf.extract_wake_command("벨로, 어?") == ""
    assert sf.extract_wake_command("헤이 밴드") == ""
    assert sf.extract_wake_command("벨로, 벨로, 벨로데스크, 벨로데스크,") == ""
    assert sf.extract_wake_command("이건 별로 안 좋네") is None
    # 9. Gemini 4 Neon structured JSON tool-call parser
    import agy_neon_engine as ane
    tcs1 = ane.extract_tool_calls('{"tool_calls":[{"name":"chrome_control","arguments":{"action":"search","site":"musinsa","value":"남성 겨울 패딩 105"}}]}')
    assert tcs1 and len(tcs1) == 1 and tcs1[0]["name"] == "chrome_control" and tcs1[0]["arguments"]["site"] == "musinsa", tcs1
    tcs2 = ane.extract_tool_calls('```json\n{"tool_calls":[{"name":"chrome_control","arguments":{"action":"annotate","duration_ms":0}}]}\n```')
    assert tcs2 and tcs2[0]["arguments"]["action"] == "annotate", tcs2
    assert ane.extract_tool_calls("네, 무신사에서 10~15만원대 다운 패딩 2개를 색연필로 표시해드렸어요.") is None
    # Teacher->Student trajectory distillation + automatic correction quarantine
    with tempfile.TemporaryDirectory() as td_t:
        orig_fn = ane._teacher_log_path
        ane._teacher_log_path = lambda: Path(td_t) / "teacher.jsonl"
        try:
            ane._save_teacher_trajectory(
                user_text="무신사에서 10~15만원 다운 패딩 찾아줘",
                context_block="[CONVERSATION]",
                steps=[{"tool_calls": [{"name": "chrome_control", "arguments": {"action": "search", "site": "musinsa", "value": "다운 패딩"}}], "tool_results": [{"name": "chrome_control", "content": '{"ok":true}'}]}],
                final_answer="네, 무신사에서 다운 패딩을 색연필로 표시해드렸어요.",
                mode="act",
                had_error=False,
            )
            rows = [json.loads(l) for l in (Path(td_t) / "teacher.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
            assert len(rows) == 1 and rows[0]["corrected"] is False and rows[0]["used_tools"] == ["chrome_control"], rows
            ane._mark_last_teacher_corrected()
            rows2 = [json.loads(l) for l in (Path(td_t) / "teacher.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
            assert rows2[0]["corrected"] is True, rows2
        finally:
            ane._teacher_log_path = orig_fn
    # get_annotated_items strictly filters by tab_id & expires_at (never leaks stale circles across tabs!)
    orig_ann = list(owner_chrome._LAST_ANNOTATED)
    try:
        owner_chrome._LAST_ANNOTATED[:] = [
            {"rank": 1, "tab_id": "TAB_HALF", "expires_at": 0.0, "color": "rose"},
            {"rank": 2, "tab_id": "TAB_HALF", "expires_at": _t.time() - 5.0, "color": "blue"},
        ]
        assert len(owner_chrome.get_annotated_items(tab_id="TAB_HALF")) == 1
        assert owner_chrome.get_annotated_items(tab_id="TAB_GOOGLE") == []
    finally:
        owner_chrome._LAST_ANNOTATED[:] = orig_ann
    assert ve._normalize_voice_stt("아프클럽에서 패딩 찾아줘") == "하프클럽에서 패딩 찾아줘"
    assert ve._normalize_voice_stt("앞으로 클럽 사이트를 열고 찾아") == "하프클럽 사이트를 열고 찾아"
    assert ve._normalize_voice_stt("카포클럽 안에서예") == "하프클럽 안에서예"
    assert ve._normalize_voice_stt("하지라고") == "지금 바로 하라고"

    orig_ctx2 = cm._CONTEXT_FILE
    with tempfile.TemporaryDirectory() as td:
        cm._CONTEXT_FILE = Path(td) / "ctx2.json"
        try:
            mem2 = cm.ConversationMemory(db_path=Path(td) / "mem2.db")
            mem2.clear()
            now_s = _t.time()
            mem2.record_turn("NVMe 1TB 어댑터 찾아줘", "MSI 보드 어댑터 추천", [], now_ts=now_s - 3600)
            mem2.record_turn("하프클럽 남성 패딩 105", "하프클럽에서 찾았습니다.", [], now_ts=now_s)
            h_msgs = mem2.build_history_messages(max_turns=10, max_chars=4500, max_gap_s=1200.0)
            blob = " ".join(m["content"] for m in h_msgs)
            assert "하프클럽" in blob and "NVMe" not in blob, h_msgs
        finally:
            cm._CONTEXT_FILE = orig_ctx2
    print("PASS test_chrome_cart_guard_error_pages_and_context_sync")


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
    test_verified_success_only_learning()
    test_desk_agc_github_stt_and_prompt_echo_guard()
    test_owner_chrome_shopping_routing_and_payment_guard()
    test_v3_redesign_clipboard_presets_and_compare()
    test_chrome_cart_guard_error_pages_and_context_sync()
    print("ALL VELODESK TESTS PASSED")
