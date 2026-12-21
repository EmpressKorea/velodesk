//! Start programs by name the way a person would find them: aliases, PATH, App Paths, then every app in
//! the Start menu (Apps folder: desktop and Store apps, Korean names included). Waits for the new window.
use crate::util::*;
use crate::win;
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};
use windows::core::{HSTRING, PCWSTR};
use windows::Win32::Foundation::*;
use windows::Win32::Storage::FileSystem::SearchPathW;
use windows::Win32::System::Com::CoTaskMemFree;
use windows::Win32::System::Registry::*;
use windows::Win32::System::Threading::GetProcessId;
use windows::Win32::UI::Shell::*;
use windows::Win32::UI::WindowsAndMessaging::{GetForegroundWindow, IsWindow, IsWindowVisible, SW_SHOWNORMAL};

fn alias(name: &str) -> Option<&'static str> {
    Some(match norm(name).as_str() {
        "notepad" | "메모장" => "notepad.exe",
        "calc" | "calculator" | "계산기" => "calc.exe",
        "paint" | "mspaint" | "그림판" => "mspaint.exe",
        "explorer" | "fileexplorer" | "files" | "파일탐색기" | "탐색기" => "explorer.exe",
        "cmd" | "commandprompt" | "명령프롬프트" => "cmd.exe",
        "powershell" | "파워쉘" | "파워셸" => "powershell.exe",
        "pwsh" => "pwsh.exe",
        "terminal" | "windowsterminal" | "터미널" => "wt.exe",
        "taskmanager" | "taskmgr" | "작업관리자" => "taskmgr.exe",
        "controlpanel" | "control" | "제어판" => "control.exe",
        "settings" | "설정" => "ms-settings:",
        "chrome" | "googlechrome" | "크롬" => "chrome.exe",
        "edge" | "msedge" | "microsoftedge" | "엣지" => "msedge.exe",
        "regedit" | "레지스트리편집기" => "regedit.exe",
        "snippingtool" | "캡처도구" => "ms-screenclip:",
        _ => return None,
    })
}

fn search_path(file: &str) -> Option<String> {
    let mut buf = vec![0u16; 1024];
    let f = HSTRING::from(file);
    let n = unsafe { SearchPathW(None, &f, &HSTRING::from(".exe"), Some(&mut buf), None) };
    (n > 0 && (n as usize) < buf.len()).then(|| from_wide(&buf))
}

fn app_paths(file: &str) -> Option<String> {
    let exe = if file.to_ascii_lowercase().ends_with(".exe") { file.to_string() } else { format!("{file}.exe") };
    let sub = HSTRING::from(format!("Software\\Microsoft\\Windows\\CurrentVersion\\App Paths\\{exe}"));
    for root in [HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE] {
        let mut buf = vec![0u16; 1024];
        let mut size = (buf.len() * 2) as u32;
        let r = unsafe {
            RegGetValueW(root, &sub, PCWSTR::null(), RRF_RT_REG_SZ, None, Some(buf.as_mut_ptr() as *mut _), Some(&mut size))
        };
        if r.is_ok() {
            let p = from_wide(&buf).trim_matches('"').to_string();
            if !p.is_empty() {
                return Some(p);
            }
        }
    }
    None
}

/// Every Start-menu app: (display name, AppsFolder parsing name).
pub fn apps_folder() -> R<Vec<(String, String)>> {
    win::in_sta(|| unsafe {
        let folder: IShellItem = SHGetKnownFolderItem(&FOLDERID_AppsFolder, KF_FLAG_DEFAULT, None).or_err("Apps folder")?;
        let items: IEnumShellItems = folder.BindToHandler(None, &BHID_EnumItems).or_err("Apps folder items")?;
        let mut out = Vec::new();
        loop {
            let mut one = [None];
            let mut fetched = 0u32;
            if items.Next(&mut one, Some(&mut fetched)).is_err() || fetched == 0 {
                break;
            }
            let Some(item) = one[0].take() else { break };
            let name = item.GetDisplayName(SIGDN_NORMALDISPLAY).ok().map(|p| {
                let s = p.to_string().unwrap_or_default();
                CoTaskMemFree(Some(p.0 as *const _));
                s
            });
            let parse = item.GetDisplayName(SIGDN_PARENTRELATIVEPARSING).ok().map(|p| {
                let s = p.to_string().unwrap_or_default();
                CoTaskMemFree(Some(p.0 as *const _));
                s
            });
            if let (Some(n), Some(p)) = (name, parse) {
                out.push((n, p));
            }
        }
        Ok(out)
    })
}

