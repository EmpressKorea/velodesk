//! The act engine: turn steps into input. A step says what to do and where: image pixels of the last
//! screenshot, screen pixels, 0..1000 units, a numbered control from the last listing, a control name
//! (UI Automation) or words on screen (OCR). Steps run under the takeover guard and are audited.
use crate::capture::{self, Rect, Target};
use crate::guard::Guard;
use crate::input::{self, Button};
use crate::util::*;
use crate::{audit, clip, launch, ocr, overlay, uia, win};
use serde_json::{json, Value};

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Coords {
    Image,
    Screen,
    Units,
}

impl Coords {
    pub fn parse(s: &str) -> R<Coords> {
        match s.to_ascii_lowercase().as_str() {
            "image" | "img" => Ok(Coords::Image),
            "screen" | "pixels" | "px" => Ok(Coords::Screen),
            "units" | "unit" | "1000" => Ok(Coords::Units),
            other => Err(format!("coords must be image, screen or units, not '{other}'")),
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Geometry {
    pub origin: Rect,
    pub img_w: u32,
    pub img_h: u32,
}

impl Geometry {
    pub fn to_screen(&self, x: f64, y: f64) -> (i32, i32) {
        (
            self.origin.x + (x * self.origin.w as f64 / self.img_w as f64).round() as i32,
            self.origin.y + (y * self.origin.h as f64 / self.img_h as f64).round() as i32,
        )
    }
    pub fn to_image(&self, sx: i32, sy: i32) -> (i32, i32) {
        (
            ((sx - self.origin.x) as f64 * self.img_w as f64 / self.origin.w as f64).round() as i32,
            ((sy - self.origin.y) as f64 * self.img_h as f64 / self.origin.h as f64).round() as i32,
        )
    }
    fn path() -> std::path::PathBuf {
        data_dir().join("last-capture.json")
    }
    pub fn save(&self) {
        let v = json!({"origin": self.origin.json(), "img_w": self.img_w, "img_h": self.img_h});
        let _ = std::fs::write(Self::path(), v.to_string());
    }
    pub fn load() -> Option<Geometry> {
        let v: Value = serde_json::from_str(&std::fs::read_to_string(Self::path()).ok()?).ok()?;
        let o = &v["origin"];
        Some(Geometry {
            origin: Rect { x: o["x"].as_i64()? as i32, y: o["y"].as_i64()? as i32, w: o["w"].as_i64()? as i32, h: o["h"].as_i64()? as i32 },
            img_w: v["img_w"].as_u64()? as u32,
            img_h: v["img_h"].as_u64()? as u32,
        })
    }
}

/// What lives between calls: the last screenshot geometry and the last control listing.
#[derive(Default)]
pub struct Session {
    pub geo: Option<Geometry>,
    pub elements: Vec<uia::El>,
    pub overlays: Vec<std::thread::JoinHandle<()>>,
}

pub struct ShotOpts {
    pub max_edge: u32,
    pub png: bool,
    pub marks: bool,
    pub cursor: bool,
    pub quality: u8,
    pub target: Target,
}

impl Default for ShotOpts {
    fn default() -> Self {
        ShotOpts { max_edge: 1600, png: false, marks: false, cursor: true, quality: 80, target: Target::Primary }
    }
}

pub fn target_from(window: Option<&str>, monitor: Option<&Value>, region: Option<&Value>) -> R<Target> {
    if let Some(w) = window.filter(|w| !w.trim().is_empty()) {
        return Ok(Target::Window(win::find(w)?.hwnd));
    }
    if let Some(r) = region.filter(|r| r.is_object()) {
        let g = |k: &str| r[k].as_f64().map(|v| v as i32).or_err(&format!("region.{k}"));
        return Ok(Target::Region(Rect { x: g("x")?, y: g("y")?, w: g("w")?, h: g("h")? }));
    }
    match monitor {
        Some(Value::String(s)) if s == "all" => Ok(Target::All),
        Some(Value::String(s)) if s == "primary" => Ok(Target::Primary),
        Some(Value::String(s)) => Ok(Target::Monitor(s.parse::<usize>().or_err("monitor")?)),
        Some(Value::Number(n)) => Ok(Target::Monitor(n.as_u64().unwrap_or(0) as usize)),
        _ => Ok(Target::Primary),
    }
}

impl Session {
    pub fn new() -> Session {
        Session { geo: Geometry::load(), ..Default::default() }
    }

    /// Capture, optionally mark controls, encode; remembers the geometry for image coordinates.
    pub fn screenshot(&mut self, o: &ShotOpts) -> R<(capture::Shot, Value)> {
        let frame = capture::capture(&o.target, o.cursor)?;
        let mut img = capture::shrink(&frame, o.max_edge);
        let geo = Geometry { origin: frame.origin, img_w: img.width(), img_h: img.height() };
        let mut meta = json!({
            "width": img.width(), "height": img.height(), "screen": frame.origin.json(),
            "coords": "x,y in this image map to the screen; act uses image coordinates by default",
        });
        let (cx, cy) = input::cursor();
        if frame.origin.contains(cx, cy) {
            let (ix, iy) = geo.to_image(cx, cy);
            meta["cursor"] = json!([ix, iy]);
        }
        if let Some(fg) = win::foreground() {
            meta["foreground"] = json!({"title": fg.title, "process": fg.process, "window": win::hwnd_text(fg.hwnd)});
        }
        if o.marks {
            let hwnd = match &o.target {
                Target::Window(h) => Some(*h),
                _ => win::foreground().map(|w| w.hwnd),
            };
            if let Some(h) = hwnd {
                let wr = capture::window_rect(h).unwrap_or(frame.origin);
                let els = uia::elements(h, false, 150, wr.intersect(&frame.origin).unwrap_or(frame.origin))?;
                let boxes: Vec<(usize, Rect)> = els.iter().enumerate().map(|(i, e)| (i + 1, e.rect)).collect();
                crate::marks::draw(&mut img, &frame.origin, &boxes);
                meta["elements"] = Value::Array(els.iter().enumerate().map(|(i, e)| el_json(e, i + 1, Some(&geo))).collect());
                self.elements = els;
            }
        }
        let bytes = capture::encode_rgb(&img, o.png, o.quality)?;
        self.geo = Some(geo);
        geo.save();
        let shot = capture::Shot { bytes, mime: if o.png { "image/png" } else { "image/jpeg" } };
        Ok((shot, meta))
    }

    pub fn list_elements(&mut self, window: Option<&str>, all: bool, max: usize) -> R<Value> {
        let w = win::find(window.unwrap_or("foreground"))?;
        let els = uia::elements(w.hwnd, all, max, w.rect)?;
        let geo = self.geo;
        let list: Vec<Value> = els.iter().enumerate().map(|(i, e)| el_json(e, i + 1, geo.as_ref())).collect();
        self.elements = els;
        Ok(json!({"window": w.json(), "count": list.len(), "elements": list,
            "use": "act with {\"action\":\"click\",\"element\":ID} or {\"action\":\"invoke\",\"element\":ID}"}))
    }

    pub fn ocr_area(&self) -> Target {
        match self.geo {
            Some(g) => Target::Region(g.origin),
            None => Target::Primary,
        }
    }

    pub fn ocr(&mut self, find: Option<&str>, window: Option<&str>, lang: Option<&str>) -> R<Value> {
        let target = match window {
            Some(w) if !w.trim().is_empty() => Target::Window(win::find(w)?.hwnd),
            _ => self.ocr_area(),
        };
        let frame = capture::capture(&target, false)?;
        let lines = ocr::recognize(&frame, lang)?;
        let geo = self.geo;
        let img_pt = |x: i32, y: i32| geo.filter(|g| g.origin.contains(x, y)).map(|g| g.to_image(x, y));
        match find {
            Some(q) => {
                let hits = ocr::find(&lines, q);
                let list: Vec<Value> = hits
                    .iter()
                    .enumerate()
                    .map(|(i, (t, r))| {
                        let (cx, cy) = r.center();
                        json!({"index": i + 1, "text": t, "rect": r.json(), "center": [cx, cy], "image_center": img_pt(cx, cy)})
                    })
                    .collect();
                Ok(json!({"query": q, "count": list.len(), "matches": list, "area": frame.origin.json()}))
            }
            None => Ok(json!({"area": frame.origin.json(), "lines": ocr::lines_json(&lines)})),
        }
    }

    /// Wait for overlay marks to finish (CLI exits only after the owner could see them).
    pub fn finish(&mut self) {
        for h in self.overlays.drain(..) {
            let _ = h.join();
        }
    }
}

/// Give the UI a moment to repaint before the after-action screenshot.
pub fn wait_settle() {
    let fast = std::env::var("OPENSKY_FAST").map(|v| v == "1").unwrap_or(false);
    sleep_ms(if fast { 120 } else { 350 });
}

pub fn wait_settle_ms(override_ms: Option<u64>) {
    match override_ms {
        Some(ms) => sleep_ms(ms.min(5000)),
        None => wait_settle(),
    }
}

pub fn el_json(e: &uia::El, id: usize, geo: Option<&Geometry>) -> Value {
    let mut v = e.json(id);
    if let Some(g) = geo {
        let (cx, cy) = e.rect.center();
        if g.origin.contains(cx, cy) {
            let (ix, iy) = g.to_image(cx, cy);
            v["image_center"] = json!([ix, iy]);
        }
    }
    v
}

fn num(v: &Value, k: &str) -> Option<f64> {
    v.get(k).and_then(|x| x.as_f64().or_else(|| x.as_str().and_then(|s| s.trim().parse().ok())))
}
fn text<'a>(v: &'a Value, k: &str) -> Option<&'a str> {
    v.get(k).and_then(|x| x.as_str())
}
fn flag(v: &Value, k: &str) -> bool {
    v.get(k).and_then(|x| x.as_bool()).unwrap_or(false)
}

/// Short human summary of a step for the audit log and the review prompt (typed text by length only).
pub fn describe(step: &Value) -> String {
    let a = text(step, "action").unwrap_or("?");
    let at = if let Some(e) = step.get("element") {
        format!(" control #{e}")
    } else if let Some(n) = text(step, "name") {
        format!(" control '{n}'")
    } else if let Some(t) = text(step, "target") {
        format!(" '{t}'")
    } else if let (Some(x), Some(y)) = (num(step, "x"), num(step, "y")) {
        format!(" at {x:.0},{y:.0}")
    } else {
        String::new()
    };
    match a {
        "type" | "write" => format!("type {} chars", text(step, "text").map(|t| t.chars().count()).unwrap_or(0)),
        "set_value" | "fill" => format!("set value ({} chars){at}", text(step, "value").map(|t| t.chars().count()).unwrap_or(0)),
        "press" | "key" | "hotkey" | "keys" => format!("press {}", text(step, "keys").or(text(step, "key")).unwrap_or("")),
        "open" | "launch" | "start" => format!("open {}", text(step, "app").unwrap_or("")),
        "focus" | "activate" => format!("focus {}", text(step, "window").unwrap_or("")),
        "clipboard" => if text(step, "set").is_some() { "set clipboard".into() } else { "read clipboard".into() },
        // never the code or the account name
        "login" | "sign_in" => format!("login {}", text(step, "site").unwrap_or("")),
        "wait" | "sleep" => {
            let what = step.get("ms").map(|m| format!("{m} ms")).or(text(step, "window").map(|w| format!("window '{w}'"))).or(text(step, "text").map(|t| format!("text '{t}'")));
            format!("wait {}", what.unwrap_or_default())
        }
        "click" | "left_click" if text(step, "text").is_some() => format!("click text '{}'", text(step, "text").unwrap_or("")),
        _ => format!("{a}{at}"),
    }
}

const POINTER_ACTIONS: &[&str] = &[
    "click", "left_click", "double_click", "doubleclick", "triple_click", "right_click", "rightclick", "context_click",
    "middle_click", "move", "hover", "mouse_move", "move_rel", "mouse_rel", "look", "drag", "left_click_drag", "mouse_down", "mouse_up", "scroll",
];
const INPUT_ACTIONS: &[&str] = &[
    "press", "key", "hotkey", "keys", "key_down", "hold", "key_up", "release", "game_hold", "hold_keys", "game_key", "scancode_press", "type", "write",
];
/// Steps that only look or draw non-interactive visual guides: never wait for the desktop lock.
const LOOK_ACTIONS: &[&str] = &["wait", "sleep", "screenshot", "cursor_position", "cursor", "label", "box", "line", "arrow", "circle", "highlight"];
pub const ACTIONS: &str = "click, double_click, triple_click, right_click, middle_click, move, drag, mouse_down, mouse_up, scroll, press, key_down, key_up, type, open, focus, window, wait, invoke, set_value, label, box, line, arrow, circle, clipboard, login, screenshot, cursor_position";

pub struct Run<'a> {
    pub session: &'a mut Session,
    pub coords: Coords,
    guard: Guard,
}

