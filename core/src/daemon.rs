//! Persistent ultra-low-latency local HTTP/JSON-RPC daemon (`127.0.0.1:47831`).
//! Runs a dedicated COM/UI-Automation worker thread holding a persistent `Session` while
//! HTTP clients connect concurrently — zero process-spawn overhead (~2-8 ms per call).
use crate::mcp;
use crate::steps::Session;
use crate::util::*;
use crate::vision;
use serde_json::{json, Value};
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc::{self, Sender};
use std::sync::{Arc, Mutex};
use std::time::Instant;

struct RpcJob {
    msg: Value,
    reply_tx: mpsc::SyncSender<Value>,
}

struct SharedMetrics {
    requests: AtomicU64,
    started: Instant,
    rpc_tx: Mutex<Sender<RpcJob>>,
}

fn write_http(stream: &mut TcpStream, status: &str, body: &str) {
    let resp = format!(
        "HTTP/1.1 {status}\r\n\
         Content-Type: application/json; charset=utf-8\r\n\
         Content-Length: {}\r\n\
         Access-Control-Allow-Origin: *\r\n\
         Connection: close\r\n\r\n{}",
        body.len(),
        body
    );
    let _ = stream.write_all(resp.as_bytes());
    let _ = stream.flush();
}

fn handle_client(mut stream: TcpStream, shared: Arc<SharedMetrics>) {
    let _ = stream.set_read_timeout(Some(std::time::Duration::from_secs(15)));
    let mut reader = BufReader::new(match stream.try_clone() {
        Ok(s) => s,
        Err(_) => return,
    });

    let mut req_line = String::new();
    if reader.read_line(&mut req_line).unwrap_or(0) == 0 {
        return;
    }
    let parts: Vec<&str> = req_line.split_whitespace().collect();
    if parts.len() < 2 {
        write_http(&mut stream, "400 Bad Request", r#"{"error":"bad request"}"#);
        return;
    }
    let method = parts[0];
    let path = parts[1];

    let mut content_len: usize = 0;
    loop {
        let mut h = String::new();
        if reader.read_line(&mut h).unwrap_or(0) == 0 {
            break;
        }
        let trimmed = h.trim();
        if trimmed.is_empty() {
            break;
        }
        if let Some((k, v)) = trimmed.split_once(':') {
            if k.eq_ignore_ascii_case("content-length") {
                content_len = v.trim().parse().unwrap_or(0);
            }
        }
    }

    if method == "OPTIONS" {
        let _ = stream.write_all(
            b"HTTP/1.1 204 No Content\r\nAccess-Control-Allow-Origin: *\r\nAccess-Control-Allow-Methods: GET, POST, OPTIONS\r\nAccess-Control-Allow-Headers: Content-Type\r\nConnection: close\r\n\r\n",
        );
        return;
    }

    if method == "GET" && (path == "/health" || path == "/metrics") {
        let body = json!({
            "ok": true,
            "version": crate::VERSION,
            "engine": vision::engine_info(),
            "avx2": vision::has_avx2(),
            "uptime_s": shared.started.elapsed().as_secs(),
            "requests": shared.requests.load(Ordering::Relaxed),
        })
        .to_string();
        write_http(&mut stream, "200 OK", &body);
        return;
    }

    if method == "POST" && (path == "/rpc" || path == "/mcp") {
        if content_len > 16 * 1024 * 1024 {
            write_http(&mut stream, "413 Payload Too Large", r#"{"error":"payload too large"}"#);
            return;
        }
        let mut buf = vec![0u8; content_len];
        if content_len > 0 && reader.read_exact(&mut buf).is_err() {
            write_http(&mut stream, "400 Bad Request", r#"{"error":"incomplete body"}"#);
            return;
        }
        let msg: Value = match serde_json::from_slice(&buf) {
            Ok(v) => v,
            Err(e) => {
                write_http(&mut stream, "400 Bad Request", &json!({"error": format!("invalid json: {e}")}).to_string());
                return;
            }
        };
        shared.requests.fetch_add(1, Ordering::Relaxed);
        let (reply_tx, reply_rx) = mpsc::sync_channel(1);
        let sent = shared.rpc_tx.lock().ok().and_then(|tx| tx.send(RpcJob { msg, reply_tx }).ok()).is_some();
        if !sent {
            write_http(&mut stream, "503 Service Unavailable", r#"{"error":"session worker stopped"}"#);
            return;
        }
        match reply_rx.recv_timeout(std::time::Duration::from_secs(90)) {
            Ok(reply) => write_http(&mut stream, "200 OK", &reply.to_string()),
            Err(_) => write_http(&mut stream, "504 Gateway Timeout", r#"{"error":"rpc timeout"}"#),
        }
        return;
    }

    write_http(&mut stream, "404 Not Found", r#"{"error":"not found; use GET /health or POST /rpc"}"#);
}

pub fn serve(port: u16) -> R<i32> {
    let addr = format!("127.0.0.1:{port}");
    let listener = TcpListener::bind(&addr).or_err(&format!("bind {addr}"))?;

    // Dedicated COM/UIA thread owns the persistent Session (safe for Win32 UIAutomation pointers).
    let (tx, rx) = mpsc::channel::<RpcJob>();
    std::thread::spawn(move || {
        let mut session = Session::new();
        for job in rx {
            let reply = mcp::handle(&mut session, &job.msg).unwrap_or_else(|| json!({"ok": true}));
            let _ = job.reply_tx.send(reply);
        }
    });

    let shared = Arc::new(SharedMetrics {
        requests: AtomicU64::new(0),
        started: Instant::now(),
        rpc_tx: Mutex::new(tx),
    });

    println!(
        "{}",
        json!({
            "ok": true,
            "listening": format!("http://{addr}"),
            "engine": vision::engine_info(),
            "avx2": vision::has_avx2(),
            "endpoints": ["GET /health", "GET /metrics", "POST /rpc"],
        })
    );
    for conn in listener.incoming() {
        if let Ok(stream) = conn {
            let sh = Arc::clone(&shared);
            std::thread::spawn(move || handle_client(stream, sh));
        }
    }
    Ok(0)
}
