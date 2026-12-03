"""Virtual phone display: krfb, pointer watch, idle brightness, clock."""

import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime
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
    "__TELEPHONY__",
    "__CALL_NOTIF__",
)

CALL_SHELL = (
    "echo __TELEPHONY__; dumpsys telephony.registry; "
    "echo __CALL_NOTIF__; dumpsys notification --noredact | "
    "sed -n '/^  Notification List:/,/^  Notification attention state:/p'"
)

DIALER_PACKAGES = {
    "com.android.dialer",
    "com.google.android.dialer",
    "com.android.incallui",
    "com.oplus.dialer",
    "com.coloros.dialer",
    "com.samsung.android.incallui",
    "com.miui.incallui",
    "com.oneplus.dialer",
}

CALL_APP_LABELS = {
    "com.whatsapp": "WhatsApp",
    "com.whatsapp.w4b": "WhatsApp Business",
    "org.telegram.messenger": "Telegram",
    "org.telegram.plus": "Telegram",
    "com.google.android.apps.tachyon": "Google Meet",
    "com.google.android.apps.messaging": "Messages",
    "com.android.mms": "Messages",
    "com.oplus.mms": "Messages",
    "com.samsung.android.messaging": "Messages",
    "com.discord": "Discord",
    "com.viber.voip": "Viber",
    "com.skype.raider": "Skype",
    "us.zoom.videomeetings": "Zoom",
    "com.microsoft.teams": "Teams",
}

SYSTEM_NOTIF_PACKAGES = {
    "android",
    "com.android.systemui",
    "com.android.settings",
    "com.android.providers.downloads",
    "com.oplus.battery",
    "com.gaurav.avnc",
}

OTP_RE = re.compile(
    r"(?:otp|verification|verify|one[- ]time|passcode|security code|auth(?:entication)? code|login code|pin)\D{0,24}(?<!\d)(\d{4,8})(?!\d)"
    r"|(?<!\d)(\d{4,8})(?!\d)\D{0,24}(?:is your|is the)\s+(?:otp|verification|verify|one[- ]time|passcode|code|pin)",
    re.IGNORECASE,
)

GENERIC_CALL_TITLES = {
    "phone",
    "incoming call",
    "ongoing call",
    "dialing",
    "calling",
}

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


def clean_phone_number(raw):
    """Keep digits and an optional leading '+' so shell queries and matching stay safe."""
    text = str(raw or "").strip()
    if not text:
        return ""
    lead = "+" if text.startswith("+") else ""
    digits = "".join(ch for ch in text if ch.isdigit())
    return f"{lead}{digits}" if digits else ""


def _unwrap_extra(raw):
    """Extract the string inside dumpsys notification extra values like String (...)."""
    val = raw.strip()
    if not val or val == "null":
        return ""
    match = re.match(r"^(?:String|SpannableString|CharSequence)\s*\((.*)\)\s*$", val)
    if match:
        return match.group(1).strip()
    return val


def _app_label(pkg):
    if not pkg:
        return "Phone"
    if pkg in DIALER_PACKAGES:
        return "Phone"
    if pkg in CALL_APP_LABELS:
        return CALL_APP_LABELS[pkg]
    tail = pkg.rsplit(".", 1)[-1]
    return tail.capitalize() if tail else pkg


def parse_telephony_calls(text):
    """Return non-idle telephony slots parsed from `dumpsys telephony.registry`."""
    if not text:
        return []
    slots = []
    parts = re.split(r"(?m)^\s*Phone Id=(\d+)\s*$", text)
    if len(parts) >= 3:
        pairs = [(int(parts[i]), parts[i + 1]) for i in range(1, len(parts), 2)]
    else:
        pairs = [(0, text)]
    for phone_id, block in pairs:
        # Stop before any nested/subsequent section if needed; only look at top fields.
        def _int(key):
            match = re.search(rf"(?m)^\s*{key}=(-?\d+)", block)
            return int(match.group(1)) if match else 0

        call_state = _int("mCallState")
        ringing_state = _int("mRingingCallState")
        fg_state = _int("mForegroundCallState")
        bg_state = _int("mBackgroundCallState")
        if call_state == 0 and ringing_state == 0 and fg_state == 0 and bg_state == 0:
            continue
        num_match = re.search(r"(?m)^\s*mCallIncomingNumber=(.*)$", block)
        number = num_match.group(1).strip() if num_match else ""
        if call_state == 1 or ringing_state in (5, 6):
            state = "ringing"
        elif fg_state in (3, 4):
            state = "dialing"
        else:
            state = "active"
        slots.append(
            {
                "phone_id": phone_id,
                "state": state,
                "number": number,
            }
        )
    order = {"ringing": 0, "dialing": 1, "active": 2}
    slots.sort(key=lambda item: order.get(item["state"], 9))
    return slots