impl<'a> Run<'a> {
    fn mode(&self, step: &Value) -> R<Coords> {
        match text(step, "coords") {
            Some(c) => Coords::parse(c),
            None => Ok(self.coords),
        }
    }

    fn resolve_xy(&self, step: &Value, x: f64, y: f64) -> R<(i32, i32)> {
        match self.mode(step)? {
            Coords::Screen => Ok((x.round() as i32, y.round() as i32)),
            Coords::Image => {
                let g = self.session.geo.or_err("image coordinates need a screenshot first (or pass coords:\"screen\")")?;
                if x < 0.0 || y < 0.0 || x > g.img_w as f64 || y > g.img_h as f64 {
                    return Err(format!("{x:.0},{y:.0} is outside the last screenshot ({}x{})", g.img_w, g.img_h));
                }
                Ok(g.to_screen(x, y))
            }
            Coords::Units => {
                if !(0.0..=1000.0).contains(&x) || !(0.0..=1000.0).contains(&y) {
                    return Err("units run from 0 to 1000".into());
                }
                let area = self.session.geo.map(|g| g.origin).unwrap_or_else(capture::primary);
                Ok((area.x + (x * (area.w - 1) as f64 / 1000.0).round() as i32, area.y + (y * (area.h - 1) as f64 / 1000.0).round() as i32))
            }
        }
    }

