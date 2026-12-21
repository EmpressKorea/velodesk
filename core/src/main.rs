//! VeloDesk — Ultra-fast Rust + C++20 SIMD Windows AI Desktop Engine & MCP Server.
//! Copyright (c) 2026 VeloDesk Contributors — MIT License
mod audit;
mod capture;
mod clip;
mod daemon;
mod desk;
mod guard;
mod input;
mod launch;
mod marks;
mod mcp;
mod nextgen;
mod ocr;
mod overlay;
mod script;
mod steps;
mod uia;
mod util;
mod vision;
mod win;

use serde_json::{json, Value};
use steps::{Coords, Session, ShotOpts};
use util::*;

pub const VERSION: &str = env!("CARGO_PKG_VERSION");

const HELP: &str = "VeloDesk — Ultra-fast Rust + C++20 SIMD AI Desktop Engine

  velodesk screen <file.jpg|png> [--max 1600] [--window W] [--monitor N|all] [--marks]
  velodesk act '<JSON steps>' | --file steps.json  [--image | --pixels | --units]
  velodesk do \"<script>\" | --file script.txt       (same as: velodesk -- \"<script>\")
  velodesk elements [--window W] [--all]           UI Automation controls
  velodesk tree [--window W] [--all]               token-compressed semantic UI tree (~85% fewer tokens)
  velodesk ocr [--find TEXT] [--window W] [--lang] offline Windows OCR
  velodesk find-image <tpl.png> [--threshold 0.85] C++20 SIMD pyramid+NCC offline visual matcher
  velodesk watch [--min-ratio 0.01] [--settle MS]  C++20 AVX2 64x64 tile-diff change/settle watcher
  velodesk flow <file.veloflow.json>               deterministic zero-LLM workflow runner
  velodesk annotate '<JSON marks>' [--ms 3500]     click-through visual guide (circle/arrow/box/label)
  velodesk windows | velodesk window <focus|close|minimize|maximize|restore|move|topmost>
  velodesk launch <app> [--args A] [--wait ms]     launch app by name, path, or URI
  velodesk clip [get | set <text>]                 read or set clipboard
  velodesk daemon [--port 47831]                   persistent local HTTP/JSON-RPC server
  velodesk mcp                                     MCP 2.0 stdio server (17 native tools)
  velodesk bench                                   live Rust + C++20 AVX2 hardware benchmark
  velodesk ui                                      launch VeloDesk floating command bar & Multi-AI UI
  velodesk doctor | velodesk status | velodesk idle [--wait MS]

Safety: Takeover Guard stops immediately when you move the mouse or press a key.
Password fields are refused by default. Audit log: %LOCALAPPDATA%/VeloDesk/actions.jsonl";

fn opt<'a>(args: &'a [String], name: &str) -> Option<&'a str> {
    args.iter().position(|a| a == name).and_then(|i| args.get(i + 1)).map(String::as_str)
}
fn has(args: &[String], name: &str) -> bool {
    args.iter().any(|a| a == name)
}
fn positional(args: &[String]) -> Vec<&str> {
    let mut out = Vec::new();
    let mut skip = false;
    for a in args {
        if skip {
            skip = false;
            continue;
        }
        if ["--max", "--window", "--monitor", "--file", "--find", "--lang", "--args", "--wait", "--ms", "--threshold", "--min-ratio", "--settle", "--timeout", "--port", "--color", "--tol", "--min-sat", "--min-pixels", "--sample-ms"].contains(&a.as_str()) {
            skip = true;
            continue;
        }
        if a.starts_with("--") {
            continue;
        }
        out.push(a.as_str());
    }
    out
}
fn print(v: &Value) {
    println!("{}", serde_json::to_string(v).unwrap_or_default());
}

