//! Clipboard text in and out (Unicode).
use crate::util::*;
use windows::Win32::Foundation::*;
use windows::Win32::System::DataExchange::*;
use windows::Win32::System::Memory::*;

const CF_UNICODETEXT: u32 = 13;

fn open() -> R<()> {
    for _ in 0..20 {
        if unsafe { OpenClipboard(None) }.is_ok() {
            return Ok(());
        }
        sleep_ms(25);
    }
    Err("the clipboard is busy in another program".into())
}

pub fn get_text() -> R<Option<String>> {
    open()?;
    let out = unsafe {
        match GetClipboardData(CF_UNICODETEXT) {
            Ok(h) if !h.is_invalid() => {
                let g = HGLOBAL(h.0);
                let p = GlobalLock(g) as *const u16;
                if p.is_null() {
                    None
                } else {
                    let n = GlobalSize(g) / 2;
                    let s = std::slice::from_raw_parts(p, n);
                    let text = from_wide(s);
                    let _ = GlobalUnlock(g);
                    Some(text)
                }
            }
            _ => None,
        }
    };
    unsafe {
        let _ = CloseClipboard();
    }
    Ok(out)
}

pub fn set_text(text: &str) -> R<()> {
    let wide = wide(text);
    open()?;
    let r = unsafe {
        (|| -> R<()> {
            EmptyClipboard().or_err("empty clipboard")?;
            let g = GlobalAlloc(GMEM_MOVEABLE, wide.len() * 2).or_err("clipboard memory")?;
            let p = GlobalLock(g) as *mut u16;
            if p.is_null() {
                return Err("clipboard memory lock".into());
            }
            std::ptr::copy_nonoverlapping(wide.as_ptr(), p, wide.len());
            let _ = GlobalUnlock(g);
            SetClipboardData(CF_UNICODETEXT, Some(HANDLE(g.0))).or_err("set clipboard")?;
            Ok(())
        })()
    };
    unsafe {
        let _ = CloseClipboard();
    }
    r
}

/// True when the clipboard holds something other than plain text (an image, files...).
pub fn holds_non_text() -> bool {
    unsafe { CountClipboardFormats() > 0 && IsClipboardFormatAvailable(CF_UNICODETEXT).is_err() }
}
