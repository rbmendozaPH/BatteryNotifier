# -*- coding: utf-8 -*-
# Battery Notifier - NVDA Add-on
# Author: Robert Mendoza
import os
import re
import math
import array
import wave
import time
import tempfile
import threading
import subprocess
import ctypes
from ctypes import wintypes

import wx
import api
import config
import globalPluginHandler
import nvwave
import scriptHandler
import tones
import ui
from gui import guiHelper, settingsDialogs
from logHandler import log

# ---------------------------------------------------------------
# Config
# ---------------------------------------------------------------
CONF_SECTION = "batteryNotifier"
config.conf.spec[CONF_SECTION] = {
    "enabled": "boolean(default=True)",
    "checkInterval": "integer(min=10, max=300, default=30)",
    "startupAnnounce": "boolean(default=True)",
    "lowAlertEnabled": "boolean(default=True)",
    "lowThreshold": "integer(min=5, max=95, default=40)",
    "lowChimeEnabled": "boolean(default=True)",
    "lowChimeVolume": "integer(min=5, max=60, default=25)",
    "criticalAlertEnabled": "boolean(default=True)",
    "criticalThreshold": "integer(min=2, max=30, default=10)",
    "severeThreshold": "integer(min=1, max=15, default=5)",
    "fullAlertEnabled": "boolean(default=True)",
    "fullThreshold": "integer(min=50, max=100, default=100)",
    "repeatEnabled": "boolean(default=True)",
    "repeatMinutes": "integer(min=1, max=60, default=5)",
    "chimeEnabled": "boolean(default=True)",
    "chimePreset": "string(default='bell')",
    "chargeWavPath": "string(default='')",
    "unplugWavPath": "string(default='')",
    "fullWavPath": "string(default='')",
    "criticalChimeEnabled": "boolean(default=True)",
    "criticalWavPath": "string(default='')",
    "logHistory": "boolean(default=False)",
}

AC_ONLINE = 1
AC_OFFLINE = 0
AC_UNKNOWN = 255
PERCENT_UNKNOWN = 255
BATTERY_TIME_UNKNOWN = 0xFFFFFFFF
AC_POLL_MS = 2000  # check the charger every 2 seconds for real-time chimes
CREATE_NO_WINDOW = 0x08000000

PRESET_CODES = ["bell", "ding", "soft"]
PRESET_LABELS = ["Bell", "Ding", "Soft"]

# ---------------------------------------------------------------
# Messages (English)
# ---------------------------------------------------------------
STRINGS = {
    "plugIn": "You need to plug it in to recharge.",
    "critical": "Critical battery, {p} percent. Plug in the charger now.",
    "severe": "Severe battery, {p} percent. Your computer may shut down soon. Plug in immediately.",
    "fullCharged": "Your computer is fully charged. You may unplug it safely.",
    "noBattery": "No battery found.",
    "checkFail": "Unable to check the battery right now.",
    "onBattery": "Battery {p} percent, on battery.",
    "onCharger": "Battery {p} percent, plugged in.",
    "unknownSrc": "Battery {p} percent.",
    "remaining": "About {h} {hU} and {m} {mU} remaining.",
    "remainingH": "About {h} {hU} remaining.",
    "remainingMin": "About {m} {mU} remaining.",
    "toFull": "About {h} {hU} and {m} {mU} until full.",
    "toFullH": "About {h} {hU} until full.",
    "toFullMin": "About {m} {mU} until full.",
    "healthOk": "Battery health {h} percent. Design capacity {d} mWh, current full capacity {f} mWh.",
    "healthFail": "Unable to read battery health. See the NVDA log for details.",
    "healthBusy": "Checking battery health, please wait.",
    "healthCopied": "Battery health copied to clipboard.",
    "healthCopyFail": "Unable to copy battery health to clipboard.",
    "sEnable": "Enable battery notifications",
    "sCheckInterval": "Check interval (seconds):",
    "sStartup": "Announce battery status at startup",
    "sLowEnable": "Enable low battery alert",
    "sLowThreshold": "Low battery alert (%):",
    "sLowChimeEnable": "Play a soft chime with the low battery alert",
    "sLowChimeVolume": "Low chime volume (%, lower is quieter):",
    "sCritEnable": "Enable critical and severe alerts",
    "sCritThreshold": "Critical battery alert (%):",
    "sSevereThreshold": "Severe battery alert (%):",
    "sFullEnable": "Enable fully charged alert",
    "sFullThreshold": "Fully charged alert (%):",
    "sRepeatEnable": "Repeat reminders while on battery",
    "sRepeatMinutes": "Repeat every (minutes):",
    "sChimeEnable": "Play chime when plugging or unplugging",
    "sChimePreset": "Chime style:",
    "sChargeWav": "Custom chime when plugged in (WAV, leave blank to use style above):",
    "sUnplugWav": "Custom chime when unplugged (WAV, leave blank to use style above):",
    "sFullWav": "Custom chime when fully charged (WAV, leave blank to use style above):",
    "sCritChime": "Play alarm chime at critical and severe battery",
    "sCritWav": "Custom alarm chime (WAV, leave blank to use style above):",
    "sLogHistory": "Save battery history log",
    "sWav": "WAV files (*.wav)",
}


