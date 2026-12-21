//! Mouse and keyboard through SendInput. Every injected event carries the injected flag, which is how the
//! takeover guard tells them apart from the owner's own hands. Keys and buttons we hold are tracked and
//! always released when a batch ends or stops.
use crate::capture::virtual_screen;
use crate::util::*;
use std::sync::Mutex;
use windows::Win32::Foundation::POINT;
use windows::Win32::UI::Input::KeyboardAndMouse::*;
use windows::Win32::UI::WindowsAndMessaging::{GetCursorPos, SetCursorPos};

const MARK: usize = 0x4F53_4B59; // "OSKY" in dwExtraInfo
static HELD_KEYS: Mutex<Vec<u16>> = Mutex::new(Vec::new());
static HELD_SCANCODES: Mutex<Vec<u16>> = Mutex::new(Vec::new());
static HELD_BUTTONS: Mutex<Vec<Button>> = Mutex::new(Vec::new());

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Button {
    Left,
    Right,
    Middle,
}

impl Button {
    pub fn parse(s: &str) -> R<Button> {
        match s.to_ascii_lowercase().as_str() {
            "" | "left" | "l" => Ok(Button::Left),
            "right" | "r" => Ok(Button::Right),
            "middle" | "m" | "wheel" => Ok(Button::Middle),
            other => Err(format!("unknown mouse button '{other}' (left, right, middle)")),
        }
    }
    fn flags(self, up: bool) -> MOUSE_EVENT_FLAGS {
        match (self, up) {
            (Button::Left, false) => MOUSEEVENTF_LEFTDOWN,
            (Button::Left, true) => MOUSEEVENTF_LEFTUP,
            (Button::Right, false) => MOUSEEVENTF_RIGHTDOWN,
            (Button::Right, true) => MOUSEEVENTF_RIGHTUP,
            (Button::Middle, false) => MOUSEEVENTF_MIDDLEDOWN,
            (Button::Middle, true) => MOUSEEVENTF_MIDDLEUP,
        }
    }
}

fn send(inputs: &[INPUT]) -> R<()> {
    if inputs.is_empty() {
        return Ok(());
    }
    let n = unsafe { SendInput(inputs, std::mem::size_of::<INPUT>() as i32) };
    if n as usize != inputs.len() {
        return Err(format!(
            "Windows accepted {n} of {} input events: the secure desktop (UAC, lock screen) or a window running as administrator is blocking input",
            inputs.len()
        ));
    }
    Ok(())
}

fn mouse_input(dx: i32, dy: i32, data: i32, flags: MOUSE_EVENT_FLAGS) -> INPUT {
    INPUT {
        r#type: INPUT_MOUSE,
        Anonymous: INPUT_0 { mi: MOUSEINPUT { dx, dy, mouseData: data as _, dwFlags: flags, time: 0, dwExtraInfo: MARK } },
    }
}

/// Screen pixel -> 0..65535 over the whole virtual desktop.
pub fn normalize(x: i32, y: i32) -> (i32, i32) {
    let v = virtual_screen();
    let nx = ((x - v.x) as f64 * 65535.0 / (v.w - 1).max(1) as f64).round().clamp(0.0, 65535.0) as i32;
    let ny = ((y - v.y) as f64 * 65535.0 / (v.h - 1).max(1) as f64).round().clamp(0.0, 65535.0) as i32;
    (nx, ny)
}

pub fn cursor() -> (i32, i32) {
    let mut p = POINT::default();
    unsafe {
        let _ = GetCursorPos(&mut p);
    }
    (p.x, p.y)
}

pub fn move_to(x: i32, y: i32) -> R<()> {
    let (nx, ny) = normalize(x, y);
    send(&[mouse_input(nx, ny, 0, MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK)])?;
    // SendInput is queued to the raw input thread: give it a moment before deciding it missed.
    for _ in 0..30 {
        let (cx, cy) = cursor();
        if (cx - x).abs() <= 1 && (cy - y).abs() <= 1 {
            return Ok(());
        }
        sleep_ms(1);
    }
    // The raw input thread is busy: put the cursor there directly. SetCursorPos raises no low-level hook event,
    // and the takeover guard measures every physical move from the cursor's real position, so this never looks
    // like the owner's hand.
    unsafe {
        let _ = SetCursorPos(x, y);
    }
    Ok(())
}

