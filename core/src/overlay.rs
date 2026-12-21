//! On-screen Skydive-style marks (label, box, line, arrow, circle) so the owner can see what an AI
//! points at or follow visual guides. The overlay is click-through, never takes focus, and is excluded
//! from every screen capture via WDA_EXCLUDEFROMCAPTURE.
use crate::capture::{virtual_screen, Rect};
use crate::util::*;
use std::sync::Mutex;
use windows::core::{w, PCWSTR};
use windows::Win32::Foundation::*;
use windows::Win32::Graphics::Gdi::*;
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::WindowsAndMessaging::*;

#[derive(Clone, Debug)]
pub enum Mark {
    Label { x: i32, y: i32, text: String, color: COLORREF },
    Box { rect: Rect, text: String, color: COLORREF },
    Line { x1: i32, y1: i32, x2: i32, y2: i32, color: COLORREF },
    Arrow { x1: i32, y1: i32, x2: i32, y2: i32, text: String, color: COLORREF },
    Circle { x: i32, y: i32, r: i32, text: String, color: COLORREF },
}

static PENDING: Mutex<Vec<(isize, Vec<Mark>, Rect)>> = Mutex::new(Vec::new());
const KEY: COLORREF = COLORREF(0x00FF00FF); // magenta = transparent
pub const DEFAULT_COLOR: COLORREF = COLORREF(0x00F8BD38); // sky cyan #38BDF8 in BGR

/// Parse a named accent ("sky", "orange", "green", "amber", "rose", "violet") or "#RRGGBB" into BGR COLORREF.
pub fn parse_color(name: Option<&str>) -> COLORREF {
    let Some(raw) = name.map(|s| s.trim()).filter(|s| !s.is_empty()) else {
        return DEFAULT_COLOR;
    };
    let lower = raw.to_ascii_lowercase();
    match lower.as_str() {
        "sky" | "blue" | "cyan" => COLORREF(0x00F8BD38),      // #38BDF8
        "orange" | "coral" => COLORREF(0x001673F9),           // #F97316
        "green" | "emerald" => COLORREF(0x0081B910),          // #10B981
        "amber" | "yellow" => COLORREF(0x000B9EF5),           // #F59E0B
        "rose" | "red" => COLORREF(0x005E3FF4),               // #F43F5E
        "violet" | "purple" => COLORREF(0x00FA8BA7),          // #A78BFA
        _ => {
            let hex = lower.strip_prefix('#').unwrap_or(&lower);
            if hex.len() == 6 {
                if let (Ok(r), Ok(g), Ok(b)) = (
                    u32::from_str_radix(&hex[0..2], 16),
                    u32::from_str_radix(&hex[2..4], 16),
                    u32::from_str_radix(&hex[4..6], 16),
                ) {
                    // avoid exact magenta colorkey collision
                    let bgr = (b << 16) | (g << 8) | r;
                    if bgr == 0x00FF00FF {
                        return COLORREF(0x00FE00FF);
                    }
                    return COLORREF(bgr);
                }
            }
            DEFAULT_COLOR
        }
    }
}

unsafe fn draw_tag(dc: HDC, x: i32, y: i32, text: &str, bg_color: COLORREF) {
    if text.is_empty() {
        return;
    }
    let mut wide: Vec<u16> = text.encode_utf16().collect();
    let mut r = RECT { left: x, top: y, right: x, bottom: y };
    DrawTextW(dc, &mut wide, &mut r, DT_CALCRECT | DT_SINGLELINE);
    let bg = RECT { left: r.left - 10, top: r.top - 5, right: r.right + 10, bottom: r.bottom + 5 };
    let pen = CreatePen(PS_SOLID, 2, COLORREF(0x00FFFFFF));
    let brush = CreateSolidBrush(bg_color);
    let old_pen = SelectObject(dc, pen.into());
    let old_brush = SelectObject(dc, brush.into());
    let _ = RoundRect(dc, bg.left, bg.top, bg.right, bg.bottom, 12, 12);
    SelectObject(dc, old_brush);
    SelectObject(dc, old_pen);
    let _ = DeleteObject(brush.into());
    let _ = DeleteObject(pen.into());
    DrawTextW(dc, &mut wide, &mut r, DT_SINGLELINE);
}