def T(key, **kw):
    text = STRINGS[key]
    if kw:
        # Correct singular/plural for English ("1 hour", "2 hours")
        if "h" in kw:
            kw["hU"] = "hour" if kw["h"] == 1 else "hours"
        if "m" in kw:
            kw["mU"] = "minute" if kw["m"] == 1 else "minutes"
        return text.format(**kw)
    return text


# ---------------------------------------------------------------
# Windows API: GetSystemPowerStatus
# ---------------------------------------------------------------
class SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", wintypes.BYTE),
        ("BatteryFlag", wintypes.BYTE),
        ("BatteryLifePercent", wintypes.BYTE),
        ("SystemStatusFlag", wintypes.BYTE),
        ("BatteryLifeTime", wintypes.DWORD),
        ("BatteryFullLifeTime", wintypes.DWORD),
    ]


def getPowerStatus():
    status = SYSTEM_POWER_STATUS()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
        return None
    return status


# ---------------------------------------------------------------
# Real-time power notification (WM_POWERBROADCAST / PBT_POWERSETTINGCHANGE)
# A hidden window receives the message when the power source changes.
# ---------------------------------------------------------------
WM_POWERBROADCAST = 0x0218
PBT_POWERSETTINGCHANGE = 0x8013
DEVICE_NOTIFY_WINDOW_HANDLE = 0x00000000
GWLP_WNDPROC = -4


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class POWERBROADCAST_SETTING(ctypes.Structure):
    _fields_ = [
        ("PowerSetting", GUID),
        ("DataLength", wintypes.DWORD),
        ("Data", ctypes.c_ubyte * 1),
    ]


# GUID_ACDC_POWER_SOURCE = {5D3E9A59-E9D5-4B00-A6BD-FF34FF516548}
GUID_ACDC_POWER_SOURCE = GUID(
    0x5D3E9A59, 0xE9D5, 0x4B00,
    (ctypes.c_ubyte * 8)(0xA6, 0xBD, 0xFF, 0x34, 0xFF, 0x51, 0x65, 0x48),
)
_ACDC_BYTES = ctypes.string_at(ctypes.addressof(GUID_ACDC_POWER_SOURCE), ctypes.sizeof(GUID))

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.RegisterPowerSettingNotification.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
_user32.RegisterPowerSettingNotification.restype = wintypes.HANDLE
_user32.UnregisterPowerSettingNotification.argtypes = [wintypes.HANDLE]
_user32.UnregisterPowerSettingNotification.restype = wintypes.BOOL
_user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
_user32.SetWindowLongPtrW.restype = ctypes.c_void_p
_user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_user32.CallWindowProcW.restype = ctypes.c_ssize_t

WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class PowerListener(object):
    def __init__(self, onChange):
        self._onChange = onChange
        self._hwnd = None
        self._prevProc = None
        self._notifyHandle = None
        self._proc = WNDPROC(self._wndProc)  # keep a reference so it isn't garbage collected

    def start(self, hwnd):
        self._hwnd = hwnd
        self._prevProc = _user32.SetWindowLongPtrW(
            hwnd, GWLP_WNDPROC, ctypes.cast(self._proc, ctypes.c_void_p))
        self._notifyHandle = _user32.RegisterPowerSettingNotification(
            hwnd, ctypes.addressof(GUID_ACDC_POWER_SOURCE), DEVICE_NOTIFY_WINDOW_HANDLE)
        if not self._notifyHandle:
            log.error("BatteryNotifier: could not register power notification (error %s)"
                      % ctypes.get_last_error())
            self.stop()  # restore the original window procedure
            return False
        return True

    def _wndProc(self, hwnd, msg, wParam, lParam):
        try:
            if msg == WM_POWERBROADCAST and wParam == PBT_POWERSETTINGCHANGE and lParam:
                setting = POWERBROADCAST_SETTING.from_address(lParam)
                if ctypes.string_at(ctypes.addressof(setting.PowerSetting), ctypes.sizeof(GUID)) == _ACDC_BYTES:
                    self._onChange()
        except Exception:
            log.exception("BatteryNotifier: error in power notification")
        return _user32.CallWindowProcW(self._prevProc, hwnd, msg, wParam, lParam)

    def stop(self):
        if self._notifyHandle:
            _user32.UnregisterPowerSettingNotification(self._notifyHandle)
            self._notifyHandle = None
        if self._hwnd and self._prevProc:
            _user32.SetWindowLongPtrW(self._hwnd, GWLP_WNDPROC, self._prevProc)
            self._prevProc = None


BATTERY_FLAG_NO_BATTERY = 128
BATTERY_FLAG_UNKNOWN = 255


def _systemHasBattery():
    status = getPowerStatus()
    if status is None or status.BatteryFlag == BATTERY_FLAG_UNKNOWN:
        return True  # not sure, keep monitoring
    return not (status.BatteryFlag & BATTERY_FLAG_NO_BATTERY)


def _hm(secs):
    hours, rem = divmod(int(secs), 3600)
    return hours, rem // 60


