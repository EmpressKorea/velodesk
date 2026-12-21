//! Top-level windows: list, find, focus, move, close; process names and elevation; process setup.
use crate::capture::{window_rect, Rect};
use crate::util::*;
use serde_json::{json, Value};
use std::ffi::c_void;
use windows::core::{BOOL, PWSTR};
use windows::Win32::Foundation::*;
use windows::Win32::Graphics::Dwm::*;
use windows::Win32::Security::*;
use windows::Win32::System::Com::*;
use windows::Win32::System::Threading::*;
use windows::Win32::UI::HiDpi::*;
use windows::Win32::UI::Input::KeyboardAndMouse::*;
use windows::Win32::UI::WindowsAndMessaging::*;

pub fn init_process() {
    unsafe {
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
    }
}

/// Run shell work (ShellExecuteEx, the Apps folder) on a short-lived STA thread, as the Shell expects.
pub fn in_sta<T: Send + 'static>(f: impl FnOnce() -> T + Send + 'static) -> T {
    std::thread::spawn(move || {
        unsafe {
            let _ = CoInitializeEx(None, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE);
        }
        let out = f();
        unsafe { CoUninitialize() };
        out
    })
    .join()
    .expect("shell thread")
}

#[derive(Clone, Debug)]
pub struct WinInfo {
    pub hwnd: HWND,
    pub title: String,
    pub class: String,
    pub pid: u32,
    pub process: String,
    pub rect: Rect,
    pub minimized: bool,
    pub maximized: bool,
    pub foreground: bool,
}

pub fn hwnd_text(h: HWND) -> String {
    format!("0x{:X}", h.0 as usize)
}

impl WinInfo {
    pub fn json(&self) -> Value {
        json!({
            "window": hwnd_text(self.hwnd), "title": self.title, "process": self.process, "pid": self.pid,
            "class": self.class, "rect": self.rect.json(), "minimized": self.minimized,
            "maximized": self.maximized, "foreground": self.foreground,
        })
    }
}

fn text_of(h: HWND) -> String {
    unsafe {
        let n = GetWindowTextLengthW(h);
        if n <= 0 {
            return String::new();
        }
        let mut buf = vec![0u16; n as usize + 1];
        let got = GetWindowTextW(h, &mut buf);
        String::from_utf16_lossy(&buf[..got.max(0) as usize])
    }
}

fn class_of(h: HWND) -> String {
    let mut buf = [0u16; 256];
    let n = unsafe { GetClassNameW(h, &mut buf) };
    String::from_utf16_lossy(&buf[..n.max(0) as usize])
}

pub fn process_name(pid: u32) -> String {
    unsafe {
        let Ok(h) = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid) else { return String::new() };
        let mut buf = [0u16; 1024];
        let mut len = buf.len() as u32;
        let ok = QueryFullProcessImageNameW(h, PROCESS_NAME_WIN32, PWSTR(buf.as_mut_ptr()), &mut len).is_ok();
        let _ = CloseHandle(h);
        if !ok {
            return String::new();
        }
        let path = String::from_utf16_lossy(&buf[..len as usize]);
        path.rsplit(['\\', '/']).next().unwrap_or("").to_string()
    }
}

fn token_elevated(process: HANDLE) -> Option<bool> {
    unsafe {
        let mut token = HANDLE::default();
        OpenProcessToken(process, TOKEN_QUERY, &mut token).ok()?;
        let mut elev = TOKEN_ELEVATION::default();
        let mut ret = 0u32;
        let r = GetTokenInformation(
            token,
            TokenElevation,
            Some(&mut elev as *mut _ as *mut c_void),
            std::mem::size_of::<TOKEN_ELEVATION>() as u32,
            &mut ret,
        );
        let _ = CloseHandle(token);
        r.ok()?;
        Some(elev.TokenIsElevated != 0)
    }
}

pub fn self_elevated() -> bool {
    token_elevated(unsafe { GetCurrentProcess() }).unwrap_or(false)
}

/// None when Windows will not say (then we try anyway).
pub fn process_elevated(pid: u32) -> Option<bool> {
    unsafe {
        let h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid).ok()?;
        let r = token_elevated(h);
        let _ = CloseHandle(h);
        r
    }
}