unsafe extern "system" fn proc(h: HWND, msg: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
    match msg {
        WM_PAINT => {
            let mut ps = PAINTSTRUCT::default();
            let dc = BeginPaint(h, &mut ps);
            let mut client = RECT::default();
            let _ = GetClientRect(h, &mut client);
            let key = CreateSolidBrush(KEY);
            FillRect(dc, &client, key);
            let _ = DeleteObject(key.into());
            let marks = PENDING.lock().unwrap().iter().find(|(k, _, _)| *k == h.0 as isize).map(|(_, m, o)| (m.clone(), *o));
            if let Some((marks, origin)) = marks {
                let font = CreateFontW(-20, 0, 0, 0, 700, 0, 0, 0, DEFAULT_CHARSET, OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS, CLEARTYPE_QUALITY, 0, w!("Segoe UI"));
                let old_font = SelectObject(dc, font.into());
                SetBkMode(dc, TRANSPARENT);
                SetTextColor(dc, COLORREF(0x00FFFFFF));
                for m in &marks {
                    let color = match m {
                        Mark::Label { color, .. }
                        | Mark::Box { color, .. }
                        | Mark::Line { color, .. }
                        | Mark::Arrow { color, .. }
                        | Mark::Circle { color, .. } => *color,
                    };
                    let pen = CreatePen(PS_SOLID, 4, color);
                    let old_pen = SelectObject(dc, pen.into());
                    let old_brush = SelectObject(dc, GetStockObject(NULL_BRUSH));
                    match m {
                        Mark::Label { x, y, text, color } => {
                            let (lx, ly) = (x - origin.x, y - origin.y);
                            let dot_brush = CreateSolidBrush(*color);
                            let prev_b = SelectObject(dc, dot_brush.into());
                            let _ = Ellipse(dc, lx - 9, ly - 9, lx + 9, ly + 9);
                            SelectObject(dc, prev_b);
                            let _ = DeleteObject(dot_brush.into());
                            draw_tag(dc, lx + 16, ly + 10, text, *color);
                        }
                        Mark::Box { rect, text, color } => {
                            let (l, t) = (rect.x - origin.x, rect.y - origin.y);
                            let _ = RoundRect(dc, l, t, l + rect.w, t + rect.h, 12, 12);
                            draw_tag(dc, l + 8, (t - 36).max(6), text, *color);
                        }
                        Mark::Line { x1, y1, x2, y2, .. } => {
                            let _ = MoveToEx(dc, x1 - origin.x, y1 - origin.y, None);
                            let _ = LineTo(dc, x2 - origin.x, y2 - origin.y);
                        }
                        Mark::Arrow { x1, y1, x2, y2, text, color } => {
                            let (ax, ay) = (x1 - origin.x, y1 - origin.y);
                            let (bx, by) = (x2 - origin.x, y2 - origin.y);
                            let _ = MoveToEx(dc, ax, ay, None);
                            let _ = LineTo(dc, bx, by);
                            let dx = (bx - ax) as f64;
                            let dy = (by - ay) as f64;
                            let len = (dx * dx + dy * dy).sqrt().max(1.0);
                            let ux = dx / len;
                            let uy = dy / len;
                            let head = 18.0;
                            let wing = 9.0;
                            let p1 = POINT { x: bx, y: by };
                            let p2 = POINT {
                                x: (bx as f64 - ux * head - uy * wing).round() as i32,
                                y: (by as f64 - uy * head + ux * wing).round() as i32,
                            };
                            let p3 = POINT {
                                x: (bx as f64 - ux * head + uy * wing).round() as i32,
                                y: (by as f64 - uy * head - ux * wing).round() as i32,
                            };
                            let fill = CreateSolidBrush(*color);
                            let prev_b = SelectObject(dc, fill.into());
                            let _ = Polygon(dc, &[p1, p2, p3]);
                            SelectObject(dc, prev_b);
                            let _ = DeleteObject(fill.into());
                            draw_tag(dc, ax + 10, (ay - 30).max(6), text, *color);
                        }
                        Mark::Circle { x, y, r, text, color } => {
                            let (cx, cy) = (x - origin.x, y - origin.y);
                            let rad = (*r).clamp(14, 300);
                            let _ = Ellipse(dc, cx - rad, cy - rad, cx + rad, cy + rad);
                            let inner_pen = CreatePen(PS_SOLID, 2, COLORREF(0x00FFFFFF));
                            let prev_p = SelectObject(dc, inner_pen.into());
                            let _ = Ellipse(dc, cx - rad - 5, cy - rad - 5, cx + rad + 5, cy + rad + 5);
                            SelectObject(dc, prev_p);
                            let _ = DeleteObject(inner_pen.into());
                            draw_tag(dc, cx + rad + 12, (cy - 14).max(6), text, *color);
                        }
                    }
                    SelectObject(dc, old_brush);
                    SelectObject(dc, old_pen);
                    let _ = DeleteObject(pen.into());
                }
                SelectObject(dc, old_font);
                let _ = DeleteObject(font.into());
            }
            let _ = EndPaint(h, &ps);
            LRESULT(0)
        }
        WM_TIMER => {
            let _ = DestroyWindow(h);
            LRESULT(0)
        }
        WM_DESTROY => {
            PENDING.lock().unwrap().retain(|(k, _, _)| *k != h.0 as isize);
            PostQuitMessage(0);
            LRESULT(0)
        }
        _ => DefWindowProcW(h, msg, wp, lp),
    }
}

