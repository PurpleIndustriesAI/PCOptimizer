//! Terminal-flash guard: hide console windows that steal the foreground.
//!
//! Event driven through a WinEvent hook (EVENT_OBJECT_SHOW and
//! EVENT_SYSTEM_FOREGROUND); no polling. Only a console that is the foreground
//! window at the moment of the event is acted on, so background daemon consoles
//! are logged but never touched. A console whose title shows it is running a
//! command or script is hidden; a bare interactive shell is left visible.

use std::sync::atomic::Ordering;

use windows::core::PWSTR;
use windows::Win32::Foundation::{CloseHandle, HMODULE, HWND, MAX_PATH};
use windows::Win32::System::Threading::{
    OpenProcess, QueryFullProcessImageNameW, PROCESS_NAME_WIN32, PROCESS_QUERY_LIMITED_INFORMATION,
};
use windows::Win32::UI::Accessibility::{SetWinEventHook, HWINEVENTHOOK};
use windows::Win32::UI::WindowsAndMessaging::{
    GetClassNameW, GetForegroundWindow, GetWindowThreadProcessId, ShowWindow, EVENT_OBJECT_SHOW,
    EVENT_SYSTEM_FOREGROUND, SW_HIDE, WINEVENT_OUTOFCONTEXT, WINEVENT_SKIPOWNPROCESS,
};

use crate::log;

const CONSOLE_CLASSES: [&str; 3] = [
    "consolewindowclass",
    "cascadia_hosting_window_class",
    "pseudoconsolewindow",
];
const TERMINAL_PROCESSES: [&str; 7] = [
    "cmd.exe",
    "powershell.exe",
    "pwsh.exe",
    "conhost.exe",
    "windowsterminal.exe",
    "openconsole.exe",
    "wt.exe",
];

/// Short image name (e.g. `cmd.exe`) for a pid, or "" if unavailable.
pub fn process_name(pid: u32) -> String {
    if pid == 0 {
        return String::new();
    }
    unsafe {
        let handle = match OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid) {
            Ok(h) => h,
            Err(_) => return String::new(),
        };
        let mut buf = [0u16; MAX_PATH as usize];
        let mut len = buf.len() as u32;
        let ok = QueryFullProcessImageNameW(handle, PROCESS_NAME_WIN32, PWSTR(buf.as_mut_ptr()), &mut len);
        let _ = CloseHandle(handle);
        if ok.is_err() || len == 0 {
            return String::new();
        }
        let full = String::from_utf16_lossy(&buf[..len as usize]);
        full.rsplit(['\\', '/']).next().unwrap_or("").to_string()
    }
}

fn class_name(hwnd: HWND) -> String {
    let mut buf = [0u16; 128];
    let n = unsafe { GetClassNameW(hwnd, &mut buf) };
    if n <= 0 {
        return String::new();
    }
    String::from_utf16_lossy(&buf[..n as usize])
}

fn is_console(class: &str, proc: &str) -> bool {
    let c = class.trim().to_ascii_lowercase();
    let p = proc.trim().to_ascii_lowercase();
    CONSOLE_CLASSES.contains(&c.as_str()) || TERMINAL_PROCESSES.contains(&p.as_str())
}

/// A console whose title shows it is running a command or script is automation
/// flashing by and is hidden. A bare interactive shell is kept visible so the
/// user never loses a terminal they opened themselves.
fn should_hide(title: &str) -> bool {
    let t = title.to_ascii_lowercase();
    if t.contains("/k ") {
        return false; // cmd /k keeps the shell open: interactive
    }
    for f in ["-command", "-encodedcommand", "-enc", "-ec", " /c ", " -c "] {
        if t.contains(f) {
            return true;
        }
    }
    for s in [".ps1", ".py", ".pyw", ".bat", ".cmd", ".vbs", ".js"] {
        if t.ends_with(s) {
            return true;
        }
    }
    for kw in ["npm ", "npx ", "node ", "exec ", "python ", "pip ", "git ", "cargo ", "agy.exe"] {
        if t.contains(kw) {
            return true;
        }
    }
    false
}

fn emit(pid: u32, proc: &str, class: &str, title: &str, action: &str, fg: bool, hwnd: HWND) {
    log::append(
        "terminal-guard.jsonl",
        &format!(
            "{{\"epoch\": {:.6}, \"pid\": {}, \"process\": \"{}\", \"class\": \"{}\", \"title\": \"{}\", \"action\": \"{}\", \"foreground\": {}, \"source\": \"native\", \"hwnd\": {}}}",
            log::epoch(),
            pid,
            log::esc(proc),
            log::esc(class),
            log::esc(title),
            action,
            fg,
            hwnd.0 as isize
        ),
    );
}

fn handle_window(hwnd: HWND) {
    let class = class_name(hwnd);
    let mut pid: u32 = 0;
    unsafe {
        GetWindowThreadProcessId(hwnd, Some(&mut pid));
    }
    if pid == std::process::id() {
        return;
    }
    let proc = process_name(pid);
    if !is_console(&class, &proc) {
        return;
    }
    let title = log::window_text(hwnd);
    let is_fg = unsafe { GetForegroundWindow().0 == hwnd.0 };
    if !is_fg {
        // Every console launch is logged even when left alone, so the user can
        // review all flashes; only foreground focus-stealers are acted on.
        emit(pid, &proc, &class, &title, "observed", false, hwnd);
        return;
    }
    let action = if should_hide(&title) {
        unsafe {
            let _ = ShowWindow(hwnd, SW_HIDE);
        }
        "hide"
    } else {
        "leave_visible_logged"
    };
    emit(pid, &proc, &class, &title, action, true, hwnd);
}

unsafe extern "system" fn win_event_proc(
    _hook: HWINEVENTHOOK,
    _event: u32,
    hwnd: HWND,
    id_object: i32,
    id_child: i32,
    _thread: u32,
    _time: u32,
) {
    if !crate::GUARD_ENABLED.load(Ordering::Relaxed) {
        return;
    }
    // OBJID_WINDOW == 0, CHILDID_SELF == 0: the window itself, not a child object.
    if hwnd.0.is_null() || id_object != 0 || id_child != 0 {
        return;
    }
    handle_window(hwnd);
}

pub fn install_hooks() {
    unsafe {
        for ev in [EVENT_OBJECT_SHOW, EVENT_SYSTEM_FOREGROUND] {
            SetWinEventHook(
                ev,
                ev,
                HMODULE::default(),
                Some(win_event_proc),
                0,
                0,
                WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS,
            );
        }
    }
}
