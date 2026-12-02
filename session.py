"""Virtual phone display: krfb, pointer watch, idle brightness, clock."""

import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote

import settings as store
import gi

gi.require_version("GLib", "2.0")
from gi.repository import GLib

PHONE_SHELL = (
    "echo __BATTERY__; dumpsys battery; "
    "echo __RING__; settings get system ringer_mode; "
    "echo __ZEN__; settings get global zen_mode; "
    "echo __SIM__; getprop gsm.sim.operator.alpha; "
    "echo __NET__; getprop gsm.network.type; "
    "echo __STATE__; getprop gsm.sim.state; "
    "echo __LIMIT__; settings get system regular_charge_protection_switch_state; "
    "echo __LIMIT_AT__; settings get system regular_charge_protection_open_power_level"
)
_MARKERS = (
    "__BATTERY__",
    "__RING__",
    "__ZEN__",
    "__SIM__",
    "__NET__",
    "__STATE__",
    "__LIMIT__",
    "__LIMIT_AT__",
)

RADIO = {
    "NR_SA": "5G",
    "NR_NSA": "5G",
    "NR": "5G",
    "LTE": "4G",
    "LTE_CA": "4G",
    "HSPAP": "3G",
    "HSPA": "3G",
    "UMTS": "3G",
    "EVDO": "3G",
    "EDGE": "2G",
    "GPRS": "2G",
    "GSM": "2G",
}
def command_map(items):
    return {str(item["id"]): str(item["command"]) for item in items}


def _db():
    return store.load()


def paired_ringer(mode):
    """Ring and vibrate clear Do Not Disturb. Silent turns it fully on."""
    mode = str(mode)
    return mode, ("2" if mode == "0" else "0")


def paired_zen(mode):
    """Priority still rings. Alarms and silence mute the ringer."""
    mode = str(mode)
    return ("2" if mode in ("0", "1") else "0"), mode


def _section(text, name):
    marker = f"__{name}__"
    if marker not in text:
        return ""
    chunk = text.split(marker, 1)[1]
    for other in _MARKERS:
        if other != marker and other in chunk:
            chunk = chunk.split(other, 1)[0]
    return chunk.strip()


def _setting(text, name):
    lines = [line.strip() for line in _section(text, name).splitlines() if line.strip()]
    if not lines:
        return ""
    value = lines[-1]
    return "" if value == "null" else value


def _field(text, key):
    prefix = key + ":"
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(prefix):
            return stripped.split(":", 1)[1].strip()
    return ""


def parse_phone(text):
    """Battery percent, SIM lines, and the ring / vibrate / silent profile."""
    if "__BATTERY__" not in text:
        return None
    battery = _section(text, "BATTERY")
    try:
        level = int(_field(battery, "level"))
        scale = int(_field(battery, "scale") or "100")
    except ValueError:
        return None
    percent = int(round(100 * level / scale)) if scale else level
    status = _field(battery, "status")
    if status == "2" and percent < 100:
        battery_text = f"{percent}% · Charging"
    else:
        battery_text = f"{percent}%"

    names = [part.strip() for part in _section(text, "SIM").split(",")]
    nets = [part.strip() for part in _section(text, "NET").split(",")]
    states = [part.strip() for part in _section(text, "STATE").split(",")]
    count = max(len(names), len(nets), len(states))
    sims = []
    for index in range(count):
        state = states[index] if index < len(states) else ""
        if state in ("ABSENT", "NOT_READY", "UNKNOWN"):
            sims.append("No SIM")
            continue
        if not state and index >= len(names):
            continue
        name = names[index] if index < len(names) and names[index] else f"SIM {index + 1}"
        kind = RADIO.get(nets[index] if index < len(nets) else "", "")
        sims.append(f"{name} {kind}".strip())
    sim_text = "  ·  ".join(part for part in sims if part) or "—"

    db = _db()
    sound_ids = {str(item["id"]) for item in db["sounds"]}
    dnd_ids = {str(item["id"]) for item in db["dnd"]}
    ringer = _setting(text, "RING")
    zen = _setting(text, "ZEN")
    if ringer not in sound_ids:
        ringer = ""
    if zen not in dnd_ids:
        zen = ""
    try:
        limit_level = int(_setting(text, "LIMIT_AT"))
    except ValueError:
        limit_level = 0
    return {
        "battery": battery_text,
        "sim": sim_text,
        "ringer": ringer,
        "zen": zen,
        "limit_on": _setting(text, "LIMIT") == "1",
        "limit_level": limit_level,
    }


