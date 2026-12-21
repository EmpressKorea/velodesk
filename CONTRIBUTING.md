# Contributing to VeloDesk ⚡

Welcome! VeloDesk is designed so **anyone** — from beginners adding a new AI provider or workflow to systems engineers optimizing C++20 AVX2 kernels — can contribute effortlessly.

## How Contributions Work (Safe & Fast)

1. **Fork** this repository on GitHub and create a branch (`git checkout -b feat/my-upgrade`).
2. Make your change and run local verification:
   ```powershell
   pwsh scripts/build.ps1
   ```
3. Open a **Pull Request** against `main`.
4. GitHub Actions automatically compiles and tests **Rust + C++20 AVX2 + Python** on `windows-latest`.
5. Once CI is green and reviewed, your PR is merged!

> Note on repository safety: `main` is protected so every change goes through automated CI and review — keeping desktop automation binaries trustworthy for every user. Active contributors can be invited as maintainers!

## Easy Ways to Contribute (Good First PRs)

- **Add a new AI Provider** in `app/multi_router.py` (`PROVIDER_CATALOG` — ~12 lines!)
- **Add a zero-LLM VeloFlow workflow** in `flows/*.veloflow.json`
- **Add a zero-latency Fast-Path command** in `app/fast_actions.py` + unit test in `tests/test_velodesk.py`
- **Add a new C++20 SIMD vision kernel** in `cpp/velo_vision.cpp` + Rust FFI test in `core/src/vision.rs`
- **Add a native Rust MCP tool** in `core/src/mcp.rs`
- **Build an alternative native UI** (Tauri / Rust egui / WinUI 3 / Swift) talking to `http://127.0.0.1:47831/rpc`!

## Coding Standards

- Never commit API keys, personal file paths, or credentials.
- Keep `cpp/velo_vision.cpp` freestanding C++20 with `extern "C"` ABI (compiles cleanly on both MSVC and Clang/GCC).
- Add a unit test for every bug fix or new capability.

## Licensing & Contributor Grant

VeloDesk is dual-licensed under **GNU AGPL-3.0** (free for personal, research, and open-source use) and a **Commercial License** for proprietary/closed-source commercial distribution (see [COMMERCIAL-LICENSE.md](COMMERCIAL-LICENSE.md)). By opening a Pull Request, you agree that your contribution may be distributed under both the AGPL-3.0 license and VeloDesk's Commercial License.
