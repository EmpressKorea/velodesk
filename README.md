# ⚡ VeloDesk

**Ultra-fast Rust + C++20 AVX2 SIMD AI Desktop Engine, Multi-AI Concurrent Router & Skydive-class Floating Command Bar for Windows.**

[![CI](https://github.com/EmpressKorea/velodesk/actions/workflows/ci.yml/badge.svg)](https://github.com/EmpressKorea/velodesk/actions/workflows/ci.yml)
[![License: AGPL v3 + Commercial](https://img.shields.io/badge/License-AGPL%20v3%20%2B%20Commercial-blue.svg)](COMMERCIAL-LICENSE.md)
[![Rust](https://img.shields.io/badge/Core-Rust%20%2B%20C%2B%2B20%20AVX2-orange.svg)](#architecture)
[![MCP](https://img.shields.io/badge/MCP%202.0-20%20Native%20Tools-10B981.svg)](#mcp-server)

> **Why VeloDesk?** OpenAI Skydive proved how magical a floating AI command bar feels — but it is closed-source, locked to one vendor, and lacks native vision diffing, offline visual matching, real-time game reflex vision, streaming native voice, and local AI routing.  
> **VeloDesk v2.1** is a bare-metal **Rust + C++20 AVX2** Windows AI operator that anyone can connect to **any AI** (OpenAI, Gemini, Claude, Groq, DeepSeek, OpenRouter, Ollama, LM Studio, or Custom URL) in 10 seconds — **race or compare multiple AIs simultaneously**, talk hands-free with **`Alt+V`**, and even **play 60FPS games & run automated Game QA** with sub-millisecond C++20 vision!

<p align="center">
  <img src="docs/assets/velodesk-demo.gif" width="640" alt="VeloDesk v2.1 Live C++20 AVX2 60FPS Reflex Game Arena Demo (100% Hit Accuracy)" />
</p>
<p align="center">
  <sub>Real unedited capture: VeloDesk C++20 AVX2 Reflex Brain (0.75 ms vision) scoring 100% accuracy on moving targets + DirectInput hazard dodges.</sub>
</p>
<p align="center">
  <img src="docs/assets/pill-dark.png" width="540" alt="VeloDesk Floating Command Bar" />
</p>
<p align="center">
  <img src="docs/assets/chat-dark.png" width="440" alt="VeloDesk Popover Chat" />
  &nbsp;&nbsp;
  <img src="docs/assets/ai-connect.png" width="440" alt="VeloDesk Beginner AI Connect & Multi-AI Router" />
</p>

---

## 🔥 Features Beyond Skydive

| Capability | OpenAI Skydive | **VeloDesk (Rust + C++20)** |
|---|---|---|
| **Core Engine** | Closed-source | **100% Open Source — Single Native Rust + C++20 AVX2 Binary** |
| **C++20 SIMD Frame Diff (`64×64` tiles)** | ❌ | ✅ **0.33 ms** on 1080p — returns exact `dirty_rects` & detects UI settle |
| **C++20 Offline Visual Template Matcher** | ❌ | ✅ **4–15 ms** pyramid + NCC match (`find-image`, 0 LLM tokens) |
| **C++20 Fused BGRA→RGB Bilinear Downscale** | ❌ | ✅ **3.6 ms** (1080p → 720p, zero intermediate buffers) |
| **Token-Compressed UIA Tree + Delta Diff** | ❌ | ✅ **~85% fewer prompt tokens** (`tree` + `diff_trees`) |
| **Persistent Local HTTP/JSON-RPC Daemon** | ❌ | ✅ `127.0.0.1:47831` warm session (**~2–11 ms** RPC, zero spawn lag) |
| **Multi-AI Concurrent Router** | ❌ OpenAI-only | ✅ **⚡ Smart Auto Failover · 🏁 Fastest Race · 🔀 Parallel Compare** |
| **Beginner 10-Second AI Connect UI** | ❌ | ✅ 9 built-in providers + **1-click Ollama / LM Studio auto-detect** |
| **Deterministic Zero-LLM Flows (`.veloflow.json`)** | ❌ | ✅ Native macro replay at bare-metal speed (`0` tokens) |
| **Hardware Takeover Guard & Safety** | Basic | ✅ Low-level hook stops immediately on human mouse/key + password box refusal |
| **Click-Outside Auto-Close + Pin** | Partial | ✅ Click outside floating widget closes chat cleanly (with Pin toggle) |
| **C++20 Game Color-Blob & Motion Tracker** | ❌ | ✅ **0.75 ms** target blobs · **0.85 ms** moving centroid + freeze QA |
| **Dual-Brain Game Mode & 3D Input** | ❌ | ✅ Sub-15ms C++20 Reflex + VLM Strategy · 3D `move_rel` + DirectInput scancodes |
| **One-Key Studio Voice (`Alt+V`)** | Cloud-only | ✅ Gapless sentence streaming (Local CUDA Qwen3-TTS / Free Edge Neural) + instant barge-in |
| **MCP 2.0 Server** | ❌ | ✅ **20 native tools** for Claude Code, Cursor, Windsurf, Codex, Antigravity |

---

## ⚡ Real Hardware Benchmarks (`velodesk bench`)

Measured live on Windows 11 (`1920×1080` → `1280×720`, `velodesk-cpp20-vision/2.0 (AVX2-SIMD)`):

| Operation | Engine | Real Measured Time |
|---|---|---|
| **64-bit Perceptual `dHash64`** | C++20 Native | **0.01 ms** |
| **510-Tile Frame Diff + Dirty Rects** | C++20 AVX2 SIMD | **0.33 – 1.15 ms** |
| **Game Color-Blob Target Detector (1080p)** | C++20 Native | **0.75 ms** |
| **Game Motion Centroid & Freeze Tracker** | C++20 Native | **0.85 ms** |
| **Luminance / Contrast / Edge Stats** | C++20 Native | **0.31 – 0.64 ms** |
| **Fused BGRA→RGB + Bilinear Downscale** | C++20 Fixed-Point | **3.63 – 5.07 ms** |
| **Full-Screen `48×48` Template Match (NCC=1.0)** | C++20 Pyramid+NCC | **4.51 – 15.65 ms** |
| **Persistent Local Daemon RPC (`tools/list`)** | Rust HTTP/JSON-RPC | **11.8 ms** |
| **Zero-LLM Fast-Path Actions** | Native Win32/Rust | **1 – 80 ms** |
| **Direct Streaming YouTube Search & Play** | HTTP/2 + Direct Tool | **~2.6 s (1 step)** |

Run `velodesk bench` anytime to verify live numbers on your own machine.

---

## 🏗️ Architecture

```mermaid
flowchart LR
    UI["VeloDesk Floating UI<br/>PySide6 · Voice · Outside-Click Close"] --> MR["Multi-AI Concurrent Router<br/>Auto Failover · Race · Parallel Compare"]
    MR --> APIs["OpenAI · Gemini · Claude · Groq<br/>DeepSeek · OpenRouter · Ollama · LM Studio"]
    UI --> FP["Zero-Latency Fast-Path<br/>Win32 · Media · Calc · Window Snap"]
    UI --> DM["Rust Local Daemon<br/>127.0.0.1:47831 JSON-RPC"]
    MCP["Claude · Cursor · Codex · Antigravity"] --> CORE["VeloDesk Rust Core<br/>UIA · WinRT OCR · SendInput · Takeover Guard"]
    DM --> CORE
    CORE --> CPP["C++20 AVX2 SIMD Vision<br/>Tile Diff · Resize · dHash · Template Match"]
```

---

## 🚀 Quick Start (30 Seconds)

### Prerequisites (Windows 10/11 x64)
- [Rust toolchain](https://rustup.rs/) + C++20 compiler (MSVC Build Tools or LLVM/Clang)
- Python 3.10+ (for the floating desktop UI)

### 1. Build Native Rust + C++20 Engine
```powershell
git clone https://github.com/EmpressKorea/velodesk.git
cd velodesk
pwsh scripts/build.ps1
```

### 2. Install UI Dependencies & Launch
```powershell
pip install -r app/requirements.txt
.\bin\velodesk.exe ui
```

### 3. Connect ANY AI (Beginner Friendly!)
1. Open the **`AI 연결` (AI Connect)** tab in the floating bar.
2. **Zero-key free local AI**: Install [Ollama](https://ollama.com/) (`ollama pull qwen3-vl:8b`) and click **`로컬 AI 자동 찾기`**!
3. **Cloud AI**: Pick OpenAI / Google Gemini / Anthropic Claude / Groq / DeepSeek / OpenRouter, click **`키 발급 열기 ↗`**, paste your key, and click **`연결 테스트 ⚡`**.
4. **Multi-AI Concurrent Routing**: Enable 2+ AIs and switch between:
   - `⚡ 스마트 자동` (Smart Fast + Auto Failover)
   - `🏁 동시 레이스` (Parallel Race — fastest answer wins!)
   - `🔀 동시 비교` (Parallel Compare — compare all AIs side-by-side!)

---

## 🔌 MCP Server (Claude Code, Cursor, Windsurf, Codex, Antigravity)

Add VeloDesk as an MCP server (or click **`MCP 설정 복사`** inside the UI):

```json
{
  "mcpServers": {
    "velodesk": {
      "command": "C:/path/to/velodesk/bin/velodesk.exe",
      "args": ["mcp"]
    }
  }
}
```

### CLI & Daemon Cheatsheet
```powershell
velodesk bench                                   # Live Rust + C++20 AVX2 benchmark
velodesk daemon --port 47831                     # Persistent local HTTP/JSON-RPC server
velodesk screen shot.jpg --marks --max 1280      # Fast screenshot + Set-of-Mark numbers
velodesk tree                                    # Token-compressed semantic UIA tree
velodesk find-image button.png --threshold 0.85  # C++20 offline visual template matcher
velodesk watch --settle 300 --timeout 5000       # C++20 AVX2 visual change/settle watcher
velodesk flow flows/demo_notepad.veloflow.json   # Zero-LLM deterministic workflow
velodesk ocr --find "Save"                       # Offline Windows OCR
velodesk annotate '[{"kind":"circle","target":"Save","text":"Click here"}]'
```

---

## 🇰🇷 한국어 빠른 안내

- **초고속 Rust + C++20 AVX2 엔진**: 화면 캡처·리사이즈·64×64 타일 Diff(0.3ms)·오프라인 이미지 매칭(4~15ms)·로컬 데몬(11ms)을 네이티브로 실행합니다.
- **초보자도 10초 만에 어느 AI나 연결**: `AI 연결` 탭에서 OpenAI, Gemini, Claude, Groq, DeepSeek, OpenRouter, Ollama/LM Studio(로컬 무료 AI)를 원클릭으로 연결·테스트할 수 있습니다.
- **여러 AI 동시 라우팅**: `⚡ 스마트 자동 폴백`, `🏁 동시 레이스(제일 빠른 AI 즉시 채택)`, `🔀 동시 비교(여러 AI 답변 한 화면 비교)`를 지원합니다.
- **원터치 스튜디오 음성 대화 (`Alt+V`)**: 어느 화면에서든 `Alt+V` 한 번으로 연속 음성 대화가 바로 시작되며, 문장 단위 스트리밍 합성(로컬 CUDA Qwen3-TTS / 무료 Edge Neural)과 즉시 끼어들기(Barge-in)를 지원합니다.
- **이중 뇌 게임 모드 & 자동 게임 QA (`/game`, `/qa`, `/arena`)**: C++20 AVX2 반사신경(0.75ms 타겟 탐지, 0.85ms 모션 추적, 3D 상대 마우스 & DirectInput 스캔코드) + VLM 전략 뇌가 실시간으로 게임을 플레이하고 프리징·블랙스크린·섬광 버그를 자동 탐지합니다.
- **편리한 위젯 UX**: 떠 있는 바깥 화면을 클릭하면 대화창이 자동으로 깔끔하게 닫히며(`고정` 버튼으로 유지 가능), `Alt+V`(바로 대화), `Ctrl+Alt+Space`(호출), `Esc ×2`(즉시 중지) 단축키를 지원합니다.

---

## 🤝 Contributing

Contributions are **warmly welcomed**! You don't need to touch Rust/C++ to contribute — adding a new AI provider preset, a `.veloflow.json` automation flow, a fast-path shortcut, or UI polish takes minutes.  
See [CONTRIBUTING.md](CONTRIBUTING.md) to get started with Fork → PR → Automated CI!

## 📄 License (Dual License: AGPL-3.0 + Commercial)

VeloDesk is **dual-licensed**:
- **Open-Source (Free)**: [GNU AGPL v3.0](LICENSE) — 100% free for personal use, research, open-source projects, and PR contributors (derivative works / hosted services must remain open-source under AGPL-3.0).
- **Commercial / Closed-Source**: Requires a [VeloDesk Commercial License](COMMERCIAL-LICENSE.md) from EmpressKorea if you embed or redistribute VeloDesk in a proprietary commercial product or SaaS without releasing source under AGPL-3.0.