pub fn best_app<'a>(apps: &'a [(String, String)], query: &str) -> Option<&'a (String, String)> {
    let q = norm(query);
    let mut best: Option<(i32, &(String, String))> = None;
    for app in apps {
        let n = norm(&app.0);
        let mut score = if n == q {
            100
        } else if n.starts_with(&q) {
            80
        } else if n.contains(&q) {
            60
        } else if q.contains(&n) && n.chars().count() >= 3 {
            40
        } else {
            continue;
        };
        if (n.contains("uninstall") || n.contains("제거")) && !q.contains("uninstall") && !q.contains("제거") {
            score -= 50;
        }
        score -= (n.chars().count() as i32 - q.chars().count() as i32).abs().min(30) / 3;
        if best.map(|(s, _)| score > s).unwrap_or(true) {
            best = Some((score, app));
        }
    }
    best.filter(|(s, _)| *s > 0).map(|(_, a)| a)
}

fn shell_open(target: &str, args: Option<&str>) -> R<Option<u32>> {
    let target = target.to_string();
    let args = args.map(str::to_string);
    win::in_sta(move || unsafe {
        let file = HSTRING::from(target.as_str());
        let params = args.as_deref().map(HSTRING::from);
        let verb = HSTRING::from("open");
        let mut info = SHELLEXECUTEINFOW {
            cbSize: std::mem::size_of::<SHELLEXECUTEINFOW>() as u32,
            fMask: SEE_MASK_NOCLOSEPROCESS | SEE_MASK_FLAG_NO_UI,
            lpVerb: PCWSTR(verb.as_ptr()),
            lpFile: PCWSTR(file.as_ptr()),
            lpParameters: params.as_ref().map(|p| PCWSTR(p.as_ptr())).unwrap_or(PCWSTR::null()),
            nShow: SW_SHOWNORMAL.0,
            ..Default::default()
        };
        ShellExecuteExW(&mut info).or_err(&format!("could not start '{target}'"))?;
        if info.hProcess.is_invalid() {
            return Ok(None);
        }
        let pid = GetProcessId(info.hProcess);
        let _ = CloseHandle(info.hProcess);
        Ok((pid != 0).then_some(pid))
    })
}

/// When a launch produced no new window: the window that existed before and now shows the request, because it
/// came to the front or its title changed (the new tab). A window that matches the app but did neither is the
/// owner's and is never claimed.
fn handoff_target<'a>(
    now: &'a [win::WinInfo],
    titles_before: &HashMap<usize, String>,
    fg_before: usize,
    matches: &dyn Fn(&win::WinInfo) -> bool,
) -> Option<&'a win::WinInfo> {
    let key = |w: &win::WinInfo| w.hwnd.0 as usize;
    let existed = |w: &win::WinInfo| titles_before.contains_key(&key(w));
    let changed = |w: &win::WinInfo| titles_before.get(&key(w)).map_or(false, |t| *t != w.title);
    now.iter()
        .filter(|w| existed(w) && matches(w))
        .find(|w| w.foreground && (key(w) != fg_before || changed(w)))
        .or_else(|| now.iter().find(|w| existed(w) && matches(w) && changed(w)))
}

/// Wait until a freshly started GUI process has finished starting and waits for user input (WaitForInputIdle),
/// so the first keystrokes are not dropped while the app is still loading. False on timeout or for processes
/// without a message queue.
fn wait_input_idle(pid: u32, ms: u32) -> bool {
    use windows::Win32::System::Threading::{OpenProcess, WaitForInputIdle, PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_SYNCHRONIZE};
    unsafe {
        let Ok(h) = OpenProcess(PROCESS_SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, false, pid) else {
            return false;
        };
        let r = WaitForInputIdle(h, ms);
        let _ = CloseHandle(h);
        r == 0
    }
}

/// True while the process is still running.
fn process_alive(pid: u32) -> bool {
    use windows::Win32::System::Threading::{GetExitCodeProcess, OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION};
    unsafe {
        let Ok(h) = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid) else {
            return false;
        };
        let mut code = 0u32;
        let ok = GetExitCodeProcess(h, &mut code).is_ok();
        let _ = CloseHandle(h);
        ok && code == 259 // STILL_ACTIVE
    }
}

fn shown(h: HWND) -> bool {
    unsafe { IsWindow(Some(h)).as_bool() && IsWindowVisible(h).as_bool() }
}

