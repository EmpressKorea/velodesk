//! Shared helpers: errors, UTF-16 wide strings, known folders, UTC ISO timestamps, and binary SHA-256.
use sha2::{Digest, Sha256};
use std::fmt::Display;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;

pub type R<T> = Result<T, String>;

pub trait OrErr<T> {
    fn or_err(self, what: &str) -> R<T>;
}
impl<T, E: Display> OrErr<T> for Result<T, E> {
    fn or_err(self, what: &str) -> R<T> {
        self.map_err(|e| format!("{what}: {e}"))
    }
}
impl<T> OrErr<T> for Option<T> {
    fn or_err(self, what: &str) -> R<T> {
        self.ok_or_else(|| what.to_string())
    }
}

pub fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

pub fn from_wide(buf: &[u16]) -> String {
    let end = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
    String::from_utf16_lossy(&buf[..end])
}

pub fn known_folder(var: &str) -> Option<PathBuf> {
    if let Some(v) = std::env::var_os(var).filter(|v| !v.is_empty()) {
        return Some(PathBuf::from(v));
    }
    use windows::Win32::UI::Shell::*;
    let id = match var.to_ascii_uppercase().as_str() {
        "LOCALAPPDATA" => FOLDERID_LocalAppData,
        "APPDATA" => FOLDERID_RoamingAppData,
        "PROGRAMDATA" => FOLDERID_ProgramData,
        "USERPROFILE" => FOLDERID_Profile,
        _ => return None,
    };
    unsafe {
        let p = SHGetKnownFolderPath(&id, KNOWN_FOLDER_FLAG(0), None).ok()?;
        let s = p.to_string().ok();
        windows::Win32::System::Com::CoTaskMemFree(Some(p.0 as _));
        s.filter(|s| !s.is_empty()).map(PathBuf::from)
    }
}

pub fn data_dir() -> PathBuf {
    let base = known_folder("LOCALAPPDATA").unwrap_or_else(std::env::temp_dir);
    let dir = base.join("VeloDesk");
    let _ = std::fs::create_dir_all(&dir);
    dir
}

pub fn home_dir() -> PathBuf {
    if let Ok(exe) = std::env::current_exe() {
        if let Some(bin) = exe.parent() {
            if let Some(home) = bin.parent() {
                if home.join("app").exists() {
                    return home.to_path_buf();
                }
            }
            return bin.to_path_buf();
        }
    }
    std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."))
}

pub fn now_iso() -> String {
    let secs = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    let (days, rem) = (secs / 86400, secs % 86400);
    let (h, m, s) = (rem / 3600, rem % 3600 / 60, rem % 60);
    let z = days as i64 + 719468;
    let era = z.div_euclid(146097);
    let doe = z - era * 146097;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let mo = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = if mo <= 2 { y + 1 } else { y };
    format!("{y:04}-{mo:02}-{d:02}T{h:02}:{m:02}:{s:02}Z")
}

pub fn sleep_ms(ms: u64) {
    std::thread::sleep(std::time::Duration::from_millis(ms));
}

pub fn norm(s: &str) -> String {
    s.chars()
        .filter(|c| !c.is_whitespace())
        .flat_map(|c| c.to_lowercase())
        .collect()
}

pub fn sha256_file(path: &Path) -> R<String> {
    let bytes = std::fs::read(path).or_err("read for sha256")?;
    let sum = Sha256::digest(&bytes);
    Ok(sum.iter().map(|b| format!("{b:02x}")).collect())
}

pub fn self_sha256() -> &'static str {
    static HASH: OnceLock<String> = OnceLock::new();
    HASH.get_or_init(|| {
        std::env::current_exe()
            .ok()
            .and_then(|p| sha256_file(&p).ok())
            .unwrap_or_else(|| "unknown".into())
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wide_roundtrip_and_norm() {
        let w = wide("VeloDesk 한글 🚀");
        assert_eq!(from_wide(&w), "VeloDesk 한글 🚀");
        assert_eq!(norm("  Hello   World "), "helloworld");
        assert_eq!(self_sha256().len(), 64);
    }
}
