//! Safe Rust FFI wrapper around the C++20 SIMD Vision Accelerator (cpp/velo_vision.cpp).
use crate::capture::{Frame, Rect};
use crate::util::*;
use serde_json::{json, Value};
use std::ffi::CStr;
use std::os::raw::c_char;

#[repr(C)]
#[derive(Clone, Copy, Debug, Default)]
pub struct VeloRect {
    pub x: i32,
    pub y: i32,
    pub w: i32,
    pub h: i32,
}

#[repr(C)]
#[derive(Clone, Copy, Debug)]
pub struct VeloDiffResult {
    pub total_tiles: u32,
    pub changed_tiles: u32,
    pub changed_ratio: f32,
    pub mean_abs_diff: f32,
    pub rect_count: u32,
    pub rects: [VeloRect; 16],
}

impl Default for VeloDiffResult {
    fn default() -> Self {
        Self {
            total_tiles: 0,
            changed_tiles: 0,
            changed_ratio: 0.0,
            mean_abs_diff: 0.0,
            rect_count: 0,
            rects: [VeloRect::default(); 16],
        }
    }
}

#[repr(C)]
#[derive(Clone, Copy, Debug, Default)]
pub struct VeloMatchResult {
    pub found: i32,
    pub x: i32,
    pub y: i32,
    pub w: i32,
    pub h: i32,
    pub score: f32,
}

#[repr(C)]
#[derive(Clone, Copy, Debug, Default)]
pub struct VeloRegionStats {
    pub mean_luma: f32,
    pub stddev_luma: f32,
    pub edge_density: f32,
    pub is_dark: i32,
}

#[repr(C)]
#[derive(Clone, Copy, Debug, Default)]
pub struct VeloBlob {
    pub cx: i32,
    pub cy: i32,
    pub x: i32,
    pub y: i32,
    pub w: i32,
    pub h: i32,
    pub pixels: u32,
}

#[repr(C)]
#[derive(Clone, Copy, Debug, Default)]
pub struct VeloBlobResult {
    pub count: u32,
    pub total_matching_pixels: u32,
    pub blobs: [VeloBlob; 8],
}

#[repr(C)]
#[derive(Clone, Copy, Debug, Default)]
pub struct VeloMotionResult {
    pub moving_pixels: u32,
    pub moving_ratio: f32,
    pub cx: i32,
    pub cy: i32,
    pub bbox: VeloRect,
}

extern "C" {
    fn velo_vision_info() -> *const c_char;
    fn velo_vision_has_avx2() -> i32;
    fn velo_resize_bgra_to_rgb(
        src_bgra: *const u8,
        src_w: u32,
        src_h: u32,
        dst_rgb: *mut u8,
        dst_w: u32,
        dst_h: u32,
    ) -> i32;
    fn velo_frame_diff_bgra(
        prev_bgra: *const u8,
        curr_bgra: *const u8,
        w: u32,
        h: u32,
        tile_size: u32,
        tile_threshold: f32,
        out_result: *mut VeloDiffResult,
    ) -> i32;
    fn velo_dhash64_bgra(bgra: *const u8, w: u32, h: u32) -> u64;
    fn velo_hamming64(a: u64, b: u64) -> u32;
    fn velo_find_template_bgra(
        screen_bgra: *const u8,
        scr_w: u32,
        scr_h: u32,
        tpl_bgra: *const u8,
        tpl_w: u32,
        tpl_h: u32,
        min_score: f32,
        out_match: *mut VeloMatchResult,
    ) -> i32;
    fn velo_region_stats_bgra(
        bgra: *const u8,
        w: u32,
        h: u32,
        out_stats: *mut VeloRegionStats,
    ) -> i32;
    fn velo_find_color_blobs_bgra(
        bgra: *const u8,
        w: u32,
        h: u32,
        target_r: u8,
        target_g: u8,
        target_b: u8,
        tol: u8,
        min_sat: u8,
        min_pixels: u32,
        out_blobs: *mut VeloBlobResult,
    ) -> i32;
    fn velo_motion_centroid_bgra(
        prev_bgra: *const u8,
        curr_bgra: *const u8,
        w: u32,
        h: u32,
        diff_threshold: u8,
        out_motion: *mut VeloMotionResult,
    ) -> i32;
}

pub fn engine_info() -> &'static str {
    unsafe {
        let p = velo_vision_info();
        if p.is_null() {
            "unknown"
        } else {
            CStr::from_ptr(p).to_str().unwrap_or("velodesk-cpp20")
        }
    }
}

pub fn has_avx2() -> bool {
    unsafe { velo_vision_has_avx2() != 0 }
}