def _parse_notif_records(text):
    """Parse active NotificationRecord blocks from `dumpsys notification --noredact`."""
    if not text:
        return []
    if "  Notification List:" in text:
        text = text.split("  Notification List:", 1)[1]
    for stop in (
        "  Notification attention state:",
        "  mArchive=",
        "  Snoozed notifications:",
        "  Ranking Config:",
    ):
        if stop in text:
            text = text.split(stop, 1)[0]
    records = re.split(r"(?m)^\s*NotificationRecord\(", text)
    items = []
    for rec in records[1:]:
        header = rec.splitlines()[0]
        outer = header.split("publicVersion=", 1)[0]
        pkg_match = re.search(r"\bpkg=([^\s]+)", outer)
        key_match = re.search(r"\bkey=([^\s:]+)", outer)
        cat_match = re.search(r"\bcategory=([^\s)]+)", outer)
        flags_match = re.search(r"\bflags=([^\s)]+)", outer)
        pkg = pkg_match.group(1) if pkg_match else ""
        key = key_match.group(1) if key_match else ""
        category = cat_match.group(1) if cat_match else ""
        flags = flags_match.group(1) if flags_match else ""
        body = rec.split("publicNotification=", 1)[0]
        title = ""
        body_text = ""
        sub_text = ""
        big_text = ""
        chronometer = False
        has_fullscreen = False
        for line in body.splitlines():
            stripped = line.strip()
            if stripped.startswith("fullscreenIntent=PendingIntent"):
                has_fullscreen = True
            elif stripped.startswith("android.title="):
                title = _unwrap_extra(stripped.split("=", 1)[1])
            elif stripped.startswith("android.text="):
                body_text = _unwrap_extra(stripped.split("=", 1)[1])
            elif stripped.startswith("android.subText="):
                sub_text = _unwrap_extra(stripped.split("=", 1)[1])
            elif stripped.startswith("android.bigText="):
                big_text = _unwrap_extra(stripped.split("=", 1)[1])
            elif stripped == "android.showChronometer=Boolean (true)":
                chronometer = True
            elif stripped.startswith("flags=") and not flags:
                flags = stripped.split("=", 1)[1]
        items.append(
            {
                "pkg": pkg,
                "key": key or f"{pkg}:{title}",
                "category": category,
                "flags": flags,
                "title": title,
                "text": body_text,
                "big_text": big_text,
                "sub_text": sub_text,
                "chronometer": chronometer,
                "has_fullscreen": has_fullscreen,
            }
        )
    return items


CALL_LOG_TYPES = {
    1: "Incoming",
    2: "Outgoing",
    3: "Missed",
    4: "Voicemail",
    5: "Rejected",
    6: "Blocked",
}
CALL_LOG_SHELL = (
    "content query --uri content://call_log/calls "
    "--projection number:name:type:date:duration --sort 'date DESC LIMIT {limit}'"
)
NOTIF_LIST_SHELL = (
    "dumpsys notification --noredact | "
    "sed -n '/^  Notification List:/,/^  Notification attention state:/p'"
)
CALL_LOG_ROW = re.compile(
    r"^Row: \d+ number=(?P<number>.*?), name=(?P<name>.*?), type=(?P<type>-?\d+), "
    r"date=(?P<date>\d+), duration=(?P<duration>\d+)\s*$"
)


def parse_call_log(text):
    """Parse `content query` rows from content://call_log/calls."""
    rows = []
    for line in (text or "").splitlines():
        match = CALL_LOG_ROW.match(line.strip())
        if not match:
            continue
        name = match.group("name").strip()
        rows.append(
            {
                "number": match.group("number").strip(),
                "name": "" if name == "NULL" else name,
                "type": CALL_LOG_TYPES.get(int(match.group("type")), "Other"),
                "date_ms": int(match.group("date")),
                "duration": int(match.group("duration")),
            }
        )
    return rows


LOG_PKG_SKIP = {"android", "app", "apps", "com", "org", "net", "in", "co", "mobile", "client", "lite"}
MULTILINE_EXTRA = re.compile(
    r"android\.(?P<name>bigText|text)=(?:String|SpannableString|CharSequence) \((?P<value>.*?)\)\n\s+android\.",
    re.S,
)


def _log_app_label(pkg):
    if pkg in DIALER_PACKAGES or pkg in CALL_APP_LABELS:
        return _app_label(pkg)
    parts = [part for part in pkg.split(".") if part and part.lower() not in LOG_PKG_SKIP]
    return parts[-1].capitalize() if parts else _app_label(pkg)


