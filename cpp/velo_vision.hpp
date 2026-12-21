// VeloDesk / OpenSky C++20 Native SIMD Vision & Screen Accelerator
// Copyright (c) 2026 VeloDesk Contributors — MIT License
#pragma once

#include <cstdint>

#ifdef __cplusplus
extern "C" {
#endif

struct VeloRect {
    int32_t x;
    int32_t y;
    int32_t w;
    int32_t h;
};

struct VeloDiffResult {
    uint32_t total_tiles;
    uint32_t changed_tiles;
    float    changed_ratio;
    float    mean_abs_diff;
    uint32_t rect_count;
    VeloRect rects[16];
};

struct VeloMatchResult {
    int32_t found;
    int32_t x;
    int32_t y;
    int32_t w;
    int32_t h;
    float   score; // Normalized Cross-Correlation in [-1.0, 1.0]
};

struct VeloRegionStats {
    float mean_luma;    // 0..255
    float stddev_luma;  // contrast proxy
    float edge_density; // 0..1 UI detail / sharpness proxy
    int32_t is_dark;    // 1 if mean_luma < 96
};

struct VeloBlob {
    int32_t cx;
    int32_t cy;
    int32_t x;
    int32_t y;
    int32_t w;
    int32_t h;
    uint32_t pixels;
};

struct VeloBlobResult {
    uint32_t count;
    uint32_t total_matching_pixels;
    VeloBlob blobs[8];
};

struct VeloMotionResult {
    uint32_t moving_pixels;
    float    moving_ratio;
    int32_t  cx;
    int32_t  cy;
    VeloRect bbox;
};

/// Returns engine identifier string (static lifetime).
const char* velo_vision_info();

/// Returns 1 if CPU supports AVX2 SIMD acceleration, else 0.
int32_t velo_vision_has_avx2();

/// Ultra-fast BGRA -> RGB conversion with bilinear downscale (or 1:1 swizzle when sizes match).
/// dst_rgb must be at least dst_w * dst_h * 3 bytes. Returns 1 on success.
int32_t velo_resize_bgra_to_rgb(
    const uint8_t* src_bgra,
    uint32_t src_w,
    uint32_t src_h,
    uint8_t* dst_rgb,
    uint32_t dst_w,
    uint32_t dst_h
);

/// Perceptual 64x64 tile-grid frame diff between two equal-sized BGRA frames.
/// tile_threshold: per-pixel mean channel delta (e.g. 6..16) to mark a tile dirty.
int32_t velo_frame_diff_bgra(
    const uint8_t* prev_bgra,
    const uint8_t* curr_bgra,
    uint32_t w,
    uint32_t h,
    uint32_t tile_size,
    float tile_threshold,
    VeloDiffResult* out_result
);

/// 64-bit perceptual difference hash (9x8 luma gradient) computed directly from BGRA pixels.
uint64_t velo_dhash64_bgra(
    const uint8_t* bgra,
    uint32_t w,
    uint32_t h
);

/// Hamming distance between two 64-bit hashes (0..64).
uint32_t velo_hamming64(uint64_t a, uint64_t b);

/// Coarse-to-fine visual template matcher (stride pyramid SAD + full-res NCC refinement).
/// Finds tpl_bgra (tpl_w x tpl_h) inside screen_bgra (scr_w x scr_h).
int32_t velo_find_template_bgra(
    const uint8_t* screen_bgra,
    uint32_t scr_w,
    uint32_t scr_h,
    const uint8_t* tpl_bgra,
    uint32_t tpl_w,
    uint32_t tpl_h,
    float min_score,
    VeloMatchResult* out_match
);

/// Fast luminance, contrast, and edge-density analyzer for a BGRA frame.
int32_t velo_region_stats_bgra(
    const uint8_t* bgra,
    uint32_t w,
    uint32_t h,
    VeloRegionStats* out_stats
);

/// Ultra-fast game color-blob detector (<1ms on 1080p). Finds up to 8 largest connected
/// regions matching (target_r, target_g, target_b) within per-channel Manhattan/box tolerance.
int32_t velo_find_color_blobs_bgra(
    const uint8_t* bgra,
    uint32_t w,
    uint32_t h,
    uint8_t target_r,
    uint8_t target_g,
    uint8_t target_b,
    uint8_t tol,
    uint8_t min_sat,
    uint32_t min_pixels,
    VeloBlobResult* out_blobs
);

/// Ultra-fast frame-to-frame motion centroid & bounding box detector (<0.5ms on 1080p).
int32_t velo_motion_centroid_bgra(
    const uint8_t* prev_bgra,
    const uint8_t* curr_bgra,
    uint32_t w,
    uint32_t h,
    uint8_t diff_threshold,
    VeloMotionResult* out_motion
);

#ifdef __cplusplus
}
#endif
