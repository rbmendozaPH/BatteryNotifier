# Changelog

All notable changes to Battery Notifier are listed here.

## 1.3.1

### Timing fix
- Custom chime WAV files now play fully before the spoken message starts. The delay uses the real length of the WAV file, plus a 150 ms margin. It no longer uses the length of the selected preset.
- Added `_wavDurationMs` to read the length of a WAV file in milliseconds.
- If a custom WAV file cannot be read, the add-on logs a warning and uses the preset chime.
- If a WAV file cannot be played, the add-on uses the beep fallback.
- Simplified `playChime` to use one play-and-log block.

### Health check thread safety
- Added `_healthLock` to guard the shared health state (`_healthBusy`, `_lastHealth`, `_copyWhenReady`).
- Added `_terminated`, which is set when the add-on stops.
- Added `_healthDone`. It runs in the GUI thread when the check ends, resets `_healthBusy`, checks `_terminated`, and then speaks or copies the result.
- A health check can no longer start after the add-on stops.

### Timer stop
- Added `_callLater`, which tracks every `wx.CallLater` timer in `_callLaters`.
- Added `_stopCallLaters`, called from `terminate()`. Pending timers cannot fire after the add-on stops.
- Timer callbacks and queued power events are skipped when `_terminated` is set.
- Removed the `_timer` and `_startupTimer` fields. `_callLaters` now does their job.

### Added
- `README.md` with add-on features, keyboard shortcuts, and compatibility.
- `CHANGELOG.md` (this file).