/// Store and WinUI apps are drawn inside an ApplicationFrameHost window; their own process owns the
/// CoreWindow child (present once the app has loaded, and while it is not minimized).
pub fn hosted_pid(h: HWND, frame_pid: u32) -> Option<u32> {
    unsafe {
        let mut after: Option<HWND> = None;
        loop {
            let child = FindWindowExW(Some(h), after, windows::core::w!("Windows.UI.Core.CoreWindow"), windows::core::PCWSTR::null()).ok()?;
            if child.is_invalid() {
                return None;
            }
            let mut pid = 0u32;
            GetWindowThreadProcessId(child, Some(&mut pid));
            if pid != 0 && pid != frame_pid {
                return Some(pid);
            }
            after = Some(child);
        }
    }
}

pub fn info(h: HWND) -> WinInfo {
    unsafe {
        let mut pid = 0u32;
        GetWindowThreadProcessId(h, Some(&mut pid));
        let class = class_of(h);
        if class == "ApplicationFrameWindow" {
            if let Some(app) = hosted_pid(h, pid) {
                pid = app;
            }
        }
        WinInfo {
            hwnd: h,
            title: text_of(h),
            class,
            pid,
            process: process_name(pid),
            rect: window_rect(h).unwrap_or_default(),
            minimized: IsIconic(h).as_bool(),
            maximized: IsZoomed(h).as_bool(),
            foreground: GetForegroundWindow() == h,
        }
    }
}

fn listed(h: HWND) -> bool {
    unsafe {
        if !IsWindowVisible(h).as_bool() || GetWindowTextLengthW(h) == 0 {
            return false;
        }
        let mut cloaked = 0u32;
        if DwmGetWindowAttribute(h, DWMWA_CLOAKED, &mut cloaked as *mut _ as *mut c_void, 4).is_ok() && cloaked != 0 {
            return false;
        }
        let ex = GetWindowLongW(h, GWL_EXSTYLE) as u32;
        if ex & WS_EX_TOOLWINDOW.0 != 0 && ex & WS_EX_APPWINDOW.0 == 0 {
            return false;
        }
        let class = class_of(h);
        !matches!(class.as_str(), "Progman" | "WorkerW" | "Shell_TrayWnd" | "Shell_SecondaryTrayWnd")
    }
}

/// Visible top-level windows in Z order (topmost first), dialogs included.
pub fn list() -> Vec<WinInfo> {
    unsafe extern "system" fn each(h: HWND, data: LPARAM) -> BOOL {
        let v = &mut *(data.0 as *mut Vec<HWND>);
        v.push(h);
        true.into()
    }
    let mut all: Vec<HWND> = Vec::new();
    unsafe {
        let _ = EnumWindows(Some(each), LPARAM(&mut all as *mut _ as isize));
    }
    all.into_iter().filter(|h| listed(*h)).map(info).collect()
}

pub fn foreground() -> Option<WinInfo> {
    let h = unsafe { GetForegroundWindow() };
    (!h.is_invalid()).then(|| info(h))
}

static LAUNCHED: std::sync::Mutex<Vec<(usize, Vec<String>)>> = std::sync::Mutex::new(Vec::new());

fn alive(x: usize) -> bool {
    unsafe { IsWindow(Some(HWND(x as *mut c_void))).as_bool() }
}

/// Remember a window OpenSky opened: while it exists, a step that names the app ("메모장", "notepad") means
/// this window and never another window of the same app (the owner's own document, say).
pub fn remember_launched(h: HWND, names: Vec<String>) {
    let mut l = LAUNCHED.lock().unwrap_or_else(|e| e.into_inner());
    l.retain(|(x, _)| *x != h.0 as usize && alive(*x));
    l.push((h.0 as usize, names));
}

fn launched_match(nq: &str) -> Option<WinInfo> {
    let l = LAUNCHED.lock().unwrap_or_else(|e| e.into_inner());
    l.iter().rev().filter(|(x, _)| alive(*x)).find_map(|(x, names)| {
        let w = info(HWND(*x as *mut c_void));
        let hit = names.iter().any(|n| n == nq)
            || norm(&w.title).contains(nq)
            || norm(&w.process) == nq
            || norm(w.process.trim_end_matches(".exe")) == nq;
        hit.then_some(w)
    })
}