fn run(args: &[String]) -> R<i32> {
    let cmd = args.first().map(String::as_str).unwrap_or("--help");
    let rest = &args[args.len().min(1)..];
    match cmd {
        "--help" | "-h" | "help" => {
            println!("{HELP}");
            Ok(0)
        }
        "--version" | "-V" | "version" => {
            println!("velodesk {VERSION} ({}) sha256 {}", vision::engine_info(), self_sha256());
            Ok(0)
        }
        "mcp" => mcp::serve(),
        "daemon" | "serve" => {
            let port = opt(rest, "--port").and_then(|p| p.parse::<u16>().ok()).unwrap_or(47831);
            daemon::serve(port)
        }
        "bench" | "benchmark" => {
            println!("{}", serde_json::to_string_pretty(&nextgen::benchmark()?).unwrap_or_default());
            Ok(0)
        }
        "find-image" | "find_image" => {
            let path = positional(rest).first().copied().or_err("Usage: velodesk find-image <template.png> [--threshold 0.85]")?;
            let thr = opt(rest, "--threshold").and_then(|v| v.parse::<f32>().ok()).unwrap_or(0.85);
            let target = steps::target_from(opt(rest, "--window"), None, None)?;
            print(&nextgen::find_image(path, &target, thr)?);
            Ok(0)
        }
        "watch" | "wait-change" | "diff" => {
            let target = steps::target_from(opt(rest, "--window"), None, None)?;
            let min_ratio = opt(rest, "--min-ratio").and_then(|v| v.parse::<f32>().ok()).unwrap_or(0.01);
            let settle_ms = opt(rest, "--settle").and_then(|v| v.parse::<u64>().ok()).unwrap_or(0);
            let timeout_ms = opt(rest, "--timeout").and_then(|v| v.parse::<u64>().ok()).unwrap_or(5000);
            print(&nextgen::watch_change(&target, min_ratio, timeout_ms, settle_ms, 64, 8.0)?);
            Ok(0)
        }
        "tree" => {
            print(&nextgen::compact_tree(opt(rest, "--window"), has(rest, "--all"), 250)?);
            Ok(0)
        }
        "game-scan" | "game_scan" => {
            let target = steps::target_from(opt(rest, "--window"), None, None)?;
            let color = opt(rest, "--color").or_else(|| positional(rest).first().copied()).unwrap_or("cyan");
            let tol = opt(rest, "--tol").and_then(|v| v.parse::<u8>().ok()).unwrap_or(45);
            let min_sat = opt(rest, "--min-sat").and_then(|v| v.parse::<u8>().ok()).unwrap_or(50);
            let min_pixels = opt(rest, "--min-pixels").and_then(|v| v.parse::<u32>().ok()).unwrap_or(80);
            print(&nextgen::game_scan(&target, color, tol, min_sat, min_pixels)?);
            Ok(0)
        }
        "game-motion" | "game_motion" => {
            let target = steps::target_from(opt(rest, "--window"), None, None)?;
            let sample_ms = opt(rest, "--sample-ms").and_then(|v| v.parse::<u64>().ok()).unwrap_or(60);
            let thr = opt(rest, "--threshold").and_then(|v| v.parse::<u8>().ok()).unwrap_or(18);
            print(&nextgen::game_motion(&target, sample_ms, thr)?);
            Ok(0)
        }
        "flow" => {
            let file = positional(rest).first().copied().or_err("Usage: velodesk flow <file.veloflow.json>")?;
            let raw = std::fs::read_to_string(file).or_err("read flow file")?;
            let v: Value = serde_json::from_str(&raw).or_err("parse flow JSON")?;
            let mut s = Session::new();
            let r = nextgen::run_flow(&mut s, &v);
            s.finish();
            print(&r?);
            Ok(0)
        }
        "status" => {
            let fg = win::foreground().map(|w| w.json());
            let v = json!({
                "version": VERSION,
                "engine": vision::engine_info(),
                "avx2": vision::has_avx2(),
                "sha256": self_sha256(),
                "live": audit::read_live(),
                "foreground": fg,
                "idle_ms": win::idle_ms(),
            });
            println!("{}", serde_json::to_string_pretty(&v).unwrap_or_default());
            Ok(0)
        }
        "annotate" => {
            let raw = match opt(rest, "--file") {
                Some(f) => std::fs::read_to_string(f).or_err("marks file")?,
                None => positional(rest).first().map(|s| s.to_string()).or_err("Usage: velodesk annotate '<JSON marks>' [--ms 3500]")?,
            };
            let parsed: Value = serde_json::from_str(&raw).or_err("marks JSON")?;
            let list = match &parsed {
                Value::Array(a) => a.clone(),
                Value::Object(o) => o.get("marks").and_then(|s| s.as_array()).cloned().unwrap_or_else(|| vec![parsed.clone()]),
                _ => return Err("marks must be JSON array or object".into()),
            };
            let ms = opt(rest, "--ms").and_then(|v| v.parse::<u32>().ok()).unwrap_or(3500);
            let coords = if has(rest, "--units") { Coords::Units } else { Coords::Screen };
            let mut s = Session::new();
            let r = steps::annotate(&mut s, &list, coords, ms)?;
            s.finish();
            print(&r);
            Ok(0)
        }
        "ui" | "desk" => {
            let candidates = [
                home_dir().join("app").join("velodesk_app.pyw"),
                std::env::current_dir().unwrap_or_default().join("app").join("velodesk_app.pyw"),
            ];
            let ui_script = candidates.into_iter().find(|p| p.exists())
                .or_err("VeloDesk UI script not found at app/velodesk_app.pyw")?;
            let wake = data_dir().join("ui-wake.signal");
            let _ = std::fs::write(&wake, now_iso());
            use std::os::windows::process::CommandExt;
            use std::process::Stdio;
            let flags = 0x0100_0000 | 0x0000_0200 | 0x0000_0008 | 0x0800_0000;
            let child = std::process::Command::new("pythonw")
                .arg(&ui_script)
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .creation_flags(flags)
                .spawn()
                .or_else(|_| {
                    std::process::Command::new("python")
                        .arg(&ui_script)
                        .stdin(Stdio::null())
                        .stdout(Stdio::null())
                        .stderr(Stdio::null())
                        .creation_flags(flags)
                        .spawn()
                })
                .or_err("launch python app/velodesk_app.pyw")?;
            print(&json!({"ok": true, "launched": ui_script.display().to_string(), "pid": child.id()}));
            Ok(0)
        }
        "idle" => {
            let want = opt(rest, "--wait").and_then(|v| v.parse::<u64>().ok()).unwrap_or(0);
            let max = opt(rest, "--max").and_then(|v| v.parse::<u64>().ok()).unwrap_or(120_000);
            let t = std::time::Instant::now();
            let ok = win::wait_idle(want, max);
            print(&json!({"idle_ms": win::idle_ms(), "waited_ms": t.elapsed().as_millis() as u64, "ok": ok}));
            Ok(if ok { 0 } else { 1 })
        }
        "doctor" | "--doctor" => doctor(),
        "screen" | "screenshot" => {
            let file = positional(rest).first().copied().or_err("Usage: velodesk screen <file.jpg|png> [--max N]")?;
            let max = opt(rest, "--max").map(|m| m.parse::<u32>().or_err("--max")).transpose()?.unwrap_or(1600);
            let monitor = opt(rest, "--monitor").map(|m| if m == "all" { json!("all") } else { json!(m.parse::<u64>().unwrap_or(0)) });
            let o = ShotOpts {
                max_edge: max,
                png: file.to_ascii_lowercase().ends_with(".png"),
                marks: has(rest, "--marks"),
                target: steps::target_from(opt(rest, "--window"), monitor.as_ref(), None)?,
                ..Default::default()
            };
            let mut s = Session::new();
            let (shot, mut meta) = s.screenshot(&o)?;
            std::fs::write(file, &shot.bytes).or_err("save screenshot")?;
            meta["file"] = json!(file);
            meta["bytes"] = json!(shot.bytes.len());
            print(&meta);
            Ok(0)
        }
        "act" => {
            let raw = match opt(rest, "--file") {
                Some(f) => std::fs::read_to_string(f).or_err("steps file")?,
                None => positional(rest).first().map(|s| s.to_string()).or_err("Usage: velodesk act '<JSON steps>'")?,
            };
            let parsed: Value = serde_json::from_str(&raw).or_err("steps JSON")?;
            let list = match &parsed {
                Value::Array(a) => a.clone(),
                Value::Object(o) => o.get("steps").and_then(|s| s.as_array()).cloned().or_err("{\"steps\": [...]}")?,
                _ => return Err("steps must be a JSON array".into()),
            };
            let coords = if has(rest, "--pixels") || has(rest, "--screen") {
                Coords::Screen
            } else if has(rest, "--image") {
                Coords::Image
            } else {
                Coords::Units
            };
            let mut s = Session::new();
            let r = steps::run(&mut s, &list, coords, 50);
            s.finish();
            let mut v = r?;
            v["audit"] = json!(audit::file());
            print(&v);
            Ok(0)
        }
        "do" | "--" | "run" => {
            let src = match opt(rest, "--file") {
                Some(f) => std::fs::read_to_string(f).or_err("script file")?,
                None => positional(rest).join(" "),
            };
            let parsed = script::parse(&src)?;
            let mut s = Session::new();
            let r = steps::run(&mut s, &parsed, Coords::Screen, 500);
            s.finish();
            print(&r?);
            Ok(0)
        }
        "elements" | "controls" => {
            let mut s = Session::new();
            print(&s.list_elements(opt(rest, "--window"), has(rest, "--all"), 1000)?);
            Ok(0)
        }
        "ocr" => {
            let mut s = Session::new();
            print(&s.ocr(opt(rest, "--find"), opt(rest, "--window"), opt(rest, "--lang"))?);
            Ok(0)
        }
        "windows" => {
            print(&Value::Array(win::list().iter().map(|w| w.json()).collect()));
            Ok(0)
        }
        "window" => {
            let p = positional(rest);
            let op = p.first().copied().or_err("Usage: velodesk window <op> [--window W] [x y [w h]]")?;
            let nums: Vec<i32> = p[1..].iter().filter_map(|n| n.parse().ok()).collect();
            let _desk = desk::acquire(desk::default_wait_ms())?;
            let w = win::find(opt(rest, "--window").unwrap_or("foreground"))?;
            audit::log("window", json!({"op": op, "window": w.title}));
            win::window_op(w.hwnd, op, nums.first().copied(), nums.get(1).copied(), nums.get(2).copied(), nums.get(3).copied())?;
            print(&json!({"ok": true, "window": win::info(w.hwnd).json()}));
            Ok(0)
        }
        "launch" | "open" => {
            let app = positional(rest).join(" ");
            let _desk = desk::acquire(desk::default_wait_ms())?;
            audit::log("launch", json!({"app": app}));
            let wait = opt(rest, "--wait").and_then(|w| w.parse().ok()).unwrap_or(8000);
            print(&launch::launch(&app, opt(rest, "--args"), wait)?);
            Ok(0)
        }
        "clip" | "clipboard" => {
            let p = positional(rest);
            match p.first().copied() {
                Some("set") => {
                    let t = p[1..].join(" ");
                    let _desk = desk::acquire(desk::default_wait_ms())?;
                    audit::log("clipboard", json!({"set_chars": t.chars().count()}));
                    clip::set_text(&t)?;
                    print(&json!({"ok": true}));
                }
                _ => print(&json!({"clipboard": clip::get_text()?})),
            }
            Ok(0)
        }
        other => Err(format!("unknown command '{other}'. Run velodesk --help")),
    }
}

