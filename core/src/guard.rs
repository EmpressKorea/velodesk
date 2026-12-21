//! Takeover guard: low-level mouse and keyboard hooks watch for input that did not come from SendInput.
//! The moment the owner really moves the mouse, presses a button, scrolls or presses a key, the batch stops.
//! Only real presses count: toggle states (Hangul/IME mode, Caps Lock) are never mistaken for typing, and the
//! release of a key or button pressed before the batch (the Enter that started the command) is not a takeover.
//! A physical move is measured as the hook point minus the cursor position while the hook runs: Windows calls
//! low-level hooks before it applies the move, so that difference is the move itself, however the cursor got
//! where it is (OpenSky's SetCursorPos correction raises no hook event at all; other programs move it too).
use crate::util::*;
use std::sync::atomic::{AtomicBool, AtomicI32, AtomicU32, Ordering};
use std::sync::Mutex;
use windows::Win32::Foundation::*;
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::System::Threading::GetCurrentThreadId;
use windows::Win32::UI::WindowsAndMessaging::*;

static TAKEN: AtomicBool = AtomicBool::new(false);
static WHAT: AtomicU32 = AtomicU32::new(0); // 1 mouse move, 2 mouse button/wheel, 3 key
// Where the takeover was seen, for the pause message and the audit.
static HIT_X: AtomicI32 = AtomicI32::new(0);
static HIT_Y: AtomicI32 = AtomicI32::new(0);
// what a pointer takeover was made of, for the pause message: real moves in the burst, net px, where the burst began
static HIT_N: AtomicU32 = AtomicU32::new(0);
static HIT_D: AtomicI32 = AtomicI32::new(0);
static FROM_X: AtomicI32 = AtomicI32::new(0);
static FROM_Y: AtomicI32 = AtomicI32::new(0);
static HIT_VK: AtomicU32 = AtomicU32::new(0);
static WATCH: Mutex<MouseWatch> = Mutex::new(MouseWatch::new());

/// Net physical pointer travel (px) within one burst that counts as the owner taking the mouse
/// (the same idea as the Windows drag rectangle SM_CXDRAG/SM_CYDRAG: small motion is not intent).
pub const MOVE_SLACK: i32 = 8;
/// A pause this long (ms) between physical moves starts a new burst, so a resting hand's tremble never adds up.
pub const QUIET_MS: i32 = 400;

const INJECTED_MOUSE: u32 = 0x3; // LLMHF_INJECTED | LLMHF_LOWER_IL_INJECTED
const INJECTED_KEY: u32 = 0x12; // LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED

/// Follows the physical pointer moves of one batch and decides when real hands moved it.
pub struct MouseWatch {
    burst: (i32, i32),      // net physical travel in the current burst
    last_phys: Option<u32>, // hook time of the previous physical move
    events: u32,            // physical moves in the current burst
    from: (i32, i32),       // where the cursor was when the burst began
}

impl MouseWatch {
    pub const fn new() -> MouseWatch {
        MouseWatch { burst: (0, 0), last_phys: None, events: 0, from: (0, 0) }
    }

    pub fn reset(&mut self) {
        *self = MouseWatch::new();
    }

    /// One hook event; `cursor` is where the cursor is while the hook runs (before Windows applies this move).
    /// True when it was the owner's hand.
    pub fn feed(&mut self, flags: u32, msg: u32, x: i32, y: i32, t: u32, cursor: (i32, i32)) -> bool {
        let injected = flags & INJECTED_MOUSE != 0;
        if msg != WM_MOUSEMOVE {
            // a real press or wheel turn counts at once; a release only ends a press made before the batch
            return !injected
                && matches!(msg, WM_LBUTTONDOWN | WM_RBUTTONDOWN | WM_MBUTTONDOWN | WM_XBUTTONDOWN | WM_MOUSEWHEEL | WM_MOUSEHWHEEL);
        }
        if injected {
            return false; // SendInput: our own move (or another tool's), never the owner's hand
        }
        let (dx, dy) = (x - cursor.0, y - cursor.1);
        let fresh = self.last_phys.map_or(true, |p| (t.wrapping_sub(p) as i32) > QUIET_MS);
        self.last_phys = Some(t);
        if fresh {
            self.events = 0;
            self.from = cursor;
        }
        self.events += 1;
        self.burst = if fresh { (dx, dy) } else { (self.burst.0 + dx, self.burst.1 + dy) };
        self.burst.0.abs() + self.burst.1.abs() > MOVE_SLACK
    }

