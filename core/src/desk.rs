//! One AI drives the desktop at a time. Every OpenSky process (each AI's MCP server, CLI calls, scripts) takes the
//! same named mutex for a batch of input, a launch or a window operation, so two AIs never interleave clicks and
//! keystrokes or type into each other's windows. A second caller waits; if the desktop stays busy it is told who
//! holds it. A holder that dies leaves the mutex abandoned, and Windows hands it to the next caller.
use crate::util::*;
use serde_json::json;
use windows::core::HSTRING;
use windows::Win32::Foundation::*;
use windows::Win32::System::Threading::*;

const NAME: &str = "Local\\VeloDesk.Desktop";

pub struct DeskLock {
    h: HANDLE,
}

fn holder_file() -> std::path::PathBuf {
    data_dir().join("desktop-holder.json")
}

/// How long a caller waits for another AI's batch (OPENSKY_DESKTOP_WAIT_MS, default 60 s).
pub fn default_wait_ms() -> u32 {
    std::env::var("OPENSKY_DESKTOP_WAIT_MS").ok().and_then(|v| v.parse().ok()).unwrap_or(60_000)
}

pub fn acquire(wait_ms: u32) -> R<DeskLock> {
    acquire_at(NAME, &holder_file(), wait_ms)
}

fn acquire_at(name: &str, holder: &std::path::Path, wait_ms: u32) -> R<DeskLock> {
    unsafe {
        let h = CreateMutexW(None, false, &HSTRING::from(name)).map_err(|e| format!("desktop lock: {e}"))?;
        let r = WaitForSingleObject(h, wait_ms);
        if r == WAIT_OBJECT_0 || r == WAIT_ABANDONED {
            let me = json!({"caller": crate::audit::caller(), "pid": std::process::id(), "since": now_iso()});
            let _ = std::fs::write(holder, me.to_string());
            return Ok(DeskLock { h });
        }
        let _ = CloseHandle(h);
        let who = std::fs::read_to_string(holder)
            .ok()
            .and_then(|t| serde_json::from_str::<serde_json::Value>(&t).ok())
            .map(|v| format!("{} (pid {}) since {}", v["caller"].as_str().unwrap_or("?"), v["pid"], v["since"].as_str().unwrap_or("?")))
            .unwrap_or_else(|| "another OpenSky caller".into());
        let waited = if wait_ms >= 1000 { format!("{:.0} s", wait_ms as f64 / 1000.0) } else { format!("{wait_ms} ms") };
        Err(format!("the desktop is busy: {who} is driving it, and OpenSky waited {waited}. Try again when that batch is done."))
    }
}

impl Drop for DeskLock {
    fn drop(&mut self) {
        unsafe {
            let _ = ReleaseMutex(self.h);
            let _ = CloseHandle(self.h);
        }
    }
}

/// Self-check for `opensky check`: a second caller is held off and told who drives the desktop, the same thread
/// may nest, and the lock is free again after the holder lets go. Uses a private mutex, never the live one.
#[allow(dead_code)]
pub fn self_check() -> R<()> {
    let name = format!("Local\\VeloDesk.DeskCheck.{}", std::process::id());
    let holder = std::env::temp_dir().join(format!("opensky-desk-check-{}.json", std::process::id()));
    let result = (|| -> R<()> {
        let first = acquire_at(&name, &holder, 1000)?;
        drop(acquire_at(&name, &holder, 10).map_err(|e| format!("nesting in one thread refused: {e}"))?);
        let (n2, h2) = (name.clone(), holder.clone());
        let refused = std::thread::spawn(move || acquire_at(&n2, &h2, 150).map(|_| ())).join().map_err(|_| "thread panicked".to_string())?;
        let msg = refused.err().ok_or("a second caller got the desktop while it was held")?;
        if !msg.contains("the desktop is busy") || !msg.contains(&format!("pid {}", std::process::id())) {
            return Err(format!("the refusal does not name the holder: {msg}"));
        }
        drop(first);
        let (n3, h3) = (name.clone(), holder.clone());
        std::thread::spawn(move || acquire_at(&n3, &h3, 1000).map(|_| ())).join().map_err(|_| "thread panicked".to_string())?
            .map_err(|e| format!("the desktop stayed locked after release: {e}"))
    })();
    let _ = std::fs::remove_file(&holder);
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_second_caller_waits_then_gets_a_clear_refusal() {
        // a private mutex and holder file, so the test never blocks an AI that is driving the desktop right now
        let name = format!("Local\\VeloDesk.DeskTest.{}", std::process::id());
        let holder = std::env::temp_dir().join(format!("opensky-desk-test-{}.json", std::process::id()));
        let first = acquire_at(&name, &holder, 1000).expect("first caller");
        // the same thread may nest (a batch that launches an app)
        drop(acquire_at(&name, &holder, 10).expect("nested in the same thread"));
        let (n2, h2) = (name.clone(), holder.clone());
        let refused = std::thread::spawn(move || acquire_at(&n2, &h2, 150).map(|_| ())).join().unwrap();
        let msg = refused.err().unwrap_or_default();
        assert!(msg.contains("the desktop is busy") && msg.contains(&format!("pid {}", std::process::id())) && msg.contains("150 ms"), "{msg}");
        drop(first);
        let (n3, h3) = (name.clone(), holder.clone());
        assert!(std::thread::spawn(move || acquire_at(&n3, &h3, 1000).map(|_| ())).join().unwrap().is_ok());
        let _ = std::fs::remove_file(&holder);
    }
}