/// Show marks for `ms`; the returned handle can be joined (CLI) or dropped (long-lived server).
pub fn show(marks: Vec<Mark>, ms: u32) -> std::thread::JoinHandle<()> {
    std::thread::spawn(move || unsafe {
        let module = GetModuleHandleW(None).map(|m| HINSTANCE(m.0)).unwrap_or_default();
        let class = w!("OpenSkyOverlay");
        let wc = WNDCLASSW { lpfnWndProc: Some(proc), hInstance: module, lpszClassName: class, ..Default::default() };
        RegisterClassW(&wc);
        let v = virtual_screen();
        let ex = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE;
        let Ok(h) = CreateWindowExW(ex, class, PCWSTR::null(), WS_POPUP, v.x, v.y, v.w, v.h, None, None, Some(module), None) else {
            return;
        };
        PENDING.lock().unwrap().push((h.0 as isize, marks, v));
        let _ = SetLayeredWindowAttributes(h, KEY, 0, LWA_COLORKEY);
        let _ = SetWindowDisplayAffinity(h, WDA_EXCLUDEFROMCAPTURE);
        let _ = ShowWindow(h, SW_SHOWNOACTIVATE);
        SetTimer(Some(h), 1, ms.max(200), None);
        let mut msg = MSG::default();
        while GetMessageW(&mut msg, None, 0, 0).as_bool() {
            let _ = TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    })
}

pub fn sleep_until_shown() {
    sleep_ms(60);
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn color_parsing_handles_names_and_hex() {
        assert_eq!(parse_color(None).0, DEFAULT_COLOR.0);
        assert_eq!(parse_color(Some("sky")).0, 0x00F8BD38);
        assert_eq!(parse_color(Some("#38BDF8")).0, 0x00F8BD38);
        assert_eq!(parse_color(Some("#FF00FF")).0, 0x00FE00FF); // never collides with colorkey
        assert_eq!(parse_color(Some("unknown")).0, DEFAULT_COLOR.0);
    }
}
