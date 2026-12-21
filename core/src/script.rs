//! A tiny deterministic command language for quick desktop jobs, used by `opensky do` and the MCP `run`
//! tool. One command per line or separated by ';'. Coordinates are screen pixels.
//!
//!   open 메모장; wait window 메모장; type 안녕하세요\n; press ctrl+s
//!   click 저장            (a control named 저장, else the words 저장 on screen)
//!   click 640 360 | click #12 | double 100 200 | right "파일" | move 10 10 | drag 10 10 300 300
//!   scroll 5 [x y] | press ctrl+shift+esc | paste <text> | wait 500 | wait text 완료 | wait gone 로딩
//!   focus Chrome | close [window] | max | min | restore | invoke 확인 | set "검색" 서울 | clip <text>
//!   label <text> | label 640 360 <text> | screenshot C:/tmp/shot.jpg
use crate::util::*;
use serde_json::{json, Value};

fn split_statements(script: &str) -> Vec<String> {
    let mut out = Vec::new();
    for raw in script.lines() {
        let mut cur = String::new();
        let mut quoted = false;
        for c in raw.chars() {
            match c {
                '"' => {
                    quoted = !quoted;
                    cur.push(c);
                }
                ';' if !quoted => {
                    out.push(std::mem::take(&mut cur));
                }
                _ => cur.push(c),
            }
        }
        out.push(cur);
    }
    out.into_iter().map(|s| s.trim().to_string()).filter(|s| !s.is_empty() && !s.starts_with('#')).collect()
}

fn unquote(s: &str) -> String {
    let t = s.trim();
    if t.len() >= 2 && t.starts_with('"') && t.ends_with('"') {
        t[1..t.len() - 1].to_string()
    } else {
        t.to_string()
    }
}

fn unescape(s: &str) -> String {
    s.replace("\\n", "\n").replace("\\t", "\t")
}

fn ints(rest: &str) -> Option<Vec<i64>> {
    let parts: Vec<&str> = rest.split_whitespace().collect();
    if parts.is_empty() {
        return None;
    }
    parts.iter().map(|p| p.parse::<i64>().ok()).collect()
}

/// Where a pointer command points: "640 360", "#12", or a name/words.
fn target(rest: &str, step: &mut Value) -> R<()> {
    let r = rest.trim();
    if r.is_empty() {
        return Ok(());
    }
    if let Some(v) = ints(r) {
        if v.len() == 2 {
            step["x"] = json!(v[0]);
            step["y"] = json!(v[1]);
            return Ok(());
        }
    }
    if let Some(id) = r.strip_prefix('#').and_then(|n| n.parse::<u64>().ok()) {
        step["element"] = json!(id);
        return Ok(());
    }
    if let Some(n) = r.strip_prefix("name:") {
        step["name"] = json!(unquote(n));
        return Ok(());
    }
    if let Some(t) = r.strip_prefix("text:") {
        step["text"] = json!(unquote(t));
        return Ok(());
    }
    step["target"] = json!(unquote(r));
    Ok(())
}