    /// (physical moves in the burst, net px, where the burst began): shown with a pointer takeover.
    pub fn burst(&self) -> (u32, i32, (i32, i32)) {
        (self.events, self.burst.0.abs() + self.burst.1.abs(), self.from)
    }
}

fn watch() -> std::sync::MutexGuard<'static, MouseWatch> {
    WATCH.lock().unwrap_or_else(|e| e.into_inner())
}

/// A real key press (not injected, not a release) is the owner typing.
pub fn physical_key(flags: u32, msg: u32) -> bool {
    flags & INJECTED_KEY == 0 && (msg == WM_KEYDOWN || msg == WM_SYSKEYDOWN)
}

unsafe extern "system" fn mouse_proc(code: i32, w: WPARAM, l: LPARAM) -> LRESULT {
    if code >= 0 && !TAKEN.load(Ordering::Relaxed) {
        let info = &*(l.0 as *const MSLLHOOKSTRUCT);
        let msg = w.0 as u32;
        let mut now = POINT::default();
        let cursor = if GetCursorPos(&mut now).is_ok() { (now.x, now.y) } else { (info.pt.x, info.pt.y) };
        let mut w = watch();
        if w.feed(info.flags, msg, info.pt.x, info.pt.y, info.time, cursor) {
            let (n, d, from) = w.burst();
            HIT_N.store(n, Ordering::SeqCst);
            HIT_D.store(d, Ordering::SeqCst);
            FROM_X.store(from.0, Ordering::SeqCst);
            FROM_Y.store(from.1, Ordering::SeqCst);
            HIT_X.store(info.pt.x, Ordering::SeqCst);
            HIT_Y.store(info.pt.y, Ordering::SeqCst);
            TAKEN.store(true, Ordering::SeqCst);
            WHAT.store(if msg == WM_MOUSEMOVE { 1 } else { 2 }, Ordering::SeqCst);
        }
    }
    CallNextHookEx(None, code, w, l)
}

unsafe extern "system" fn key_proc(code: i32, w: WPARAM, l: LPARAM) -> LRESULT {
    if code >= 0 && !TAKEN.load(Ordering::Relaxed) {
        let info = &*(l.0 as *const KBDLLHOOKSTRUCT);
        if physical_key(info.flags.0, w.0 as u32) {
            HIT_VK.store(info.vkCode, Ordering::SeqCst);
            TAKEN.store(true, Ordering::SeqCst);
            WHAT.store(3, Ordering::SeqCst);
        }
    }
    CallNextHookEx(None, code, w, l)
}

pub struct Guard {
    tid: u32,
    join: Option<std::thread::JoinHandle<()>>,
}

impl Guard {
    pub fn start() -> Guard {
        TAKEN.store(false, Ordering::SeqCst);
        WHAT.store(0, Ordering::SeqCst);
        watch().reset();
        if std::env::var("OPENSKY_GUARD").map(|v| v == "0").unwrap_or(false) {
            return Guard { tid: 0, join: None };
        }
        let (tx, rx) = std::sync::mpsc::channel();
        let join = std::thread::spawn(move || unsafe {
            let module = GetModuleHandleW(None).ok().map(|m| HINSTANCE(m.0));
            let mh = SetWindowsHookExW(WH_MOUSE_LL, Some(mouse_proc), module, 0).ok();
            let kh = SetWindowsHookExW(WH_KEYBOARD_LL, Some(key_proc), module, 0).ok();
            let mut msg = MSG::default();
            let _ = PeekMessageW(&mut msg, None, 0, 0, PM_NOREMOVE);
            let _ = tx.send(GetCurrentThreadId());
            while GetMessageW(&mut msg, None, 0, 0).as_bool() {
                let _ = TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }
            if let Some(h) = mh {
                let _ = UnhookWindowsHookEx(h);
            }
            if let Some(h) = kh {
                let _ = UnhookWindowsHookEx(h);
            }
        });
        let tid = rx.recv_timeout(std::time::Duration::from_secs(2)).unwrap_or(0);
        Guard { tid, join: Some(join) }
    }

    /// Err with the standard pause message once the owner has taken control.
    pub fn check(&self) -> R<()> {
        if TAKEN.load(Ordering::SeqCst) {
            let (x, y) = (HIT_X.load(Ordering::SeqCst), HIT_Y.load(Ordering::SeqCst));
            let what = match WHAT.load(Ordering::SeqCst) {
                1 => format!(
                    "moved the mouse to {x},{y}: {} real move(s), {} px from {},{}",
                    HIT_N.load(Ordering::SeqCst),
                    HIT_D.load(Ordering::SeqCst),
                    FROM_X.load(Ordering::SeqCst),
                    FROM_Y.load(Ordering::SeqCst)
                ),
                2 => format!("clicked or scrolled at {x},{y}"),
                _ => format!("pressed key 0x{:02X}", HIT_VK.load(Ordering::SeqCst)),
            };
            return Err(format!("Paused · You took control (the owner {what}). Wait, take a new screenshot, then continue."));
        }
        Ok(())
    }

