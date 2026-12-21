//! Screen capture with GDI: a monitor, the whole desktop, a region or one window, with the cursor drawn in.
//! Returns BGRA frames in physical pixels (the process is per-monitor DPI aware).
use crate::util::*;
use std::ffi::c_void;
use windows::core::BOOL;
use windows::Win32::Foundation::*;
use windows::Win32::Graphics::Dwm::*;
use windows::Win32::Graphics::Gdi::*;
use windows::Win32::Storage::Xps::{PrintWindow, PRINT_WINDOW_FLAGS};
use windows::Win32::UI::WindowsAndMessaging::*;

#[derive(Clone, Copy, Debug, PartialEq, Default)]
pub struct Rect {
    pub x: i32,
    pub y: i32,
    pub w: i32,
    pub h: i32,
}

impl Rect {
    pub fn from_win(r: RECT) -> Rect {
        Rect { x: r.left, y: r.top, w: r.right - r.left, h: r.bottom - r.top }
    }
    pub fn intersect(&self, o: &Rect) -> Option<Rect> {
        let (l, t) = (self.x.max(o.x), self.y.max(o.y));
        let (r, b) = ((self.x + self.w).min(o.x + o.w), (self.y + self.h).min(o.y + o.h));
        (r > l && b > t).then(|| Rect { x: l, y: t, w: r - l, h: b - t })
    }
    pub fn center(&self) -> (i32, i32) {
        (self.x + self.w / 2, self.y + self.h / 2)
    }
    pub fn contains(&self, x: i32, y: i32) -> bool {
        x >= self.x && y >= self.y && x < self.x + self.w && y < self.y + self.h
    }
    pub fn json(&self) -> serde_json::Value {
        serde_json::json!({"x": self.x, "y": self.y, "w": self.w, "h": self.h})
    }
}

pub struct Frame {
    pub bgra: Vec<u8>,
    pub w: u32,
    pub h: u32,
    /// Screen rectangle the frame shows (physical pixels, virtual-desktop coordinates).
    pub origin: Rect,
}

pub enum Target {
    Primary,
    Monitor(usize),
    All,
    Region(Rect),
    Window(HWND),
}

pub fn monitors() -> Vec<(Rect, bool)> {
    unsafe extern "system" fn each(m: HMONITOR, _: HDC, _: *mut RECT, data: LPARAM) -> BOOL {
        let list = &mut *(data.0 as *mut Vec<(Rect, bool)>);
        let mut info = MONITORINFO { cbSize: std::mem::size_of::<MONITORINFO>() as u32, ..Default::default() };
        if GetMonitorInfoW(m, &mut info).as_bool() {
            list.push((Rect::from_win(info.rcMonitor), info.dwFlags & 1 == 1));
        }
        true.into()
    }
    let mut list: Vec<(Rect, bool)> = Vec::new();
    unsafe {
        let _ = EnumDisplayMonitors(None, None, Some(each), LPARAM(&mut list as *mut _ as isize));
    }
    // Primary first, then left to right.
    list.sort_by_key(|(r, p)| (!*p, r.x, r.y));
    list
}

pub fn virtual_screen() -> Rect {
    unsafe {
        Rect {
            x: GetSystemMetrics(SM_XVIRTUALSCREEN),
            y: GetSystemMetrics(SM_YVIRTUALSCREEN),
            w: GetSystemMetrics(SM_CXVIRTUALSCREEN),
            h: GetSystemMetrics(SM_CYVIRTUALSCREEN),
        }
    }
}

pub fn primary() -> Rect {
    monitors().into_iter().find(|(_, p)| *p).map(|(r, _)| r).unwrap_or_else(|| unsafe {
        Rect { x: 0, y: 0, w: GetSystemMetrics(SM_CXSCREEN), h: GetSystemMetrics(SM_CYSCREEN) }
    })
}

/// Visible bounds of a window without the invisible resize border.
pub fn window_rect(hwnd: HWND) -> R<Rect> {
    unsafe {
        let mut r = RECT::default();
        if DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, &mut r as *mut _ as *mut c_void, std::mem::size_of::<RECT>() as u32).is_err() {
            GetWindowRect(hwnd, &mut r).or_err("window bounds")?;
        }
        Ok(Rect::from_win(r))
    }
}