    fn scale_len(&self, step: &Value, w: f64, h: f64) -> R<(i32, i32)> {
        Ok(match (self.mode(step)?, self.session.geo) {
            (Coords::Image, Some(g)) => ((w * g.origin.w as f64 / g.img_w as f64).round() as i32, (h * g.origin.h as f64 / g.img_h as f64).round() as i32),
            (Coords::Units, _) => {
                let a = self.session.geo.map(|g| g.origin).unwrap_or_else(capture::primary);
                ((w * a.w as f64 / 1000.0).round() as i32, (h * a.h as f64 / 1000.0).round() as i32)
            }
            _ => (w.round() as i32, h.round() as i32),
        })
    }

    fn by_name(&self, step: &Value, name: &str) -> R<(i32, i32)> {
        let w = win::find(text(step, "window").unwrap_or("foreground"))?;
        let els = uia::elements(w.hwnd, true, 600, w.rect)?;
        let e = uia::find(&els, name, text(step, "role")).ok_or_else(|| {
            let names: Vec<String> = els
                .iter()
                .filter(|e| uia::interactive(e.role) && !e.name.is_empty())
                .take(25)
                .map(|e| format!("{} '{}'", e.role, e.name))
                .collect();
            format!("no control named '{name}' in '{}'. Controls: {}", w.title, names.join(", "))
        })?;
        let (x, y) = e.rect.center();
        win::ensure_reaches(w.hwnd, x, y)?;
        Ok((x, y))
    }

