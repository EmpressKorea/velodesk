//! UI Automation: read a window's controls (role, name, place, state) in one cached round trip, find a
//! control by name, press it without the mouse (Invoke/Toggle/Select/Expand/default action) and set text.
//! Password fields are never read and never typed into.
use crate::capture::Rect;
use crate::util::*;
use serde_json::{json, Value};
use windows::core::{Interface, BSTR};
use windows::Win32::Foundation::HWND;
use windows::Win32::System::Com::*;
use windows::Win32::UI::Accessibility::*;

pub struct El {
    pub role: &'static str,
    pub name: String,
    pub auto_id: String,
    pub rect: Rect,
    pub enabled: bool,
    pub password: bool,
    pub focused: bool,
    pub value: Option<String>,
    pub elem: IUIAutomationElement,
}

impl El {
    pub fn json(&self, id: usize) -> Value {
        let mut v = json!({"id": id, "role": self.role, "name": self.name, "rect": self.rect.json(),
            "center": [self.rect.center().0, self.rect.center().1]});
        if !self.auto_id.is_empty() {
            v["automation_id"] = json!(self.auto_id);
        }
        if !self.enabled {
            v["enabled"] = json!(false);
        }
        if self.focused {
            v["focused"] = json!(true);
        }
        if self.password {
            v["password"] = json!(true);
        }
        if let Some(val) = &self.value {
            v["value"] = json!(val);
        }
        v
    }
}

pub fn role_name(ct: i32) -> &'static str {
    match ct {
        50000 => "button",
        50001 => "calendar",
        50002 => "checkbox",
        50003 => "combobox",
        50004 => "edit",
        50005 => "link",
        50006 => "image",
        50007 => "listitem",
        50008 => "list",
        50009 => "menu",
        50010 => "menubar",
        50011 => "menuitem",
        50012 => "progressbar",
        50013 => "radio",
        50014 => "scrollbar",
        50015 => "slider",
        50016 => "spinner",
        50017 => "statusbar",
        50018 => "tab",
        50019 => "tabitem",
        50020 => "text",
        50021 => "toolbar",
        50022 => "tooltip",
        50023 => "tree",
        50024 => "treeitem",
        50025 => "custom",
        50026 => "group",
        50027 => "thumb",
        50028 => "datagrid",
        50029 => "dataitem",
        50030 => "document",
        50031 => "splitbutton",
        50032 => "window",
        50033 => "pane",
        50034 => "header",
        50035 => "headeritem",
        50036 => "table",
        50037 => "titlebar",
        50038 => "separator",
        50039 => "semanticzoom",
        50040 => "appbar",
        _ => "other",
    }
}

pub fn interactive(role: &str) -> bool {
    matches!(
        role,
        "button" | "checkbox" | "combobox" | "edit" | "link" | "listitem" | "menuitem" | "radio" | "slider" | "spinner"
            | "tabitem" | "treeitem" | "splitbutton" | "dataitem" | "headeritem"
    )
}

thread_local! {
    static AUTO: std::cell::RefCell<Option<IUIAutomation>> = const { std::cell::RefCell::new(None) };
}

pub fn automation() -> R<IUIAutomation> {
    AUTO.with(|cell| {
        if let Some(a) = cell.borrow().as_ref() {
            return Ok(a.clone());
        }
        let a: IUIAutomation = unsafe { CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER) }.or_err("UI Automation")?;
        if let Ok(a2) = a.cast::<IUIAutomation2>() {
            unsafe {
                let _ = a2.SetTransactionTimeout(4000);
                let _ = a2.SetConnectionTimeout(2000);
            }
        }
        *cell.borrow_mut() = Some(a.clone());
        Ok(a)
    })
}