    /// Sleep in small slices so a takeover stops a long wait at once.
    pub fn wait(&self, ms: u64) -> R<()> {
        let end = std::time::Instant::now() + std::time::Duration::from_millis(ms);
        while std::time::Instant::now() < end {
            self.check()?;
            sleep_ms(ms.min(20));
        }
        self.check()
    }
}

impl Drop for Guard {
    fn drop(&mut self) {
        if self.tid != 0 {
            unsafe {
                let _ = PostThreadMessageW(self.tid, WM_QUIT, WPARAM(0), LPARAM(0));
            }
        }
        if let Some(j) = self.join.take() {
            let _ = j.join();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_real_presses_count() {
        // injected keys never count; a real press counts, including the Hangul key itself; a release does not
        assert!(!physical_key(0x10, WM_KEYDOWN));
        assert!(!physical_key(0x02, WM_KEYDOWN));
        assert!(physical_key(0, WM_KEYDOWN));
        assert!(physical_key(0, WM_SYSKEYDOWN));
        assert!(!physical_key(0, WM_KEYUP));
        let mut w = MouseWatch::new();
        assert!(!w.feed(1, WM_LBUTTONDOWN, 0, 0, 0, (0, 0)));
        assert!(w.feed(0, WM_LBUTTONDOWN, 0, 0, 0, (0, 0)));
        assert!(!w.feed(0, WM_LBUTTONUP, 0, 0, 0, (0, 0)));
        assert!(w.feed(0, WM_MOUSEWHEEL, 0, 0, 0, (0, 0)));
    }

    #[test]
    fn tremble_after_a_silent_cursor_jump_is_not_a_takeover() {
        // The 2026-12-20 false pauses: OpenSky's SetCursorPos fallback moved the cursor from 100,100 to our drag
        // point 567,460 without any hook event; a 1 px tremble there was reported as "moved the mouse to 567,460".
        let mut w = MouseWatch::new();
        assert!(!w.feed(0, WM_MOUSEMOVE, 101, 100, 0, (100, 100))); // tremble before we move
        assert!(!w.feed(0, WM_MOUSEMOVE, 568, 460, 120, (567, 460))); // after the silent jump: +1 px
        assert!(!w.feed(0, WM_MOUSEMOVE, 567, 461, 140, (568, 460))); // and back
        assert!(!w.feed(1, WM_MOUSEMOVE, 600, 476, 150, (567, 461))); // our next injected step: never counts
        // a real hand move of more than 8 px within one burst counts
        assert!(w.feed(0, WM_MOUSEMOVE, 612, 482, 160, (600, 476)));
    }

    #[test]
    fn slow_real_moves_add_up_and_pauses_reset() {
        let mut w = MouseWatch::new();
        // 1 px every 8 ms (a slow, deliberate move) adds up past the slack
        let hits: Vec<bool> = (1..=10).map(|i| w.feed(0, WM_MOUSEMOVE, 500 + i, 500, i as u32 * 8, (499 + i, 500))).collect();
        assert!(!hits[7] && hits[8]);
        // the same 1 px steps with long pauses between them never add up, nor does a back-and-forth tremble
        let mut w = MouseWatch::new();
        assert!((1..=20).all(|i| !w.feed(0, WM_MOUSEMOVE, 500 + i, 500, i as u32 * 500, (499 + i, 500))));
        let mut w = MouseWatch::new();
        assert!((0..40).all(|i| {
            let (from, to) = if i % 2 == 0 { (500, 502) } else { (502, 500) };
            !w.feed(0, WM_MOUSEMOVE, to, 300, i as u32 * 10, (from, 300))
        }));
    }

    #[test]
    fn a_pointer_takeover_says_what_it_was_made_of() {
        let mut w = MouseWatch::new();
        // three real 4 px moves within one burst, starting at 100,100: the third passes 8 px
        assert!(!w.feed(0, WM_MOUSEMOVE, 104, 100, 1000, (100, 100)));
        assert!(!w.feed(0, WM_MOUSEMOVE, 108, 100, 1010, (104, 100)));
        assert!(w.feed(0, WM_MOUSEMOVE, 112, 100, 1020, (108, 100)));
        assert_eq!(w.burst(), (3, 12, (100, 100)));
    }
}