    fn by_text(&self, step: &Value, phrase: &str) -> R<(i32, i32)> {
        let named = text(step, "window").map(win::find).transpose()?;
        let target = match &named {
            Some(w) => Target::Window(w.hwnd),
            None => self.session.ocr_area(),
        };
        let frame = capture::capture(&target, false)?;
        let lines = ocr::recognize(&frame, text(step, "lang"))?;
        let hits = ocr::find(&lines, phrase);
        let idx = num(step, "index").unwrap_or(1.0).max(1.0) as usize;
        match hits.get(idx - 1) {
            Some((_, r)) => {
                let (x, y) = r.center();
                if let Some(w) = &named {
                    win::ensure_reaches(w.hwnd, x, y)?;
                }
                Ok((x, y))
            }
            None => {
                let seen: Vec<String> = lines.iter().take(20).map(|l| format!("'{}'", l.text)).collect();
                Err(format!("'{phrase}' is not on screen ({} matches). Visible text: {}", hits.len(), seen.join(", ")))
            }
        }
    }

    /// Where a pointer step acts; `p` is "" for the main point or "to_" for a drag end.
    fn point(&self, step: &Value, p: &str) -> R<Option<(i32, i32)>> {
        if let Some(id) = step.get(format!("{p}element")).and_then(|v| v.as_u64()) {
            let e = self
                .session
                .elements
                .get((id as usize).saturating_sub(1))
                .filter(|_| id > 0)
                .or_err(&format!("no control #{id}; list controls (elements, or screenshot with marks) first"))?;
            return Ok(Some(e.rect.center()));
        }
        if let Some(n) = text(step, &format!("{p}name")) {
            return self.by_name(step, n).map(Some);
        }
        if let Some(t) = text(step, &format!("{p}text")) {
            return self.by_text(step, t).map(Some);
        }
        if let Some(t) = text(step, &format!("{p}target")) {
            // a control name first, then words on screen
            return match self.by_name(step, t) {
                Ok(pt) => Ok(Some(pt)),
                Err(_) => self.by_text(step, t).map(Some),
            };
        }
        match (num(step, &format!("{p}x")), num(step, &format!("{p}y"))) {
            (Some(x), Some(y)) => self.resolve_xy(step, x, y).map(Some),
            (None, None) => Ok(None),
            _ => Err(format!("give both {p}x and {p}y")),
        }
    }

    fn go(&self, step: &Value) -> R<(i32, i32)> {
        match self.point(step, "")? {
            Some((x, y)) => {
                if let Some(ms) = num(step, "glide_ms") {
                    input::glide_to(x, y, ms as u64, &|| self.guard.check())?;
                } else {
                    input::move_to(x, y)?;
                }
                Ok((x, y))
            }
            None => Ok(input::cursor()),
        }
    }

    fn with_modifiers<T>(&self, step: &Value, f: impl FnOnce() -> R<T>) -> R<T> {
        let mods = match text(step, "modifiers").or(text(step, "hold_keys")) {
            Some(m) => input::parse_chord(m)?,
            None => Vec::new(),
        };
        for &k in &mods {
            input::key(k, false)?;
        }
        let r = f();
        for &k in mods.iter().rev() {
            let _ = input::key(k, true);
        }
        r
    }