/// "0x1A2B" handle, "foreground", "pid:1234", "chrome.exe", or part of the title (case and spaces ignored).
/// A window OpenSky launched in this session wins over other windows of the same app.
pub fn find(query: &str) -> R<WinInfo> {
    let q = query.trim();
    if q.is_empty() || q.eq_ignore_ascii_case("foreground") || q.eq_ignore_ascii_case("active") {
        return foreground().or_err("no foreground window");
    }
    if let Some(hex) = q.strip_prefix("0x").or_else(|| q.strip_prefix("0X")) {
        let v = usize::from_str_radix(hex, 16).or_err("window handle")?;
        let h = HWND(v as *mut c_void);
        if unsafe { IsWindow(Some(h)).as_bool() } {
            return Ok(info(h));
        }
        return Err(format!("window {q} no longer exists"));
    }
    let windows = list();
    if let Some(pid) = q.strip_prefix("pid:").and_then(|p| p.trim().parse::<u32>().ok()) {
        return windows.into_iter().find(|w| w.pid == pid).or_err(&format!("no window for process {pid}"));
    }
    let nq = norm(q);
    if let Some(w) = launched_match(&nq) {
        return Ok(w);
    }
    let by_process = windows.iter().find(|w| norm(&w.process) == nq || norm(w.process.trim_end_matches(".exe")) == nq);
    if let Some(w) = by_process {
        return Ok(w.clone());
    }
    let exact = windows.iter().find(|w| norm(&w.title) == nq);
    let part = windows.iter().find(|w| norm(&w.title).contains(&nq));
    exact.or(part).cloned().ok_or_else(|| {
        let titles: Vec<String> = windows.iter().take(12).map(|w| format!("'{}'", w.title)).collect();
        format!("no window matches '{q}'. Open windows: {}", titles.join(", "))
    })
}

/// True when a click at x,y reaches window `h` (or a popup it owns) rather than a window lying over it.
pub fn reaches(h: HWND, x: i32, y: i32) -> bool {
    unsafe {
        let at = WindowFromPoint(POINT { x, y });
        if at.is_invalid() {
            return false;
        }
        let root = GetAncestor(at, GA_ROOT);
        root == h || GetAncestor(at, GA_ROOTOWNER) == GetAncestor(h, GA_ROOTOWNER)
    }
}

/// Make a click at x,y land on `h`: when another window lies over that point, bring `h` to the front first;
/// if it still cannot be reached, say which window is in the way instead of clicking the wrong program.
pub fn ensure_reaches(h: HWND, x: i32, y: i32) -> R<()> {
    if reaches(h, x, y) {
        return Ok(());
    }
    let _ = focus(h);
    for _ in 0..10 {
        if reaches(h, x, y) {
            return Ok(());
        }
        sleep_ms(20);
    }
    let over = unsafe { WindowFromPoint(POINT { x, y }) };
    let other = if over.is_invalid() { "nothing clickable".to_string() } else {
        let o = info(unsafe { GetAncestor(over, GA_ROOT) });
        format!("'{}' ({})", o.title, o.process)
    };
    Err(format!("{other} lies over {x},{y}, so the click would miss '{}'; it stayed in front even after focusing the target", info(h).title))
}

pub fn focus(h: HWND) -> R<()> {
    unsafe {
        if IsIconic(h).as_bool() {
            let _ = ShowWindow(h, SW_RESTORE);
        }
        if GetForegroundWindow() == h {
            return Ok(());
        }
        let me = GetCurrentThreadId();
        let fg = GetForegroundWindow();
        let fg_thread = GetWindowThreadProcessId(fg, None);
        let target_thread = GetWindowThreadProcessId(h, None);
        let a1 = fg_thread != 0 && fg_thread != me && AttachThreadInput(me, fg_thread, true).as_bool();
        let a2 = target_thread != me && target_thread != fg_thread && AttachThreadInput(me, target_thread, true).as_bool();
        let _ = BringWindowToTop(h);
        let _ = SetForegroundWindow(h);
        if a1 {
            let _ = AttachThreadInput(me, fg_thread, false);
        }
        if a2 {
            let _ = AttachThreadInput(me, target_thread, false);
        }
        for _ in 0..15 {
            if GetForegroundWindow() == h {
                return Ok(());
            }
            sleep_ms(15);
        }
        // Foreground lock: a released Alt key lets the system hand over the foreground.
        let alt = |up: bool| INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT { wVk: VK_MENU, wScan: 0, dwFlags: if up { KEYEVENTF_KEYUP } else { KEYBD_EVENT_FLAGS(0) }, time: 0, dwExtraInfo: 0x4F53_4B59 },
            },
        };
        SendInput(&[alt(false), alt(true)], std::mem::size_of::<INPUT>() as i32);
        let _ = SetForegroundWindow(h);
        for _ in 0..10 {
            if GetForegroundWindow() == h {
                return Ok(());
            }
            sleep_ms(20);
        }
        SwitchToThisWindow(h, true);
        sleep_ms(120);
        if GetForegroundWindow() == h {
            return Ok(());
        }
    }
    Err("Windows refused to bring the window to the front".into())
}