pub fn resize_bgra_to_rgb(frame: &Frame, dst_w: u32, dst_h: u32) -> R<Vec<u8>> {
    if dst_w == 0 || dst_h == 0 {
        return Err("invalid target size".into());
    }
    let expected = (frame.w as usize) * (frame.h as usize) * 4;
    if frame.bgra.len() < expected {
        return Err("source BGRA buffer truncated".into());
    }
    let mut out = vec![0u8; (dst_w as usize) * (dst_h as usize) * 3];
    let ok = unsafe {
        velo_resize_bgra_to_rgb(
            frame.bgra.as_ptr(),
            frame.w,
            frame.h,
            out.as_mut_ptr(),
            dst_w,
            dst_h,
        )
    };
    if ok == 0 {
        return Err("C++20 resize failed".into());
    }
    Ok(out)
}

pub fn frame_diff(prev: &Frame, curr: &Frame, tile_size: u32, tile_threshold: f32) -> R<VeloDiffResult> {
    if prev.w != curr.w || prev.h != curr.h {
        return Err(format!("frame size mismatch: {}x{} vs {}x{}", prev.w, prev.h, curr.w, curr.h));
    }
    let mut res = VeloDiffResult::default();
    let ok = unsafe {
        velo_frame_diff_bgra(
            prev.bgra.as_ptr(),
            curr.bgra.as_ptr(),
            curr.w,
            curr.h,
            tile_size,
            tile_threshold,
            &mut res,
        )
    };
    if ok == 0 {
        return Err("C++20 frame_diff failed".into());
    }
    Ok(res)
}

pub fn diff_json(d: &VeloDiffResult, origin: Rect) -> Value {
    let rects: Vec<Value> = d.rects[..d.rect_count.min(16) as usize]
        .iter()
        .map(|r| {
            json!({
                "x": origin.x + r.x,
                "y": origin.y + r.y,
                "w": r.w,
                "h": r.h,
            })
        })
        .collect();
    json!({
        "total_tiles": d.total_tiles,
        "changed_tiles": d.changed_tiles,
        "changed_ratio": (d.changed_ratio * 10000.0).round() / 10000.0,
        "mean_abs_diff": (d.mean_abs_diff * 100.0).round() / 100.0,
        "dirty_rects": rects,
    })
}

pub fn dhash64(frame: &Frame) -> u64 {
    unsafe { velo_dhash64_bgra(frame.bgra.as_ptr(), frame.w, frame.h) }
}

pub fn hamming64(a: u64, b: u64) -> u32 {
    unsafe { velo_hamming64(a, b) }
}

pub fn find_template(screen: &Frame, tpl_bgra: &[u8], tpl_w: u32, tpl_h: u32, min_score: f32) -> R<VeloMatchResult> {
    let mut out = VeloMatchResult::default();
    let ok = unsafe {
        velo_find_template_bgra(
            screen.bgra.as_ptr(),
            screen.w,
            screen.h,
            tpl_bgra.as_ptr(),
            tpl_w,
            tpl_h,
            min_score,
            &mut out,
        )
    };
    if ok == 0 {
        return Err("C++20 find_template failed (template larger than screen or invalid)".into());
    }
    Ok(out)
}

pub fn region_stats(frame: &Frame) -> R<VeloRegionStats> {
    let mut out = VeloRegionStats::default();
    let ok = unsafe { velo_region_stats_bgra(frame.bgra.as_ptr(), frame.w, frame.h, &mut out) };
    if ok == 0 {
        return Err("C++20 region_stats failed".into());
    }
    Ok(out)
}

pub fn find_color_blobs(
    frame: &Frame,
    target_rgb: (u8, u8, u8),
    tol: u8,
    min_sat: u8,
    min_pixels: u32,
) -> R<VeloBlobResult> {
    let mut out = VeloBlobResult::default();
    let ok = unsafe {
        velo_find_color_blobs_bgra(
            frame.bgra.as_ptr(),
            frame.w,
            frame.h,
            target_rgb.0,
            target_rgb.1,
            target_rgb.2,
            tol,
            min_sat,
            min_pixels,
            &mut out,
        )
    };
    if ok == 0 {
        return Err("C++20 find_color_blobs failed".into());
    }
    Ok(out)
}

