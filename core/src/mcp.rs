//! VeloDesk MCP 2.0 Server over stdio & local HTTP daemon (17 native Rust + C++20 tools).
use crate::steps::{self, Coords, Session, ShotOpts};
use crate::util::*;
use crate::{audit, clip, launch, script, win};
use base64::Engine;
use serde_json::{json, Value};
use std::io::{BufRead, Write};

const STEP_HELP: &str = "Steps run in order (max 30). Where: x,y (image/screen/units), element (#N from marks/elements), name (+role), text (OCR), or target. Actions: click, double_click, triple_click, right_click, middle_click, move, drag, scroll, press, type, open, focus, window, wait, invoke, set_value, label, box, line, arrow, circle, clipboard, cursor_position. Stops immediately if user takes control. Password boxes refused.";

fn tools() -> Value {
    json!([
        {"name": "screenshot", "description": "Capture screen (accelerated by C++20 SIMD BGRA->RGB + downscale). marks:true numbers UIA controls (Set-of-Mark).",
         "inputSchema": {"type": "object", "properties": {
            "max_edge": {"type": "integer"}, "marks": {"type": "boolean"}, "window": {"type": "string"},
            "monitor": {}, "region": {"type": "object"}, "format": {"type": "string", "enum": ["jpeg", "png"]}}}},
        {"name": "act", "description": format!("Drive mouse, keyboard, windows and apps natively. {STEP_HELP}"),
         "inputSchema": {"type": "object", "required": ["steps"], "properties": {
            "steps": {"type": "array", "items": {"type": "object"}},
            "coords": {"type": "string", "enum": ["image", "screen", "units"]},
            "screenshot_after": {"type": "boolean"}, "marks_after": {"type": "boolean"},
            "settle_ms": {"type": "integer"}, "max_edge": {"type": "integer"}}}},
        {"name": "elements", "description": "List UI Automation controls of a window.",
         "inputSchema": {"type": "object", "properties": {"window": {"type": "string"}, "all": {"type": "boolean"}, "max": {"type": "integer"}}}},
        {"name": "tree", "description": "Token-compressed semantic UI Automation tree (~85% fewer tokens) with optional structural delta diff.",
         "inputSchema": {"type": "object", "properties": {"window": {"type": "string"}, "all": {"type": "boolean"}, "max": {"type": "integer"}, "prev_nodes": {"type": "array"}}}},
        {"name": "ocr", "description": "Offline Windows OCR (Korean, English, and installed system languages).",
         "inputSchema": {"type": "object", "properties": {"find": {"type": "string"}, "window": {"type": "string"}, "lang": {"type": "string"}}}},
        {"name": "find_image", "description": "C++20 SIMD pyramid+NCC offline visual template matcher (~4-15 ms, 0 LLM tokens).",
         "inputSchema": {"type": "object", "required": ["path"], "properties": {"path": {"type": "string"}, "threshold": {"type": "number"}, "window": {"type": "string"}}}},
        {"name": "wait_change", "description": "C++20 AVX2 64x64 tile-grid frame diff watcher: wait until screen changes or settles and return dirty_rects.",
         "inputSchema": {"type": "object", "properties": {"window": {"type": "string"}, "min_ratio": {"type": "number"}, "settle_ms": {"type": "integer"}, "timeout_ms": {"type": "integer"}}}},
        {"name": "windows", "description": "List open windows in Z order.", "inputSchema": {"type": "object", "properties": {}}},
        {"name": "window", "description": "Focus, close, minimize, maximize, restore, move/resize, topmost a window.",
         "inputSchema": {"type": "object", "required": ["op"], "properties": {
            "window": {"type": "string"},
            "op": {"type": "string", "enum": ["focus", "close", "minimize", "maximize", "restore", "move", "topmost", "notopmost"]},
            "x": {"type": "integer"}, "y": {"type": "integer"}, "w": {"type": "integer"}, "h": {"type": "integer"}}}},
        {"name": "launch", "description": "Launch an app by name, path or URL and wait for input readiness.",
         "inputSchema": {"type": "object", "required": ["app"], "properties": {"app": {"type": "string"}, "args": {"type": "string"}, "wait_ms": {"type": "integer"}}}},
        {"name": "clipboard", "description": "Read or set clipboard text.", "inputSchema": {"type": "object", "properties": {"set": {"type": "string"}}}},
        {"name": "wait_for", "description": "Wait until a window, UIA control, or OCR text appears or disappears.",
         "inputSchema": {"type": "object", "properties": {"window": {"type": "string"}, "name": {"type": "string"}, "role": {"type": "string"}, "text": {"type": "string"}, "gone": {"type": "boolean"}, "timeout_ms": {"type": "integer"}}}},
        {"name": "run", "description": "Run a concise VeloDesk script (open, focus, click, type, press, wait, invoke, set, clip, label, circle, arrow).",
         "inputSchema": {"type": "object", "required": ["script"], "properties": {"script": {"type": "string"}, "screenshot_after": {"type": "boolean"}}}},
        {"name": "annotate", "description": "Draw click-through capture-excluded visual guide overlays (circle, arrow, box, label, line) without stealing focus.",
         "inputSchema": {"type": "object", "required": ["marks"], "properties": {"marks": {"type": "array", "items": {"type": "object"}}, "coords": {"type": "string"}, "ms": {"type": "integer"}}}},
        {"name": "flow_run", "description": "Run a deterministic zero-LLM VeloFlow workflow JSON at native speed.",
         "inputSchema": {"type": "object", "required": ["flow"], "properties": {"flow": {"type": "object"}}}},
        {"name": "game_scan", "description": "Sub-1ms C++20 Game Reflex Vision: finds up to 8 largest color-matched target/hazard/button blobs + luma/edge/dhash stats.",
         "inputSchema": {"type": "object", "properties": {
            "window": {"type": "string"}, "region": {"type": "object"}, "color": {"type": "string"},
            "tol": {"type": "integer"}, "min_sat": {"type": "integer"}, "min_pixels": {"type": "integer"}}}},
        {"name": "game_motion", "description": "Sub-1ms C++20 Game Motion & Freeze Tracker: computes moving-object centroid, bbox, moving_ratio, and is_frozen flag.",
         "inputSchema": {"type": "object", "properties": {
            "window": {"type": "string"}, "region": {"type": "object"}, "sample_ms": {"type": "integer"}, "threshold": {"type": "integer"}}}},
        {"name": "game_aim_click", "description": "Single-call C++20 Game Reflex: capture -> color-blob locate -> instant aim & click in ~10ms (0 LLM tokens).",
         "inputSchema": {"type": "object", "properties": {
            "window": {"type": "string"}, "region": {"type": "object"}, "color": {"type": "string"},
            "tol": {"type": "integer"}, "min_sat": {"type": "integer"}, "min_pixels": {"type": "integer"}, "button": {"type": "string"}}}},
        {"name": "bench", "description": "Run live Rust + C++20 AVX2 hardware benchmark (including game color-blob and motion vision).", "inputSchema": {"type": "object", "properties": {}}}
    ])
}