def parse_notification_list(text):
    """Return every active notification on the phone, newest first."""
    items = []
    seen = set()
    for rec in re.split(r"(?m)^\s*NotificationRecord\(", text or "")[1:]:
        when = re.search(r"mUpdateTimeMs=(\d+)", rec) or re.search(r"mCreationTimeMs=(\d+)", rec)
        parsed = _parse_notif_records("NotificationRecord(" + rec)
        if not parsed:
            continue
        item = parsed[0]
        if item["pkg"] in SYSTEM_NOTIF_PACKAGES or "GROUP_SUMMARY" in item["flags"]:
            continue
        full = {m.group("name"): m.group("value") for m in MULTILINE_EXTRA.finditer(rec.split("publicNotification=", 1)[0])}
        body = full.get("bigText") or item["big_text"] or full.get("text") or item["text"]
        body = " ".join(body.split())
        if not (item["title"] or body):
            continue
        dedupe = (item["pkg"], item["title"], body)
        if dedupe in seen:
            continue
        seen.add(dedupe)
        items.append(
            {
                "app": _log_app_label(item["pkg"]),
                "pkg": item["pkg"],
                "title": item["title"],
                "text": body,
                "category": item["category"],
                "time_ms": int(when.group(1)) if when else 0,
            }
        )
    items.sort(key=lambda item: item["time_ms"], reverse=True)
    return items


def parse_call_notifications(text):
    """Return active category=call notifications from `dumpsys notification --noredact`."""
    calls = []
    for item in _parse_notif_records(text):
        if item["category"] != "call":
            continue
        pkg = item["pkg"]
        lowered = item["text"].lower()
        if item["chronometer"]:
            state = "active"
        elif item["has_fullscreen"] or any(word in lowered for word in ("incoming", "ringing", "calling")):
            state = "ringing"
        else:
            state = "active"
        calls.append(
            {
                "pkg": pkg,
                "source": "phone" if pkg in DIALER_PACKAGES else _app_label(pkg),
                "is_dialer": pkg in DIALER_PACKAGES,
                "title": item["title"],
                "text": item["text"],
                "sub_text": item["sub_text"],
                "state": state,
            }
        )
    return calls


def extract_otp(text):
    """Extract a verification/OTP code when OTP context keywords are present."""
    if not text:
        return ""
    match = OTP_RE.search(text)
    if not match:
        return ""
    return match.group(1) or match.group(2) or ""


def parse_messages_and_otp(text):
    """Return (recent_messages, latest_otp) from active notifications."""
    notif_text = _section(text, "CALL_NOTIF") if "__CALL_NOTIF__" in text else text
    messages = []
    latest_otp = None
    seen_texts = set()
    for item in _parse_notif_records(notif_text):
        pkg = item["pkg"]
        if item["category"] == "call" or pkg in SYSTEM_NOTIF_PACKAGES:
            continue
        flags = item["flags"]
        if "GROUP_SUMMARY" in flags or "ONGOING_EVENT" in flags:
            continue
        body = item["big_text"] or item["text"]
        title = item["title"]
        if not (title and body):
            continue
        dedupe = (pkg, title, body)
        if dedupe in seen_texts:
            continue
        seen_texts.add(dedupe)
        app = _app_label(pkg)
        otp_code = extract_otp(f"{title} {body}")
        if otp_code and latest_otp is None:
            latest_otp = {
                "code": otp_code,
                "sender": title,
                "app": app,
                "text": body,
                "key": f"{item['key']}:{otp_code}",
            }
        if item["category"] in ("msg", "email", "social", "") or otp_code:
            messages.append(
                {
                    "app": app,
                    "sender": title,
                    "text": body,
                    "otp": otp_code,
                    "key": item["key"],
                }
            )
    return messages[:3], latest_otp


def _sim_label(phone_id, sim_text):
    parts = [part.strip() for part in str(sim_text or "").split("·") if part.strip()]
    base = f"SIM {phone_id + 1}"
    if phone_id < len(parts) and parts[phone_id] not in ("No SIM", "—"):
        return f"{base} · {parts[phone_id]}"
    return base


def _lookup_cached_name(number, contacts):
    if not number or not contacts:
        return ""
    if number in contacts:
        return contacts[number]
    cleaned = clean_phone_number(number)
    if cleaned and cleaned in contacts:
        return contacts[cleaned]
    digits = cleaned.lstrip("+")
    if len(digits) >= 7:
        tail = digits[-10:]
        for key, name in contacts.items():
            key_digits = clean_phone_number(key).lstrip("+")
            if key_digits and (key_digits == digits or key_digits.endswith(tail) or tail.endswith(key_digits)):
                if name:
                    return name
    return ""


