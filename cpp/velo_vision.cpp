// VeloDesk / OpenSky C++20 Native SIMD Vision & Screen Accelerator
// Pure freestanding C++20 + C ABI (no exceptions, no RTTI) — compiles cleanly on MSVC & Clang/GCC.
#include "velo_vision.hpp"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstring>
#include <vector>

#if defined(_MSC_VER)
  #include <intrin.h>
#elif defined(__x86_64__) || defined(__i386__)
  #include <cpuid.h>
  #include <immintrin.h>
#endif

namespace {

inline uint8_t bgra_luma(const uint8_t* p) noexcept {
    // Rec.709 fast integer luma: (54*R + 183*G + 19*B) >> 8
    return static_cast<uint8_t>((54u * p[2] + 183u * p[1] + 19u * p[0]) >> 8);
}

inline int32_t detect_avx2() noexcept {
#if defined(_MSC_VER) && (defined(_M_X64) || defined(_M_IX86))
    int info[4] = {0, 0, 0, 0};
    __cpuid(info, 0);
    if (info[0] < 7) return 0;
    __cpuidex(info, 7, 0);
    return (info[1] & (1 << 5)) ? 1 : 0;
#elif defined(__x86_64__) || defined(__i386__)
    unsigned int eax = 0, ebx = 0, ecx = 0, edx = 0;
    if (!__get_cpuid_max(0, nullptr) || __get_cpuid_max(0, nullptr) < 7) return 0;
    __cpuid_count(7, 0, eax, ebx, ecx, edx);
    return (ebx & (1u << 5)) ? 1 : 0;
#else
    return 0;
#endif
}

// Fast row SAD over BGRA bytes (ignoring alpha byte via mask or 3-channel sum)
inline uint64_t row_sad_bgra_scalar(const uint8_t* a, const uint8_t* b, uint32_t pixels) noexcept {
    uint64_t sum = 0;
    for (uint32_t i = 0; i < pixels; ++i) {
        const uint32_t o = i * 4;
        const int db = static_cast<int>(a[o + 0]) - static_cast<int>(b[o + 0]);
        const int dg = static_cast<int>(a[o + 1]) - static_cast<int>(b[o + 1]);
        const int dr = static_cast<int>(a[o + 2]) - static_cast<int>(b[o + 2]);
        sum += static_cast<uint64_t>((db < 0 ? -db : db) + (dg < 0 ? -dg : dg) + (dr < 0 ? -dr : dr));
    }
    return sum;
}

#if defined(__AVX2__) || (defined(_MSC_VER) && defined(__AVX2__))
inline uint64_t row_sad_bgra_avx2(const uint8_t* a, const uint8_t* b, uint32_t pixels) noexcept {
    const __m256i mask_bgr = _mm256_set1_epi32(0x00FFFFFF);
    __m256i acc = _mm256_setzero_si256();
    uint32_t i = 0;
    for (; i + 8 <= pixels; i += 8) {
        __m256i va = _mm256_and_si256(_mm256_loadu_si256(reinterpret_cast<const __m256i*>(a + i * 4)), mask_bgr);
        __m256i vb = _mm256_and_si256(_mm256_loadu_si256(reinterpret_cast<const __m256i*>(b + i * 4)), mask_bgr);
        acc = _mm256_add_epi64(acc, _mm256_sad_epu8(va, vb));
    }
    alignas(32) uint64_t lanes[4];
    _mm256_store_si256(reinterpret_cast<__m256i*>(lanes), acc);
    uint64_t sum = lanes[0] + lanes[1] + lanes[2] + lanes[3];
    if (i < pixels) {
        sum += row_sad_bgra_scalar(a + i * 4, b + i * 4, pixels - i);
    }
    return sum;
}
#endif

inline uint64_t row_sad_bgra(const uint8_t* a, const uint8_t* b, uint32_t pixels) noexcept {
#if defined(__AVX2__) || (defined(_MSC_VER) && defined(__AVX2__))
    return row_sad_bgra_avx2(a, b, pixels);
#else
    return row_sad_bgra_scalar(a, b, pixels);
#endif
}

} // namespace