# ---------------------------------------------------------------
# Chime generation: bell, ding, and soft presets
# Written as WAV files in the temp folder when first needed.
# ---------------------------------------------------------------
SAMPLE_RATE = 44100
# Soft chimes: major chord tones, low volume, long fade-out
CHIME_PRESETS = {
    "bell": {  # soft bell: mid-range note, quick attack, no harsh high partials
        "partials": [(1.00, 1.000), (0.25, 2.000), (0.06, 3.000)],
        "decayBase": 2.2,
        "decayScale": 1.0,
        "attack": 0.020,
        "volume": 0.38,
        "gap": 0.04,
        "charge": [(392.00, 0.70), (523.25, 0.70), (659.25, 1.10)],   # G4-C5-E5 ascending
        "unplug": [(659.25, 0.70), (523.25, 0.70), (392.00, 1.10)],   # descending
        "full": [(392.00, 0.60), (523.25, 0.60), (659.25, 0.60), (783.99, 1.60)],
        "critical": [(523.25, 0.45), (415.30, 0.45), (523.25, 0.45), (415.30, 0.90)],  # gentle two-tone warning
        "criticalGain": 0.80,
    },
    "ding": {  # light glockenspiel, not harsh
        "partials": [(1.00, 1.000), (0.08, 4.000)],
        "decayBase": 4.0,
        "decayScale": 0.8,
        "attack": 0.008,
        "volume": 0.34,
        "gap": 0.05,
        "charge": [(523.25, 0.45), (659.25, 0.75)],
        "unplug": [(659.25, 0.45), (523.25, 0.75)],
        "full": [(523.25, 0.35), (659.25, 0.35), (783.99, 1.10)],
        "critical": [(523.25, 0.35), (415.30, 0.35), (523.25, 0.35), (415.30, 0.80)],
        "criticalGain": 0.75,
    },
    "soft": {  # softest: sine wave with a long fade
        "partials": [(1.00, 1.000), (0.05, 2.000)],
        "decayBase": 1.4,
        "decayScale": 0.3,
        "attack": 0.050,
        "volume": 0.32,
        "gap": 0.06,
        "charge": [(392.00, 0.90), (523.25, 1.20)],
        "unplug": [(523.25, 0.90), (392.00, 1.20)],
        "full": [(392.00, 0.80), (523.25, 0.80), (659.25, 1.80)],
        "critical": [(415.30, 0.60), (523.25, 0.60), (415.30, 1.20)],
        "criticalGain": 0.85,
    },
}

_chimeDir = os.path.join(tempfile.gettempdir(), "batteryNotifier")


def _makeChimeWav(path, preset, direction):
    cfg = CHIME_PRESETS[preset]
    frames = array.array("h")
    gap = [0] * int(SAMPLE_RATE * cfg["gap"])
    total = sum(a for a, _r in cfg["partials"])
    attackN = max(1, int(SAMPLE_RATE * cfg["attack"]))
    vol = cfg["volume"] * cfg.get(direction + "Gain", 1.0)
    for freq, dur in cfg[direction]:
        n = int(SAMPLE_RATE * dur)
        releaseN = max(1, int(n * 0.35))  # fade-out over the last 35% of each note
        for i in range(n):
            t = i / SAMPLE_RATE
            val = 0.0
            for amp, ratio in cfg["partials"]:
                decay = math.exp(-t * (cfg["decayBase"] + cfg["decayScale"] * ratio))
                val += amp * decay * math.sin(2 * math.pi * freq * ratio * t)
            val /= total
            if i < attackN:
                val *= i / attackN
            if i >= n - releaseN:
                val *= (n - i) / releaseN
            frames.append(int(max(-1.0, min(1.0, val)) * vol * 32767))
        frames.extend(gap)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(frames.tobytes())


_chimeLock = threading.Lock()


def _ensureChime(preset, direction):
    if preset not in CHIME_PRESETS:
        preset = "bell"
    path = os.path.join(_chimeDir, "%s_%s_v3.wav" % (preset, direction))
    with _chimeLock:
        try:
            os.makedirs(_chimeDir, exist_ok=True)
            if not os.path.isfile(path):
                tmp = path + ".tmp"
                _makeChimeWav(tmp, preset, direction)
                os.replace(tmp, path)  # only expose the final file once it is complete
            return path
        except Exception:
            log.exception("BatteryNotifier: could not generate chime WAV")
            return None


def _pregenerateChimes():
    for preset in CHIME_PRESETS:
        for direction in ("charge", "unplug", "full", "critical"):
            _ensureChime(preset, direction)
    log.info("BatteryNotifier: finished generating all chimes")


def _beepFallback(direction):
    if direction == "charge":
        tones.beep(1046, 150)
        tones.beep(1568, 250)
    elif direction == "full":
        tones.beep(1046, 120)
        tones.beep(1318, 120)
        tones.beep(1568, 120)
        tones.beep(2093, 300)
    elif direction == "critical":
        tones.beep(523, 200)
        tones.beep(415, 200)
        tones.beep(523, 200)
        tones.beep(415, 400)
    else:
        tones.beep(1568, 150)
        tones.beep(1046, 250)