ROOT = Path(__file__).resolve().parent
WATCH_JS = ROOT / "phonewatch.js"
CLOCK_PY = ROOT / "phone-clock.py"
BRIGHT_FILE = Path("/tmp/phone-screen.brightness")
KWIN_ID_FILE = Path("/tmp/phone-screen.kwinscript")
CLOCK_PID_FILE = Path("/tmp/phone-screen.clock")


def _run(args, timeout=12):
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return result.returncode, (result.stdout or "").strip()
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as exc:
        return 1, str(exc)


class Session:
    def __init__(self, emit):
        self.emit = emit
        self.settings = {}
        self.pointer_on = False
        self.idle = False
        self.running = False
        self.watch_ok = False
        self.left_at = time.monotonic()
        self.saved_bright = None
        self.bright_max = None
        self.saved_mode = None
        self._state = "stopped"
        self._detail = "Display is off"
        self._last_bright = None
        self._phone = None
        self._gen = 0
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._adb_lock = threading.Lock()
        self._krfb = None
        self._journal = None
        self._clock = None
        self._kwin_id = None
        self._force_idle = False
        self._dimmed_to = None
        self._polling = False
        self._ensuring = False
        self._ensure_after = 0.0
        self._auto_checking = False
        self._auto_after = 0.0
        self._watch_seen = 0.0
        self._watch_reloading = False
        self._watch_lock = threading.Lock()
        self._waking = False
        self._device_was_present = False
        self._device_misses = 0
        self._settled_gone = False
        self._suppress_auto = False
        self._vnc_ready = False
        self._vnc_opening = False

    def configure(self, settings):
        self.settings = dict(settings)

    def _opt(self, key):
        return self.settings[key]

    def _command(self, key, mode):
        return command_map(self.settings[key]).get(str(mode))

    def _bright_target(self, current=None):
        if current:
            return int(current)
        return int(self.settings["brightness"])

    def snapshot(self):
        return {
            "state": self._state,
            "detail": self._detail,
            "pointer": self.pointer_on,
            "idle": self.idle,
            "brightness": self._last_bright,
            "bright_max": self.bright_max,
            "saved": self.saved_bright,
            "phone": self._phone,
            "phone_lock": bool(self.settings["phone_lock"]),
            "running": self.running,
            "left_at": self.left_at,
        }

    def _push(self):
        payload = self.snapshot()
        GLib.idle_add(self._deliver, payload)

    def _deliver(self, payload):
        self.emit(payload)
        return False

    def _alive(self, gen):
        return gen == self._gen and not self._cancel.is_set()

    def start(self):
        if self._state in ("starting", "running", "stopping"):
            return
        self._kick()

    def reconnect(self):
        """Debugging is on. Restart the VNC server for this phone, then open it."""
        if self._state in ("starting", "stopping"):
            return
        self._kick()

    def _kick(self):
        self._suppress_auto = False
        self._vnc_ready = False
        self._vnc_opening = False
        self.running = False
        if self._state in ("starting", "running"):
            self._cancel.set()
        self._state = "starting"
        self._gen += 1
        gen = self._gen
        self._cancel.clear()
        self._push()
        threading.Thread(target=self._start, args=(gen,), daemon=True).start()

    def stop(self):
        if self._state == "stopping":
            return
        self._suppress_auto = True
        self._vnc_ready = False
        self._gen += 1
        self._cancel.set()
        self._state = "stopping"
        self._detail = "Stopping the display"
        self._push()
        threading.Thread(target=self._finish_stop, daemon=True).start()

    def tick(self):
        self._auto_async()
        self._ensure_async()
        self._revive_watch()
        if not (self.running and self.watch_ok and not self.pointer_on and not self.idle):
            return
        wait = int(self.settings["idle_secs"])
        if time.monotonic() - self.left_at >= wait:
            self.idle = True
            self._push()
            threading.Thread(target=self._idle_work, daemon=True).start()

    def dim_now(self):
        self.idle = True
        self._force_idle = True
        self._push()
        threading.Thread(target=self._idle_work, daemon=True).start()

    def wake_now(self):
        self.idle = False
        self.left_at = time.monotonic()
        self._push()
        threading.Thread(target=self._wake_work, daemon=True).start()

    def set_brightness(self, value):
        value = int(value)
        threading.Thread(target=self._brightness_work, args=(value,), daemon=True).start()

    def set_ringer(self, mode):
        mode = str(mode)
        if self._command("sounds", mode) is None:
            return
        ringer, zen = paired_ringer(mode)
        threading.Thread(target=self._profile_work, args=(ringer, zen), daemon=True).start()

    def set_dnd(self, mode):
        mode = str(mode)
        if self._command("dnd", mode) is None:
            return
        ringer, zen = paired_zen(mode)
        threading.Thread(target=self._profile_work, args=(ringer, zen), daemon=True).start()

    def set_phone_lock(self, enabled):
        self.settings["phone_lock"] = bool(enabled)
        threading.Thread(target=self._phone_lock_work, args=(bool(enabled),), daemon=True).start()

    def set_charge_limit(self, level):
        threading.Thread(target=self._limit_work, args=(int(level),), daemon=True).start()

    def poll_brightness(self):
        if not self.running or self._polling:
            return
        self._polling = True
        threading.Thread(target=self._poll_work, daemon=True).start()

    def _start(self, gen):
        try:
            self._state = "starting"
            self._detail = "Waiting for USB debugging."
            self._stop_clock()
            self._push()
            while self._alive(gen):
                if self._device_status() == "device":
                    break
                time.sleep(0.4)
            if not self._alive(gen):
                return
            self._stop_krfb()
            if not self._alive(gen):
                return
            code, model = self._adb("shell", "getprop", "ro.product.model", timeout=5)
            name = model if code == 0 and model else "the phone"
            self._capture_brightness()
            self._apply_saved_brightness()
            port = int(self._opt("port"))
            self._adb("reverse", f"tcp:{port}", f"tcp:{port}")
            if self.settings["stay_awake"]:
                self._adb("shell", "svc", "power", "stayon", "usb")
            resolution = str(self._opt("resolution"))
            self._detail = f"Starting the {resolution} display on {name}"
            self._push()
            self._launch_krfb()
            for _ in range(25):
                if not self._alive(gen):
                    return
                if self._server_up(port) and self._krfb is not None and self._krfb.poll() is None:
                    break
                time.sleep(0.2)
            else:
                raise RuntimeError("The virtual display did not start.")
            if self._krfb is None or self._krfb.poll() is not None:
                raise RuntimeError("The virtual display stopped as soon as it started.")
            self.watch_ok = self._load_watch()
            self._start_journal()
            if not self._alive(gen):
                return
            self.running = True
            self.pointer_on = False
            self.idle = False
            self.left_at = time.monotonic()
            self._state = "running"
            if self._alive(gen):
                self._open_and_pin()
            if self.watch_ok:
                self._detail = f"{name}  ·  AVNC at localhost:{port}"
            else:
                self._detail = f"{name} is connected. Pointer watch failed, so it will not dim on its own."
            self._push()
            self.poll_brightness()
        except Exception as exc:
            if not self._alive(gen):
                return
            self._state = "error"
            self._detail = str(exc)
            self._teardown(restore=False)
            self.running = False
            self._push()

    def _finish_stop(self):
        self._teardown(restore=True)
        self.pointer_on = False
        self.idle = False
        self.running = False
        self.watch_ok = False
        self._state = "stopped"
        self._detail = "Display is off"
        self._last_bright = None
        self._push()

    def _teardown(self, restore, phone=True):
        with self._lock:
            self._stop_journal()
            self._stop_clock()
            self._unload_watch()
            self._stop_krfb()
            if phone:
                self._phone_lock_work(False)
                if restore:
                    self._restore_phone()

    def _drop_display(self):
        """The phone is gone. Turn the virtual display off and reap its processes."""
        if self._state == "stopping" or getattr(self, "_dropping", False):
            return
        self._dropping = True
        try:
            self._gen += 1
            self._cancel.set()
            self.running = False
            self.idle = False
            self.pointer_on = False
            self.watch_ok = False
            self._vnc_ready = False
            self._vnc_opening = False
            self._state = "stopped"
            self._detail = "Phone unplugged. Display is off."
            self._teardown(restore=False, phone=False)
            self._push()
        finally:
            self._dropping = False

    def _adb(self, *args, timeout=12):
        with self._adb_lock:
            return _run(["adb", *args], timeout=timeout)

    def _device_status(self):
        """none until the cable is in, then unauthorized or offline, then device."""
        code, out = self._adb("devices", timeout=5)
        if code != 0:
            return "none"
        for line in out.splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2 and parts[1] in ("device", "unauthorized", "offline"):
                return parts[1]
        return "none"

    def _server_up(self, port):
        try:
            with socket.create_connection(("127.0.0.1", int(port)), timeout=0.3):
                return True
        except OSError:
            return False

    def _read_bright_max(self):
        """The phone's normal full brightness. Above this is a boost, not 100%."""
        if self.bright_max:
            return self.bright_max
        code, out = self._adb(
            "shell",
            "dumpsys display | grep -E 'mScreenBrightnessNormalMaximum=|mCachedBrightnessInfo.brightnessMax='",
            timeout=8,
        )
        if code != 0:
            return None
        normal = re.search(r"mScreenBrightnessNormalMaximum=([0-9]+)", out)
        cached = re.search(r"mCachedBrightnessInfo\.brightnessMax=([0-9]+)", out)
        match = normal or cached
        if not match:
            return None
        found = int(match.group(1))
        if found < 255:
            return None
        self.bright_max = found
        return found

    def _bright_value(self):
        code, out = self._adb("shell", "settings", "get", "system", "screen_brightness", timeout=5)
        if code != 0:
            return None
        try:
            return int(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return None

    def _capture_brightness(self):
        code, mode = self._adb("shell", "settings", "get", "system", "screen_brightness_mode", timeout=5)
        if code == 0 and mode.strip().lstrip("-").isdigit():
            self.saved_mode = mode.strip()
        stored = None
        if BRIGHT_FILE.is_file():
            try:
                stored = int(BRIGHT_FILE.read_text().strip())
            except ValueError:
                stored = None
        if stored and stored > 30 and (not self.saved_bright or stored > self.saved_bright):
            self.saved_bright = stored
        self._read_bright_max()
        current = self._bright_value()
        # A dimmed panel must not replace the brightness we restore to.
        if (
            self._dimmed_to is None
            and current is not None
            and current > 30
            and (not self.saved_bright or current > self.saved_bright)
        ):
            self.saved_bright = current
            self._write_bright(current)
        if not self.saved_bright:
            self.saved_bright = self._bright_target()
            self._write_bright(self.saved_bright)
        self._last_bright = current

    def _saved_brightness(self):
        raw = self.settings.get("brightness") if isinstance(self.settings, dict) else None
        try:
            target = int(raw)
        except (TypeError, ValueError):
            return None
        if target <= 30:
            return None
        self._read_bright_max()
        if self.bright_max:
            target = min(target, int(self.bright_max))
        return target

    def _apply_saved_brightness(self):
        """Put the phone on the brightness chosen for the next time the display starts."""
        target = self._saved_brightness()
        if target is None:
            return
        self.saved_bright = target
        self._write_bright(target)
        self._adb("shell", "settings", "put", "system", "screen_brightness_mode", "0")
        self._adb("shell", "settings", "put", "system", "screen_brightness", str(target))
        self._last_bright = target

    def _write_bright(self, value):
        try:
            BRIGHT_FILE.write_text(f"{int(value)}\n")
        except OSError:
            pass

    def _restore_phone(self):
        target = self.saved_bright
        if BRIGHT_FILE.is_file():
            try:
                target = int(BRIGHT_FILE.read_text().strip())
            except ValueError:
                pass
        if target:
            self._adb("shell", "settings", "put", "system", "screen_brightness_mode", "0")
            self._adb("shell", "settings", "put", "system", "screen_brightness", str(int(target)))
        if self.saved_mode is not None:
            self._adb(
                "shell",
                "settings",
                "put",
                "system",
                "screen_brightness_mode",
                str(self.saved_mode),
            )
        self._adb("reverse", "--remove-all", timeout=5)
        self._adb("shell", "svc", "power", "stayon", "false", timeout=5)
        try:
            BRIGHT_FILE.unlink()
        except OSError:
            pass

    def _launch_krfb(self):
        resolution = str(self._opt("resolution"))
        password = str(self.settings["password"])
        port = str(int(self._opt("port")))
        if not password:
            raise RuntimeError("Set a VNC password before starting.")
        self._krfb = subprocess.Popen(
            [
                "krfb-virtualmonitor",
                "--name",
                "phone",
                "--resolution",
                resolution,
                "--password",
                password,
                "--port",
                port,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def _stop_krfb(self):
        proc = self._krfb
        self._krfb = None
        if proc is not None:
            self._reap(proc)
        _run(["pkill", "-f", "krfb-virtualmonitor"], timeout=3)
        if proc is not None:
            self._reap(proc)

    def _load_watch(self):
        with self._watch_lock:
            return self._load_watch_locked()

    def _load_watch_locked(self):
        self._unload_watch()
        for _ in range(10):
            code, out = _run(
                [
                    "qdbus6",
                    "org.kde.KWin",
                    "/Scripting",
                    "org.kde.kwin.Scripting.isScriptLoaded",
                    "phonewatch",
                ],
                timeout=4,
            )
            if code != 0 or out.strip().lower() != "true":
                break
            time.sleep(0.2)
        code, ident = _run(
            [
                "qdbus6",
                "org.kde.KWin",
                "/Scripting",
                "org.kde.kwin.Scripting.loadScript",
                str(WATCH_JS),
                "phonewatch",
            ],
            timeout=8,
        )
        if code != 0 or not ident or ident.strip().lstrip("-") == "" or ident.strip().startswith("-"):
            return False
        try:
            if int(ident.strip()) < 0:
                return False
        except ValueError:
            return False
        ident = ident.strip()
        run_code, _out = _run(
            [
                "qdbus6",
                "org.kde.KWin",
                f"/Scripting/Script{ident}",
                "org.kde.kwin.Script.run",
            ],
            timeout=8,
        )
        if run_code != 0:
            return False
        self._kwin_id = ident
        try:
            KWIN_ID_FILE.write_text(ident)
        except OSError:
            pass
        return True

    def _unload_watch(self):
        ident = self._kwin_id
        if not ident and KWIN_ID_FILE.is_file():
            ident = KWIN_ID_FILE.read_text().strip()
        if ident:
            _run(
                [
                    "qdbus6",
                    "org.kde.KWin",
                    f"/Scripting/Script{ident}",
                    "org.kde.kwin.Script.stop",
                ],
                timeout=4,
            )
        _run(
            [
                "qdbus6",
                "org.kde.KWin",
                "/Scripting",
                "org.kde.kwin.Scripting.unloadScript",
                "phonewatch",
            ],
            timeout=4,
        )
        self._kwin_id = None
        try:
            KWIN_ID_FILE.unlink()
        except OSError:
            pass

    def _start_journal(self):
        self._stop_journal()
        proc = subprocess.Popen(
            ["journalctl", "--user", "-f", "-n", "0", "-o", "cat"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        self._journal = proc
        threading.Thread(target=self._read_journal, args=(proc,), daemon=True).start()

    def _stop_journal(self):
        proc = self._journal
        self._journal = None
        if proc is not None:
            self._reap(proc, timeout=1)

    def _read_journal(self, proc):
        stream = proc.stdout
        if stream is None:
            return
        for line in stream:
            if "PHONEWATCH" not in line:
                continue
            self._watch_seen = time.monotonic()
            on = _pointer_line(line)
            if on is None:
                continue
            self._on_pointer(on)

    def _revive_watch(self):
        if not self.running or self._state in ("starting", "stopping") or self._watch_reloading:
            return
        if self._watch_seen and time.monotonic() - self._watch_seen < 5:
            return
        if not self._watch_seen and time.monotonic() - self.left_at < 5:
            return
        self._watch_reloading = True
        threading.Thread(target=self._revive_watch_work, daemon=True).start()

    def _revive_watch_work(self):
        try:
            self.watch_ok = self._load_watch()
            if not self._journal_alive():
                self._start_journal()
        finally:
            self._watch_seen = time.monotonic()
            self._watch_reloading = False

    def _journal_alive(self):
        proc = self._journal
        return proc is not None and proc.poll() is None

    def _clock_alive(self):
        proc = self._clock
        if proc is not None and proc.poll() is None:
            return True
        code, _out = _run(["pgrep", "-f", str(CLOCK_PY)], timeout=3)
        return code == 0

    def _ensure_async(self):
        """Keep the pointer watch alive for a display this app did not launch."""
        if self._ensuring or time.monotonic() < self._ensure_after:
            return
        if self._state in ("starting", "stopping") or not self._device_was_present:
            return
        if not _krfb_alive():
            return
        if self.running and self.watch_ok and self._journal_alive():
            return
        self._ensuring = True
        threading.Thread(target=self._ensure_work, daemon=True).start()

    def _ensure_work(self):
        try:
            if self._state in ("starting", "stopping") or not _krfb_alive():
                return
            if not self.watch_ok:
                self.watch_ok = self._load_watch()
            if not self._journal_alive():
                self._start_journal()
            if not self.watch_ok or not self._journal_alive():
                self._ensure_after = time.monotonic() + 5
                return
            if self.running:
                return
            dimmed = self.idle or self._clock_alive()
            self._capture_brightness()
            if dimmed and self._dimmed_to is None:
                self._dimmed_to = self._bright_value()
            self.running = True
            self.idle = dimmed
            if not dimmed:
                self.pointer_on = False
                self.left_at = time.monotonic()
            self._state = "running"
            self._detail = "Pointer watch is on. Move onto the phone to wake it."
            self._push()
        finally:
            self._ensuring = False

    def _on_pointer(self, on):
        if not self.running:
            return
        if on:
            self.pointer_on = True
            if (self.idle or self._clock is not None) and not self._waking:
                self._waking = True
                self._detail = "Pointer is on the phone"
                self._push()
                threading.Thread(target=self._wake_guard, daemon=True).start()
            return
        if self.pointer_on:
            self.pointer_on = False
            self.left_at = time.monotonic()
            self._detail = "Pointer left the phone"
            self._push()

    def _wake_guard(self):
        try:
            self._maybe_wake()
        finally:
            self._waking = False

    def _maybe_wake(self):
        current = self._bright_value()
        if current is not None:
            self._last_bright = current
        target = self.saved_bright
        stuck = current is not None and current <= 30 and (not target or target > 30)
        if self.idle or stuck or self._clock is not None or self._clock_alive():
            self._wake_work()
        else:
            self._push()

    def _idle_work(self):
        forced = self._force_idle
        self._force_idle = False
        if not forced and (self.pointer_on or not self.idle):
            return
        mode = self._opt("mode")
        if mode == "sleep":
            self._adb("shell", "input", "keyevent", "KEYCODE_SLEEP")
            self._stop_clock()
            self._detail = "The phone screen is off"
            self._push()
            return
        if not self.saved_bright:
            self._capture_brightness()
        target = self._bright_target(self.saved_bright)
        dim = max(target // 2, int(self.settings["dim_floor"]))
        self._dimmed_to = dim
        self._adb("shell", "settings", "put", "system", "screen_brightness_mode", "0")
        self._adb("shell", "settings", "put", "system", "screen_brightness", str(dim))
        self._last_bright = dim
        if self.pointer_on:
            self.idle = False
            self._stop_clock()
            self._push()
            return
        if self._opt("clock") and (self.running or _krfb_alive()):
            self._start_clock()
            self._detail = "Idle. The clock is on the phone."
        else:
            self._detail = "Idle. The phone is dimmed."
        self._push()

    def _wake_work(self):
        self.idle = False
        self.left_at = time.monotonic()
        self._stop_clock()
        self._dimmed_to = None
        mode = self._opt("mode")
        if mode == "sleep":
            self._adb("shell", "input", "keyevent", "KEYCODE_WAKEUP")
            self._detail = "Phone woken"
            self._push()
            return
        target = self.saved_bright
        if BRIGHT_FILE.is_file():
            try:
                target = int(BRIGHT_FILE.read_text().strip())
            except ValueError:
                pass
        target = self._bright_target(target)
        self._adb("shell", "settings", "put", "system", "screen_brightness_mode", "0")
        self._adb("shell", "settings", "put", "system", "screen_brightness", str(target))
        time.sleep(0.2)
        now = self._bright_value()
        if now is not None and now <= 30 and target > 30:
            self._adb("shell", "settings", "put", "system", "screen_brightness", str(target))
            now = self._bright_value()
        self._last_bright = now if now is not None else target
        self._detail = f"Brightness back to {target}"
        self._push()

    def _brightness_work(self, value):
        self._adb("shell", "settings", "put", "system", "screen_brightness_mode", "0")
        self._adb("shell", "settings", "put", "system", "screen_brightness", str(value))
        self._last_bright = value
        if value > 30:
            self.saved_bright = value
            self._write_bright(value)
        self._push()

    def _auto_async(self):
        if self._auto_checking or time.monotonic() < self._auto_after:
            return
        self._auto_checking = True
        threading.Thread(target=self._auto_work, daemon=True).start()

    def _auto_work(self):
        try:
            status = self._device_status()
            if status != "device":
                self._device_misses += 1
                if self._device_misses < 2:
                    return
                if not self._settled_gone:
                    self._settled_gone = True
                    self._device_was_present = False
                    self._suppress_auto = False
                    self._vnc_ready = False
                    if (
                        self.running
                        or self._state == "running"
                        or self._krfb is not None
                        or self._clock is not None
                        or _krfb_alive()
                    ):
                        self._drop_display()
                return
            self._device_misses = 0
            self._settled_gone = False
            appeared = not self._device_was_present
            self._device_was_present = True
            if self._suppress_auto or self._state in ("starting", "stopping"):
                return
            if appeared:
                self.reconnect()
                return
            if self.running and not self._vnc_ready:
                self._open_and_pin()
        finally:
            self._auto_checking = False
            gap = 1.5 if self._device_was_present else 3
            self._auto_after = time.monotonic() + gap

    def _canvas_focused(self):
        code, out = self._adb("shell", "dumpsys", "window", timeout=6)
        if code != 0:
            return False
        return any(
            "mCurrentFocus=" in line and "com.gaurav.avnc" in line and "VncActivity" in line
            for line in out.splitlines()
        )

    def _launch_viewer(self):
        """Open AVNC. A viewer left open from before the unplug is a dead connection."""
        port = int(self._opt("port"))
        self._adb("reverse", f"tcp:{port}", f"tcp:{port}")
        password = quote(str(self.settings.get("password") or ""), safe="")
        uri = (
            f"vnc://127.0.0.1:{port}?VncPassword={password}"
            "&SecurityType=2&ColorLevel=7"
        )
        self._adb("shell", "am", "task", "lock", "stop")
        self._adb("shell", "input", "keyevent", "KEYCODE_WAKEUP")
        self._adb(
            "shell",
            "am start -S -a android.intent.action.VIEW "
            f"-d '{uri}' "
            "-n com.gaurav.avnc/.UriReceiverActivity",
        )

    def _open_and_pin(self):
        if self._vnc_ready or self._vnc_opening:
            return
        self._vnc_opening = True
        try:
            self._launch_viewer()
            focused = False
            for _ in range(20):
                if self._canvas_focused():
                    focused = True
                    break
                time.sleep(0.35)
            if not focused:
                return
            self._adb("shell", "am", "force-stop", "com.iiordanov.freebVNC")
            if self.settings["phone_lock"]:
                self._phone_lock_work(True)
            self._vnc_ready = True
            self._push()
        finally:
            self._vnc_opening = False

    def _bvnc_lock(self):
        """Task id of the phone's display app, and whether the phone is already pinned."""
        code, out = self._adb(
            "shell",
            "dumpsys",
            "activity",
            "activities",
            timeout=8,
        )
        if code != 0:
            return None, False
        task = None
        pinned = False
        for line in out.splitlines():
            if "mLockTaskModeState=" in line and "PINNED" in line:
                pinned = True
            if "Task{" in line and "com.gaurav.avnc" in line:
                match = re.search(r"#(\d+)", line)
                if match:
                    task = match.group(1)
        return task, pinned

    def _phone_lock_work(self, enabled):
        if enabled:
            self._adb("shell", "settings", "put", "system", "lock_to_app_enabled", "1")
            self._adb("shell", "settings", "put", "secure", "lock_to_app_exit_locked", "1")
            task, pinned = self._bvnc_lock()
            if task and not pinned:
                self._adb("shell", "am", "task", "lock", task)
            return
        self._adb("shell", "am", "task", "lock", "stop")
        self._adb("shell", "settings", "put", "system", "lock_to_app_enabled", "0")

    def _profile_work(self, ringer, zen):
        self._adb("shell", "cmd", "audio", "set-ringer-mode", self._command("sounds", ringer))
        self._adb("shell", "settings", "put", "system", "ringer_mode", ringer)
        self._adb("shell", "cmd", "notification", "set_dnd", self._command("dnd", zen))
        self._read_phone()
        self._push()

    def _limit_work(self, level):
        if level:
            self._adb(
                "shell", "settings", "put", "system",
                "regular_charge_protection_open_power_level", str(level),
            )
            self._adb(
                "shell", "settings", "put", "system",
                "regular_charge_protection_switch_state", "1",
            )
        else:
            self._adb(
                "shell", "settings", "put", "system",
                "regular_charge_protection_switch_state", "0",
            )
        self._read_phone()
        self._push()

    def _read_phone(self):
        code, out = self._adb("shell", PHONE_SHELL, timeout=8)
        if code != 0:
            return
        parsed = parse_phone(out)
        if parsed is not None:
            self._phone = parsed

    def _poll_work(self):
        try:
            self._read_bright_max()
            value = self._bright_value()
            if value is not None:
                self._last_bright = value
                if self.running and self.pointer_on and value > 30 and self._dimmed_to is None:
                    self.saved_bright = value
                    self._write_bright(value)
            self._read_phone()
            if self.settings["phone_lock"] and self.running:
                task, pinned = self._bvnc_lock()
                if task and not pinned:
                    self._adb("shell", "settings", "put", "system", "lock_to_app_enabled", "1")
                    self._adb("shell", "settings", "put", "secure", "lock_to_app_exit_locked", "1")
                    self._adb("shell", "am", "task", "lock", task)
            self._push()
        finally:
            self._polling = False

    def _start_clock(self):
        self._stop_clock()
        log = open("/tmp/phone-clock.log", "a", encoding="utf-8")
        self._clock = subprocess.Popen(
            [sys.executable, str(CLOCK_PY)],
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            CLOCK_PID_FILE.write_text(str(self._clock.pid))
        except OSError:
            pass

    def _stop_clock(self):
        proc = self._clock
        self._clock = None
        if proc is not None:
            self._reap(proc, timeout=1)
        if CLOCK_PID_FILE.is_file():
            try:
                pid = int(CLOCK_PID_FILE.read_text().strip())
                _run(["kill", str(pid)], timeout=2)
            except ValueError:
                pass
            try:
                CLOCK_PID_FILE.unlink()
            except OSError:
                pass
        _run(["pkill", "-f", str(CLOCK_PY)], timeout=3)
        if proc is not None:
            self._reap(proc, timeout=1)


    def _reap(self, proc, timeout=2):
        if proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass


def _krfb_alive():
    code, _out = _run(["pgrep", "-f", "krfb-virtualmonitor"], timeout=3)
    return code == 0


def _pointer_line(line):
    if "PHONEWATCH_STATE" in line:
        tail = line.split("PHONEWATCH_STATE", 1)[1]
        return "on" in tail and "off" not in tail
    if "PHONEWATCH_ON" in line:
        return True
    if "PHONEWATCH_OFF" in line:
        return False
    return None