def parse_call(text, sim_text="", contacts=None):
    """Combine telephony state and call notifications into a single call snapshot or None."""
    telephony = _section(text, "TELEPHONY") if "__TELEPHONY__" in text else text
    notif_text = _section(text, "CALL_NOTIF") if "__CALL_NOTIF__" in text else ""
    slots = parse_telephony_calls(telephony)
    notifs = parse_call_notifications(notif_text)

    if slots:
        slot = slots[0]
        state = slot["state"]
        number = slot["number"]
        sim = _sim_label(slot["phone_id"], sim_text)
        dialer_notif = next((n for n in notifs if n["is_dialer"]), None)
        if dialer_notif is None and notifs:
            dialer_notif = notifs[0]
        contact_name = _lookup_cached_name(number, contacts)
        notif_title = dialer_notif["title"] if dialer_notif else ""
        if notif_title.lower() in GENERIC_CALL_TITLES:
            notif_title = ""
        caller = contact_name or notif_title or number or (
            "Incoming call" if state == "ringing" else "Call in progress"
        )
        detail_parts = []
        if number and caller != number:
            detail_parts.append(number)
        if sim:
            detail_parts.append(sim)
        if dialer_notif and dialer_notif["text"] and dialer_notif["text"] != caller:
            detail_parts.append(dialer_notif["text"])
        return {
            "state": state,
            "caller": caller,
            "number": number,
            "detail": "  ·  ".join(detail_parts),
            "source": "phone",
            "sim": sim,
            "key": f"phone:{slot['phone_id']}:{number or caller}",
        }

    if notifs:
        notif = next((n for n in notifs if n["state"] == "ringing"), notifs[0])
        caller = notif["title"] or notif["source"]
        detail_parts = [part for part in (notif["source"], notif["text"]) if part and part != caller]
        return {
            "state": notif["state"],
            "caller": caller,
            "number": "",
            "detail": "  ·  ".join(detail_parts),
            "source": notif["source"],
            "sim": "",
            "key": f"notif:{notif['pkg']}:{caller}",
        }

    return None