fn doctor() -> R<i32> {
    let t = std::time::Instant::now();
    let frame = capture::capture(&capture::Target::Primary, true)?;
    let capture_ms = t.elapsed().as_millis();
    let img = capture::shrink(&frame, 1600);
    let jpeg = capture::encode_rgb(&img, false, 80)?;
    let valid = jpeg.starts_with(&[0xFF, 0xD8]) && !capture::is_black(&frame);
    let fg = win::foreground();
    let uia_count = fg.as_ref().and_then(|w| uia::elements(w.hwnd, true, 400, w.rect).ok()).map(|e| e.len());
    let ocr_langs: Vec<String> = windows::Media::Ocr::OcrEngine::AvailableRecognizerLanguages()
        .map(|l| l.into_iter().filter_map(|x| x.LanguageTag().ok().map(|s| s.to_string())).collect())
        .unwrap_or_default();
    let guard_ok = {
        let g = guard::Guard::start();
        let ok = g.check().is_ok();
        drop(g);
        ok
    };
    let report = json!({
        "version": VERSION,
        "engine": "rust+cpp20-native",
        "vision": vision::engine_info(),
        "avx2": vision::has_avx2(),
        "exe_sha256": self_sha256(),
        "monitors": capture::monitors().iter().map(|(r, p)| json!({"rect": r.json(), "primary": p})).collect::<Vec<_>>(),
        "capture": {"ok": valid, "ms": capture_ms, "width": frame.w, "height": frame.h, "jpegBytes": jpeg.len()},
        "foregroundWindow": fg.as_ref().map(|w| w.title.clone()),
        "uiAutomationControls": uia_count,
        "ocrLanguages": ocr_langs,
        "takeoverGuard": guard_ok,
        "elevated": win::self_elevated(),
        "audit": audit::file(),
    });
    print(&report);
    Ok(if valid && guard_ok { 0 } else { 1 })
}

fn main() {
    win::init_process();
    let args: Vec<String> = std::env::args().skip(1).collect();
    let code = match run(&args) {
        Ok(c) => c,
        Err(e) => {
            eprintln!("VeloDesk: {e}");
            input::release_all();
            1
        }
    };
    std::process::exit(code);
}
