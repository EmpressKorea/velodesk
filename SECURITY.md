# Security Policy

VeloDesk drives the local Windows desktop, so safety is built into the Rust core by default:

- **Hardware Takeover Guard**: Low-level mouse & keyboard hooks detect any physical user input (`LLMHF_INJECTED == 0`) and immediately abort running automation (`Paused · You took control`) while releasing all held keys/buttons.
- **Password Field Refusal**: UI Automation `IsPassword` controls are refused by default — VeloDesk never types into or reads password fields.
- **UIPI Privilege Isolation**: Non-elevated VeloDesk reports elevated/admin windows clearly instead of clicking blindly.
- **Capture-Excluded Overlays**: Visual guides and the floating UI use `WDA_EXCLUDEFROMCAPTURE` so screenshots never leak overlay state.
- **Local-Only Daemon**: `velodesk daemon` binds strictly to `127.0.0.1` (loopback only).
- **Redacted Audit Log**: Every batch is logged to `%LOCALAPPDATA%/VeloDesk/actions.jsonl` recording typed text by character length only (never content).

## Reporting a Vulnerability

Please open a private security advisory on GitHub or contact the repository maintainer rather than posting exploit details publicly.
