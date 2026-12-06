//! Device / error-sound logger.
//!
//! A hidden message-only window receives WM_DEVICECHANGE and logs the device
//! arrive/remove events that play the Windows connect and disconnect dings, so
//! an unexplained "I heard a ding but nothing showed" can be traced to a flaky
//! device resetting. Written to the same sound-events.jsonl the Python app reads.

use windows::core::w;
use windows::Win32::Foundation::{HINSTANCE, HWND, LPARAM, LRESULT, WPARAM};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DefWindowProcW, RegisterClassW, HWND_MESSAGE, WINDOW_EX_STYLE, WINDOW_STYLE,
    WNDCLASSW,
};

use crate::log;

const WM_DEVICECHANGE: u32 = 0x0219;
const DBT_DEVICEARRIVAL: usize = 0x8000;
const DBT_DEVICEREMOVECOMPLETE: usize = 0x8004;
const DBT_DEVNODES_CHANGED: usize = 0x0007;

fn event_name(wparam: usize) -> Option<&'static str> {
    match wparam {
        DBT_DEVICEARRIVAL => Some("device_arrived"),
        DBT_DEVICEREMOVECOMPLETE => Some("device_removed"),
        DBT_DEVNODES_CHANGED => Some("device_nodes_changed"),
        _ => None,
    }
}

unsafe extern "system" fn wndproc(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    if msg == WM_DEVICECHANGE {
        if let Some(name) = event_name(wparam.0) {
            let (title, proc) = log::foreground();
            log::append(
                "sound-events.jsonl",
                &format!(
                    "{{\"epoch\": {:.6}, \"event\": \"{}\", \"foreground_title\": \"{}\", \"foreground_process\": \"{}\", \"source\": \"native\"}}",
                    log::epoch(),
                    name,
                    log::esc(&title),
                    log::esc(&proc)
                ),
            );
        }
        return LRESULT(0);
    }
    DefWindowProcW(hwnd, msg, wparam, lparam)
}

pub fn register() {
    unsafe {
        let hmod = GetModuleHandleW(None).unwrap_or_default();
        let hinstance = HINSTANCE(hmod.0);
        let class = w!("PCOptNativeSoundWatch");
        let wc = WNDCLASSW {
            lpfnWndProc: Some(wndproc),
            lpszClassName: class,
            hInstance: hinstance,
            ..Default::default()
        };
        RegisterClassW(&wc);
        let _ = CreateWindowExW(
            WINDOW_EX_STYLE(0),
            class,
            class,
            WINDOW_STYLE(0),
            0,
            0,
            0,
            0,
            Some(HWND_MESSAGE),
            None,
            Some(hinstance),
            None,
        );
    }
}
