"""Shared settings for the desktop app and the phone clock."""

import json
from pathlib import Path

DIR = Path.home() / ".config" / "phone-screen"
PATH = DIR / "settings.json"

FACES = ("orbit", "stack", "hands", "sweep")

DEFAULTS = {
    "resolution": "2400x1080",
    "port": 5900,
    "password": "yourpass",
    "idle_secs": 120,
    "mode": "dim",
    "clock": True,
    "stay_awake": True,
    "autostart": False,
    "hour12": False,
    "face": "orbit",
    "show_ring": True,
    "show_date": True,
    "show_day": True,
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
    for key in ("clock", "stay_awake", "autostart", "hour12", "show_ring", "show_date", "show_day"):
        data[key] = bool(data.get(key))
    data["resolution"] = str(data.get("resolution") or DEFAULTS["resolution"])
    data["password"] = str(data.get("password") or "")
    return data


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
    for key in ("clock", "stay_awake", "autostart", "hour12", "show_ring", "show_date", "show_day"):
        data[key] = bool(data.get(key))
    data["resolution"] = str(data.get("resolution") or DEFAULTS["resolution"])
    data["password"] = str(data.get("password") or "")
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
        }
        _style_mtime = mtime
    return _style_cache