pub fn parse(script: &str) -> R<Vec<Value>> {
    let mut steps = Vec::new();
    for (n, st) in split_statements(script).iter().enumerate() {
        let (cmd, rest) = match st.find(char::is_whitespace) {
            Some(i) => (st[..i].to_lowercase(), st[i..].trim().to_string()),
            None => (st.to_lowercase(), String::new()),
        };
        let err = |m: &str| format!("line {}: '{st}': {m}", n + 1);
        let step = match cmd.as_str() {
            "open" | "launch" | "start" | "run" => json!({"action": "open", "app": unquote(&rest)}),
            "focus" | "switch" | "activate" => json!({"action": "focus", "window": unquote(&rest)}),
            "click" | "double" | "doubleclick" | "right" | "rightclick" | "middle" | "move" | "hover" => {
                let action = match cmd.as_str() {
                    "double" | "doubleclick" => "double_click",
                    "right" | "rightclick" => "right_click",
                    "middle" => "middle_click",
                    "move" | "hover" => "move",
                    _ => "click",
                };
                let mut s = json!({"action": action, "coords": "screen"});
                target(&rest, &mut s).map_err(|e| err(&e))?;
                s
            }
            "drag" => {
                let v = ints(&rest).filter(|v| v.len() == 4).ok_or_else(|| err("drag x1 y1 x2 y2"))?;
                json!({"action": "drag", "coords": "screen", "x": v[0], "y": v[1], "to_x": v[2], "to_y": v[3]})
            }
            "scroll" => {
                let v = ints(&rest).filter(|v| v.len() == 1 || v.len() == 3).ok_or_else(|| err("scroll N [x y] (N notches, positive = down)"))?;
                let mut s = json!({"action": "scroll", "coords": "screen", "dy": v[0]});
                if v.len() == 3 {
                    s["x"] = json!(v[1]);
                    s["y"] = json!(v[2]);
                }
                s
            }
            "type" | "write" => json!({"action": "type", "text": unescape(&unquote(&rest))}),
            "paste" => json!({"action": "type", "text": unescape(&unquote(&rest)), "via": "paste"}),
            "press" | "key" | "keys" | "hotkey" => {
                if rest.is_empty() {
                    return Err(err("press <keys>"));
                }
                json!({"action": "press", "keys": rest})
            }
            "wait" | "sleep" => {
                if let Some(v) = ints(&rest).filter(|v| v.len() == 1) {
                    json!({"action": "wait", "ms": v[0]})
                } else {
                    let (kind, what) = match rest.find(char::is_whitespace) {
                        Some(i) => (rest[..i].to_lowercase(), unquote(&rest[i..])),
                        None => (rest.to_lowercase(), String::new()),
                    };
                    match kind.as_str() {
                        "window" => json!({"action": "wait", "window": what}),
                        "text" => json!({"action": "wait", "text": what}),
                        "name" | "control" => json!({"action": "wait", "name": what}),
                        "gone" => json!({"action": "wait", "text": what, "gone": true}),
                        _ => return Err(err("wait <ms> | wait window|text|name|gone <what>")),
                    }
                }
            }
            "close" | "max" | "maximize" | "min" | "minimize" | "restore" => {
                let op = match cmd.as_str() {
                    "max" => "maximize",
                    "min" => "minimize",
                    c => c,
                };
                let w = if rest.is_empty() { "foreground".to_string() } else { unquote(&rest) };
                json!({"action": "window", "op": op, "window": w})
            }
            "invoke" => json!({"action": "invoke", "name": unquote(&rest)}),
            "set" => {
                let (name, value) = if let Some(stripped) = rest.strip_prefix('"') {
                    let end = stripped.find('"').ok_or_else(|| err("set \"name\" value"))?;
                    (stripped[..end].to_string(), stripped[end + 1..].trim().to_string())
                } else {
                    let i = rest.find(char::is_whitespace).ok_or_else(|| err("set <name> <value>"))?;
                    (rest[..i].to_string(), rest[i..].trim().to_string())
                };
                json!({"action": "set_value", "name": name, "value": unescape(&value)})
            }
            "clip" | "clipboard" => json!({"action": "clipboard", "set": unescape(&unquote(&rest))}),
            // login <site> [user <name>] - our auto-login (custom login hook) in the owner's Chrome
            "login" | "signin" => {
                let mut parts = rest.split_whitespace();
                let site = parts.next().ok_or_else(|| err("login <site|host|URL> [user <name>]"))?;
                let mut step = json!({"action": "login", "site": unquote(site)});
                match (parts.next(), parts.next()) {
                    (Some("user"), Some(u)) => step["user"] = json!(unquote(u)),
                    (None, _) => {}
                    _ => return Err(err("login <site|host|URL> [user <name>]")),
                }
                step
            }
            "label" => {
                let parts: Vec<&str> = rest.splitn(3, char::is_whitespace).collect();
                match (parts.first().and_then(|p| p.parse::<i64>().ok()), parts.get(1).and_then(|p| p.parse::<i64>().ok())) {
                    (Some(x), Some(y)) => json!({"action": "label", "coords": "screen", "x": x, "y": y, "text": parts.get(2).copied().unwrap_or("")}),
                    _ => json!({"action": "label", "text": rest}),
                }
            }
            "circle" => {
                let parts: Vec<&str> = rest.splitn(3, char::is_whitespace).collect();
                match (parts.first().and_then(|p| p.parse::<i64>().ok()), parts.get(1).and_then(|p| p.parse::<i64>().ok())) {
                    (Some(x), Some(y)) => json!({"action": "circle", "coords": "screen", "x": x, "y": y, "text": parts.get(2).copied().unwrap_or("")}),
                    _ => {
                        let mut s = json!({"action": "circle", "coords": "screen"});
                        target(&rest, &mut s).map_err(|e| err(&e))?;
                        s
                    }
                }
            }
            "arrow" => {
                let parts: Vec<&str> = rest.splitn(5, char::is_whitespace).collect();
                if parts.len() >= 4 {
                    if let (Ok(x1), Ok(y1), Ok(x2), Ok(y2)) = (
                        parts[0].parse::<i64>(),
                        parts[1].parse::<i64>(),
                        parts[2].parse::<i64>(),
                        parts[3].parse::<i64>(),
                    ) {
                        json!({"action": "arrow", "coords": "screen", "x": x1, "y": y1, "to_x": x2, "to_y": y2, "text": parts.get(4).copied().unwrap_or("")})
                    } else {
                        return Err(err("arrow x1 y1 x2 y2 [label]"));
                    }
                } else {
                    return Err(err("arrow x1 y1 x2 y2 [label]"));
                }
            }
            "screenshot" | "shot" => json!({"action": "screenshot", "file": unquote(&rest)}),
            _ => return Err(err("unknown command (open, focus, click, double, right, move, drag, scroll, type, paste, press, wait, close, max, min, restore, invoke, set, clip, login, label, circle, arrow, screenshot)")),
        };
        steps.push(step);
    }
    if steps.is_empty() {
        return Err("the script is empty".into());
    }
    Ok(steps)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn parses_a_session() {
        let s = parse("open 메모장; wait window 메모장\ntype 안녕\\n; press ctrl+s\n# note\nclick 저장; click 640 360; click #3; scroll 3 10 20; set \"검색 창\" 서울; wait gone 로딩").unwrap();
        assert_eq!(s.len(), 10);
        assert_eq!(s[0]["app"], "메모장");
        assert_eq!(s[1]["window"], "메모장");
        assert_eq!(s[2]["text"], "안녕\n");
        assert_eq!(s[4]["target"], "저장");
        assert_eq!(s[5]["x"], 640);
        assert_eq!(s[6]["element"], 3);
        assert_eq!(s[7]["dy"], 3);
        assert_eq!(s[8]["name"], "검색 창");
        assert_eq!(s[8]["value"], "서울");
        assert_eq!(s[9]["gone"], true);
        assert!(parse("fly away").is_err());
        assert_eq!(parse("type a; press b").unwrap().len(), 2);
        assert!(parse("type a;b").is_err(), "an unquoted ; ends the statement, so 'b' is an unknown command");
        let q = parse("type \"a;b\"").unwrap();
        assert_eq!(q.len(), 1);
        assert_eq!(q[0]["text"], "a;b");
    }
}
