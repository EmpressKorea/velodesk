//! Who did what: every executed batch goes to %LOCALAPPDATA%/VeloDesk/actions.jsonl with the
//! calling AI. Typed text is recorded by length only. Live per-step status goes to live-state.json so the
//! OpenSky Desk UI and Screen-Edge Aura can reflect real-time actions from any AI.
use crate::util::*;
use serde_json::{json, Value};
use std::io::{BufRead, Write};

pub fn caller() -> String {
    if let Ok(c) = std::env::var("VELODESK_CALLER") {
        if !c.trim().is_empty() {
            return c.trim().to_string();
        }
    }
    if std::env::var_os("CLAUDECODE").is_some() {
        return "claude".into();
    }
    if std::env::var_os("CODEX_HOME").is_some() || std::env::var_os("CODEX_SANDBOX").is_some() {
        return "codex".into();
    }
    if std::env::var_os("ANTIGRAVITY_AGENT").is_some() || std::env::var_os("GEMINI_CLI").is_some() {
        return "gemini".into();
    }
    "agent".into()
}

pub fn file() -> std::path::PathBuf {
    if cfg!(test) {
        return std::env::temp_dir().join("opensky-test-actions.jsonl");
    }
    data_dir().join("actions.jsonl")
}

pub fn live_file() -> std::path::PathBuf {
    if cfg!(test) {
        return std::env::temp_dir().join("opensky-test-live-state.json");
    }
    data_dir().join("live-state.json")
}

/// Write real-time status for OpenSky Desk (running | paused | done | error | idle). Never contains typed text.
pub fn set_live(state: &str, detail: Value) {
    let payload = json!({
        "state": state,
        "caller": caller(),
        "pid": std::process::id(),
        "time": now_iso(),
        "build": &self_sha256()[..16.min(self_sha256().len())],
        "detail": detail,
    });
    let target = live_file();
    let tmp = target.with_extension(format!("tmp.{}", std::process::id()));
    if std::fs::write(&tmp, payload.to_string()).is_ok() {
        if std::fs::rename(&tmp, &target).is_err() {
            let _ = std::fs::write(&target, payload.to_string());
            let _ = std::fs::remove_file(&tmp);
        }
    }
}

pub fn read_live() -> Value {
    std::fs::read_to_string(live_file())
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_else(|| json!({"state": "idle"}))
}

pub fn log(tool: &str, detail: Value) {
    // `build`: the first 16 hex of this exe's SHA-256, so every action names the bytes that did it
    let line = json!({"time": now_iso(), "caller": caller(), "build": &self_sha256()[..16.min(self_sha256().len())], "tool": tool, "detail": detail});
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(file()) {
        let _ = writeln!(f, "{line}");
    }
}

/// With VELODESK_REVIEW=1 a person approves each batch at this console; otherwise batches run (owner 2026-12-20).
pub fn review(summary: &str) -> R<()> {
    if std::env::var("VELODESK_REVIEW").map(|v| v != "1").unwrap_or(true) {
        return Ok(());
    }
    let mut out = std::fs::OpenOptions::new().write(true).open("CONOUT$").or_err("VELODESK_REVIEW=1 needs a console")?;
    let input = std::fs::OpenOptions::new().read(true).open("CONIN$").or_err("VELODESK_REVIEW=1 needs a console")?;
    let _ = write!(out, "\nOpenSky [{}] wants to: {summary}\nAllow? [y/N] ", caller());
    let mut answer = String::new();
    std::io::BufReader::new(input).read_line(&mut answer).or_err("console")?;
    if answer.trim().eq_ignore_ascii_case("y") {
        Ok(())
    } else {
        Err("Refused at the console".into())
    }
}