fn text_block(v: &Value) -> Value {
    json!({"type": "text", "text": if let Some(s) = v.as_str() { s.to_string() } else { serde_json::to_string(v).unwrap_or_default() }})
}

fn shot_blocks(session: &mut Session, o: &ShotOpts) -> R<Vec<Value>> {
    let (shot, meta) = session.screenshot(o)?;
    let data = base64::engine::general_purpose::STANDARD.encode(&shot.bytes);
    Ok(vec![json!({"type": "image", "data": data, "mimeType": shot.mime}), text_block(&json!({"image": meta}))])
}

fn opts(args: &Value) -> R<ShotOpts> {
    Ok(ShotOpts {
        max_edge: args["max_edge"].as_u64().unwrap_or(1600).clamp(256, 4096) as u32,
        png: args["format"].as_str() == Some("png"),
        marks: args["marks"].as_bool().or(args["marks_after"].as_bool()).unwrap_or(false),
        target: steps::target_from(args["window"].as_str(), args.get("monitor"), args.get("region"))?,
        ..Default::default()
    })
}

fn call(session: &mut Session, name: &str, args: &Value) -> R<Vec<Value>> {
    match name {
        "screenshot" => shot_blocks(session, &opts(args)?),
        "act" => {
            let steps = args["steps"].as_array().or_err("steps must be an array")?;
            let coords = match args["coords"].as_str() {
                Some(c) => Coords::parse(c)?,
                None if session.geo.is_some() => Coords::Image,
                None => Coords::Screen,
            };
            let result = steps::run(session, steps, coords, 30)?;
            let mut out = vec![text_block(&result)];
            if args["screenshot_after"].as_bool().unwrap_or(true) {
                steps::wait_settle_ms(args["settle_ms"].as_u64());
                let o = ShotOpts {
                    max_edge: args["max_edge"].as_u64().unwrap_or(1600).clamp(256, 4096) as u32,
                    marks: args["marks_after"].as_bool().unwrap_or(false),
                    ..Default::default()
                };
                out.extend(shot_blocks(session, &o)?);
            }
            Ok(out)
        }
        "elements" => Ok(vec![text_block(&session.list_elements(args["window"].as_str(), args["all"].as_bool().unwrap_or(false), args["max"].as_u64().unwrap_or(300).clamp(1, 2000) as usize)?)]),
        "tree" => {
            let max = args["max"].as_u64().unwrap_or(250).clamp(1, 2000) as usize;
            let curr = crate::nextgen::compact_tree(args["window"].as_str(), args["all"].as_bool().unwrap_or(false), max)?;
            let mut out = curr.clone();
            if let Some(prev_nodes) = args["prev_nodes"].as_array() {
                if let Some(curr_nodes) = curr["nodes"].as_array() {
                    out["diff"] = crate::nextgen::diff_trees(prev_nodes, curr_nodes);
                }
            }
            Ok(vec![text_block(&out)])
        }
        "ocr" => Ok(vec![text_block(&session.ocr(args["find"].as_str(), args["window"].as_str(), args["lang"].as_str())?)]),
        "find_image" => {
            let path = args["path"].as_str().or_err("find_image needs path")?;
            let thr = args["threshold"].as_f64().unwrap_or(0.85) as f32;
            let target = steps::target_from(args["window"].as_str(), None, None)?;
            Ok(vec![text_block(&crate::nextgen::find_image(path, &target, thr)?)])
        }
        "wait_change" => {
            let target = steps::target_from(args["window"].as_str(), None, None)?;
            let min_ratio = args["min_ratio"].as_f64().unwrap_or(0.01) as f32;
            let settle_ms = args["settle_ms"].as_u64().unwrap_or(0);
            let timeout_ms = args["timeout_ms"].as_u64().unwrap_or(5000);
            Ok(vec![text_block(&crate::nextgen::watch_change(&target, min_ratio, timeout_ms, settle_ms, 64, 8.0)?)])
        }
        "windows" => Ok(vec![text_block(&Value::Array(win::list().iter().map(|w| w.json()).collect()))]),
        "window" => {
            let _desk = crate::desk::acquire(crate::desk::default_wait_ms())?;
            let w = win::find(args["window"].as_str().unwrap_or("foreground"))?;
            let op = args["op"].as_str().or_err("op")?;
            let n = |k: &str| args[k].as_i64().map(|v| v as i32);
            audit::log("window", json!({"op": op, "window": w.title}));
            win::window_op(w.hwnd, op, n("x"), n("y"), n("w"), n("h"))?;
            Ok(vec![text_block(&json!({"ok": true, "op": op, "window": win::info(w.hwnd).json()}))])
        }
        "launch" => {
            let app = args["app"].as_str().or_err("app")?;
            let _desk = crate::desk::acquire(crate::desk::default_wait_ms())?;
            audit::log("launch", json!({"app": app}));
            Ok(vec![text_block(&launch::launch(app, args["args"].as_str(), args["wait_ms"].as_u64().unwrap_or(8000))?)])
        }
        "clipboard" => match args["set"].as_str() {
            Some(t) => {
                let _desk = crate::desk::acquire(crate::desk::default_wait_ms())?;
                audit::log("clipboard", json!({"set_chars": t.chars().count()}));
                clip::set_text(t)?;
                Ok(vec![text_block(&json!({"ok": true}))])
            }
            None => Ok(vec![text_block(&json!({"clipboard": clip::get_text()?, "other_formats": clip::holds_non_text()}))]),
        },
        "wait_for" => {
            let mut step = args.clone();
            step["action"] = json!("wait");
            Ok(vec![text_block(&steps::run(session, &[step], Coords::Screen, 1)?)])
        }
        "run" => {
            let parsed = script::parse(args["script"].as_str().or_err("script")?)?;
            let result = steps::run(session, &parsed, Coords::Screen, 200)?;
            let mut out = vec![text_block(&result)];
            if args["screenshot_after"].as_bool().unwrap_or(true) {
                steps::wait_settle();
                out.extend(shot_blocks(session, &ShotOpts::default())?);
            }
            Ok(out)
        }
        "annotate" => {
            let marks = args["marks"].as_array().or_err("annotate needs a marks array")?;
            let coords = match args["coords"].as_str() {
                Some(c) => Coords::parse(c)?,
                None if session.geo.is_some() => Coords::Image,
                None => Coords::Screen,
            };
            let ms = args["ms"].as_u64().unwrap_or(3500) as u32;
            Ok(vec![text_block(&steps::annotate(session, marks, coords, ms)?)])
        }
        "flow_run" => Ok(vec![text_block(&crate::nextgen::run_flow(session, &args["flow"])?)]),
        "game_scan" => {
            let target = steps::target_from(args["window"].as_str(), args.get("monitor"), args.get("region"))?;
            let color = args["color"].as_str().unwrap_or("cyan");
            let tol = args["tol"].as_u64().unwrap_or(45).clamp(1, 255) as u8;
            let min_sat = args["min_sat"].as_u64().unwrap_or(50).clamp(0, 255) as u8;
            let min_pixels = args["min_pixels"].as_u64().unwrap_or(80).clamp(1, 500_000) as u32;
            Ok(vec![text_block(&crate::nextgen::game_scan(&target, color, tol, min_sat, min_pixels)?)])
        }
        "game_motion" => {
            let target = steps::target_from(args["window"].as_str(), args.get("monitor"), args.get("region"))?;
            let sample_ms = args["sample_ms"].as_u64().unwrap_or(60).clamp(16, 1000);
            let thr = args["threshold"].as_u64().unwrap_or(18).clamp(1, 255) as u8;
            Ok(vec![text_block(&crate::nextgen::game_motion(&target, sample_ms, thr)?)])
        }
        "game_aim_click" => {
            let target = steps::target_from(args["window"].as_str(), args.get("monitor"), args.get("region"))?;
            let color = args["color"].as_str().unwrap_or("cyan");
            let tol = args["tol"].as_u64().unwrap_or(45).clamp(1, 255) as u8;
            let min_sat = args["min_sat"].as_u64().unwrap_or(50).clamp(0, 255) as u8;
            let min_pixels = args["min_pixels"].as_u64().unwrap_or(80).clamp(1, 500_000) as u32;
            let button = args["button"].as_str().unwrap_or("left");
            Ok(vec![text_block(&crate::nextgen::game_aim_click(session, &target, color, tol, min_sat, min_pixels, button)?)])
        }
        "bench" => Ok(vec![text_block(&crate::nextgen::benchmark()?)]),
        other => Err(format!("unknown tool '{other}'")),
    }
}