    fn wait_until(&self, step: &Value) -> R<Value> {
        let timeout = num(step, "timeout_ms").unwrap_or(10_000.0).clamp(0.0, 300_000.0) as u64;
        let gone = flag(step, "gone");
        let start = std::time::Instant::now();
        let probe: Box<dyn Fn() -> bool> = if let Some(w) = text(step, "window") {
            let w = w.to_string();
            Box::new(move || win::find(&w).is_ok())
        } else if let Some(t) = text(step, "text") {
            let t = t.to_string();
            let area = match self.session.ocr_area() {
                Target::Region(r) => Target::Region(r),
                _ => Target::Primary,
            };
            Box::new(move || {
                capture::capture(&area, false)
                    .ok()
                    .and_then(|f| ocr::recognize(&f, None).ok())
                    .map(|l| !ocr::find(&l, &t).is_empty())
                    .unwrap_or(false)
            })
        } else if let Some(n) = text(step, "name") {
            let n = n.to_string();
            let role = text(step, "role").map(str::to_string);
            Box::new(move || {
                win::foreground()
                    .and_then(|w| uia::elements(w.hwnd, true, 600, w.rect).ok())
                    .map(|els| uia::find(&els, &n, role.as_deref()).is_some())
                    .unwrap_or(false)
            })
        } else {
            let ms = num(step, "ms").unwrap_or(500.0).clamp(0.0, 120_000.0) as u64;
            self.guard.wait(ms)?;
            return Ok(json!(format!("waited {ms} ms")));
        };
        loop {
            self.guard.check()?;
            if probe() != gone {
                return Ok(json!(format!("{} after {} ms", if gone { "gone" } else { "appeared" }, start.elapsed().as_millis())));
            }
            if start.elapsed().as_millis() as u64 >= timeout {
                return Err(format!("still {} after {timeout} ms", if gone { "there" } else { "not there" }));
            }
            self.guard.wait(250)?;
        }
    }

    fn type_text(&self, step: &Value) -> R<Value> {
        let t = text(step, "text").or_err("type needs text")?;
        if uia::focused_is_password() {
            return Err("the focused field is a password box: passwords are typed by the owner only".into());
        }
        let paste = text(step, "via").map(|v| v.eq_ignore_ascii_case("paste")).unwrap_or(false) && !clip::holds_non_text();
        if paste {
            let before = clip::get_text().ok().flatten();
            clip::set_text(t)?;
            input::press_chord(&[0x11, 0x56])?;
            self.guard.wait(250)?;
            if let Some(b) = before {
                clip::set_text(&b)?;
            }
        } else {
            input::type_text(t, num(step, "delay_ms").unwrap_or(0.0) as u64, &|| self.guard.check())?;
        }
        if flag(step, "submit") || flag(step, "enter") {
            self.guard.wait(40)?;
            input::press_chord(&[0x0D])?;
        }
        Ok(json!(format!("typed {} chars{}", t.chars().count(), if paste { " (paste)" } else { "" })))
    }

    fn build_mark(&self, step: &Value, kind: &str) -> R<overlay::Mark> {
        let label = text(step, "text").or(text(step, "label")).unwrap_or("").to_string();
        let color = overlay::parse_color(text(step, "color"));
        match kind {
            "box" => {
                let (x, y) = self.resolve_xy(step, num(step, "x").or_err("box needs x")?, num(step, "y").or_err("box needs y")?)?;
                let (w, h) = self.scale_len(step, num(step, "w").or_err("box needs w")?, num(step, "h").or_err("box needs h")?)?;
                Ok(overlay::Mark::Box { rect: Rect { x, y, w, h }, text: label, color })
            }
            "line" => {
                let (x1, y1) = self.point(step, "")?.or_err("line needs x,y or target")?;
                let (x2, y2) = self.point(step, "to_")?.or_err("line needs to_x,to_y or to_target")?;
                Ok(overlay::Mark::Line { x1, y1, x2, y2, color })
            }
            "arrow" => {
                let to = self.point(step, "to_")?.or_err("arrow needs to_x/to_y or to_name/to_element/to_text")?;
                let from = self.point(step, "")?.unwrap_or((to.0 - 110, (to.1 - 70).max(24)));
                Ok(overlay::Mark::Arrow { x1: from.0, y1: from.1, x2: to.0, y2: to.1, text: label, color })
            }
            "circle" => {
                let (x, y) = self.point(step, "")?.unwrap_or_else(input::cursor);
                let r = num(step, "r").or(num(step, "radius")).unwrap_or(34.0).clamp(14.0, 300.0) as i32;
                Ok(overlay::Mark::Circle { x, y, r, text: label, color })
            }
            _ => {
                let (x, y) = self.point(step, "")?.unwrap_or_else(input::cursor);
                Ok(overlay::Mark::Label { x, y, text: label, color })
            }
        }
    }

    fn mark(&mut self, step: &Value, kind: &str) -> R<Value> {
        let ms = num(step, "ms").unwrap_or(2500.0).clamp(200.0, 20_000.0) as u32;
        let m = self.build_mark(step, kind)?;
        self.session.overlays.push(overlay::show(vec![m], ms));
        overlay::sleep_until_shown();
        Ok(json!(format!("{kind} shown for {ms} ms")))
    }