# Low battery chime (40%): two soft sine tones, descending (A5 -> E5).
# Quiet by default (25%) with a long fade, so it is not startling.
LOW_CHIME_NOTES = [(880.00, 0.38), (659.25, 1.00)]  # (frequency Hz, duration s)
LOW_CHIME_LEAD_MS = 1100


def _makeLowChimeWav(path, volume):
    amp = max(5, min(60, int(volume))) / 100.0 * 0.5  # 100% = half of full scale
    frames = array.array("h")
    gap = [0] * int(SAMPLE_RATE * 0.10)
    attackN = int(SAMPLE_RATE * 0.015)
    for idx, (freq, dur) in enumerate(LOW_CHIME_NOTES):
        n = int(SAMPLE_RATE * dur)
        releaseN = max(1, int(n * 0.6))
        for i in range(n):
            t = i / SAMPLE_RATE
            val = (math.sin(2 * math.pi * freq * t) * math.exp(-t * 3.0)
                   + 0.15 * math.sin(2 * math.pi * freq * 2 * t) * math.exp(-t * 6.0)) / 1.15
            if i < attackN:
                val *= i / attackN
            if i >= n - releaseN:
                val *= (n - i) / releaseN
            frames.append(int(max(-1.0, min(1.0, val)) * amp * 32767))
        if idx < len(LOW_CHIME_NOTES) - 1:
            frames.extend(gap)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(frames.tobytes())


def _ensureLowChime(volume):
    path = os.path.join(_chimeDir, "low_v1_%d.wav" % int(volume))
    with _chimeLock:
        try:
            os.makedirs(_chimeDir, exist_ok=True)
            if not os.path.isfile(path):
                tmp = path + ".tmp"
                _makeLowChimeWav(tmp, volume)
                os.replace(tmp, path)
            return path
        except Exception:
            log.exception("BatteryNotifier: could not generate low chime WAV")
            return None


def playLowChime(volume):
    path = _ensureLowChime(volume)
    if path:
        try:
            nvwave.playWaveFile(path, asynchronous=True)
            log.info("BatteryNotifier: played low battery chime (volume %s)" % volume)
            return True
        except Exception:
            log.exception("BatteryNotifier: could not play low chime WAV")
    log.warning("BatteryNotifier: using beep fallback (low)")
    tones.beep(880, 150)
    return True


def _wavDurationMs(path):
    """Returns the length of a WAV file in milliseconds, or None if it cannot be read."""
    try:
        with wave.open(path, "rb") as w:
            frames = w.getnframes()
            rate = w.getframerate()
            if rate <= 0:
                return None
            return int(frames * 1000 / rate)
    except Exception:
        return None


def playChime(direction, customPath, preset):
    """Plays a chime: custom WAV first, then the selected preset, then a beep fallback.

    Returns the length of the played sound in milliseconds, or None if no WAV was played.
    """
    path = None
    duration = None
    if customPath and os.path.isfile(customPath):
        duration = _wavDurationMs(customPath)
        if duration:
            path = customPath
        else:
            log.warning("BatteryNotifier: custom WAV is not readable, using preset (%s): %s"
                        % (direction, customPath))
    if path is None:
        path = _ensureChime(preset, direction)
        duration = _wavDurationMs(path) if path else None
    if duration:
        try:
            nvwave.playWaveFile(path, asynchronous=True)
            log.info("BatteryNotifier: played chime (%s): %s" % (direction, path))
            return duration
        except Exception:
            log.exception("BatteryNotifier: could not play WAV (%s): %s" % (direction, path))
    log.warning("BatteryNotifier: using beep fallback (%s)" % direction)
    _beepFallback(direction)
    return None


# ---------------------------------------------------------------
# Battery health (powercfg /batteryreport)
# ---------------------------------------------------------------
def _extractMWh(text, label):
    # The first number after the label must be the mWh value; don't cross into another row
    m = re.search(re.escape(label) + r"[^\d]{0,200}?([\d][\d,\.]*)\s*mWh", text, re.I)
    if not m:
        return None
    return int(m.group(1).replace(",", "").replace(".", ""))


def _readCapacities(html):
    # Strip HTML tags first so labels and values are matched as plain text
    text = re.sub(r"<[^>]+>", " ", html)
    text = re.sub(r"\s+", " ", text)
    return _extractMWh(text, "DESIGN CAPACITY"), _extractMWh(text, "FULL CHARGE CAPACITY")