/// Resolve and start `app`; optional `args`; wait up to `wait_ms` for its window.
pub fn launch(app: &str, args: Option<&str>, wait_ms: u64) -> R<Value> {
    let app = app.trim();
    if app.is_empty() {
        return Err("name the app to open".into());
    }
    let before_list = win::list();
    let before: HashSet<usize> = before_list.iter().map(|w| w.hwnd.0 as usize).collect();
    let titles_before: HashMap<usize, String> = before_list.iter().map(|w| (w.hwnd.0 as usize, w.title.clone())).collect();
    let fg_before = unsafe { GetForegroundWindow() }.0 as usize;
    let is_url = app.contains("://") || app.starts_with("ms-") || app.to_ascii_lowercase().starts_with("shell:");
    let path_like = std::path::Path::new(app).exists();
    let (target, via) = if is_url || path_like {
        (app.to_string(), if is_url { "url" } else { "path" })
    } else if let Some(a) = alias(app) {
        if a.ends_with(':') { (a.to_string(), "alias") } else {
            (search_path(a).or_else(|| app_paths(a)).unwrap_or_else(|| a.to_string()), "alias")
        }
    } else if let Some(p) = search_path(app).or_else(|| app_paths(app)) {
        (p, "path search")
    } else {
        let apps = apps_folder()?;
        let (name, parse) = best_app(&apps, app).or_err(&format!("no app named '{app}' in PATH, App Paths or the Start menu"))?;
        let _ = name;
        (format!("shell:AppsFolder\\{parse}"), "start menu")
    };
    let pid = shell_open(&target, args)?;
    let mut window = Value::Null;
    let mut chosen: Option<HWND> = None;
    let mut reused = false;
    let end = std::time::Instant::now() + std::time::Duration::from_millis(wait_ms);
    let want = norm(app.trim_end_matches(".exe"));
    let mut names = vec![want.clone()];
    if let Some(stem) = std::path::Path::new(&target).file_stem().and_then(|s| s.to_str()).map(norm) {
        if !stem.is_empty() && !names.contains(&stem) {
            names.push(stem);
        }
    }
    let matches = |w: &win::WinInfo| {
        names.iter().any(|n| !n.is_empty() && (norm(&w.title).contains(n.as_str()) || norm(&w.process).contains(n.as_str())))
    };
    let mut handed_off = false; // a new window came and went: the request went to a copy already running
    while wait_ms > 0 && std::time::Instant::now() < end {
        sleep_ms(150);
        let now = win::list();
        let fresh: Vec<&win::WinInfo> = now.iter().filter(|w| !before.contains(&(w.hwnd.0 as usize))).collect();
        let pick = fresh
            .iter()
            .find(|w| Some(w.pid) == pid)
            .or_else(|| fresh.iter().find(|w| norm(&w.title).contains(&want) || norm(&w.process).contains(&want)))
            .or_else(|| fresh.first());
        if let Some(w) = pick {
            let h = w.hwnd;
            if w.class == "ApplicationFrameWindow" {
                // A Store app's frame appears before the app inside it has loaded: wait for its content.
                let until = std::time::Instant::now() + std::time::Duration::from_millis(6000);
                while win::hosted_pid(h, 0).is_none() && std::time::Instant::now() < until {
                    sleep_ms(100);
                }
                sleep_ms(400);
            } else {
                sleep_ms(250); // let the window finish its first layout
            }
            if !shown(h) {
                // Windows 11 Notepad and other single-instance apps pass the request on through a window
                // that closes again at once: keep looking for the window that really holds the result.
                handed_off = true;
                continue;
            }
            // A window that did not exist before is ours, even when an app copy that was already running
            // opened it (Windows 11 Notepad, Explorer and browsers do): it holds only what we opened.
            window = win::info(h).json();
            chosen = Some(h);
            break;
        }
        if handed_off || pid.map_or(false, |p| !process_alive(p)) {
            // The new process handed the request to a running copy and quit. That copy's window shows it:
            // it came to the front, or its title changed to the new tab.
            if let Some(w) = handoff_target(&now, &titles_before, fg_before, &matches) {
                reused = true;
                window = w.json();
                chosen = Some(w.hwnd);
                break;
            }
        }
    }
    if let Some(h) = chosen {
        win::remember_launched(h, names.clone());
    }
    // A new app window can show before the app takes input (a Store app's content loads inside the frame):
    // wait for the app's process to go input-idle, up to what is left of wait_ms (at most 5 s).
    let input_ready = match (chosen, reused) {
        (Some(h), false) => {
            let info = win::info(h);
            let app_pid = if info.class == "ApplicationFrameWindow" { win::hosted_pid(h, info.pid).unwrap_or(info.pid) } else { info.pid };
            let left = end.saturating_duration_since(std::time::Instant::now()).as_millis().min(5000) as u32;
            Some(wait_input_idle(app_pid, left.max(500)))
        }
        _ => None,
    };
    // Tabs the window shows. An app can restore earlier work into a NEW window (Windows 11 Notepad restores the
    // owner's unsaved tabs when it starts again; browsers and editors reopen sessions), so a new window is not
    // proof that everything in it is ours: the caller sees the tabs and closes only one it opened.
    let tabs: Vec<String> = chosen
        .and_then(|h| crate::uia::elements(h, false, 300, win::info(h).rect).ok())
        .map(|els| els.iter().filter(|e| e.role == "tabitem").map(|e| e.name.clone()).collect())
        .unwrap_or_default();
    let note = if reused {
        "opened inside a window that was already running (tabbed or single-instance app): it holds the owner's other tabs - close only the tab you opened (invoke its close button), never the whole window"
    } else if !tabs.is_empty() {
        "a new window, but apps such as Notepad, browsers and editors restore earlier work into a new window: close only a tab you opened yourself (an untitled, unmodified one); if none of these tabs is yours, leave the window open"
    } else if window.is_null() && wait_ms > 0 {
        "started; no new window appeared yet (single-instance apps may reuse an open window)"
    } else {
        ""
    };
    let mut out = json!({"launched": target, "via": via, "pid": pid, "window": window, "new_window": chosen.is_some() && !reused,
                         "reused_window": reused, "note": note});
    if !tabs.is_empty() {
        out["tabs"] = json!(tabs);
    }
    if let Some(ready) = input_ready {
        out["input_ready"] = json!(ready);
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn app_matching() {
        let apps = vec![
            ("메모장".to_string(), "a".to_string()),
            ("Notepad++".to_string(), "b".to_string()),
            ("Uninstall Notepad++".to_string(), "c".to_string()),
            ("Visual Studio Code".to_string(), "d".to_string()),
        ];
        assert_eq!(best_app(&apps, "메모장").unwrap().1, "a");
        assert_eq!(best_app(&apps, "notepad++").unwrap().1, "b");
        assert!(best_app(&apps, "nothing-like-this").is_none());
        assert_eq!(best_app(&apps, "visual studio").unwrap().1, "d");
        assert!(alias("계산기").is_some() && alias("Notepad").is_some());
    }

    fn wi(h: usize, title: &str, fg: bool) -> win::WinInfo {
        win::WinInfo {
            hwnd: HWND(h as *mut std::ffi::c_void),
            title: title.into(),
            class: String::new(),
            pid: 1,
            process: "Notepad.exe".into(),
            rect: crate::capture::Rect { x: 0, y: 0, w: 100, h: 100 },
            minimized: false,
            maximized: false,
            foreground: fg,
        }
    }

    #[test]
    fn handoff_claims_only_the_window_that_shows_the_request() {
        let titles: HashMap<usize, String> = [(1, "owner.md - 메모장".to_string()), (2, "작업 - Terminal".to_string())].into();
        let m = |w: &win::WinInfo| norm(&w.title).contains("메모장");
        let pick = |now: &[win::WinInfo], fg: usize| handoff_target(now, &titles, fg, &m).map(|w| w.hwnd.0 as usize);
        // the running copy came to the front with the new tab's title
        assert_eq!(pick(&[wi(1, "제목 없음 - 메모장", true), wi(2, "작업 - Terminal", false)], 2), Some(1));
        // it was already in front, but its title changed to the new tab
        assert_eq!(pick(&[wi(1, "제목 없음 - 메모장", true)], 1), Some(1));
        // the owner's window neither came forward nor changed: never claimed
        assert_eq!(pick(&[wi(1, "owner.md - 메모장", false), wi(2, "작업 - Terminal", true)], 2), None);
        assert_eq!(pick(&[wi(1, "owner.md - 메모장", true)], 1), None);
        // a window that did not exist before is not a hand-off (it is a new window, handled earlier)
        assert_eq!(pick(&[wi(9, "제목 없음 - 메모장", true)], 2), None);
    }
}