/// Glide in small steps so drag targets and hover effects see the motion.
pub fn glide_to(x: i32, y: i32, ms: u64, check: &dyn Fn() -> R<()>) -> R<()> {
    let (sx, sy) = cursor();
    let steps = ((ms / 16).max(4)) as i32;
    for i in 1..=steps {
        check()?;
        let t = i as f64 / steps as f64;
        let e = t * t * (3.0 - 2.0 * t); // smoothstep
        move_to(sx + ((x - sx) as f64 * e).round() as i32, sy + ((y - sy) as f64 * e).round() as i32)?;
        sleep_ms(ms / steps as u64);
    }
    Ok(())
}

/// True relative mouse delta movement (MOUSEEVENTF_MOVE without ABSOLUTE) for 3D FPS/TPS
/// camera rotation and smooth aiming inside games that lock the cursor.
pub fn move_rel(dx: i32, dy: i32, steps: u32, step_ms: u64, check: &dyn Fn() -> R<()>) -> R<()> {
    let n = steps.clamp(1, 120) as i32;
    let mut sent_x = 0i32;
    let mut sent_y = 0i32;
    for i in 1..=n {
        check()?;
        let target_x = (dx as i64 * i as i64 / n as i64) as i32;
        let target_y = (dy as i64 * i as i64 / n as i64) as i32;
        let step_dx = target_x - sent_x;
        let step_dy = target_y - sent_y;
        if step_dx != 0 || step_dy != 0 {
            send(&[mouse_input(step_dx, step_dy, 0, MOUSEEVENTF_MOVE)])?;
            sent_x = target_x;
            sent_y = target_y;
        }
        if step_ms > 0 && i < n {
            sleep_ms(step_ms.min(50));
        }
    }
    Ok(())
}

pub fn button(b: Button, up: bool) -> R<()> {
    send(&[mouse_input(0, 0, 0, b.flags(up))])?;
    let mut held = HELD_BUTTONS.lock().unwrap();
    if up {
        held.retain(|h| *h != b);
    } else if !held.contains(&b) {
        held.push(b);
    }
    Ok(())
}

pub fn click(b: Button, count: u32, hold_ms: u64) -> R<()> {
    for i in 0..count.max(1) {
        if i > 0 {
            sleep_ms(45);
        }
        button(b, false)?;
        if hold_ms > 0 {
            sleep_ms(hold_ms);
        }
        button(b, true)?;
    }
    Ok(())
}

/// Positive dy scrolls down (content moves up), positive dx scrolls right; units are wheel notches.
pub fn scroll(dy: i32, dx: i32) -> R<()> {
    for _ in 0..dy.unsigned_abs() {
        send(&[mouse_input(0, 0, if dy > 0 { -120 } else { 120 }, MOUSEEVENTF_WHEEL)])?;
        sleep_ms(12);
    }
    for _ in 0..dx.unsigned_abs() {
        send(&[mouse_input(0, 0, if dx > 0 { 120 } else { -120 }, MOUSEEVENTF_HWHEEL)])?;
        sleep_ms(12);
    }
    Ok(())
}

fn extended(vk: u16) -> bool {
    matches!(vk, 0x21..=0x28 | 0x2C | 0x2D | 0x2E | 0x5B | 0x5C | 0x5D | 0x6F | 0x90 | 0xA3 | 0xA5)
}

fn key_input(vk: u16, up: bool) -> INPUT {
    let scan = unsafe { MapVirtualKeyW(vk as u32, MAPVK_VK_TO_VSC) } as u16;
    let mut flags = if up { KEYEVENTF_KEYUP } else { KEYBD_EVENT_FLAGS(0) };
    if extended(vk) {
        flags |= KEYEVENTF_EXTENDEDKEY;
    }
    INPUT {
        r#type: INPUT_KEYBOARD,
        Anonymous: INPUT_0 { ki: KEYBDINPUT { wVk: VIRTUAL_KEY(vk), wScan: scan, dwFlags: flags, time: 0, dwExtraInfo: MARK } },
    }
}

