//! Set-of-Mark drawing: numbered boxes on the screenshot image itself (not on the screen), so a model can
//! say "click 12" instead of guessing pixels. Technique: Set-of-Mark prompting (Yang et al. 2023,
//! arXiv 2310.11441) with UI Automation boxes as in Microsoft UFO (github.com/microsoft/UFO).
use crate::capture::Rect;
use image::{Rgb, RgbImage};

const DIGITS: [[u8; 5]; 10] = [
    [0b111, 0b101, 0b101, 0b101, 0b111],
    [0b010, 0b110, 0b010, 0b010, 0b111],
    [0b111, 0b001, 0b111, 0b100, 0b111],
    [0b111, 0b001, 0b111, 0b001, 0b111],
    [0b101, 0b101, 0b111, 0b001, 0b001],
    [0b111, 0b100, 0b111, 0b001, 0b111],
    [0b111, 0b100, 0b111, 0b101, 0b111],
    [0b111, 0b001, 0b010, 0b010, 0b010],
    [0b111, 0b101, 0b111, 0b101, 0b111],
    [0b111, 0b101, 0b111, 0b001, 0b111],
];
const PALETTE: [[u8; 3]; 6] = [[230, 25, 75], [0, 130, 200], [245, 130, 48], [145, 30, 180], [60, 140, 60], [200, 0, 120]];

fn put(img: &mut RgbImage, x: i32, y: i32, c: [u8; 3]) {
    if x >= 0 && y >= 0 && (x as u32) < img.width() && (y as u32) < img.height() {
        img.put_pixel(x as u32, y as u32, Rgb(c));
    }
}

fn frame(img: &mut RgbImage, r: &Rect, c: [u8; 3]) {
    for t in 0..2 {
        for x in r.x..r.x + r.w {
            put(img, x, r.y + t, c);
            put(img, x, r.y + r.h - 1 - t, c);
        }
        for y in r.y..r.y + r.h {
            put(img, r.x + t, y, c);
            put(img, r.x + r.w - 1 - t, y, c);
        }
    }
}

fn tag(img: &mut RgbImage, x: i32, y: i32, n: usize, c: [u8; 3]) {
    let s = 2; // pixel size
    let digits: Vec<usize> = n.to_string().bytes().map(|b| (b - b'0') as usize).collect();
    let w = digits.len() as i32 * 4 * s + s;
    let h = 7 * s;
    for yy in 0..h {
        for xx in 0..w {
            put(img, x + xx, y + yy, c);
        }
    }
    for (i, d) in digits.iter().enumerate() {
        for (row, bits) in DIGITS[*d].iter().enumerate() {
            for col in 0..3 {
                if bits >> (2 - col) & 1 == 1 {
                    for a in 0..s {
                        for b in 0..s {
                            put(img, x + s + (i as i32 * 4 + col) * s + a, y + s + row as i32 * s + b, [255, 255, 255]);
                        }
                    }
                }
            }
        }
    }
}

fn tag_size(n: usize) -> (i32, i32) {
    let s = 2;
    (n.to_string().len() as i32 * 4 * s + s, 7 * s)
}

fn overlaps(a: &Rect, b: &Rect) -> bool {
    a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h
}

/// Pick a spot for a number tag next to its box that does not cover a tag already drawn.
pub fn place(ir: &Rect, tw: i32, th: i32, iw: i32, ih: i32, taken: &[Rect]) -> Rect {
    let candidates = [
        (ir.x, ir.y - th),                     // above, left
        (ir.x + 2, ir.y + 2),                  // inside, top left
        (ir.x + ir.w - tw, ir.y - th),         // above, right
        (ir.x + ir.w - tw - 2, ir.y + 2),      // inside, top right
        (ir.x, ir.y + ir.h),                   // below, left
        (ir.x - tw, ir.y),                     // left side
        (ir.x + ir.w, ir.y),                   // right side
        (ir.x + ir.w - tw - 2, ir.y + ir.h - th - 2), // inside, bottom right
    ];
    let fit = |(x, y): (i32, i32)| Rect { x: x.clamp(0, (iw - tw).max(0)), y: y.clamp(0, (ih - th).max(0)), w: tw, h: th };
    for c in candidates {
        let r = fit(c);
        if !taken.iter().any(|t| overlaps(t, &r)) {
            return r;
        }
    }
    fit(candidates[0])
}

/// Draw boxes given in screen pixels onto an image that shows `origin` scaled to the image size.
/// Boxes first, then the number tags on top, each placed where it covers no other tag.
pub fn draw(img: &mut RgbImage, origin: &Rect, boxes: &[(usize, Rect)]) {
    let sx = img.width() as f64 / origin.w as f64;
    let sy = img.height() as f64 / origin.h as f64;
    let (iw, ih) = (img.width() as i32, img.height() as i32);
    let mapped: Vec<(usize, Rect)> = boxes
        .iter()
        .map(|(id, r)| {
            (
                *id,
                Rect {
                    x: ((r.x - origin.x) as f64 * sx).round() as i32,
                    y: ((r.y - origin.y) as f64 * sy).round() as i32,
                    w: ((r.w as f64 * sx).round() as i32).max(3),
                    h: ((r.h as f64 * sy).round() as i32).max(3),
                },
            )
        })
        .collect();
    for (id, ir) in &mapped {
        frame(img, ir, PALETTE[id % PALETTE.len()]);
    }
    let mut taken: Vec<Rect> = Vec::with_capacity(mapped.len());
    for (id, ir) in &mapped {
        let (tw, th) = tag_size(*id);
        let spot = place(ir, tw, th, iw, ih, &taken);
        tag(img, spot.x, spot.y, *id, PALETTE[id % PALETTE.len()]);
        taken.push(spot);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn draws_inside_bounds() {
        let mut img = RgbImage::new(100, 50);
        let origin = Rect { x: 1000, y: 500, w: 200, h: 100 };
        draw(&mut img, &origin, &[(7, Rect { x: 1020, y: 520, w: 40, h: 20 }), (123, Rect { x: 1190, y: 590, w: 50, h: 50 })]);
        assert_ne!(img.get_pixel(10, 10), &Rgb([0, 0, 0]));
    }

    #[test]
    fn tags_do_not_cover_each_other() {
        let taken = vec![Rect { x: 0, y: 0, w: 10, h: 14 }];
        let r = place(&Rect { x: 0, y: 14, w: 40, h: 20 }, 10, 14, 200, 100, &taken);
        assert!(!overlaps(&r, &taken[0]));
        // a tag never leaves the image
        let r = place(&Rect { x: 195, y: 95, w: 4, h: 4 }, 18, 14, 200, 100, &[]);
        assert!(r.x + r.w <= 200 && r.y + r.h <= 100);
    }
}