struct Dc {
    screen: HDC,
    mem: HDC,
    bmp: HBITMAP,
    old: HGDIOBJ,
}
impl Dc {
    fn new(w: i32, h: i32) -> R<Dc> {
        unsafe {
            let screen = GetDC(None);
            if screen.is_invalid() {
                return Err("no screen device context (is the desktop locked?)".into());
            }
            let mem = CreateCompatibleDC(Some(screen));
            let bmp = CreateCompatibleBitmap(screen, w, h);
            if mem.is_invalid() || bmp.is_invalid() {
                ReleaseDC(None, screen);
                return Err("could not allocate a capture bitmap".into());
            }
            let old = SelectObject(mem, bmp.into());
            Ok(Dc { screen, mem, bmp, old })
        }
    }
    fn read(&self, w: i32, h: i32) -> R<Vec<u8>> {
        let mut info = BITMAPINFO {
            bmiHeader: BITMAPINFOHEADER {
                biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
                biWidth: w,
                biHeight: -h,
                biPlanes: 1,
                biBitCount: 32,
                biCompression: BI_RGB.0,
                ..Default::default()
            },
            ..Default::default()
        };
        let mut buf = vec![0u8; (w * h * 4) as usize];
        unsafe {
            SelectObject(self.mem, self.old);
            let lines = GetDIBits(self.mem, self.bmp, 0, h as u32, Some(buf.as_mut_ptr() as *mut c_void), &mut info, DIB_RGB_COLORS);
            if lines != h {
                return Err("reading the captured pixels failed".into());
            }
        }
        Ok(buf)
    }
}
impl Drop for Dc {
    fn drop(&mut self) {
        unsafe {
            let _ = DeleteObject(self.bmp.into());
            let _ = DeleteDC(self.mem);
            ReleaseDC(None, self.screen);
        }
    }
}

fn draw_cursor(dc: HDC, origin: &Rect) {
    unsafe {
        let mut ci = CURSORINFO { cbSize: std::mem::size_of::<CURSORINFO>() as u32, ..Default::default() };
        if GetCursorInfo(&mut ci).is_err() || ci.flags.0 & CURSOR_SHOWING.0 == 0 {
            return;
        }
        let mut ii = ICONINFO::default();
        let icon = HICON(ci.hCursor.0);
        if GetIconInfo(icon, &mut ii).is_ok() {
            let x = ci.ptScreenPos.x - ii.xHotspot as i32 - origin.x;
            let y = ci.ptScreenPos.y - ii.yHotspot as i32 - origin.y;
            let _ = DrawIconEx(dc, x, y, icon, 0, 0, 0, None, DI_NORMAL);
            if !ii.hbmMask.is_invalid() {
                let _ = DeleteObject(ii.hbmMask.into());
            }
            if !ii.hbmColor.is_invalid() {
                let _ = DeleteObject(ii.hbmColor.into());
            }
        }
    }
}

fn blt(area: Rect, cursor: bool) -> R<Frame> {
    if area.w <= 0 || area.h <= 0 {
        return Err("nothing to capture: empty area".into());
    }
    let dc = Dc::new(area.w, area.h)?;
    unsafe {
        BitBlt(dc.mem, 0, 0, area.w, area.h, Some(dc.screen), area.x, area.y, SRCCOPY | CAPTUREBLT).or_err("screen copy")?;
    }
    if cursor {
        draw_cursor(dc.mem, &area);
    }
    let bgra = dc.read(area.w, area.h)?;
    Ok(Frame { bgra, w: area.w as u32, h: area.h as u32, origin: area })
}

fn print_window(hwnd: HWND, cursor: bool) -> R<Frame> {
    let full = unsafe {
        let mut r = RECT::default();
        GetWindowRect(hwnd, &mut r).or_err("window bounds")?;
        Rect::from_win(r)
    };
    let visible = window_rect(hwnd)?;
    let dc = Dc::new(full.w, full.h)?;
    let ok = unsafe { PrintWindow(hwnd, dc.mem, PRINT_WINDOW_FLAGS(2)).as_bool() }; // PW_RENDERFULLCONTENT
    if !ok {
        return Err("PrintWindow failed".into());
    }
    if cursor {
        draw_cursor(dc.mem, &full);
    }
    let bgra = dc.read(full.w, full.h)?;
    // Crop the invisible resize border away.
    let crop = visible.intersect(&full).unwrap_or(full);
    let (ox, oy) = ((crop.x - full.x) as usize, (crop.y - full.y) as usize);
    let mut out = Vec::with_capacity((crop.w * crop.h * 4) as usize);
    for row in 0..crop.h as usize {
        let start = ((oy + row) * full.w as usize + ox) * 4;
        out.extend_from_slice(&bgra[start..start + crop.w as usize * 4]);
    }
    Ok(Frame { bgra: out, w: crop.w as u32, h: crop.h as u32, origin: crop })
}

