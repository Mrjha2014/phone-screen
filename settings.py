"""Shared settings for the desktop app and the phone clock."""

import json
from pathlib import Path

TASK_COLORS = ("#e2b15a", "#e08a6a", "#8fb59a", "#7eb0d4", "#c4a4d4")


def task_color(value, index):
    if isinstance(value, str) and value.lower() in TASK_COLORS:
        return value.lower()
    return TASK_COLORS[index % len(TASK_COLORS)]


def normalize_todos(raw):
    items = []
    if not isinstance(raw, list):
        return items
    for item in raw[:40]:
        color = None
        if isinstance(item, str):
            text, done = item, False
        elif isinstance(item, dict):
            text, done = item.get("text"), bool(item.get("done"))
            color = item.get("color")
        else:
            continue
        text = " ".join(str(text or "").split())
        if not text:
            continue
        items.append({"text": text[:120], "done": done, "color": task_color(color, len(items))})
    return items

DIR = Path.home() / ".config" / "phone-screen"
PATH = DIR / "settings.json"

FACES = (
    "orbit",
    "stack",
    "hands",
    "sweep",
    "hue",
    "blocks",
    "arcade",
    "radar",
    "pixel",
    "boss",
    "lap",
)

DEFAULTS = {
    "resolution": "2400x1080",
    "port": 5900,
    "password": "yourpass",
    "idle_secs": 120,
    "mode": "dim",
    "clock": True,
    "stay_awake": True,
    "phone_lock": False,
    "autostart": False,
    "hour12": False,
    "face": "orbit",
    "show_ring": True,
    "show_date": True,
    "show_day": True,
    "todos": [],
    "brightness": None,
}

_style_cache = None
_style_mtime = None


def load():
    data = dict(DEFAULTS)
    try:
        stored = json.loads(PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        stored = None
    if isinstance(stored, dict):
        for key in DEFAULTS:
            if key in stored:
                data[key] = stored[key]
    try:
        data["port"] = int(data["port"])
    except (TypeError, ValueError):
        data["port"] = DEFAULTS["port"]
    try:
        data["idle_secs"] = max(15, int(data["idle_secs"]))
    except (TypeError, ValueError):
        data["idle_secs"] = DEFAULTS["idle_secs"]
    data["mode"] = "sleep" if data.get("mode") == "sleep" else "dim"
    data["face"] = data.get("face") if data.get("face") in FACES else "orbit"
    for key in ("clock", "stay_awake", "phone_lock", "autostart", "hour12", "show_ring", "show_date", "show_day"):
        data[key] = bool(data.get(key))
    data["resolution"] = str(data.get("resolution") or DEFAULTS["resolution"])
    data["password"] = str(data.get("password") or "")
    data["todos"] = normalize_todos(data.get("todos"))
    data["brightness"] = normalize_brightness(data.get("brightness"))
    return data


def normalize_brightness(value):
    """A saved phone brightness, or nothing if the user has not chosen one."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    return min(number, 100000)


def save(data):
    payload = load()
    payload.update({key: data[key] for key in DEFAULTS if key in data})
    payload = load_from(payload)
    DIR.mkdir(parents=True, exist_ok=True)
    PATH.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    try:
        PATH.chmod(0o600)
    except OSError:
        pass
    global _style_cache, _style_mtime
    _style_cache = None
    _style_mtime = None
    return payload


def load_from(raw):
    """Normalize a dict the same way load() does, without reading the file."""
    data = dict(DEFAULTS)
    for key in DEFAULTS:
        if key in raw:
            data[key] = raw[key]
    try:
        data["port"] = int(data["port"])
    except (TypeError, ValueError):
        data["port"] = DEFAULTS["port"]
    try:
        data["idle_secs"] = max(15, int(data["idle_secs"]))
    except (TypeError, ValueError):
        data["idle_secs"] = DEFAULTS["idle_secs"]
    data["mode"] = "sleep" if data.get("mode") == "sleep" else "dim"
    data["face"] = data.get("face") if data.get("face") in FACES else "orbit"
    for key in ("clock", "stay_awake", "phone_lock", "autostart", "hour12", "show_ring", "show_date", "show_day"):
        data[key] = bool(data.get(key))
    data["resolution"] = str(data.get("resolution") or DEFAULTS["resolution"])
    data["password"] = str(data.get("password") or "")
    data["todos"] = normalize_todos(data.get("todos"))
    data["brightness"] = normalize_brightness(data.get("brightness"))
    return data


def clock_style():
    """Style flags the phone clock reads. Cached until the file changes."""
    global _style_cache, _style_mtime
    try:
        mtime = PATH.stat().st_mtime
    except OSError:
        mtime = None
    if _style_cache is None or mtime != _style_mtime:
        data = load()
        _style_cache = {
            "face": data["face"],
            "hour12": data["hour12"],
            "todos": data["todos"],
        }
        _style_mtime = mtime
    return _style_cache