/// close | minimize | maximize | restore | move (x, y, w, h; omitted size keeps it) | topmost | notopmost
pub fn window_op(h: HWND, op: &str, x: Option<i32>, y: Option<i32>, w: Option<i32>, hgt: Option<i32>) -> R<()> {
    unsafe {
        match op.to_ascii_lowercase().as_str() {
            "close" => PostMessageW(Some(h), WM_CLOSE, WPARAM(0), LPARAM(0)).or_err("close")?,
            "minimize" | "min" => {
                let _ = ShowWindow(h, SW_MINIMIZE);
            }
            "maximize" | "max" => {
                let _ = ShowWindow(h, SW_MAXIMIZE);
            }
            "restore" => {
                let _ = ShowWindow(h, SW_RESTORE);
            }
            "focus" | "activate" => focus(h)?,
            "move" | "resize" => {
                if IsZoomed(h).as_bool() || IsIconic(h).as_bool() {
                    let _ = ShowWindow(h, SW_RESTORE);
                }
                let cur = window_rect(h)?;
                let mut flags = SWP_NOZORDER | SWP_NOACTIVATE;
                if w.is_none() && hgt.is_none() {
                    flags |= SWP_NOSIZE;
                }
                SetWindowPos(h, None, x.unwrap_or(cur.x), y.unwrap_or(cur.y), w.unwrap_or(cur.w), hgt.unwrap_or(cur.h), flags).or_err("move window")?;
            }
            "topmost" => SetWindowPos(h, Some(HWND_TOPMOST), 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE).or_err("topmost")?,
            "notopmost" => SetWindowPos(h, Some(HWND_NOTOPMOST), 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE).or_err("notopmost")?,
            other => return Err(format!("unknown window action '{other}' (focus, close, minimize, maximize, restore, move, topmost, notopmost)")),
        }
    }
    Ok(())
}

/// Milliseconds since the last keyboard or mouse input on this session (anyone's).
pub fn idle_ms() -> u64 {
    use windows::Win32::System::SystemInformation::GetTickCount;
    use windows::Win32::UI::Input::KeyboardAndMouse::{GetLastInputInfo, LASTINPUTINFO};
    let mut li = LASTINPUTINFO { cbSize: std::mem::size_of::<LASTINPUTINFO>() as u32, dwTime: 0 };
    unsafe {
        if !GetLastInputInfo(&mut li).as_bool() {
            return 0;
        }
        GetTickCount().wrapping_sub(li.dwTime) as u64
    }
}

/// Wait (up to `max_ms`) until nobody has touched the mouse or keyboard for `want_ms`; true when that happened.
pub fn wait_idle(want_ms: u64, max_ms: u64) -> bool {
    let start = std::time::Instant::now();
    loop {
        if idle_ms() >= want_ms {
            return true;
        }
        if start.elapsed().as_millis() as u64 >= max_ms {
            return false;
        }
        crate::util::sleep_ms(100);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use windows::core::w;

    #[test]
    fn a_launched_window_wins_over_same_named_windows() {
        // A hidden top-level window stands in for the window `launch` opened; `list()` skips hidden windows,
        // so only the launch registry can resolve the app name to it.
        let h = unsafe {
            CreateWindowExW(WINDOW_EX_STYLE(0), w!("STATIC"), w!("osky-registry-probe 제목 없음"), WS_OVERLAPPED, 0, 0, 10, 10, None, None, None, None)
        }
        .expect("test window");
        remember_launched(h, vec![norm("osky-probe-app")]);
        assert_eq!(find("osky-probe-app").map(|w| w.hwnd).ok(), Some(h));
        assert_eq!(find("osky-registry-probe").map(|w| w.hwnd).ok(), Some(h));
        unsafe {
            let _ = DestroyWindow(h);
        }
        // once it is gone the name no longer resolves to it
        assert!(find("osky-probe-app").map(|w| w.hwnd != h).unwrap_or(true));
    }
}