# ---------------------------------------------------------------
# Settings panel
# ---------------------------------------------------------------
class BatteryNotifierPanel(settingsDialogs.SettingsPanel):
    title = "Battery Notifier"

    def makeSettings(self, settingsSizer):
        conf = config.conf[CONF_SECTION]
        s = STRINGS
        sHelper = guiHelper.BoxSizerHelper(self, sizer=settingsSizer)

        self.enableCheck = self._check(sHelper, s["sEnable"], conf["enabled"])
        self.intervalSpin = sHelper.addLabeledControl(
            s["sCheckInterval"], wx.SpinCtrl, min=10, max=300, initial=conf["checkInterval"])
        self.startupCheck = self._check(sHelper, s["sStartup"], conf["startupAnnounce"])

        self.lowEnableCheck = self._check(sHelper, s["sLowEnable"], conf["lowAlertEnabled"])
        self.lowSpin = sHelper.addLabeledControl(
            s["sLowThreshold"], wx.SpinCtrl, min=5, max=95, initial=conf["lowThreshold"])
        self.lowChimeCheck = self._check(sHelper, s["sLowChimeEnable"], conf["lowChimeEnabled"])
        self.lowChimeVolSpin = sHelper.addLabeledControl(
            s["sLowChimeVolume"], wx.SpinCtrl, min=5, max=60, initial=conf["lowChimeVolume"])
        self.critEnableCheck = self._check(sHelper, s["sCritEnable"], conf["criticalAlertEnabled"])
        self.critSpin = sHelper.addLabeledControl(
            s["sCritThreshold"], wx.SpinCtrl, min=2, max=30, initial=conf["criticalThreshold"])
        self.severeSpin = sHelper.addLabeledControl(
            s["sSevereThreshold"], wx.SpinCtrl, min=1, max=15, initial=conf["severeThreshold"])
        self.fullEnableCheck = self._check(sHelper, s["sFullEnable"], conf["fullAlertEnabled"])
        self.fullSpin = sHelper.addLabeledControl(
            s["sFullThreshold"], wx.SpinCtrl, min=50, max=100, initial=conf["fullThreshold"])

        self.repeatCheck = self._check(sHelper, s["sRepeatEnable"], conf["repeatEnabled"])
        self.repeatSpin = sHelper.addLabeledControl(
            s["sRepeatMinutes"], wx.SpinCtrl, min=1, max=60, initial=conf["repeatMinutes"])

        self.chimeCheck = self._check(sHelper, s["sChimeEnable"], conf["chimeEnabled"])
        self.presetChoice = sHelper.addLabeledControl(s["sChimePreset"], wx.Choice, choices=PRESET_LABELS)
        self.presetChoice.SetSelection(
            PRESET_CODES.index(conf["chimePreset"]) if conf["chimePreset"] in PRESET_CODES else 0)
        wildcard = s["sWav"] + "|*.wav"
        self.chargePicker = self._filePicker(sHelper, s["sChargeWav"], conf["chargeWavPath"], wildcard)
        self.unplugPicker = self._filePicker(sHelper, s["sUnplugWav"], conf["unplugWavPath"], wildcard)
        self.fullPicker = self._filePicker(sHelper, s["sFullWav"], conf["fullWavPath"], wildcard)
        self.critChimeCheck = self._check(sHelper, s["sCritChime"], conf["criticalChimeEnabled"])
        self.critWavPicker = self._filePicker(sHelper, s["sCritWav"], conf["criticalWavPath"], wildcard)

        self.logCheck = self._check(sHelper, s["sLogHistory"], conf["logHistory"])

    def _filePicker(self, sHelper, label, path, wildcard):
        sHelper.addItem(wx.StaticText(self, label=label))
        return sHelper.addItem(wx.FilePickerCtrl(self, path=path, wildcard=wildcard))

    def _check(self, sHelper, label, value):
        cb = sHelper.addItem(wx.CheckBox(self, label=label))
        cb.SetValue(value)
        return cb

    def onSave(self):
        conf = config.conf[CONF_SECTION]
        conf["enabled"] = self.enableCheck.GetValue()
        conf["checkInterval"] = self.intervalSpin.GetValue()
        conf["startupAnnounce"] = self.startupCheck.GetValue()
        conf["lowAlertEnabled"] = self.lowEnableCheck.GetValue()
        conf["lowThreshold"] = self.lowSpin.GetValue()
        conf["lowChimeEnabled"] = self.lowChimeCheck.GetValue()
        conf["lowChimeVolume"] = self.lowChimeVolSpin.GetValue()
        conf["criticalAlertEnabled"] = self.critEnableCheck.GetValue()
        conf["criticalThreshold"] = self.critSpin.GetValue()
        conf["severeThreshold"] = self.severeSpin.GetValue()
        conf["fullAlertEnabled"] = self.fullEnableCheck.GetValue()
        conf["fullThreshold"] = self.fullSpin.GetValue()
        conf["repeatEnabled"] = self.repeatCheck.GetValue()
        conf["repeatMinutes"] = self.repeatSpin.GetValue()
        conf["chimeEnabled"] = self.chimeCheck.GetValue()
        conf["chimePreset"] = PRESET_CODES[self.presetChoice.GetSelection()]
        conf["chargeWavPath"] = self.chargePicker.GetPath()
        conf["unplugWavPath"] = self.unplugPicker.GetPath()
        conf["fullWavPath"] = self.fullPicker.GetPath()
        conf["criticalChimeEnabled"] = self.critChimeCheck.GetValue()
        conf["criticalWavPath"] = self.critWavPicker.GetPath()
        conf["logHistory"] = self.logCheck.GetValue()