    fn element_for(&self, step: &Value) -> R<windows::Win32::UI::Accessibility::IUIAutomationElement> {
        if let Some(id) = step.get("element").and_then(|v| v.as_u64()) {
            let e = self
                .session
                .elements
                .get((id as usize).saturating_sub(1))
                .filter(|_| id > 0)
                .or_err(&format!("no control #{id}; list controls first"))?;
            return Ok(e.elem.clone());
        }
        let name = text(step, "name").or(text(step, "target")).or_err("give element (number) or name")?;
        let w = win::find(text(step, "window").unwrap_or("foreground"))?;
        let els = uia::elements(w.hwnd, true, 600, w.rect)?;
        Ok(uia::find(&els, name, text(step, "role")).or_err(&format!("no control named '{name}' in '{}'", w.title))?.elem.clone())
    }

    fn step(&mut self, step: &Value) -> R<Value> {
        let action = text(step, "action").or_err("every step needs an action")?.to_ascii_lowercase().replace('-', "_");
        match action.as_str() {
            "click" | "left_click" | "double_click" | "doubleclick" | "triple_click" | "right_click" | "rightclick" | "context_click"
            | "middle_click" => {
                let b = match action.as_str() {
                    "right_click" | "rightclick" | "context_click" => Button::Right,
                    "middle_click" => Button::Middle,
                    _ => Button::parse(text(step, "button").unwrap_or("left"))?,
                };
                let count = match action.as_str() {
                    "double_click" | "doubleclick" => 2,
                    "triple_click" => 3,
                    _ => num(step, "count").unwrap_or(1.0).clamp(1.0, 5.0) as u32,
                };
                let (x, y) = self.go(step)?;
                sleep_ms(30);
                self.guard.check()?;
                self.with_modifiers(step, || input::click(b, count, num(step, "hold_ms").unwrap_or(0.0) as u64))?;
                sleep_ms(60);
                Ok(json!(format!("{} at {x},{y}", action.replace('_', " "))))
            }
            "move" | "hover" | "mouse_move" => {
                let (x, y) = self.go(step)?;
                Ok(json!(format!("moved to {x},{y}")))
            }
            "move_rel" | "mouse_rel" | "look" => {
                let dx = num(step, "dx").unwrap_or(0.0).clamp(-4000.0, 4000.0) as i32;
                let dy = num(step, "dy").unwrap_or(0.0).clamp(-4000.0, 4000.0) as i32;
                let steps_n = num(step, "steps").unwrap_or(6.0).clamp(1.0, 120.0) as u32;
                let step_ms = num(step, "step_ms").unwrap_or(8.0).clamp(0.0, 50.0) as u64;
                input::move_rel(dx, dy, steps_n, step_ms, &|| self.guard.check())?;
                Ok(json!(format!("moved relative dx={dx} dy={dy}")))
            }
            "mouse_down" | "mouse_up" => {
                self.go(step)?;
                input::button(Button::parse(text(step, "button").unwrap_or("left"))?, action == "mouse_up")?;
                Ok(json!(action))
            }
            "drag" | "left_click_drag" => {
                let from = self.point(step, "")?.unwrap_or_else(input::cursor);
                let to = self.point(step, "to_")?.or_err("drag needs an end: to_x/to_y, to_element, to_name, to_text or to_target")?;
                input::move_to(from.0, from.1)?;
                sleep_ms(40);
                let b = Button::parse(text(step, "button").unwrap_or("left"))?;
                let ms = num(step, "ms").unwrap_or(300.0).clamp(60.0, 5000.0) as u64;
                self.with_modifiers(step, || {
                    input::button(b, false)?;
                    sleep_ms(60);
                    input::glide_to(to.0, to.1, ms, &|| self.guard.check())?;
                    sleep_ms(60);
                    input::button(b, true)
                })?;
                Ok(json!(format!("dragged {},{} -> {},{}", from.0, from.1, to.0, to.1)))
            }
            "scroll" => {
                self.go(step)?;
                let dy = num(step, "dy").or(num(step, "amount")).unwrap_or(0.0).clamp(-100.0, 100.0) as i32;
                let dx = num(step, "dx").unwrap_or(0.0).clamp(-100.0, 100.0) as i32;
                if dy == 0 && dx == 0 {
                    return Err("scroll needs dy (wheel notches, positive = down) or dx".into());
                }
                input::scroll(dy, dx)?;
                Ok(json!(format!("scrolled dy={dy} dx={dx}")))
            }
            "press" | "key" | "hotkey" | "keys" => {
                let keys = text(step, "keys").or(text(step, "key")).or_err("press needs keys, e.g. \"ctrl+s\"")?;
                let chords = input::parse_keys(keys)?;
                let times = num(step, "repeat").unwrap_or(1.0).clamp(1.0, 200.0) as u32;
                for _ in 0..times {
                    for c in &chords {
                        self.guard.check()?;
                        input::press_chord(c)?;
                        sleep_ms(35);
                    }
                }
                Ok(json!(format!("pressed {keys}{}", if times > 1 { format!(" x{times}") } else { String::new() })))
            }
            "key_down" | "hold" => {
                for k in input::parse_chord(text(step, "keys").or(text(step, "key")).or_err("key_down needs keys")?)? {
                    input::key(k, false)?;
                }
                Ok(json!("keys held (released at the end of this batch)"))
            }
            "key_up" | "release" => {
                for k in input::parse_chord(text(step, "keys").or(text(step, "key")).or_err("key_up needs keys")?)?.into_iter().rev() {
                    input::key(k, true)?;
                }
                Ok(json!("keys released"))
            }
            "game_hold" | "hold_keys" => {
                let keys_str = text(step, "keys").or(text(step, "key")).or_err("game_hold needs keys, e.g. \"w+shift\"")?;
                let keys = input::parse_chord(keys_str)?;
                let ms = num(step, "ms").or(num(step, "hold_ms")).unwrap_or(250.0).clamp(15.0, 10_000.0) as u64;
                let scancode = step.get("scancode").and_then(|v| v.as_bool()).unwrap_or(true);
                input::hold_keys(&keys, ms, scancode, &|| self.guard.check())?;
                Ok(json!(format!("held {keys_str} for {ms} ms (scancode={scancode})")))
            }
            "game_key" | "scancode_press" => {
                let keys_str = text(step, "keys").or(text(step, "key")).or_err("game_key needs keys")?;
                let keys = input::parse_chord(keys_str)?;
                let ms = num(step, "ms").unwrap_or(45.0).clamp(15.0, 2000.0) as u64;
                input::hold_keys(&keys, ms, true, &|| self.guard.check())?;
                Ok(json!(format!("game_key {keys_str} ({ms} ms)")))
            }
            "type" | "write" => self.type_text(step),
            "open" | "launch" | "start" => {
                let app = text(step, "app").or(text(step, "target")).or_err("open needs app")?;
                launch::launch(app, text(step, "args"), num(step, "wait_ms").unwrap_or(8000.0) as u64)
            }
            "focus" | "activate" | "switch" => {
                let w = win::find(text(step, "window").or(text(step, "target")).or_err("focus needs window")?)?;
                win::focus(w.hwnd)?;
                sleep_ms(120);
                Ok(json!(format!("focused '{}'", w.title)))
            }
            "window" => {
                let w = win::find(text(step, "window").unwrap_or("foreground"))?;
                let op = text(step, "op").or(text(step, "do")).or_err("window needs op")?;
                let n = |k: &str| num(step, k).map(|v| v as i32);
                win::window_op(w.hwnd, op, n("x"), n("y"), n("w"), n("h"))?;
                Ok(json!(format!("{op} '{}'", w.title)))
            }
            "wait" | "sleep" => self.wait_until(step),
            "invoke" | "press_control" => {
                let e = self.element_for(step)?;
                let how = uia::invoke(&e)?;
                sleep_ms(80);
                Ok(json!(format!("pressed control ({how})")))
            }
            "set_value" | "fill" => {
                let e = self.element_for(step)?;
                uia::set_value(&e, text(step, "value").or_err("set_value needs value")?)?;
                Ok(json!("value set"))
            }
            "label" | "box" | "line" | "arrow" | "circle" | "highlight" => {
                let kind = if action == "highlight" { "box".to_string() } else { action.clone() };
                self.mark(step, &kind)
            }
            "clipboard" => {
                if let Some(t) = text(step, "set") {
                    clip::set_text(t)?;
                    Ok(json!("clipboard set"))
                } else {
                    Ok(json!({"clipboard": clip::get_text()?}))
                }
            }
            "screenshot" => {
                if let Some(f) = text(step, "file") {
                    let o = ShotOpts { png: f.to_ascii_lowercase().ends_with(".png"), ..Default::default() };
                    let (shot, _) = self.session.screenshot(&o)?;
                    std::fs::write(f, &shot.bytes).or_err("save screenshot")?;
                    Ok(json!(format!("saved {f}")))
                } else {
                    Ok(json!("screenshot follows"))
                }
            }
            "login" | "sign_in" => Err("built-in password login is disabled in VeloDesk OSS; use browser passkeys or manual sign-in".into()),
            "cursor_position" | "cursor" => {
                let (x, y) = input::cursor();
                Ok(json!({"cursor": [x, y]}))
            }
            other => Err(format!("unknown action '{other}'. Actions: {ACTIONS}")),
        }
    }
}

