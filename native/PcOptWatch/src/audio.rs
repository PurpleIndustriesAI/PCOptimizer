//! System-sound (beep) monitor via WASAPI.
//!
//! Catches the in-app dings that leave no window and no device event: the
//! "System Sounds" audio session (which renders MessageBeep / PlaySound system
//! events) is sampled on a dedicated low-priority COM thread, and a rise in its
//! peak meter after silence is logged to sound-events.jsonl with the foreground
//! app, so an unexplained beep can be attributed to what was on screen.
//!
//! Status: the single-instance wiring (the `Local\PCOptimizerBeepWatch` mutex in
//! main) is in place; the WASAPI sampling thread lands in the next build so the
//! guard + device-sound watchers can be compiled and validated on their own
//! first. Until then this is a no-op and no beep lines are written.

pub fn spawn() {
    // Intentionally empty for this build. See module docs.
}
