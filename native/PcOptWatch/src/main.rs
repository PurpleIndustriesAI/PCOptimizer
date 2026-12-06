//! PC Optimizer native always-on watcher (`pcopt-watch`).
//!
//! One tiny, EcoQoS-friendly Win32 binary that replaces the always-on Python
//! watcher threads with native code so a console flash is hidden before a frame
//! leaks, and so the always-on footprint is a few hundred KB of RAM instead of a
//! pythonw interpreter per watch.
//!
//! Watchers:
//!   * guard  -- hides/annotates console windows that steal the foreground
//!               (the "terminal flashes"), via a WinEvent hook.
//!   * sound  -- logs device arrive/remove events (the Windows connect/
//!               disconnect dings) via a hidden WM_DEVICECHANGE window.
//!   * audio  -- logs system-sound (beep) playback via WASAPI (added in the
//!               next build; the single-instance wiring is already here).
//!
//! It shares the Python watchers' named mutexes, so whichever process starts
//! first owns each watcher and the other quietly no-ops -- no duplicated work.

#![windows_subsystem = "windows"]

mod audio;
mod guard;
mod log;
mod sound;

use std::path::PathBuf;
use std::sync::atomic::AtomicBool;
use std::sync::OnceLock;

use windows::core::{w, PCWSTR};
use windows::Win32::Foundation::{CloseHandle, GetLastError, ERROR_ALREADY_EXISTS};
use windows::Win32::System::Threading::CreateMutexW;
use windows::Win32::UI::WindowsAndMessaging::{DispatchMessageW, GetMessageW, TranslateMessage, MSG};

/// `%LOCALAPPDATA%\PCOptimizer`, the shared data directory.
pub static DATA_DIR: OnceLock<PathBuf> = OnceLock::new();
/// Live on/off for the guard, flipped from the `terminal_guard_enabled` setting.
pub static GUARD_ENABLED: AtomicBool = AtomicBool::new(true);

fn main() {
    let base = std::env::var("LOCALAPPDATA").unwrap_or_else(|_| ".".to_string());
    let dir = PathBuf::from(base).join("PCOptimizer");
    let _ = std::fs::create_dir_all(&dir);
    let _ = DATA_DIR.set(dir);

    let have_guard = own_mutex(w!("Local\\PCOptimizerTerminalGuard"));
    let have_sound = own_mutex(w!("Local\\PCOptimizerSoundEvents"));
    let have_audio = own_mutex(w!("Local\\PCOptimizerBeepWatch"));

    if have_audio {
        audio::spawn();
    }
    if have_sound {
        sound::register();
    }
    if have_guard {
        guard::install_hooks();
    }

    if have_guard || have_sound {
        // One message loop drives both the WinEvent hook and the hidden
        // device-change window; out-of-context hooks are delivered here.
        let mut msg = MSG::default();
        unsafe {
            while GetMessageW(&mut msg, None, 0, 0).0 > 0 {
                let _ = TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }
        }
    } else if have_audio {
        loop {
            std::thread::park();
        }
    }
}

/// Take a named mutex. Returns true only if this process created it (so it owns
/// the watcher); false if another process already holds it.
fn own_mutex(name: PCWSTR) -> bool {
    unsafe {
        match CreateMutexW(None, false, name) {
            Ok(handle) => {
                if GetLastError() == ERROR_ALREADY_EXISTS {
                    let _ = CloseHandle(handle);
                    false
                } else {
                    // Keep the handle open for the process lifetime.
                    true
                }
            }
            Err(_) => false,
        }
    }
}