/// Run a batch. `limit` caps the step count (MCP 30, scripts more).
pub fn run(session: &mut Session, steps: &[Value], coords: Coords, limit: usize) -> R<Value> {
    if steps.is_empty() {
        return Err("no steps".into());
    }
    if steps.len() > limit {
        return Err(format!("{} steps; at most {limit} per call - look at the screen between batches", steps.len()));
    }
    let summaries: Vec<String> = steps.iter().map(describe).collect();
    audit::review(&summaries.join("; "))?;
    // one AI at a time on the desktop: a batch that clicks, types, opens or moves anything waits for another
    // AI's batch instead of interleaving with it; a batch that only waits or looks never holds the desktop
    let changes = steps.iter().any(|s| !LOOK_ACTIONS.contains(&text(s, "action").unwrap_or("").to_ascii_lowercase().as_str()));
    let _desk = if changes { Some(crate::desk::acquire(crate::desk::default_wait_ms())?) } else { None };
    let needs_input = steps.iter().any(|s| {
        let a = text(s, "action").unwrap_or("").to_ascii_lowercase();
        POINTER_ACTIONS.contains(&a.as_str()) || INPUT_ACTIONS.contains(&a.as_str())
    });
    if needs_input && !win::self_elevated() {
        if let Some(fg) = win::foreground() {
            if win::process_elevated(fg.pid) == Some(true) {
                audit::log("act", json!({"steps": summaries, "error": "elevated foreground window"}));
                return Err(format!(
                    "'{}' ({}) runs as administrator, so Windows blocks input from a normal process. Focus another window, or run OpenSky elevated.",
                    fg.title, fg.process
                ));
            }
        }
    }
    let guard = Guard::start();
    let mut run = Run { session, coords, guard };
    let mut results = Vec::new();
    let n = steps.len();
    let mut failure = None;
    for (i, s) in steps.iter().enumerate() {
        if let Err(e) = run.guard.check() {
            failure = Some(format!("{e} ({i} of {n} steps done)"));
            break;
        }
        audit::set_live(
            "running",
            json!({"step": i + 1, "total": n, "summary": summaries[i], "steps": summaries}),
        );
        match run.step(s) {
            Ok(v) => results.push(v),
            Err(e) => {
                failure = Some(format!("step {} of {n} ({}): {e}", i + 1, summaries[i]));
                break;
            }
        }
    }
    input::release_all();
    drop(run);
    let done = results.len();
    audit::log("act", json!({"steps": summaries, "done": done, "error": failure}));
    if let Some(f) = failure {
        let state = if f.contains("You took control") { "paused" } else { "error" };
        audit::set_live(state, json!({"done": done, "total": n, "error": f, "steps": summaries}));
        return Err(f);
    }
    let (cx, cy) = input::cursor();
    let fg = win::foreground().map(|w| json!({"title": w.title, "process": w.process, "window": win::hwnd_text(w.hwnd)}));
    audit::set_live("done", json!({"done": done, "total": n, "summary": summaries.last().cloned().unwrap_or_default(), "cursor": [cx, cy]}));
    Ok(json!({"ok": true, "done": done, "results": results, "cursor": [cx, cy], "foreground": fg}))
}

