"""JSON database for the phone display. Values come from settings.json in this folder."""

import json
from pathlib import Path

PATH = Path(__file__).resolve().parent / "settings.json"

_style_cache = None
_style_mtime = None


def normalize_todos(raw):
    items = []
    if not isinstance(raw, list):
        return items
    for item in raw:
        color = ""
        if isinstance(item, str):
            text, done = item, False
        elif isinstance(item, dict):
            text, done = item.get("text"), bool(item.get("done"))
            if item.get("color"):
                color = str(item["color"]).lower()
        else:
            continue
        text = " ".join(str(text or "").split())
        if not text:
            continue
        items.append({"text": text, "done": done, "color": color})
    return items


def load():
    data = json.loads(PATH.read_text(encoding="utf-8"))
    data["todos"] = normalize_todos(data["todos"])
    return data


def save(data):
    payload = load()
    payload.update(data)
    payload["todos"] = normalize_todos(payload["todos"])
    PATH.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    try:
        PATH.chmod(0o600)
    except OSError:
        pass
    global _style_cache, _style_mtime
    _style_cache = None
    _style_mtime = None
    return payload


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
            "motion": data["motion"],
            "point_secs": int(data["point_secs"]),
            "theme": data["theme"],
        }
        _style_mtime = mtime
    return _style_cache