/// Hardware scan-code keyboard event (KEYEVENTF_SCANCODE) required by DirectInput / DirectX / 3D games.
pub fn key_scancode_input(vk: u16, up: bool) -> INPUT {
    let scan = unsafe { MapVirtualKeyW(vk as u32, MAPVK_VK_TO_VSC) } as u16;
    let mut flags = KEYEVENTF_SCANCODE;
    if up {
        flags |= KEYEVENTF_KEYUP;
    }
    if extended(vk) {
        flags |= KEYEVENTF_EXTENDEDKEY;
    }
    INPUT {
        r#type: INPUT_KEYBOARD,
        Anonymous: INPUT_0 { ki: KEYBDINPUT { wVk: VIRTUAL_KEY(0), wScan: scan, dwFlags: flags, time: 0, dwExtraInfo: MARK } },
    }
}

fn unicode_input(unit: u16, up: bool) -> INPUT {
    let flags = if up { KEYEVENTF_UNICODE | KEYEVENTF_KEYUP } else { KEYEVENTF_UNICODE };
    INPUT {
        r#type: INPUT_KEYBOARD,
        Anonymous: INPUT_0 { ki: KEYBDINPUT { wVk: VIRTUAL_KEY(0), wScan: unit, dwFlags: flags, time: 0, dwExtraInfo: MARK } },
    }
}

/// One key name -> (virtual key, needs shift). Names are case-insensitive; single characters use the
/// current keyboard layout.
pub fn vk_of(name: &str) -> R<(u16, bool)> {
    let n = name.trim().to_lowercase();
    let vk: u16 = match n.as_str() {
        "ctrl" | "control" | "ctl" => 0x11,
        "shift" => 0x10,
        "alt" | "menu" | "option" => 0x12,
        "win" | "windows" | "meta" | "cmd" | "super" | "lwin" => 0x5B,
        "rwin" => 0x5C,
        "lctrl" => 0xA2,
        "rctrl" => 0xA3,
        "lshift" => 0xA0,
        "rshift" => 0xA1,
        "lalt" => 0xA4,
        "ralt" | "altgr" => 0xA5,
        "enter" | "return" => 0x0D,
        "tab" => 0x09,
        "esc" | "escape" => 0x1B,
        "space" | "spacebar" => 0x20,
        "backspace" | "back" | "bksp" => 0x08,
        "delete" | "del" => 0x2E,
        "insert" | "ins" => 0x2D,
        "home" => 0x24,
        "end" => 0x23,
        "pageup" | "pgup" | "prior" => 0x21,
        "pagedown" | "pgdn" | "next" => 0x22,
        "up" | "arrowup" => 0x26,
        "down" | "arrowdown" => 0x28,
        "left" | "arrowleft" => 0x25,
        "right" | "arrowright" => 0x27,
        "capslock" | "caps" => 0x14,
        "numlock" => 0x90,
        "scrolllock" => 0x91,
        "printscreen" | "prtsc" | "print" | "snapshot" => 0x2C,
        "pause" | "break" => 0x13,
        "apps" | "contextmenu" | "context" => 0x5D,
        "hangul" | "hanguel" | "한영" | "kana" => 0x15,
        "hanja" | "한자" | "kanji" => 0x19,
        "volumeup" => 0xAF,
        "volumedown" => 0xAE,
        "volumemute" | "mute" => 0xAD,
        "playpause" | "mediaplaypause" => 0xB3,
        "mediastop" => 0xB2,
        "medianext" | "nexttrack" => 0xB0,
        "mediaprev" | "prevtrack" => 0xB1,
        "browserback" => 0xA6,
        "browserforward" => 0xA7,
        "browserrefresh" => 0xA8,
        "multiply" => 0x6A,
        "add" => 0x6B,
        "subtract" => 0x6D,
        "decimal" => 0x6E,
        "divide" => 0x6F,
        "plus" => return vk_char('+'),
        "minus" => return vk_char('-'),
        _ => {
            if let Some(f) = n.strip_prefix('f').and_then(|d| d.parse::<u16>().ok()).filter(|f| (1..=24).contains(f)) {
                0x70 + f - 1
            } else if let Some(d) = n.strip_prefix("num").and_then(|d| d.parse::<u16>().ok()).filter(|d| *d <= 9) {
                0x60 + d
            } else {
                let mut chars = name.trim().chars();
                match (chars.next(), chars.next()) {
                    (Some(c), None) => return vk_char(c),
                    _ => return Err(format!("unknown key '{name}'")),
                }
            }
        }
    };
    Ok((vk, false))
}

