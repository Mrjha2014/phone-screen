"""Shared settings for the desktop app and the phone clock."""

import json
from pathlib import Path


def task_colors():
    return tuple(DEFAULTS["task_colors"])


def task_color(value, index):
    colors = task_colors()
    if isinstance(value, str) and value.lower() in colors:
        return value.lower()
    return colors[index % len(colors)]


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

DEFAULTS = {
    "resolution": "2400x1080",
    "resolutions": ["2400x1080", "1600x720", "1200x540"],
    "port": 5900,
    "password": "yourpass",
    "idle_secs": 120,
    "idle_choices": [
        {"secs": 30, "label": "30s"},
        {"secs": 60, "label": "1m"},
        {"secs": 120, "label": "2m"},
        {"secs": 300, "label": "5m"},
        {"secs": 600, "label": "10m"},
    ],
    "mode": "dim",
    "modes": [
        {"id": "dim", "label": "Dim + clock"},
        {"id": "sleep", "label": "Screen off"},
    ],
    "clock": True,
    "stay_awake": True,
    "phone_lock": False,
    "autostart": False,
    "hour12": False,
    "face": "orbit",
    "faces": [
        {"id": "orbit", "label": "Orbit", "group": "clock"},
        {"id": "stack", "label": "Stack", "group": "clock"},
        {"id": "hands", "label": "Hands", "group": "clock"},
        {"id": "sweep", "label": "Sweep", "group": "clock"},
        {"id": "hue", "label": "Hue", "group": "clock"},
        {"id": "blocks", "label": "Blocks", "group": "clock"},
        {"id": "arcade", "label": "Arcade", "group": "game"},
        {"id": "radar", "label": "Radar", "group": "game"},
        {"id": "pixel", "label": "Pixel", "group": "game"},
        {"id": "boss", "label": "Boss", "group": "game"},
        {"id": "lap", "label": "Lap", "group": "game"},
    ],
    "show_ring": True,
    "show_date": True,
    "show_day": True,
    "todos": [],
    "task_colors": ["#e2b15a", "#e08a6a", "#8fb59a", "#7eb0d4", "#c4a4d4"],
    "brightness": None,
    "dim_floor": 1500,
    "sounds": [
        {"id": "2", "label": "Ring", "command": "NORMAL"},
        {"id": "1", "label": "Vibrate", "command": "VIBRATE"},
        {"id": "0", "label": "Silent", "command": "SILENT"},
    ],
    "dnd": [
        {"id": "0", "label": "Off", "command": "off"},
        {"id": "1", "label": "Priority", "command": "priority"},
        {"id": "3", "label": "Alarms", "command": "alarms"},
        {"id": "2", "label": "Silence", "command": "none"},
    ],
    "charge_limits": [
        {"id": "0", "label": "Off"},
        {"id": "80", "label": "80%"},
        {"id": "85", "label": "85%"},
        {"id": "90", "label": "90%"},
    ],
}

_style_cache = None
_style_mtime = None


def _strings(raw, fallback):
    if not isinstance(raw, list):
        return list(fallback)
    values = [str(item).strip() for item in raw if str(item).strip()]
    return values or list(fallback)


def _records(raw, fallback, required):
    if not isinstance(raw, list):
        return [dict(item) for item in fallback]
    cleaned = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        if any(not str(item.get(key) or "").strip() for key in required):
            continue
        cleaned.append({key: item[key] for key in item})
    return cleaned or [dict(item) for item in fallback]


def _apply(raw):
    data = dict(DEFAULTS)
    if isinstance(raw, dict):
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
    try:
        data["dim_floor"] = max(0, int(data["dim_floor"]))
    except (TypeError, ValueError):
        data["dim_floor"] = DEFAULTS["dim_floor"]
    data["resolutions"] = _strings(data.get("resolutions"), DEFAULTS["resolutions"])
    data["idle_choices"] = _records(data.get("idle_choices"), DEFAULTS["idle_choices"], ("secs", "label"))
    for item in data["idle_choices"]:
        item["secs"] = int(item["secs"])
        item["label"] = str(item["label"])
    data["modes"] = _records(data.get("modes"), DEFAULTS["modes"], ("id", "label"))
    data["faces"] = _records(data.get("faces"), DEFAULTS["faces"], ("id", "label", "group"))
    data["sounds"] = _records(data.get("sounds"), DEFAULTS["sounds"], ("id", "label", "command"))
    data["dnd"] = _records(data.get("dnd"), DEFAULTS["dnd"], ("id", "label", "command"))
    data["charge_limits"] = _records(data.get("charge_limits"), DEFAULTS["charge_limits"], ("id", "label"))
    data["task_colors"] = [str(color).lower() for color in _strings(data.get("task_colors"), DEFAULTS["task_colors"])]
    mode_ids = {str(item["id"]) for item in data["modes"]}
    data["mode"] = str(data.get("mode")) if str(data.get("mode")) in mode_ids else DEFAULTS["mode"]
    face_ids = {str(item["id"]) for item in data["faces"]}
    data["face"] = str(data.get("face")) if str(data.get("face")) in face_ids else DEFAULTS["face"]
    if data["resolution"] not in data["resolutions"]:
        data["resolutions"] = [str(data["resolution"]), *data["resolutions"]]
    data["resolution"] = str(data.get("resolution") or DEFAULTS["resolution"])
    for key in ("clock", "stay_awake", "phone_lock", "autostart", "hour12", "show_ring", "show_date", "show_day"):
        data[key] = bool(data.get(key))
    data["password"] = str(data.get("password") or "")
    data["todos"] = normalize_todos(data.get("todos"))
    data["brightness"] = normalize_brightness(data.get("brightness"))
    return data


def load():
    try:
        stored = json.loads(PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        stored = None
    return _apply(stored)


def ensure():
    """Write any missing config into the JSON file without changing saved values."""
    try:
        stored = json.loads(PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        stored = None
    data = _apply(stored)
    if not isinstance(stored, dict) or any(key not in stored for key in DEFAULTS):
        return save(data)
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
    return _apply(raw)


FACES = tuple(item["id"] for item in DEFAULTS["faces"])
TASK_COLORS = tuple(DEFAULTS["task_colors"])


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