/// Show multiple Skydive-style on-screen visual annotations in one non-blocking overlay (never takes focus or desktop lock).
pub fn annotate(session: &mut Session, items: &[Value], coords: Coords, ms: u32) -> R<Value> {
    if items.is_empty() {
        return Err("annotate needs at least one mark".into());
    }
    let guard = Guard::start();
    let run = Run { session, coords, guard };
    let mut built = Vec::with_capacity(items.len());
    for item in items.iter().take(24) {
        let kind = text(item, "kind")
            .or(text(item, "action"))
            .unwrap_or("circle")
            .to_ascii_lowercase();
        built.push(run.build_mark(item, &kind)?);
    }
    drop(run);
    let count = built.len();
    let dur = ms.clamp(300, 20_000);
    session.overlays.push(overlay::show(built, dur));
    overlay::sleep_until_shown();
    audit::log("annotate", json!({"marks": count, "ms": dur}));
    audit::set_live("done", json!({"tool": "annotate", "summary": format!("안내 표시 {count}건 ({dur}ms)")}));
    Ok(json!({"ok": true, "marks": count, "ms": dur}))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn geometry_roundtrip() {
        let g = Geometry { origin: Rect { x: -1920, y: 0, w: 1920, h: 1080 }, img_w: 1600, img_h: 900 };
        assert_eq!(g.to_screen(800.0, 450.0), (-960, 540));
        assert_eq!(g.to_image(-960, 540), (800, 450));
        assert_eq!(g.to_screen(0.0, 0.0), (-1920, 0));
    }
    #[test]
    fn audit_never_keeps_typed_text() {
        let d = describe(&json!({"action": "type", "text": "secret words"}));
        assert_eq!(d, "type 12 chars");
        assert!(!d.contains("secret"));
        assert_eq!(describe(&json!({"action": "press", "keys": "ctrl+s"})), "press ctrl+s");
        assert_eq!(describe(&json!({"action": "click", "x": 5, "y": 6})), "click at 5,6");
        assert_eq!(describe(&json!({"action": "set_value", "value": "pw", "element": 3})), "set value (2 chars) control #3");
    }
    #[test]
    fn coords_parse() {
        assert_eq!(Coords::parse("Image").unwrap(), Coords::Image);
        assert!(Coords::parse("feet").is_err());
    }
}