fn vk_char(c: char) -> R<(u16, bool)> {
    if c.is_ascii_alphabetic() {
        return Ok((c.to_ascii_uppercase() as u16, false));
    }
    if c.is_ascii_digit() {
        return Ok((c as u16, false));
    }
    let mut buf = [0u16; 2];
    let units = c.encode_utf16(&mut buf);
    if units.len() != 1 {
        return Err(format!("key '{c}' cannot be pressed; type it instead"));
    }
    let r = unsafe { VkKeyScanW(units[0]) };
    if r == -1 {
        return Err(format!("key '{c}' is not on the current keyboard layout; type it instead"));
    }
    Ok(((r as u16) & 0xFF, (r as u16 >> 8) & 1 == 1))
}

/// "ctrl+shift+s" -> [ctrl, shift, s]; "ctrl++" -> [ctrl, +].
pub fn parse_chord(chord: &str) -> R<Vec<u16>> {
    let c = chord.trim();
    if c.is_empty() {
        return Err("empty key chord".into());
    }
    let mut parts: Vec<String> = Vec::new();
    if c == "+" {
        parts.push("+".into());
    } else if let Some(head) = c.strip_suffix("++") {
        parts.extend(head.split('+').map(str::to_string));
        parts.push("+".into());
    } else {
        parts.extend(c.split('+').map(str::to_string));
    }
    let mut keys = Vec::new();
    for p in parts.iter().filter(|p| !p.trim().is_empty()) {
        let (vk, shift) = vk_of(p)?;
        if shift && !keys.contains(&0x10) {
            keys.push(0x10);
        }
        keys.push(vk);
    }
    Ok(keys)
}

/// Keys separated by spaces are pressed one chord after another: "ctrl+k ctrl+s".
pub fn parse_keys(keys: &str) -> R<Vec<Vec<u16>>> {
    keys.split_whitespace().map(parse_chord).collect()
}

pub fn key(vk: u16, up: bool) -> R<()> {
    send(&[key_input(vk, up)])?;
    let mut held = HELD_KEYS.lock().unwrap();
    if up {
        held.retain(|k| *k != vk);
    } else if !held.contains(&vk) {
        held.push(vk);
    }
    Ok(())
}

pub fn key_scancode(vk: u16, up: bool) -> R<()> {
    send(&[key_scancode_input(vk, up)])?;
    let mut held = HELD_SCANCODES.lock().unwrap();
    if up {
        held.retain(|k| *k != vk);
    } else if !held.contains(&vk) {
        held.push(vk);
    }
    Ok(())
}

/// Hold one or more game keys simultaneously (e.g. W+Shift+Space) for `hold_ms`, checking owner takeover
/// every 15 ms and always releasing every held key cleanly even if interrupted.
pub fn hold_keys(keys: &[u16], hold_ms: u64, scancode: bool, check: &dyn Fn() -> R<()>) -> R<()> {
    if keys.is_empty() {
        return Ok(());
    }
    for &k in keys {
        if scancode {
            key_scancode(k, false)?;
        } else {
            key(k, false)?;
        }
    }
    let started = std::time::Instant::now();
    let target = hold_ms.clamp(15, 10_000);
    let mut err: Option<String> = None;
    while (started.elapsed().as_millis() as u64) < target {
        if let Err(e) = check() {
            err = Some(e);
            break;
        }
        let rem = target.saturating_sub(started.elapsed().as_millis() as u64);
        sleep_ms(rem.min(15));
    }
    for &k in keys.iter().rev() {
        let _ = if scancode { key_scancode(k, true) } else { key(k, true) };
    }
    if let Some(e) = err {
        return Err(e);
    }
    Ok(())
}