# ---------------------------------------------------------------
# Global plugin
# ---------------------------------------------------------------
class GlobalPlugin(globalPluginHandler.GlobalPlugin):

    scriptCategory = "Battery Notifier"

    # Default gestures (can be changed in NVDA Preferences > Input Gestures)
    __gestures = {
        "kb:NVDA+shift+b": "checkBattery",
        "kb:NVDA+shift+h": "checkBatteryHealth",
    }

    def __init__(self):
        super().__init__()
        self._lastPoll = None
        self._lastAlertCheck = 0.0
        self._lastAC = None
        self._rank = 0            # 0 = no alert, 1 = low, 2 = critical, 3 = severe
        self._lastRemind = 0.0
        self._fullAlerted = False
        self._chargeStart = None  # (time, percent) when charging started
        self._chargeLast = None   # (time, percent) latest sample while on charger
        self._lastLogged = None
        self._lastHealth = None   # last battery health result
        self._healthBusy = False
        self._copyWhenReady = False
        # Guards the health state above; it is shared with the health worker thread
        self._healthLock = threading.Lock()
        self._terminated = False
        # Pending wx.CallLater timers, so terminate() can stop them
        self._callLaters = set()

        if BatteryNotifierPanel not in settingsDialogs.NVDASettingsDialog.categoryClasses:
            settingsDialogs.NVDASettingsDialog.categoryClasses.append(BatteryNotifierPanel)

        # Real-time power notification; if it can't be registered, polling is used instead
        self._powerWin = wx.Frame(None)
        self._powerWin.Hide()
        self._powerListener = PowerListener(lambda: wx.CallAfter(self._onPowerEvent))
        try:
            self._powerEvents = self._powerListener.start(self._powerWin.GetHandle())
        except Exception:
            log.exception("BatteryNotifier: could not set up power listener; using polling only")
            self._powerListener.stop()
            self._powerEvents = False
        if not _systemHasBattery():
            log.info("BatteryNotifier: no battery on this computer; add-on is idle")
            self._teardownPowerListener()
            return
        threading.Thread(target=_pregenerateChimes, daemon=True).start()
        self._schedule(1000)
        if config.conf[CONF_SECTION]["startupAnnounce"]:
            self._callLater(4000, self._startupAnnounce)

    def terminate(self):
        with self._healthLock:
            self._terminated = True
        self._stopCallLaters()
        self._teardownPowerListener()
        if BatteryNotifierPanel in settingsDialogs.NVDASettingsDialog.categoryClasses:
            settingsDialogs.NVDASettingsDialog.categoryClasses.remove(BatteryNotifierPanel)
        super().terminate()

    def _callLater(self, ms, func, *args):
        """Schedules a callback in the GUI thread and keeps track of it, so it can be stopped."""
        if self._terminated:
            return None
        holder = {}

        def run():
            self._callLaters.discard(holder.get("timer"))
            if not self._terminated:
                func(*args)

        timer = wx.CallLater(ms, run)
        holder["timer"] = timer
        self._callLaters.add(timer)
        return timer

    def _stopCallLaters(self):
        for timer in list(self._callLaters):
            try:
                timer.Stop()
            except Exception:
                log.exception("BatteryNotifier: could not stop pending timer")
        self._callLaters.clear()

    def _teardownPowerListener(self):
        if self._powerListener is not None:
            self._powerListener.stop()
            self._powerListener = None
        if self._powerWin is not None:
            self._powerWin.Destroy()
            self._powerWin = None
        self._powerEvents = False

    # --- gestures ---------------------------------------------------
    @scriptHandler.script(
        description="Announces battery level, charger status, and time remaining",
        category="Battery Notifier",
    )
    def script_checkBattery(self, gesture):
        status = getPowerStatus()
        if status is None:
            ui.message(T("checkFail"))
            return
        if status.BatteryLifePercent == PERCENT_UNKNOWN:
            ui.message(T("noBattery"))
            return
        ui.message(self._describe(status))

    @scriptHandler.script(
        description="Announces battery health. Press twice to copy to clipboard",
        category="Battery Notifier",
    )
    def script_checkBatteryHealth(self, gesture):
        if not _systemHasBattery():
            ui.message(T("noBattery"))
            return
        doublePress = scriptHandler.getLastScriptRepeatCount() >= 1
        with self._healthLock:
            if doublePress:
                if self._healthBusy:
                    # Still waiting for the result; copy it when ready
                    self._copyWhenReady = True
                    action = "busyReturn"
                elif self._lastHealth:
                    action = "copy"
                    text = self._lastHealth
                else:
                    self._copyWhenReady = True
                    action = "start"
            else:
                action = "start"
        if action == "copy":
            self._copyHealth(text)
            return
        if action == "busyReturn":
            ui.message(T("healthBusy"))
            return
        if not doublePress:
            ui.message(T("healthBusy"))
        self._startHealthCheck()

    def _startHealthCheck(self):
        with self._healthLock:
            if self._healthBusy or self._terminated:
                return
            self._healthBusy = True
        threading.Thread(target=self._healthWorker, daemon=True).start()

    def _copyHealth(self, text):
        try:
            ok = api.copyToClip(text)
        except Exception:
            log.exception("BatteryNotifier: could not copy to clipboard")
            ok = False
        ui.message(T("healthCopied") if ok else T("healthCopyFail"))

    def _healthWorker(self):
        msg = None
        try:
            os.makedirs(_chimeDir, exist_ok=True)
            report = os.path.join(_chimeDir, "batteryreport.html")
            # Delete the old report so stale data is never shown if powercfg fails this time
            try:
                os.remove(report)
            except OSError:
                pass

            result = subprocess.run(
                ["powercfg", "/batteryreport", "/output", report],
                capture_output=True, timeout=60, creationflags=CREATE_NO_WINDOW, check=False,
            )
            if result.returncode != 0 or not os.path.isfile(report):
                output = (result.stderr or result.stdout or b"").decode("utf-8", "ignore").strip()
                log.error("BatteryNotifier: powercfg failed (exit code %s, report exists: %s, output: %s)"
                          % (result.returncode, os.path.isfile(report), output))
            else:
                with open(report, "rb") as f:
                    html = f.read().decode("utf-8", errors="ignore")
                design, full = _readCapacities(html)
                if design and full:
                    health = round(full * 100.0 / design)
                    msg = T("healthOk", h=health, d=format(design, ","), f=format(full, ","))
                    with self._healthLock:
                        self._lastHealth = msg
                else:
                    log.error("BatteryNotifier: report created but capacity values were not found "
                              "(design=%s, full=%s). Report file: %s" % (design, full, report))
        except subprocess.TimeoutExpired:
            log.error("BatteryNotifier: powercfg did not finish within 60 seconds")
        except Exception:
            log.exception("BatteryNotifier: could not check battery health")
        if msg is None:
            msg = T("healthFail")

        wx.CallAfter(self._healthDone, msg)

    def _healthDone(self, msg):
        """Runs in the GUI thread when the health check finishes."""
        with self._healthLock:
            if self._terminated:
                return
            self._healthBusy = False
            copyNow = self._copyWhenReady and self._lastHealth == msg
            self._copyWhenReady = False
        if copyNow:
            self._copyHealth(msg)
        else:
            ui.message(msg)

    # --- scheduling -------------------------------------------------
    def _schedule(self, ms):
        self._callLater(ms, self._poll)

    def _poll(self):
        try:
            self._check()
        except Exception:
            log.exception("BatteryNotifier: error while checking battery")
        self._schedule(10000 if self._powerEvents else AC_POLL_MS)

    def _onPowerEvent(self):
        if self._terminated:
            return  # a power event was queued just before the add-on shut down
        try:
            self._check()
        except Exception:
            log.exception("BatteryNotifier: error in power event")

    def _startupAnnounce(self):
        status = getPowerStatus()
        if status is None or status.BatteryLifePercent == PERCENT_UNKNOWN:
            return
        if self._rank >= 2:
            return  # a critical alert with its chime already played at startup
        direction = "charge" if status.ACLineStatus == AC_ONLINE else "unplug"
        self._speakAfterChime(direction, self._describe(status))

    # --- helpers ----------------------------------------------------
    def _describe(self, status):
        percent = status.BatteryLifePercent
        ac = status.ACLineStatus
        if ac == AC_ONLINE:
            msg = T("onCharger", p=percent)
        elif ac == AC_OFFLINE:
            msg = T("onBattery", p=percent)
        else:
            msg = T("unknownSrc", p=percent)

        secs = status.BatteryLifeTime
        if ac == AC_OFFLINE and secs not in (0, BATTERY_TIME_UNKNOWN):
            h, m = _hm(secs)
            if h and m:
                msg += " " + T("remaining", h=h, m=m)
            elif h:
                msg += " " + T("remainingH", h=h)
            else:
                msg += " " + T("remainingMin", m=max(m, 1))
        elif ac == AC_ONLINE and percent < 100:
            est = self._estimateToFull(percent)
            if est:
                msg += " " + est
        return msg

    def _estimateToFull(self, percent):
        if not self._chargeStart or not self._chargeLast:
            return None
        t0, p0 = self._chargeStart
        t1, p1 = self._chargeLast
        # Needs at least 2 minutes and a rise in percentage to produce a valid rate
        if t1 - t0 < 120 or p1 <= p0 or percent >= 100:
            return None
        rate = (p1 - p0) / (t1 - t0)  # percent per second
        minutes = int(round((100 - percent) / rate / 60.0))
        if minutes >= 60:
            h, m = divmod(minutes, 60)
            return T("toFull", h=h, m=m) if m else T("toFullH", h=h)
        return T("toFullMin", m=max(minutes, 1))

    def _resetAlerts(self):
        self._rank = 0
        self._fullAlerted = False
        self._lastRemind = 0.0

    def _effectiveThresholds(self, conf):
        """Ensures low > critical > severe, regardless of what is set in the settings."""
        low = conf["lowThreshold"]
        crit = min(conf["criticalThreshold"], low - 1)
        severe = min(conf["severeThreshold"], crit - 1)
        return low, crit, severe

    def _alertLevel(self, percent, conf):
        low, crit, severe = self._effectiveThresholds(conf)
        if conf["criticalAlertEnabled"] and percent <= severe:
            return 3
        if conf["criticalAlertEnabled"] and percent <= crit:
            return 2
        if conf["lowAlertEnabled"] and percent <= low:
            return 1
        return 0

    def _announceRank(self, rank, percent):
        if rank == 3:
            self._speakAfterChime("critical", T("severe", p=percent))
        elif rank == 2:
            self._speakAfterChime("critical", T("critical", p=percent))
        else:
            ui.message(T("plugIn"))

    def _logState(self, ac, percent):
        conf = config.conf[CONF_SECTION]
        if not conf["logHistory"] or self._lastLogged == (ac, percent):
            return
        self._lastLogged = (ac, percent)
        try:
            path = os.path.join(config.getUserDefaultConfigPath(), "batteryNotifier_history.log")
            source = "charger" if ac == AC_ONLINE else "battery" if ac == AC_OFFLINE else "unknown"
            if os.path.isfile(path) and os.path.getsize(path) > 1024 * 1024:
                os.replace(path, path + ".old")
            with open(path, "a", encoding="utf-8") as f:
                f.write("%s  source=%s  percent=%s\n" % (
                    time.strftime("%Y-%m-%d %H:%M:%S"), source, percent))
        except Exception:
            log.exception("BatteryNotifier: could not write history log")

    # --- main logic -------------------------------------------------
    def _check(self):
        conf = config.conf[CONF_SECTION]
        if not conf["enabled"]:
            # Reset state so there are no wrong calculations when re-enabled
            self._lastPoll = None
            self._chargeStart = None
            self._chargeLast = None
            return

        status = getPowerStatus()
        if status is None:
            return

        percent = status.BatteryLifePercent
        ac = status.ACLineStatus
        if percent == PERCENT_UNKNOWN or ac == AC_UNKNOWN:
            return

        now = time.time()

        # Sleep/hibernate detection: a gap longer than expected means the computer resumed,
        # so reset the alerts to make the next warning accurate.
        if self._lastPoll is not None and now - self._lastPoll > max(conf["checkInterval"] * 3, 120):
            self._resetAlerts()
            self._chargeStart = None
            self._chargeLast = None
        self._lastPoll = now

        self._logState(ac, percent)

        # 1) Chime and reset when charger status changes
        if self._lastAC is not None and ac != self._lastAC:
            log.info("BatteryNotifier: charger changed, ac=%s percent=%s" % (ac, percent))
            self._resetAlerts()
            if ac == AC_ONLINE:
                self._playChime("charge")
            else:
                self._playChime("unplug")
        self._lastAC = ac

        # 2) Time-to-full tracking while on charger
        if ac == AC_ONLINE:
            if self._chargeStart is None:
                self._chargeStart = (now, percent)
            self._chargeLast = (now, percent)
        else:
            self._chargeStart = None
            self._chargeLast = None

        if now - self._lastAlertCheck < conf["checkInterval"]:
            return
        self._lastAlertCheck = now

        fullT = conf["fullThreshold"]

        if ac == AC_OFFLINE:
            self._fullAlerted = False
            rank = self._alertLevel(percent, conf)
            if rank > self._rank:
                # New, more severe level: announce right away
                self._lastRemind = now
                if rank == 1 and conf["lowChimeEnabled"]:
                    # Low battery (40%): soft chime first, then the spoken message
                    playLowChime(conf["lowChimeVolume"])
                    self._callLater(LOW_CHIME_LEAD_MS, ui.message, T("plugIn"))
                else:
                    self._announceRank(rank, percent)
            elif rank > 0 and conf["repeatEnabled"] and now - self._lastRemind >= conf["repeatMinutes"] * 60:
                self._lastRemind = now
                self._announceRank(rank, percent)
            self._rank = rank
        else:
            # On charger: no low alert
            self._rank = 0
            if conf["fullAlertEnabled"]:
                if percent >= fullT and not self._fullAlerted:
                    self._fullAlerted = True
                    self._playChime("full")
                    ui.message(T("fullCharged"))
                elif percent < fullT:
                    self._fullAlerted = False

    # --- sounds -----------------------------------------------------
    # Extra delay after a chime so the audio output has finished before speech starts.
    CHIME_TAIL_MS = 150

    def _playChime(self, direction):
        """Plays the chime for this direction.

        Returns the lead time in milliseconds before a spoken message should start,
        or None if no chime was played.
        """
        conf = config.conf[CONF_SECTION]
        enabledKey = "criticalChimeEnabled" if direction == "critical" else "chimeEnabled"
        if not conf[enabledKey]:
            return None
        customKey = {"charge": "chargeWavPath", "unplug": "unplugWavPath", "full": "fullWavPath",
                     "critical": "criticalWavPath"}[direction]
        duration = playChime(direction, conf[customKey], conf["chimePreset"])
        if duration is None:
            return None
        return duration + self.CHIME_TAIL_MS

    def _speakAfterChime(self, direction, text):
        # Play the chime first and speak once it finishes, so the two don't overlap
        lead = self._playChime(direction)
        if lead is None:
            ui.message(text)
            return
        self._callLater(lead, ui.message, text)
