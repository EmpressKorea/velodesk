//! Text on screen with the Windows OCR engine (built in, offline, Korean and English from the user's
//! language list). Finds a phrase and returns where it is, so the AI can click words it can see.
use crate::capture::{Frame, Rect};
use crate::util::*;
use serde_json::{json, Value};
use windows::core::HSTRING;
use windows::Globalization::Language;
use windows::Graphics::Imaging::{BitmapPixelFormat, SoftwareBitmap};
use windows::Media::Ocr::OcrEngine;
use windows::Security::Cryptography::CryptographicBuffer;

pub struct Word {
    pub text: String,
    pub rect: Rect,
}
pub struct Line {
    pub text: String,
    pub words: Vec<Word>,
}

fn engine(lang: Option<&str>) -> R<OcrEngine> {
    match lang {
        Some(l) if !l.is_empty() => {
            let language = Language::CreateLanguage(&HSTRING::from(l)).or_err("language tag")?;
            OcrEngine::TryCreateFromLanguage(&language).or_err(&format!("Windows OCR has no '{l}' language pack"))
        }
        _ => OcrEngine::TryCreateFromUserProfileLanguages().or_err("Windows OCR is not available"),
    }
}

/// Recognise the frame; word boxes come back in screen pixels.
pub fn recognize(f: &Frame, lang: Option<&str>) -> R<Vec<Line>> {
    let eng = engine(lang)?;
    let max = OcrEngine::MaxImageDimension().unwrap_or(2600).max(1000);
    // Small text reads better a little larger; very large frames must shrink to the engine limit.
    let longest = f.w.max(f.h);
    let scale = if longest > max { max as f64 / longest as f64 } else if longest <= max / 2 { 2.0 } else { 1.0 };
    let (bw, bh, data) = if (scale - 1.0).abs() < f64::EPSILON {
        (f.w, f.h, f.bgra.clone())
    } else {
        let (w, h) = (((f.w as f64) * scale).round().max(1.0) as u32, ((f.h as f64) * scale).round().max(1.0) as u32);
        let img = image::RgbaImage::from_raw(f.w, f.h, f.bgra.clone()).or_err("frame")?;
        let resized = image::imageops::resize(&img, w, h, image::imageops::FilterType::CatmullRom);
        (w, h, resized.into_raw())
    };
    let mut bgra = data;
    for p in bgra.chunks_exact_mut(4) {
        p[3] = 255;
    }
    let buffer = CryptographicBuffer::CreateFromByteArray(&bgra).or_err("OCR buffer")?;
    let bitmap = SoftwareBitmap::CreateCopyFromBuffer(&buffer, BitmapPixelFormat::Bgra8, bw as i32, bh as i32).or_err("OCR bitmap")?;
    let result = eng.RecognizeAsync(&bitmap).or_err("OCR start")?.get().or_err("OCR")?;
    let mut lines = Vec::new();
    for line in result.Lines().or_err("OCR lines")? {
        let mut words = Vec::new();
        for w in line.Words().or_err("OCR words")? {
            let r = w.BoundingRect().or_err("OCR box")?;
            let rect = Rect {
                x: f.origin.x + (r.X as f64 / scale).round() as i32,
                y: f.origin.y + (r.Y as f64 / scale).round() as i32,
                w: (r.Width as f64 / scale).round().max(1.0) as i32,
                h: (r.Height as f64 / scale).round().max(1.0) as i32,
            };
            words.push(Word { text: w.Text().map(|t| t.to_string()).unwrap_or_default(), rect });
        }
        lines.push(Line { text: line.Text().map(|t| t.to_string()).unwrap_or_default(), words });
    }
    Ok(lines)
}

fn union(words: &[Word]) -> Rect {
    let l = words.iter().map(|w| w.rect.x).min().unwrap_or(0);
    let t = words.iter().map(|w| w.rect.y).min().unwrap_or(0);
    let r = words.iter().map(|w| w.rect.x + w.rect.w).max().unwrap_or(0);
    let b = words.iter().map(|w| w.rect.y + w.rect.h).max().unwrap_or(0);
    Rect { x: l, y: t, w: r - l, h: b - t }
}

/// Every place the phrase appears (spaces and case ignored, so Korean/CJK word splits do not matter).
pub fn find(lines: &[Line], phrase: &str) -> Vec<(String, Rect)> {
    let q = norm(phrase);
    let mut hits = Vec::new();
    if q.is_empty() {
        return hits;
    }
    for line in lines {
        // map each normalized char back to its word
        let mut joined = String::new();
        let mut owner: Vec<usize> = Vec::new();
        for (i, w) in line.words.iter().enumerate() {
            for c in norm(&w.text).chars() {
                joined.push(c);
                owner.push(i);
            }
        }
        let chars: Vec<char> = joined.chars().collect();
        let qc: Vec<char> = q.chars().collect();
        if qc.len() > chars.len() {
            continue;
        }
        let mut s = 0;
        while s + qc.len() <= chars.len() {
            if chars[s..s + qc.len()] == qc[..] {
                let (a, b) = (owner[s], owner[s + qc.len() - 1]);
                let span = &line.words[a..=b];
                let text: Vec<&str> = span.iter().map(|w| w.text.as_str()).collect();
                hits.push((text.join(" "), union(span)));
                s += qc.len();
            } else {
                s += 1;
            }
        }
    }
    hits.sort_by_key(|(_, r)| (r.y / 8, r.x));
    hits
}

pub fn lines_json(lines: &[Line]) -> Value {
    Value::Array(lines.iter().map(|l| json!({"text": l.text, "rect": union(&l.words).json()})).collect())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn w(t: &str, x: i32) -> Word {
        Word { text: t.into(), rect: Rect { x, y: 10, w: 20, h: 10 } }
    }
    #[test]
    fn phrase_spans_words() {
        let lines = vec![Line { text: "파일 저 장 하기".into(), words: vec![w("파일", 0), w("저", 30), w("장", 60), w("하기", 90)] }];
        let hits = find(&lines, "저장");
        assert_eq!(hits.len(), 1);
        assert_eq!(hits[0].1, Rect { x: 30, y: 10, w: 50, h: 10 });
        assert_eq!(find(&lines, "SAVE").len(), 0);
        assert_eq!(find(&lines, "파일저장하기").len(), 1);
    }
}