pub fn handle(session: &mut Session, msg: &Value) -> Option<Value> {
    let id = msg.get("id").cloned()?;
    let method = msg["method"].as_str().unwrap_or("");
    let result = match method {
        "initialize" => json!({
            "protocolVersion": msg["params"]["protocolVersion"].as_str().unwrap_or("2025-06-18"),
            "capabilities": {"tools": {"listChanged": false}},
            "serverInfo": {"name": "velodesk", "version": crate::VERSION},
            "instructions": "VeloDesk drives Windows natively with Rust + C++20 SIMD vision. Prefer tree/elements/find_image/ocr over pixel guessing. Stop immediately when the user takes control."
        }),
        "ping" => json!({}),
        "tools/list" => json!({"tools": tools()}),
        "tools/call" => {
            let name = msg["params"]["name"].as_str().unwrap_or("");
            let args = msg["params"].get("arguments").cloned().unwrap_or(json!({}));
            match call(session, name, &args) {
                Ok(content) => json!({"content": content, "isError": false}),
                Err(e) => json!({"content": [{"type": "text", "text": format!("VeloDesk: {e}")}], "isError": true}),
            }
        }
        "resources/list" => json!({"resources": []}),
        "prompts/list" => json!({"prompts": []}),
        _ => return Some(json!({"jsonrpc": "2.0", "id": id, "error": {"code": -32601, "message": format!("method not found: {method}")}})),
    };
    Some(json!({"jsonrpc": "2.0", "id": id, "result": result}))
}

pub fn serve() -> R<i32> {
    let mut session = Session::new();
    let stdin = std::io::stdin();
    let mut out = std::io::stdout().lock();
    for line in stdin.lock().lines() {
        let line = line.or_err("stdin")?;
        if line.trim().is_empty() {
            continue;
        }
        let reply = match serde_json::from_str::<Value>(&line) {
            Ok(msg) => handle(&mut session, &msg),
            Err(e) => Some(json!({"jsonrpc": "2.0", "id": null, "error": {"code": -32700, "message": format!("parse error: {e}")}})),
        };
        if let Some(r) = reply {
            writeln!(out, "{r}").or_err("stdout")?;
            out.flush().or_err("stdout")?;
        }
    }
    Ok(0)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn protocol_basics() {
        let mut s = Session::new();
        let init = handle(&mut s, &json!({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})).unwrap();
        assert_eq!(init["result"]["serverInfo"]["name"], "velodesk");
        let list = handle(&mut s, &json!({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})).unwrap();
        let n = list["result"]["tools"].as_array().unwrap().len();
        assert!(n >= 16, "expected >=16 MCP tools, got {n}");
    }
}