pub fn press_chord(keys: &[u16]) -> R<()> {
    let mut inputs: Vec<INPUT> = keys.iter().map(|&k| key_input(k, false)).collect();
    inputs.extend(keys.iter().rev().map(|&k| key_input(k, true)));
    send(&inputs)
}

/// Unicode typing: any language, emoji included, independent of the keyboard layout and the IME mode.
pub fn type_text(text: &str, per_char_ms: u64, check: &dyn Fn() -> R<()>) -> R<()> {
    let mut batch: Vec<INPUT> = Vec::new();
    let flush = |batch: &mut Vec<INPUT>| -> R<()> {
        send(batch)?;
        batch.clear();
        Ok(())
    };
    for (i, ch) in text.chars().enumerate() {
        match ch {
            '\r' => continue,
            '\n' => {
                batch.push(key_input(0x0D, false));
                batch.push(key_input(0x0D, true));
            }
            '\t' => {
                batch.push(key_input(0x09, false));
                batch.push(key_input(0x09, true));
            }
            _ => {
                let mut buf = [0u16; 2];
                for &u in ch.encode_utf16(&mut buf).iter() {
                    batch.push(unicode_input(u, false));
                    batch.push(unicode_input(u, true));
                }
            }
        }
        if per_char_ms > 0 {
            flush(&mut batch)?;
            sleep_ms(per_char_ms);
            check()?;
        } else if batch.len() >= 96 || (i % 48 == 47) {
            flush(&mut batch)?;
            sleep_ms(4);
            check()?;
        }
    }
    flush(&mut batch)
}

/// Let go of every key and button this process still holds (after a stop, an error or a finished batch).
pub fn release_all() {
    let keys: Vec<u16> = std::mem::take(&mut *HELD_KEYS.lock().unwrap());
    for k in keys.into_iter().rev() {
        let _ = send(&[key_input(k, true)]);
    }
    let sc_keys: Vec<u16> = std::mem::take(&mut *HELD_SCANCODES.lock().unwrap());
    for k in sc_keys.into_iter().rev() {
        let _ = send(&[key_scancode_input(k, true)]);
    }
    let buttons: Vec<Button> = std::mem::take(&mut *HELD_BUTTONS.lock().unwrap());
    for b in buttons {
        let _ = send(&[mouse_input(0, 0, 0, b.flags(true))]);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn chords() {
        assert_eq!(parse_chord("ctrl+s").unwrap(), vec![0x11, 0x53]);
        assert_eq!(parse_chord("Ctrl+Shift+Esc").unwrap(), vec![0x11, 0x10, 0x1B]);
        assert_eq!(parse_chord("alt+f4").unwrap(), vec![0x12, 0x73]);
        assert_eq!(parse_chord("win+r").unwrap(), vec![0x5B, 0x52]);
        assert_eq!(parse_chord("한영").unwrap(), vec![0x15]);
        assert_eq!(parse_chord("enter").unwrap(), vec![0x0D]);
        assert_eq!(parse_keys("ctrl+k ctrl+s").unwrap().len(), 2);
        assert!(parse_chord("ctrl+nosuchkey").is_err());
        let plus = parse_chord("ctrl++").unwrap();
        assert_eq!(plus[0], 0x11);
        assert!(plus.len() >= 2);
    }

    #[test]
    fn scancode_encoding_sets_hardware_flags() {
        let down = key_scancode_input(0x57, false); // 'W'
        let up = key_scancode_input(0x57, true);
        unsafe {
            assert_eq!(down.Anonymous.ki.wVk, VIRTUAL_KEY(0));
            assert_ne!(down.Anonymous.ki.wScan, 0);
            assert!(down.Anonymous.ki.dwFlags.contains(KEYEVENTF_SCANCODE));
            assert!(!down.Anonymous.ki.dwFlags.contains(KEYEVENTF_KEYUP));
            assert!(up.Anonymous.ki.dwFlags.contains(KEYEVENTF_SCANCODE));
            assert!(up.Anonymous.ki.dwFlags.contains(KEYEVENTF_KEYUP));
        }
    }
}