ROOT = Path(__file__).resolve().parent
WATCH_JS = ROOT / "phonewatch.js"
CLOCK_PY = ROOT / "phone-clock.py"
BRIGHT_FILE = Path("/tmp/phone-screen.brightness")
KWIN_ID_FILE = Path("/tmp/phone-screen.kwinscript")
CLOCK_PID_FILE = Path("/tmp/phone-screen.clock")
CALL_FILE = Path("/tmp/phone-screen.call")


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
        self._call = None
        self._missed_call = None
        self._messages = []
        self._otp = None
        self._call_started_at = None
        self._call_started_key = None
        self._answered_key = None
        self._declined_key = None
        self._call_unpinned = False
        self._pinned_on_phone = False
        self._phone_sync_after = 0.0
        self._adb_serial = None
        self._adb_transport = None
        self._connection_mode = "none"
        self._wireless_target = ""
        self._wireless_status = ""
        self._gen = 0
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._adb_lock = threading.Lock()
        self._call_lock = threading.Lock()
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
        self._call_checking = False
        self._call_after = 0.0
        self._last_call_raw = ""
        self._contact_cache = {}
        self._contact_inflight = set()
        self._watch_seen = 0.0
        self._watch_reloading = False
        self._watch_lock = threading.Lock()
        self._waking = False
        self._device_was_present = False
        self._device_misses = 0
        self._settled_gone = False
        self._suppress_auto = False
        self._shutting_down = False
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
            "auto_brightness": self._auto_bright(),
            "phone": self._phone,
            "call": self._call,
            "missed_call": self._missed_call,
            "messages": self._messages,
            "otp": self._otp,
            "wireless": {
                "mode": self._connection_mode,
                "target": self._wireless_target,
                "status": self._wireless_status,
            },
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
        if self._shutting_down:
            return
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

    def shutdown(self):
        """Synchronously stop every host and phone component before app exit."""
        self._shutting_down = True
        self._suppress_auto = True
        self._vnc_ready = False
        self._gen += 1
        self._cancel.set()
        self.running = False
        self.idle = False
        self.pointer_on = False
        self.watch_ok = False
        self._call = None
        self._missed_call = None
        self._messages = []
        self._otp = None
        self._state = "stopped"
        phone_up = self._device_status() == "device"
        self._teardown(restore=phone_up, phone=phone_up)

    def tick(self):
        if self._shutting_down:
            return
        self._auto_async()
        self._call_async()
        self._ensure_async()
        self._revive_watch()
        if self._call:
            return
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

    def call_action(self, action):
        threading.Thread(target=self._call_action_work, args=(str(action),), daemon=True).start()

    def clear_missed_call(self):
        if self._missed_call is None:
            return
        self._missed_call = None
        self._write_call_file()
        self._push()

    def enable_wireless_adb(self):
        threading.Thread(target=self._enable_wireless_work, daemon=True).start()

    def connect_wireless(self, target=""):
        threading.Thread(target=self._connect_wireless_work, args=(str(target),), daemon=True).start()

    def disconnect_wireless(self):
        threading.Thread(target=self._disconnect_wireless_work, daemon=True).start()

    def poll_brightness(self):
        if self._shutting_down or not self.running or self._polling:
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
            try:
                CALL_FILE.unlink()
            except OSError:
                pass
            if phone:
                if self._pinned_on_phone or self.settings.get("phone_lock"):
                    self._phone_lock_work(False)
                if restore:
                    self._adb("shell", "am", "force-stop", "com.gaurav.avnc", timeout=5)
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
            cmd = ["adb"]
            if (
                self._adb_serial
                and args
                and args[0] not in ("devices", "connect", "disconnect", "start-server", "kill-server")
            ):
                cmd.extend(["-s", self._adb_serial])
            cmd.extend(args)
            return _run(cmd, timeout=timeout)

    def _device_status(self):
        """none until a device appears, then unauthorized or offline, then device."""
        code, out = self._adb("devices", "-l", timeout=5)
        if code != 0:
            self._adb_serial = None
            self._adb_transport = None
            self._connection_mode = "none"
            return "none"
        usb_devices = []
        wifi_devices = []
        other_state = None
        for line in out.splitlines()[1:]:
            parts = line.split()
            if len(parts) < 2:
                continue
            serial, state = parts[0], parts[1]
            tmatch = re.search(r"\btransport_id:(\S+)", line)
            tid = tmatch.group(1) if tmatch else ""
            if state == "device":
                if ":" in serial:
                    wifi_devices.append((serial, tid))
                else:
                    usb_devices.append((serial, tid))
            elif state in ("unauthorized", "offline") and other_state is None:
                other_state = state
        if usb_devices:
            self._adb_serial, tid = usb_devices[0]
            self._adb_transport = (self._adb_serial, tid)
            self._connection_mode = "usb"
            return "device"
        if wifi_devices:
            self._adb_serial, tid = wifi_devices[0]
            self._adb_transport = (self._adb_serial, tid)
            self._connection_mode = "wifi"
            self._wireless_target = self._adb_serial
            return "device"
        self._adb_serial = None
        self._adb_transport = None
        self._connection_mode = "none"
        return other_state or "none"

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
        # While dimmed the app has forced manual mode, so the phone's mode is not the user's choice.
        if self._dimmed_to is None and not self.idle:
            self._read_bright_mode()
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

    def _read_bright_mode(self):
        code, mode = self._adb("shell", "settings", "get", "system", "screen_brightness_mode", timeout=5)
        if code == 0 and mode.strip().lstrip("-").isdigit():
            self.saved_mode = mode.strip()
    def _auto_bright(self):
        """True when the user has auto-brightness on. The app then leaves it on except while dimmed."""
        return self.saved_mode == "1"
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
        if self._auto_bright():
            return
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
        try:
            floor = int(store.load().get("dim_floor", self.settings["dim_floor"]))
        except (OSError, ValueError, TypeError, KeyError):
            floor = int(self.settings["dim_floor"])
        self.settings["dim_floor"] = floor
        target = self._bright_target(self.saved_bright)
        dim = max(target // 2, floor)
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
        if self._auto_bright():
            self._adb("shell", "settings", "put", "system", "screen_brightness_mode", "1")
            time.sleep(0.2)
            self._last_bright = self._bright_value()
            self._detail = "Auto-brightness back on"
            self._push()
            return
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
        if self._auto_bright():
            return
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
            prev_transport = self._adb_transport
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
                    had_live = (
                        self._call is not None
                        or self._missed_call is not None
                        or self._otp is not None
                        or bool(self._messages)
                    )
                    self._call = None
                    self._missed_call = None
                    self._messages = []
                    self._otp = None
                    self._call_started_at = None
                    self._call_started_key = None
                    self._call_unpinned = False
                    self._last_call_raw = ""
                    self._contact_cache.clear()
                    self._contact_inflight.clear()
                    self._write_call_file()
                    if (
                        self.running
                        or self._state == "running"
                        or self._krfb is not None
                        or self._clock is not None
                        or _krfb_alive()
                    ):
                        self._drop_display()
                    elif had_live:
                        self._push()
                return
            self._device_misses = 0
            self._settled_gone = False
            appeared = not self._device_was_present
            transport_changed = bool(
                prev_transport and self._adb_transport and self._adb_transport != prev_transport
            )
            self._device_was_present = True
            if transport_changed:
                self._vnc_ready = False
                self._push()
            if appeared:
                self._sync_from_phone()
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
                if not self.running:
                    return
                if self._canvas_focused():
                    focused = True
                    break
                time.sleep(0.35)
            if not focused:
                return
            if self.settings["phone_lock"] and not self._call:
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
            if self._call:
                self._call_unpinned = True
                self._pinned_on_phone = False
                return
            self._adb("shell", "settings", "put", "system", "lock_to_app_enabled", "1")
            self._adb("shell", "settings", "put", "secure", "lock_to_app_exit_locked", "1")
            task, pinned = self._bvnc_lock()
            if task and not pinned:
                self._adb("shell", "am", "task", "lock", task)
            if task or pinned:
                self._pinned_on_phone = True
            return
        self._pinned_on_phone = False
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

    def _call_async(self):
        if self._call_checking or time.monotonic() < self._call_after:
            return
        if not (self._device_was_present or self.running):
            return
        if self._state in ("starting", "stopping") or self._polling or self._waking:
            return
        self._call_checking = True
        threading.Thread(target=self._call_work, daemon=True).start()

    def _call_work(self):
        try:
            now = time.monotonic()
            need_phone = self._phone is None or (not self.running and now >= self._phone_sync_after)
            if need_phone:
                self._read_phone()
                self._sync_brightness_from_phone()
                self._phone_sync_after = now + 5.0
            pushed = self._read_call()
            if need_phone and not pushed:
                self._push()
        finally:
            self._call_checking = False
            self._call_after = time.monotonic() + (0.9 if self._call else 3.0)

    def _write_call_file(self):
        payload = self._call or (
            {**self._missed_call, "state": "missed"} if self._missed_call else None
        )
        if not payload:
            try:
                CALL_FILE.unlink()
            except OSError:
                pass
            return
        tmp = CALL_FILE.with_suffix(".tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(payload))
            os.replace(tmp, CALL_FILE)
        except OSError:
            pass

    def _normalize_call(self, parsed):
        if parsed is None:
            return None
        result = dict(parsed)
        if result["state"] == "active":
            if self._call_started_key != result["key"] or self._call_started_at is None:
                self._call_started_key = result["key"]
                self._call_started_at = time.time()
            result["started_at"] = self._call_started_at
        else:
            result["started_at"] = None
        return result

    def _apply_call_snapshot(self, parsed, messages=None, otp=None):
        with self._call_lock:
            prev = self._call
            next_call = self._normalize_call(parsed)
            changed = next_call != prev

            if prev is not None and next_call is None:
                key = prev.get("key")
                if prev.get("state") == "ringing" and key not in (self._answered_key, self._declined_key):
                    self._missed_call = {
                        "caller": prev["caller"],
                        "number": prev.get("number", ""),
                        "detail": prev.get("detail", ""),
                        "source": prev.get("source", "phone"),
                        "at": datetime.now().strftime("%H:%M"),
                        "key": f"missed:{key}:{int(time.time())}",
                    }
                    changed = True
                self._call_started_at = None
                self._call_started_key = None
                self._answered_key = None
                self._declined_key = None
            elif next_call is not None and self._missed_call is not None:
                self._missed_call = None
                changed = True

            self._call = next_call

            if messages is not None and messages != self._messages:
                self._messages = messages
                changed = True
            if otp != self._otp and (otp is not None or messages is not None):
                self._otp = otp
                changed = True

            unpin_now = False
            repin_now = False
            if prev is None and next_call is not None:
                if self.running and self.settings.get("phone_lock") and not self._call_unpinned:
                    self._call_unpinned = True
                    self._pinned_on_phone = False
                    unpin_now = True
            elif prev is not None and next_call is None and self._call_unpinned:
                self._call_unpinned = False
                if self.running and self.settings.get("phone_lock"):
                    repin_now = True

        if unpin_now:
            self._adb("shell", "am", "task", "lock", "stop", timeout=5)
        elif repin_now:
            self._phone_lock_work(True)

        if changed:
            self._write_call_file()
            self._push()
        return changed

    def _read_call(self):
        code, out = self._adb("shell", CALL_SHELL, timeout=6)
        if code != 0:
            return False
        self._last_call_raw = out
        sim_text = (self._phone or {}).get("sim") or ""
        parsed = parse_call(out, sim_text=sim_text, contacts=self._contact_cache)
        messages, otp = parse_messages_and_otp(out)
        if parsed and parsed.get("number"):
            number = parsed["number"]
            if number not in self._contact_cache and number not in self._contact_inflight:
                self._contact_inflight.add(number)
                threading.Thread(
                    target=self._lookup_contact_work, args=(number,), daemon=True
                ).start()
        return self._apply_call_snapshot(parsed, messages=messages, otp=otp)

    def _lookup_contact_work(self, number):
        try:
            cleaned = clean_phone_number(number)
            name = ""
            if len(cleaned.lstrip("+")) >= 3:
                query = (
                    "content query --uri content://com.android.contacts/data/phones "
                    "--projection display_name:data1 "
                    f"--where \"PHONE_NUMBERS_EQUAL(data1, '{cleaned}')\""
                )
                code, out = self._adb("shell", query, timeout=8)
                if code == 0:
                    match = re.search(r"display_name=([^,\n]+)", out)
                    if match:
                        candidate = match.group(1).strip()
                        if candidate and candidate != "NULL":
                            name = candidate
            if len(self._contact_cache) > 500:
                self._contact_cache.clear()
            self._contact_cache[number] = name
            if cleaned:
                self._contact_cache[cleaned] = name
            if name and self._call and self._call.get("number") == number and self._last_call_raw:
                sim_text = (self._phone or {}).get("sim") or ""
                updated = parse_call(
                    self._last_call_raw, sim_text=sim_text, contacts=self._contact_cache
                )
                self._apply_call_snapshot(updated)
        finally:
            self._contact_inflight.discard(number)

    def fetch_phone_log(self, on_done, limit=100):
        """Read the phone's call log and notifications in a thread; on_done(result) runs on the GTK loop."""
        def work():
            result = {"calls": [], "notifications": [], "error": ""}
            code, out = self._adb("shell", CALL_LOG_SHELL.format(limit=int(limit)), timeout=10)
            if code == 0:
                result["calls"] = parse_call_log(out)
            else:
                result["error"] = "Could not read call log. Is the phone connected?"
            code, out = self._adb("shell", NOTIF_LIST_SHELL, timeout=10)
            if code == 0:
                result["notifications"] = parse_notification_list(out)
            elif not result["error"]:
                result["error"] = "Could not read notifications."
            GLib.idle_add(on_done, result)
        threading.Thread(target=work, daemon=True).start()

    def _call_action_work(self, action):
        keycodes = {
            "silence": "KEYCODE_VOLUME_DOWN",
            "answer": "KEYCODE_CALL",
            "end": "KEYCODE_ENDCALL",
        }
        keycode = keycodes.get(action)
        if not keycode:
            return
        if self._call:
            if action == "answer":
                self._answered_key = self._call.get("key")
            elif action == "end":
                self._declined_key = self._call.get("key")
        self._adb("shell", "input", "keyevent", keycode, timeout=5)
        time.sleep(0.35)
        self._read_call()

    def _enable_wireless_work(self):
        if self._connection_mode == "wifi" and self._wireless_target:
            self._wireless_status = f"Connected over Wi-Fi ({self._wireless_target})"
            self._push()
            return
        if self._connection_mode != "usb":
            self._wireless_status = "Plug in USB first to enable Wi-Fi ADB"
            self._push()
            return
        code, ip_out = self._adb(
            "shell",
            "ip -f inet addr show wlan0 | awk '/inet /{print $2}' | cut -d/ -f1",
            timeout=5,
        )
        ip = ip_out.strip().splitlines()[0] if code == 0 and ip_out.strip() else ""
        if not ip:
            self._wireless_status = "Phone Wi-Fi IP not found"
            self._push()
            return
        self._adb("tcpip", "5555", timeout=8)
        time.sleep(1.0)
        target = f"{ip}:5555"
        c_code, c_out = self._adb("connect", target, timeout=8)
        if c_code == 0 and ("connected" in c_out.lower() or "already" in c_out.lower()):
            self._wireless_target = target
            self._wireless_status = f"Ready over Wi-Fi ({target}). Safe to unplug USB."
            if self.running:
                port = int(self._opt("port"))
                with self._adb_lock:
                    _run(["adb", "-s", target, "reverse", f"tcp:{port}", f"tcp:{port}"], timeout=6)
                self._vnc_ready = False
        else:
            self._wireless_status = c_out or "Could not connect over Wi-Fi"
        self._push()

    def _connect_wireless_work(self, target):
        target = target.strip() or self._wireless_target
        if not target:
            self._wireless_status = "Enter phone IP (e.g. 192.168.1.50)"
            self._push()
            return
        if ":" not in target:
            target = f"{target}:5555"
        host, port_str = target.rsplit(":", 1)
        try:
            ipaddress.ip_address(host)
            port_num = int(port_str)
            if not (1 <= port_num <= 65535):
                raise ValueError
        except ValueError:
            self._wireless_status = "Invalid IP or port (expected e.g. 192.168.1.50:5555)"
            self._push()
            return
        code, out = self._adb("connect", target, timeout=8)
        if code == 0 and ("connected" in out.lower() or "already" in out.lower()):
            self._wireless_target = target
            self._wireless_status = f"Connected to {target}"
            self._device_status()
            if self.running:
                self._vnc_ready = False
        else:
            self._wireless_status = out or f"Failed to connect to {target}"
        self._push()

    def _disconnect_wireless_work(self):
        if self._wireless_target:
            self._adb("disconnect", self._wireless_target, timeout=5)
        else:
            self._adb("disconnect", timeout=5)
        self._wireless_status = "Wi-Fi ADB disconnected"
        self._device_status()
        self._push()

    def _sync_brightness_from_phone(self):
        self._read_bright_max()
        value = self._bright_value()
        if value is None:
            return
        self._last_bright = value
        if self.idle or self._dimmed_to is not None or self._waking or self._clock_alive():
            return
        was_auto = self._auto_bright()
        self._read_bright_mode()
        if was_auto != self._auto_bright():
            self._push()
        stored = None
        if BRIGHT_FILE.is_file():
            try:
                stored = int(BRIGHT_FILE.read_text().strip())
            except ValueError:
                stored = None
        # When not actively awake with the pointer on the phone, never let a leftover dimmed value overwrite BRIGHT_FILE.
        if not (self.running and self.pointer_on) and stored and stored > value:
            if not self.saved_bright:
                self.saved_bright = stored
            return
        if value > 30:
            changed = self.settings.get("brightness") != value
            self.saved_bright = value
            self._write_bright(value)
            # Auto-brightness moves the value all the time; only save levels the user picked.
            if changed and not self._auto_bright():
                self.settings["brightness"] = value
                try:
                    store.save({"brightness": value})
                except OSError:
                    pass

    def _set_phone_lock_state(self, enabled):
        enabled = bool(enabled)
        if bool(self.settings.get("phone_lock")) == enabled:
            return
        self.settings["phone_lock"] = enabled
        try:
            store.save({"phone_lock": enabled})
        except OSError:
            pass

    def _sync_pin_state(self):
        if self._vnc_opening or self._call or self._call_unpinned:
            return
        task, pinned = self._bvnc_lock()
        if pinned:
            self._pinned_on_phone = True
            self._set_phone_lock_state(True)
            return
        if self._pinned_on_phone and self.settings.get("phone_lock"):
            # User manually unpinned AVNC on the phone; mirror that to desktop settings.
            self._pinned_on_phone = False
            self._set_phone_lock_state(False)
            return
        if self.settings.get("phone_lock") and task:
            self._phone_lock_work(True)

    def _sync_from_phone(self):
        """Pull live phone config (profile, limits, brightness, pin state, calls) on connect."""
        self._read_phone()
        self._sync_brightness_from_phone()
        task, pinned = self._bvnc_lock()
        if pinned:
            self._pinned_on_phone = True
            self._set_phone_lock_state(True)
        else:
            self._pinned_on_phone = False
            code, lock_on = self._adb("shell", "settings", "get", "system", "lock_to_app_enabled", timeout=4)
            if (code == 0 and lock_on.strip() == "0") or (task and self._canvas_focused()):
                self._set_phone_lock_state(False)
        self._read_call()
        self._phone_sync_after = time.monotonic() + 5.0
        self._push()

    def _poll_work(self):
        try:
            self._sync_brightness_from_phone()
            self._read_phone()
            if self.running and self._vnc_ready:
                port = int(self._opt("port"))
                rev_code, rev_out = self._adb("reverse", "--list", timeout=4)
                if rev_code == 0 and f"tcp:{port}" not in rev_out:
                    self._vnc_ready = False
            if self.running:
                self._sync_pin_state()
            self._push()
        finally:
            self._polling = False

    def _start_clock(self):
        self._stop_clock()
        with open("/tmp/phone-clock.log", "a", encoding="utf-8") as log:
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
        _run(
            [
                "qdbus6",
                "org.kde.KWin",
                "/Scripting",
                "org.kde.kwin.Scripting.unloadScript",
                "phoneclockstay",
            ],
            timeout=4,
        )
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