pub fn motion_centroid(prev: &Frame, curr: &Frame, diff_threshold: u8) -> R<VeloMotionResult> {
    if prev.w != curr.w || prev.h != curr.h {
        return Err(format!("frame size mismatch: {}x{} vs {}x{}", prev.w, prev.h, curr.w, curr.h));
    }
    let mut out = VeloMotionResult::default();
    let ok = unsafe {
        velo_motion_centroid_bgra(
            prev.bgra.as_ptr(),
            curr.bgra.as_ptr(),
            curr.w,
            curr.h,
            diff_threshold,
            &mut out,
        )
    };
    if ok == 0 {
        return Err("C++20 motion_centroid failed".into());
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn solid_frame(w: u32, h: u32, b: u8, g: u8, r: u8) -> Frame {
        let mut bgra = vec![0u8; (w * h * 4) as usize];
        for px in bgra.chunks_exact_mut(4) {
            px[0] = b;
            px[1] = g;
            px[2] = r;
            px[3] = 255;
        }
        Frame { bgra, w, h, origin: Rect { x: 0, y: 0, w: w as i32, h: h as i32 } }
    }

    #[test]
    fn cpp20_resize_swizzles_bgra_to_rgb() {
        let f = solid_frame(64, 64, 10, 120, 240);
        let rgb = resize_bgra_to_rgb(&f, 32, 32).unwrap();
        assert_eq!(rgb.len(), 32 * 32 * 3);
        assert_eq!((rgb[0], rgb[1], rgb[2]), (240, 120, 10));
    }

    #[test]
    fn cpp20_frame_diff_detects_dirty_rect() {
        let f1 = solid_frame(256, 256, 30, 30, 30);
        let mut f2 = solid_frame(256, 256, 30, 30, 30);
        for y in 64..128 {
            for x in 128..192 {
                let off = (y * 256 + x) * 4;
                f2.bgra[off] = 220;
                f2.bgra[off + 1] = 220;
                f2.bgra[off + 2] = 220;
            }
        }
        let d = frame_diff(&f1, &f2, 64, 10.0).unwrap();
        assert_eq!(d.total_tiles, 16);
        assert_eq!(d.changed_tiles, 1);
        assert_eq!(d.rect_count, 1);
        assert_eq!((d.rects[0].x, d.rects[0].y, d.rects[0].w, d.rects[0].h), (128, 64, 64, 64));
    }

    #[test]
    fn cpp20_template_match_finds_embedded_patch() {
        let mut screen = solid_frame(320, 240, 20, 20, 20);
        let mut tpl = vec![0u8; 32 * 32 * 4];
        for y in 0..32u32 {
            for x in 0..32u32 {
                let v = ((x * 7 + y * 5) & 0xFF) as u8;
                let toff = ((y * 32 + x) * 4) as usize;
                tpl[toff] = v;
                tpl[toff + 1] = v.wrapping_add(40);
                tpl[toff + 2] = 255u8.wrapping_sub(v);
                tpl[toff + 3] = 255;

                let soff = (((y + 93) * 320 + (x + 147)) * 4) as usize;
                screen.bgra[soff..soff + 4].copy_from_slice(&tpl[toff..toff + 4]);
            }
        }
        let m = find_template(&screen, &tpl, 32, 32, 0.90).unwrap();
        assert_eq!(m.found, 1);
        assert!((m.x - 147).abs() <= 1 && (m.y - 93).abs() <= 1, "got ({}, {}) score={}", m.x, m.y, m.score);
        assert!(m.score > 0.98, "score={}", m.score);
    }

    #[test]
    fn cpp20_dhash_and_stats() {
        let dark = solid_frame(128, 128, 12, 12, 12);
        let st = region_stats(&dark).unwrap();
        assert_eq!(st.is_dark, 1);
        assert!(st.mean_luma < 20.0);
        let h1 = dhash64(&dark);
        assert_eq!(hamming64(h1, h1), 0);
    }

    #[test]
    fn cpp20_color_blobs_detects_target_cluster() {
        let mut f = solid_frame(320, 240, 20, 20, 20);
        // Paint a bright red target circle/square at (200..232, 110..142)
        for y in 110..142u32 {
            for x in 200..232u32 {
                let off = ((y * 320 + x) * 4) as usize;
                f.bgra[off] = 25;      // B
                f.bgra[off + 1] = 30;  // G
                f.bgra[off + 2] = 235; // R
            }
        }
        let res = find_color_blobs(&f, (235, 30, 25), 35, 60, 100).unwrap();
        assert_eq!(res.count, 1);
        let b = res.blobs[0];
        assert!((b.cx - 216).abs() <= 2 && (b.cy - 126).abs() <= 2, "got ({}, {})", b.cx, b.cy);
        assert!(b.pixels >= 900);
    }

    #[test]
    fn cpp20_motion_centroid_tracks_moving_object() {
        let f1 = solid_frame(320, 240, 15, 15, 15);
        let mut f2 = solid_frame(320, 240, 15, 15, 15);
        for y in 40..80u32 {
            for x in 100..140u32 {
                let off = ((y * 320 + x) * 4) as usize;
                f2.bgra[off] = 200;
                f2.bgra[off + 1] = 240;
                f2.bgra[off + 2] = 255;
            }
        }
        let m = motion_centroid(&f1, &f2, 20).unwrap();
        assert!(m.moving_pixels >= 1500);
        assert!((m.cx - 120).abs() <= 2 && (m.cy - 60).abs() <= 2, "got ({}, {})", m.cx, m.cy);
    }
}