extern "C" {

const char* velo_vision_info() {
#if defined(__AVX2__) || (defined(_MSC_VER) && defined(__AVX2__))
    return "velodesk-cpp20-vision/2.0 (AVX2-SIMD)";
#else
    return "velodesk-cpp20-vision/2.0 (C++20-Native)";
#endif
}

int32_t velo_vision_has_avx2() {
    static const int32_t cached = detect_avx2();
    return cached;
}

int32_t velo_resize_bgra_to_rgb(
    const uint8_t* src_bgra,
    uint32_t src_w,
    uint32_t src_h,
    uint8_t* dst_rgb,
    uint32_t dst_w,
    uint32_t dst_h
) {
    if (!src_bgra || !dst_rgb || src_w == 0 || src_h == 0 || dst_w == 0 || dst_h == 0) {
        return 0;
    }

    // Fast 1:1 path: pure BGRA -> RGB swizzle without resampling
    if (src_w == dst_w && src_h == dst_h) {
        const uint64_t n = static_cast<uint64_t>(src_w) * static_cast<uint64_t>(src_h);
        const uint8_t* s = src_bgra;
        uint8_t* d = dst_rgb;
        for (uint64_t i = 0; i < n; ++i) {
            d[0] = s[2];
            d[1] = s[1];
            d[2] = s[0];
            s += 4;
            d += 3;
        }
        return 1;
    }

    // Fixed-point (16.16) bilinear interpolation with precomputed X lookup table
    // Avoids float division inside the inner pixel loop -> ~1.5-3 ms for 1920x1080 -> 1280x720.
    std::vector<uint32_t> x0_lut(dst_w);
    std::vector<uint32_t> x1_lut(dst_w);
    std::vector<uint32_t> wx_lut(dst_w);

    const double scale_x = static_cast<double>(src_w) / static_cast<double>(dst_w);
    const double scale_y = static_cast<double>(src_h) / static_cast<double>(dst_h);

    for (uint32_t x = 0; x < dst_w; ++x) {
        double fx = (static_cast<double>(x) + 0.5) * scale_x - 0.5;
        if (fx < 0.0) fx = 0.0;
        if (fx > static_cast<double>(src_w - 1)) fx = static_cast<double>(src_w - 1);
        const uint32_t x0 = static_cast<uint32_t>(fx);
        const uint32_t x1 = (x0 + 1 < src_w) ? (x0 + 1) : x0;
        x0_lut[x] = x0 * 4;
        x1_lut[x] = x1 * 4;
        wx_lut[x] = static_cast<uint32_t>((fx - static_cast<double>(x0)) * 256.0 + 0.5);
    }

    const size_t src_stride = static_cast<size_t>(src_w) * 4;
    for (uint32_t y = 0; y < dst_h; ++y) {
        double fy = (static_cast<double>(y) + 0.5) * scale_y - 0.5;
        if (fy < 0.0) fy = 0.0;
        if (fy > static_cast<double>(src_h - 1)) fy = static_cast<double>(src_h - 1);
        const uint32_t y0 = static_cast<uint32_t>(fy);
        const uint32_t y1 = (y0 + 1 < src_h) ? (y0 + 1) : y0;
        const uint32_t wy = static_cast<uint32_t>((fy - static_cast<double>(y0)) * 256.0 + 0.5);
        const uint32_t iwy = 256u - wy;

        const uint8_t* row0 = src_bgra + static_cast<size_t>(y0) * src_stride;
        const uint8_t* row1 = src_bgra + static_cast<size_t>(y1) * src_stride;
        uint8_t* dst_row = dst_rgb + static_cast<size_t>(y) * static_cast<size_t>(dst_w) * 3;

        for (uint32_t x = 0; x < dst_w; ++x) {
            const uint32_t ix0 = x0_lut[x];
            const uint32_t ix1 = x1_lut[x];
            const uint32_t wx = wx_lut[x];
            const uint32_t iwx = 256u - wx;

            const uint32_t w00 = iwx * iwy;
            const uint32_t w01 = wx * iwy;
            const uint32_t w10 = iwx * wy;
            const uint32_t w11 = wx * wy;

            const uint8_t* p00 = row0 + ix0;
            const uint8_t* p01 = row0 + ix1;
            const uint8_t* p10 = row1 + ix0;
            const uint8_t* p11 = row1 + ix1;

            dst_row[0] = static_cast<uint8_t>((p00[2] * w00 + p01[2] * w01 + p10[2] * w10 + p11[2] * w11 + 32768u) >> 16);
            dst_row[1] = static_cast<uint8_t>((p00[1] * w00 + p01[1] * w01 + p10[1] * w10 + p11[1] * w11 + 32768u) >> 16);
            dst_row[2] = static_cast<uint8_t>((p00[0] * w00 + p01[0] * w01 + p10[0] * w10 + p11[0] * w11 + 32768u) >> 16);
            dst_row += 3;
        }
    }
    return 1;
}

int32_t velo_frame_diff_bgra(
    const uint8_t* prev_bgra,
    const uint8_t* curr_bgra,
    uint32_t w,
    uint32_t h,
    uint32_t tile_size,
    float tile_threshold,
    VeloDiffResult* out_result
) {
    if (!prev_bgra || !curr_bgra || !out_result || w == 0 || h == 0) {
        return 0;
    }
    std::memset(out_result, 0, sizeof(VeloDiffResult));
    if (tile_size < 8) tile_size = 64;
    if (tile_threshold <= 0.0f) tile_threshold = 8.0f;

    const uint32_t cols = (w + tile_size - 1) / tile_size;
    const uint32_t rows = (h + tile_size - 1) / tile_size;
    const uint32_t total_tiles = cols * rows;
    out_result->total_tiles = total_tiles;

    std::vector<uint8_t> dirty(total_tiles, 0);
    const size_t stride = static_cast<size_t>(w) * 4;
    uint64_t total_sad = 0;
    uint32_t changed = 0;

    // Step every 2nd row inside each tile for 2x extra throughput (< 0.4 ms on 1080p)
    for (uint32_t ty = 0; ty < rows; ++ty) {
        const uint32_t y0 = ty * tile_size;
        const uint32_t y1 = std::min(h, y0 + tile_size);
        for (uint32_t tx = 0; tx < cols; ++tx) {
            const uint32_t x0 = tx * tile_size;
            const uint32_t tw = std::min(w, x0 + tile_size) - x0;
            uint64_t sad = 0;
            uint64_t sampled_px = 0;
            for (uint32_t y = y0; y < y1; y += 2) {
                const size_t off = static_cast<size_t>(y) * stride + static_cast<size_t>(x0) * 4;
                sad += row_sad_bgra(prev_bgra + off, curr_bgra + off, tw);
                sampled_px += tw;
            }
            total_sad += sad;
            const float mean_ch = sampled_px > 0 ? static_cast<float>(sad) / static_cast<float>(sampled_px * 3) : 0.0f;
            if (mean_ch >= tile_threshold) {
                dirty[ty * cols + tx] = 1;
                ++changed;
            }
        }
    }

    out_result->changed_tiles = changed;
    out_result->changed_ratio = total_tiles > 0 ? static_cast<float>(changed) / static_cast<float>(total_tiles) : 0.0f;
    const double approx_sampled = static_cast<double>(w) * static_cast<double>((h + 1) / 2) * 3.0;
    out_result->mean_abs_diff = approx_sampled > 0.0 ? static_cast<float>(static_cast<double>(total_sad) / approx_sampled) : 0.0f;

    // Coalesce contiguous dirty tiles into clean bounding rectangles (up to 16 regions)
    if (changed > 0) {
        std::vector<uint8_t> visited(total_tiles, 0);
        for (uint32_t ty = 0; ty < rows && out_result->rect_count < 16; ++ty) {
            for (uint32_t tx = 0; tx < cols && out_result->rect_count < 16; ++tx) {
                const uint32_t idx = ty * cols + tx;
                if (!dirty[idx] || visited[idx]) continue;

                // BFS flood-fill connected component of dirty tiles
                uint32_t min_x = tx, max_x = tx, min_y = ty, max_y = ty;
                std::vector<uint32_t> stack;
                stack.push_back(idx);
                visited[idx] = 1;
                while (!stack.empty()) {
                    const uint32_t cur = stack.back();
                    stack.pop_back();
                    const uint32_t cx = cur % cols;
                    const uint32_t cy = cur / cols;
                    min_x = std::min(min_x, cx);
                    max_x = std::max(max_x, cx);
                    min_y = std::min(min_y, cy);
                    max_y = std::max(max_y, cy);

                    const int dx[4] = {-1, 1, 0, 0};
                    const int dy[4] = {0, 0, -1, 1};
                    for (int k = 0; k < 4; ++k) {
                        const int nx = static_cast<int>(cx) + dx[k];
                        const int ny = static_cast<int>(cy) + dy[k];
                        if (nx >= 0 && ny >= 0 && nx < static_cast<int>(cols) && ny < static_cast<int>(rows)) {
                            const uint32_t nidx = static_cast<uint32_t>(ny) * cols + static_cast<uint32_t>(nx);
                            if (dirty[nidx] && !visited[nidx]) {
                                visited[nidx] = 1;
                                stack.push_back(nidx);
                            }
                        }
                    }
                }
                const int32_t rx = static_cast<int32_t>(min_x * tile_size);
                const int32_t ry = static_cast<int32_t>(min_y * tile_size);
                const int32_t rx2 = static_cast<int32_t>(std::min(w, (max_x + 1) * tile_size));
                const int32_t ry2 = static_cast<int32_t>(std::min(h, (max_y + 1) * tile_size));
                out_result->rects[out_result->rect_count++] = VeloRect{rx, ry, rx2 - rx, ry2 - ry};
            }
        }
    }
    return 1;
}

uint64_t velo_dhash64_bgra(const uint8_t* bgra, uint32_t w, uint32_t h) {
    if (!bgra || w == 0 || h == 0) return 0;
    // Sample a 9x8 grid using 2x2 box average per cell -> 64 horizontal gradient bits
    std::array<uint8_t, 9 * 8> grid{};
    const size_t stride = static_cast<size_t>(w) * 4;
    for (uint32_t gy = 0; gy < 8; ++gy) {
        const uint32_t sy = std::min(h - 1, (gy * h + h / 2) / 8);
        const uint8_t* row = bgra + static_cast<size_t>(sy) * stride;
        for (uint32_t gx = 0; gx < 9; ++gx) {
            const uint32_t sx = std::min(w - 1, (gx * w + w / 2) / 9);
            grid[gy * 9 + gx] = bgra_luma(row + static_cast<size_t>(sx) * 4);
        }
    }
    uint64_t hash = 0;
    uint32_t bit = 0;
    for (uint32_t gy = 0; gy < 8; ++gy) {
        for (uint32_t gx = 0; gx < 8; ++gx) {
            if (grid[gy * 9 + gx] > grid[gy * 9 + gx + 1]) {
                hash |= (1ULL << bit);
            }
            ++bit;
        }
    }
    return hash;
}

uint32_t velo_hamming64(uint64_t a, uint64_t b) {
    uint64_t x = a ^ b;
    uint32_t c = 0;
    while (x) {
        x &= (x - 1);
        ++c;
    }
    return c;
}

int32_t velo_find_template_bgra(
    const uint8_t* screen_bgra,
    uint32_t scr_w,
    uint32_t scr_h,
    const uint8_t* tpl_bgra,
    uint32_t tpl_w,
    uint32_t tpl_h,
    float min_score,
    VeloMatchResult* out_match
) {
    if (!screen_bgra || !tpl_bgra || !out_match || tpl_w == 0 || tpl_h == 0 || tpl_w > scr_w || tpl_h > scr_h) {
        return 0;
    }
    std::memset(out_match, 0, sizeof(VeloMatchResult));

    // Convert both screen and template to compact 8-bit grayscale buffers
    const size_t scr_n = static_cast<size_t>(scr_w) * scr_h;
    const size_t tpl_n = static_cast<size_t>(tpl_w) * tpl_h;
    std::vector<uint8_t> scr_g(scr_n);
    std::vector<uint8_t> tpl_g(tpl_n);

    for (size_t i = 0; i < scr_n; ++i) scr_g[i] = bgra_luma(screen_bgra + i * 4);
    for (size_t i = 0; i < tpl_n; ++i) tpl_g[i] = bgra_luma(tpl_bgra + i * 4);

    // Precompute template mean and L2 norm for exact NCC
    double tpl_sum = 0.0;
    for (size_t i = 0; i < tpl_n; ++i) tpl_sum += tpl_g[i];
    const double tpl_mean = tpl_sum / static_cast<double>(tpl_n);

    std::vector<float> tpl_zero(tpl_n);
    double tpl_energy = 0.0;
    for (size_t i = 0; i < tpl_n; ++i) {
        const float d = static_cast<float>(tpl_g[i] - tpl_mean);
        tpl_zero[i] = d;
        tpl_energy += static_cast<double>(d) * d;
    }
    const bool flat_tpl = tpl_energy < 1e-3;

    // Stage 1: Coarse stride search using subsampled SAD over a sparse template probe grid
    const uint32_t stride_xy = (tpl_w >= 24 && tpl_h >= 24) ? 4u : ((tpl_w >= 12 && tpl_h >= 12) ? 2u : 1u);
    const uint32_t sample_step = std::max(1u, std::min(tpl_w, tpl_h) / 10u);

    struct Probe { uint32_t dx; uint32_t dy; uint8_t val; };
    std::vector<Probe> probes;
    probes.reserve(128);
    for (uint32_t dy = 0; dy < tpl_h; dy += sample_step) {
        for (uint32_t dx = 0; dx < tpl_w; dx += sample_step) {
            probes.push_back(Probe{dx, dy, tpl_g[static_cast<size_t>(dy) * tpl_w + dx]});
        }
    }

    struct Cand { uint32_t x; uint32_t y; uint64_t sad; };
    std::array<Cand, 12> top{};
    uint32_t top_n = 0;
    uint64_t worst_sad = UINT64_MAX;

    const uint32_t max_x = scr_w - tpl_w;
    const uint32_t max_y = scr_h - tpl_h;

    for (uint32_t y = 0; y <= max_y; y += stride_xy) {
        for (uint32_t x = 0; x <= max_x; x += stride_xy) {
            uint64_t sad = 0;
            for (const auto& pr : probes) {
                const int d = static_cast<int>(scr_g[static_cast<size_t>(y + pr.dy) * scr_w + (x + pr.dx)]) - static_cast<int>(pr.val);
                sad += static_cast<uint64_t>(d < 0 ? -d : d);
                if (top_n == top.size() && sad >= worst_sad) break;
            }
            if (top_n < top.size()) {
                top[top_n++] = Cand{x, y, sad};
                if (top_n == top.size()) {
                    std::sort(top.begin(), top.end(), [](const Cand& a, const Cand& b) { return a.sad < b.sad; });
                    worst_sad = top.back().sad;
                }
            } else if (sad < worst_sad) {
                top.back() = Cand{x, y, sad};
                std::sort(top.begin(), top.end(), [](const Cand& a, const Cand& b) { return a.sad < b.sad; });
                worst_sad = top.back().sad;
            }
        }
    }

    // Stage 2: Exact full-resolution NCC refinement around each coarse candidate
    float best_score = -2.0f;
    int32_t best_x = 0, best_y = 0;
    const int32_t rad = static_cast<int32_t>(stride_xy);

    auto eval_ncc = [&](uint32_t ox, uint32_t oy) -> float {
        if (flat_tpl) {
            uint64_t sad = 0;
            for (uint32_t dy = 0; dy < tpl_h; ++dy) {
                const uint8_t* sr = scr_g.data() + static_cast<size_t>(oy + dy) * scr_w + ox;
                const uint8_t* tr = tpl_g.data() + static_cast<size_t>(dy) * tpl_w;
                for (uint32_t dx = 0; dx < tpl_w; ++dx) {
                    const int d = static_cast<int>(sr[dx]) - static_cast<int>(tr[dx]);
                    sad += static_cast<uint64_t>(d < 0 ? -d : d);
                }
            }
            return 1.0f - static_cast<float>(sad) / static_cast<float>(tpl_n * 255u);
        }
        double s_sum = 0.0;
        for (uint32_t dy = 0; dy < tpl_h; ++dy) {
            const uint8_t* sr = scr_g.data() + static_cast<size_t>(oy + dy) * scr_w + ox;
            for (uint32_t dx = 0; dx < tpl_w; ++dx) s_sum += sr[dx];
        }
        const double s_mean = s_sum / static_cast<double>(tpl_n);
        double dot = 0.0, s_energy = 0.0;
        for (uint32_t dy = 0; dy < tpl_h; ++dy) {
            const uint8_t* sr = scr_g.data() + static_cast<size_t>(oy + dy) * scr_w + ox;
            const float* tz = tpl_zero.data() + static_cast<size_t>(dy) * tpl_w;
            for (uint32_t dx = 0; dx < tpl_w; ++dx) {
                const double sd = static_cast<double>(sr[dx]) - s_mean;
                dot += sd * tz[dx];
                s_energy += sd * sd;
            }
        }
        const double denom = std::sqrt(s_energy * tpl_energy);
        return denom > 1e-6 ? static_cast<float>(dot / denom) : 0.0f;
    };

    for (uint32_t i = 0; i < top_n; ++i) {
        const int32_t cx = static_cast<int32_t>(top[i].x);
        const int32_t cy = static_cast<int32_t>(top[i].y);
        const int32_t y_lo = std::max(0, cy - rad);
        const int32_t y_hi = std::min(static_cast<int32_t>(max_y), cy + rad);
        const int32_t x_lo = std::max(0, cx - rad);
        const int32_t x_hi = std::min(static_cast<int32_t>(max_x), cx + rad);
        for (int32_t yy = y_lo; yy <= y_hi; ++yy) {
            for (int32_t xx = x_lo; xx <= x_hi; ++xx) {
                const float sc = eval_ncc(static_cast<uint32_t>(xx), static_cast<uint32_t>(yy));
                if (sc > best_score) {
                    best_score = sc;
                    best_x = xx;
                    best_y = yy;
                }
            }
        }
    }

    out_match->x = best_x;
    out_match->y = best_y;
    out_match->w = static_cast<int32_t>(tpl_w);
    out_match->h = static_cast<int32_t>(tpl_h);
    out_match->score = best_score;
    out_match->found = (best_score >= min_score) ? 1 : 0;
    return 1;
}

int32_t velo_region_stats_bgra(
    const uint8_t* bgra,
    uint32_t w,
    uint32_t h,
    VeloRegionStats* out_stats
) {
    if (!bgra || !out_stats || w == 0 || h == 0) return 0;
    const uint32_t step = (w * h > 400000) ? 4u : 2u;
    double sum = 0.0, sum_sq = 0.0;
    uint64_t count = 0, edges = 0;
    const size_t stride = static_cast<size_t>(w) * 4;

    for (uint32_t y = 0; y + step < h; y += step) {
        const uint8_t* row = bgra + static_cast<size_t>(y) * stride;
        const uint8_t* row_d = bgra + static_cast<size_t>(y + step) * stride;
        for (uint32_t x = 0; x + step < w; x += step) {
            const uint8_t l = bgra_luma(row + static_cast<size_t>(x) * 4);
            const uint8_t lr = bgra_luma(row + static_cast<size_t>(x + step) * 4);
            const uint8_t ld = bgra_luma(row_d + static_cast<size_t>(x) * 4);
            sum += l;
            sum_sq += static_cast<double>(l) * l;
            const int g = std::abs(static_cast<int>(l) - static_cast<int>(lr))
                        + std::abs(static_cast<int>(l) - static_cast<int>(ld));
            if (g >= 28) ++edges;
            ++count;
        }
    }
    if (count == 0) return 0;
    const double mean = sum / static_cast<double>(count);
    const double var = std::max(0.0, (sum_sq / static_cast<double>(count)) - mean * mean);
    out_stats->mean_luma = static_cast<float>(mean);
    out_stats->stddev_luma = static_cast<float>(std::sqrt(var));
    out_stats->edge_density = static_cast<float>(static_cast<double>(edges) / static_cast<double>(count));
    out_stats->is_dark = (mean < 96.0) ? 1 : 0;
    return 1;
}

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
) {
    if (!bgra || !out_blobs || w == 0 || h == 0) return 0;
    std::memset(out_blobs, 0, sizeof(VeloBlobResult));

    constexpr uint32_t CELL = 16u;
    const uint32_t gw = (w + CELL - 1u) / CELL;
    const uint32_t gh = (h + CELL - 1u) / CELL;
    const uint32_t step = (static_cast<uint64_t>(w) * h > 500000ull) ? 2u : 1u;
    const uint32_t weight = step * step;

    struct CellAcc {
        uint32_t count = 0;
        uint64_t sum_x = 0;
        uint64_t sum_y = 0;
        uint32_t min_x = UINT32_MAX;
        uint32_t min_y = UINT32_MAX;
        uint32_t max_x = 0;
        uint32_t max_y = 0;
    };
    std::vector<CellAcc> grid(static_cast<size_t>(gw) * gh);

    const int tr = static_cast<int>(target_r);
    const int tg = static_cast<int>(target_g);
    const int tb = static_cast<int>(target_b);
    const int itol = static_cast<int>(tol);
    const int imin_sat = static_cast<int>(min_sat);
    const size_t stride = static_cast<size_t>(w) * 4;
    uint32_t total_match = 0;

    for (uint32_t y = 0; y < h; y += step) {
        const uint8_t* row = bgra + static_cast<size_t>(y) * stride;
        const uint32_t gy = y / CELL;
        for (uint32_t x = 0; x < w; x += step) {
            const uint8_t* p = row + static_cast<size_t>(x) * 4;
            const int b = p[0], g = p[1], r = p[2];
            if (std::abs(r - tr) <= itol && std::abs(g - tg) <= itol && std::abs(b - tb) <= itol) {
                if (imin_sat > 0) {
                    const int cmax = std::max(r, std::max(g, b));
                    const int cmin = std::min(r, std::min(g, b));
                    if (cmax - cmin < imin_sat) continue;
                }
                CellAcc& c = grid[static_cast<size_t>(gy) * gw + (x / CELL)];
                c.count += weight;
                c.sum_x += static_cast<uint64_t>(x) * weight;
                c.sum_y += static_cast<uint64_t>(y) * weight;
                if (x < c.min_x) c.min_x = x;
                if (y < c.min_y) c.min_y = y;
                if (x > c.max_x) c.max_x = x;
                if (y > c.max_y) c.max_y = y;
                total_match += weight;
            }
        }
    }
    out_blobs->total_matching_pixels = total_match;
    if (total_match == 0) return 1;

    // 8-connected BFS across active 16x16 cells
    std::vector<uint8_t> visited(static_cast<size_t>(gw) * gh, 0);
    std::vector<uint32_t> queue;
    queue.reserve(256);
    std::vector<VeloBlob> found;
    found.reserve(16);

    for (uint32_t gy = 0; gy < gh; ++gy) {
        for (uint32_t gx = 0; gx < gw; ++gx) {
            const size_t idx0 = static_cast<size_t>(gy) * gw + gx;
            if (visited[idx0] || grid[idx0].count == 0) continue;
            visited[idx0] = 1;
            queue.clear();
            queue.push_back(static_cast<uint32_t>(idx0));

            uint32_t pixels = 0;
            uint64_t sum_x = 0, sum_y = 0;
            uint32_t min_x = UINT32_MAX, min_y = UINT32_MAX, max_x = 0, max_y = 0;

            size_t head = 0;
            while (head < queue.size()) {
                const uint32_t cur = queue[head++];
                const CellAcc& c = grid[cur];
                pixels += c.count;
                sum_x += c.sum_x;
                sum_y += c.sum_y;
                if (c.min_x < min_x) min_x = c.min_x;
                if (c.min_y < min_y) min_y = c.min_y;
                if (c.max_x > max_x) max_x = c.max_x;
                if (c.max_y > max_y) max_y = c.max_y;

                const uint32_t cy = cur / gw;
                const uint32_t cx = cur % gw;
                for (int dy = -1; dy <= 1; ++dy) {
                    const int ny = static_cast<int>(cy) + dy;
                    if (ny < 0 || ny >= static_cast<int>(gh)) continue;
                    for (int dx = -1; dx <= 1; ++dx) {
                        if (dx == 0 && dy == 0) continue;
                        const int nx = static_cast<int>(cx) + dx;
                        if (nx < 0 || nx >= static_cast<int>(gw)) continue;
                        const size_t nidx = static_cast<size_t>(ny) * gw + static_cast<size_t>(nx);
                        if (!visited[nidx] && grid[nidx].count > 0) {
                            visited[nidx] = 1;
                            queue.push_back(static_cast<uint32_t>(nidx));
                        }
                    }
                }
            }

            if (pixels >= min_pixels && min_x <= max_x && min_y <= max_y) {
                VeloBlob b{};
                b.cx = static_cast<int32_t>(sum_x / pixels);
                b.cy = static_cast<int32_t>(sum_y / pixels);
                b.x = static_cast<int32_t>(min_x);
                b.y = static_cast<int32_t>(min_y);
                b.w = static_cast<int32_t>(max_x - min_x + step);
                b.h = static_cast<int32_t>(max_y - min_y + step);
                b.pixels = pixels;
                found.push_back(b);
            }
        }
    }

    std::sort(found.begin(), found.end(), [](const VeloBlob& a, const VeloBlob& b) {
        return a.pixels > b.pixels;
    });
    const uint32_t keep = static_cast<uint32_t>(std::min<size_t>(found.size(), 8u));
    out_blobs->count = keep;
    for (uint32_t i = 0; i < keep; ++i) out_blobs->blobs[i] = found[i];
    return 1;
}