pub fn is_black(f: &Frame) -> bool {
    f.bgra.chunks_exact(4).step_by(97).all(|p| p[0] < 8 && p[1] < 8 && p[2] < 8)
}

pub fn capture(target: &Target, cursor: bool) -> R<Frame> {
    match target {
        Target::Primary => blt(primary(), cursor),
        Target::All => blt(virtual_screen(), cursor),
        Target::Monitor(i) => {
            let list = monitors();
            let (r, _) = list.get(*i).or_err(&format!("monitor {i} does not exist ({} found)", list.len()))?;
            blt(*r, cursor)
        }
        Target::Region(r) => {
            let clipped = r.intersect(&virtual_screen()).or_err("the region is outside the desktop")?;
            blt(clipped, cursor)
        }
        Target::Window(hwnd) => {
            let fg = unsafe { GetForegroundWindow() };
            let minimized = unsafe { IsIconic(*hwnd).as_bool() };
            if minimized {
                return Err("the window is minimized; focus it first".into());
            }
            if fg == *hwnd {
                let r = window_rect(*hwnd)?.intersect(&virtual_screen()).or_err("the window is off screen")?;
                return blt(r, cursor);
            }
            match print_window(*hwnd, cursor) {
                Ok(f) if !is_black(&f) => Ok(f),
                _ => {
                    let r = window_rect(*hwnd)?.intersect(&virtual_screen()).or_err("the window is off screen")?;
                    blt(r, cursor)
                }
            }
        }
    }
}

/// An encoded screenshot; the image-to-screen geometry lives in `steps::Geometry`.
pub struct Shot {
    pub bytes: Vec<u8>,
    pub mime: &'static str,
}

pub fn to_rgb(f: &Frame) -> image::RgbImage {
    let mut rgb = Vec::with_capacity((f.w * f.h * 3) as usize);
    for p in f.bgra.chunks_exact(4) {
        rgb.extend_from_slice(&[p[2], p[1], p[0]]);
    }
    image::RgbImage::from_raw(f.w, f.h, rgb).expect("frame size")
}

pub fn scaled_size(w: u32, h: u32, max_edge: u32) -> (u32, u32) {
    let edge = w.max(h);
    if max_edge == 0 || edge <= max_edge {
        return (w, h);
    }
    let s = max_edge as f64 / edge as f64;
    (((w as f64 * s).round() as u32).max(1), ((h as f64 * s).round() as u32).max(1))
}

pub fn encode_rgb(img: &image::RgbImage, png: bool, quality: u8) -> R<Vec<u8>> {
    use image::ImageEncoder;
    let mut out = Vec::new();
    if png {
        image::codecs::png::PngEncoder::new(&mut out)
            .write_image(img.as_raw(), img.width(), img.height(), image::ExtendedColorType::Rgb8)
            .or_err("png encode")?;
    } else {
        image::codecs::jpeg::JpegEncoder::new_with_quality(&mut out, quality)
            .write_image(img.as_raw(), img.width(), img.height(), image::ExtendedColorType::Rgb8)
            .or_err("jpeg encode")?;
    }
    Ok(out)
}

pub fn shrink(f: &Frame, max_edge: u32) -> image::RgbImage {
    let (w, h) = scaled_size(f.w, f.h, max_edge);
    // Accelerated fused C++20 BGRA->RGB + fixed-point bilinear downscaler (~5-10x faster than scalar thumbnail)
    if let Ok(rgb) = crate::vision::resize_bgra_to_rgb(f, w, h) {
        if let Some(img) = image::RgbImage::from_raw(w, h, rgb) {
            return img;
        }
    }
    let rgb = to_rgb(f);
    if (w, h) == (f.w, f.h) {
        rgb
    } else {
        image::imageops::thumbnail(&rgb, w, h)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn rect_math_and_scaling() {
        let a = Rect { x: 0, y: 0, w: 100, h: 100 };
        let b = Rect { x: 50, y: 60, w: 100, h: 100 };
        assert_eq!(a.intersect(&b), Some(Rect { x: 50, y: 60, w: 50, h: 40 }));
        assert_eq!(a.intersect(&Rect { x: 200, y: 0, w: 5, h: 5 }), None);
        assert_eq!(scaled_size(1920, 1080, 1600), (1600, 900));
        assert_eq!(scaled_size(800, 600, 1600), (800, 600));
        assert_eq!(scaled_size(1080, 2400, 1200), (540, 1200));
    }
}
