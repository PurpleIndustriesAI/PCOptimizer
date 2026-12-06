//! Tiny JSON-lines logger shared by every watcher.
//!
//! Writes to the same `%LOCALAPPDATA%\PCOptimizer\*.jsonl` files the Python
//! app already reads, so the existing CLI and dashboard page keep working
//! unchanged whether the Python or the native watcher produced the line.

use std::fs::OpenOptions;
use std::io::Write;
use std::path::PathBuf;
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};

use windows::Win32::Foundation::HWND;
use windows::Win32::UI::WindowsAndMessaging::{
    GetForegroundWindow, GetWindowTextW, GetWindowThreadProcessId,
};

static WRITE_LOCK: Mutex<()> = Mutex::new(());
const LOG_MAX_BYTES: u64 = 512 * 1024;
const KEEP_LINES: usize = 2000;

/// Seconds since the Unix epoch as a float, matching the Python `epoch` field.
pub fn epoch() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

/// Escape a string for embedding inside a JSON double-quoted value.
pub fn esc(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 2);
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out
}

/// Append one line to `<DATA_DIR>/<file>`, rotating when it grows past the cap.
pub fn append(file: &str, line: &str) {
    let dir: &PathBuf = match crate::DATA_DIR.get() {
        Some(d) => d,
        None => return,
    };
    let path = dir.join(file);
    let _guard = WRITE_LOCK.lock();

    if let Ok(meta) = std::fs::metadata(&path) {
        if meta.len() > LOG_MAX_BYTES {
            if let Ok(content) = std::fs::read_to_string(&path) {
                let all: Vec<&str> = content.lines().collect();
                let start = all.len().saturating_sub(KEEP_LINES);
                let kept = all[start..].join("\n");
                let _ = std::fs::write(&path, format!("{}\n", kept));
            }
        }
    }

    if let Ok(mut f) = OpenOptions::new().create(true).append(true).open(&path) {
        let _ = writeln!(f, "{}", line);
    }
}

/// Read the title text of a window.
pub fn window_text(hwnd: HWND) -> String {
    let mut buf = [0u16; 256];
    let n = unsafe { GetWindowTextW(hwnd, &mut buf) };
    if n <= 0 {
        return String::new();
    }
    String::from_utf16_lossy(&buf[..n as usize])
}

/// Current foreground window's (title, process-name), used to attribute an
/// event (a ding, a device change) to whatever the user was looking at.
pub fn foreground() -> (String, String) {
    unsafe {
        let hwnd = GetForegroundWindow();
        if hwnd.0.is_null() {
            return (String::new(), String::new());
        }
        let title = window_text(hwnd);
        let mut pid: u32 = 0;
        GetWindowThreadProcessId(hwnd, Some(&mut pid));
        (title, crate::guard::process_name(pid))
    }
}