/// Controls of `hwnd` in reading order. `all` adds text, images, groups; otherwise only things you can operate.
pub fn elements(hwnd: HWND, all: bool, max: usize, window: Rect) -> R<Vec<El>> {
    let auto = automation()?;
    unsafe {
        let root = auto.ElementFromHandle(hwnd).or_err("UI Automation could not open the window")?;
        let cache = auto.CreateCacheRequest().or_err("cache request")?;
        for p in [
            UIA_NamePropertyId,
            UIA_ControlTypePropertyId,
            UIA_BoundingRectanglePropertyId,
            UIA_IsEnabledPropertyId,
            UIA_IsOffscreenPropertyId,
            UIA_AutomationIdPropertyId,
            UIA_IsPasswordPropertyId,
            UIA_HasKeyboardFocusPropertyId,
        ] {
            let _ = cache.AddProperty(p);
        }
        let cond = auto.CreateTrueCondition().or_err("condition")?;
        let found = root.FindAllBuildCache(TreeScope_Descendants, &cond, &cache).or_err("reading the controls")?;
        let n = found.Length().unwrap_or(0);
        let mut out: Vec<El> = Vec::new();
        let mut seen = std::collections::HashSet::new();
        for i in 0..n {
            let Ok(e) = found.GetElement(i) else { continue };
            let role = role_name(e.CachedControlType().map(|c| c.0).unwrap_or(0));
            if !all && !interactive(role) {
                continue;
            }
            if e.CachedIsOffscreen().map(|b| b.as_bool()).unwrap_or(false) {
                continue;
            }
            let rect = Rect::from_win(e.CachedBoundingRectangle().unwrap_or_default());
            if rect.w <= 1 || rect.h <= 1 || rect.intersect(&window).is_none() {
                continue;
            }
            let name = e.CachedName().map(|b| b.to_string()).unwrap_or_default().trim().to_string();
            if all && name.is_empty() && !interactive(role) {
                continue;
            }
            let key = (rect.x, rect.y, rect.w, rect.h, name.clone());
            if !seen.insert(key) {
                continue;
            }
            let password = e.CachedIsPassword().map(|b| b.as_bool()).unwrap_or(false);
            let value = if role == "edit" && !password && out.len() < 80 {
                e.GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
                    .and_then(|p| p.CurrentValue())
                    .ok()
                    .map(|b| b.to_string())
                    .filter(|s| !s.is_empty())
                    .map(|s| if s.chars().count() > 200 { s.chars().take(200).collect::<String>() + "…" } else { s })
            } else {
                None
            };
            out.push(El {
                role,
                name,
                auto_id: e.CachedAutomationId().map(|b| b.to_string()).unwrap_or_default(),
                rect,
                enabled: e.CachedIsEnabled().map(|b| b.as_bool()).unwrap_or(true),
                password,
                focused: e.CachedHasKeyboardFocus().map(|b| b.as_bool()).unwrap_or(false),
                value,
                elem: e,
            });
            if out.len() >= max {
                break;
            }
        }
        out.sort_by_key(|e| (e.rect.y / 8, e.rect.x));
        Ok(out)
    }
}

/// Best control whose name matches (exact beats contains); `role` narrows it.
pub fn find<'a>(els: &'a [El], name: &str, role: Option<&str>) -> Option<&'a El> {
    let q = norm(name);
    let role_ok = |e: &&El| role.map(|r| e.role.eq_ignore_ascii_case(r)).unwrap_or(true);
    els.iter()
        .filter(role_ok)
        .find(|e| norm(&e.name) == q || norm(&e.auto_id) == q)
        .or_else(|| els.iter().filter(role_ok).find(|e| norm(&e.name).contains(&q)))
}

/// Press a control without moving the mouse; returns the pattern that worked.
pub fn invoke(e: &IUIAutomationElement) -> R<&'static str> {
    unsafe {
        if let Ok(p) = e.GetCurrentPatternAs::<IUIAutomationInvokePattern>(UIA_InvokePatternId) {
            if p.Invoke().is_ok() {
                return Ok("invoke");
            }
        }
        if let Ok(p) = e.GetCurrentPatternAs::<IUIAutomationTogglePattern>(UIA_TogglePatternId) {
            if p.Toggle().is_ok() {
                return Ok("toggle");
            }
        }
        if let Ok(p) = e.GetCurrentPatternAs::<IUIAutomationSelectionItemPattern>(UIA_SelectionItemPatternId) {
            if p.Select().is_ok() {
                return Ok("select");
            }
        }
        if let Ok(p) = e.GetCurrentPatternAs::<IUIAutomationExpandCollapsePattern>(UIA_ExpandCollapsePatternId) {
            if p.Expand().is_ok() {
                return Ok("expand");
            }
        }
        if let Ok(p) = e.GetCurrentPatternAs::<IUIAutomationLegacyIAccessiblePattern>(UIA_LegacyIAccessiblePatternId) {
            if p.DoDefaultAction().is_ok() {
                return Ok("default action");
            }
        }
    }
    Err("this control has no press action; click it instead".into())
}

pub fn set_value(e: &IUIAutomationElement, value: &str) -> R<()> {
    unsafe {
        if e.CurrentIsPassword().map(|b| b.as_bool()).unwrap_or(false) {
            return Err("password fields are filled by the owner only".into());
        }
        let p = e
            .GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
            .or_err("this control does not take a value; click it and type instead")?;
        p.SetValue(&BSTR::from(value)).or_err("setting the value")
    }
}

/// True when the keyboard focus sits in a password box (typing there is refused).
pub fn focused_is_password() -> bool {
    automation()
        .ok()
        .and_then(|a| unsafe { a.GetFocusedElement().ok() })
        .and_then(|e| unsafe { e.CurrentIsPassword().ok() })
        .map(|b| b.as_bool())
        .unwrap_or(false)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn roles() {
        assert_eq!(role_name(50000), "button");
        assert_eq!(role_name(50004), "edit");
        assert!(interactive("menuitem") && !interactive("text"));
    }
}