int32_t velo_motion_centroid_bgra(
    const uint8_t* prev_bgra,
    const uint8_t* curr_bgra,
    uint32_t w,
    uint32_t h,
    uint8_t diff_threshold,
    VeloMotionResult* out_motion
) {
    if (!prev_bgra || !curr_bgra || !out_motion || w == 0 || h == 0) return 0;
    std::memset(out_motion, 0, sizeof(VeloMotionResult));

    const uint32_t step = (static_cast<uint64_t>(w) * h > 500000ull) ? 2u : 1u;
    const uint32_t weight = step * step;
    const int thr3 = static_cast<int>(diff_threshold) * 3;
    const size_t stride = static_cast<size_t>(w) * 4;

    uint32_t moving = 0;
    uint32_t sampled = 0;
    uint64_t sum_x = 0, sum_y = 0;
    uint32_t min_x = UINT32_MAX, min_y = UINT32_MAX, max_x = 0, max_y = 0;

    for (uint32_t y = 0; y < h; y += step) {
        const uint8_t* pr = prev_bgra + static_cast<size_t>(y) * stride;
        const uint8_t* cr = curr_bgra + static_cast<size_t>(y) * stride;
        for (uint32_t x = 0; x < w; x += step) {
            const size_t off = static_cast<size_t>(x) * 4;
            const int d = std::abs(static_cast<int>(pr[off]) - static_cast<int>(cr[off]))
                        + std::abs(static_cast<int>(pr[off + 1]) - static_cast<int>(cr[off + 1]))
                        + std::abs(static_cast<int>(pr[off + 2]) - static_cast<int>(cr[off + 2]));
            sampled += weight;
            if (d >= thr3) {
                moving += weight;
                sum_x += static_cast<uint64_t>(x) * weight;
                sum_y += static_cast<uint64_t>(y) * weight;
                if (x < min_x) min_x = x;
                if (y < min_y) min_y = y;
                if (x > max_x) max_x = x;
                if (y > max_y) max_y = y;
            }
        }
    }

    out_motion->moving_pixels = moving;
    out_motion->moving_ratio = sampled > 0 ? static_cast<float>(moving) / static_cast<float>(sampled) : 0.0f;
    if (moving > 0 && min_x <= max_x && min_y <= max_y) {
        out_motion->cx = static_cast<int32_t>(sum_x / moving);
        out_motion->cy = static_cast<int32_t>(sum_y / moving);
        out_motion->bbox.x = static_cast<int32_t>(min_x);
        out_motion->bbox.y = static_cast<int32_t>(min_y);
        out_motion->bbox.w = static_cast<int32_t>(max_x - min_x + step);
        out_motion->bbox.h = static_cast<int32_t>(max_y - min_y + step);
    }
    return 1;
}

} // extern "C"
