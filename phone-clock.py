#!/usr/bin/env python3
"""Ambient clock for the phone panel.

One instrument on a black field: a seconds ring, large light figures,
and how much of the day is already gone. The group drifts so the same
pixels are never lit for long.
"""

import json
import math
import random
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk
import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFont

from settings import clock_style

FRAME_MS = 80

INK = (242, 240, 235, 255)
MUTED = (168, 163, 154, 255)
QUIET = (122, 117, 109, 255)
TRACK = (54, 53, 50, 255)
TICK = (128, 124, 116, 255)

UBUNTU = "/usr/share/fonts/truetype/ubuntu/UbuntuSans[wdth,wght].ttf"

_fonts = {}
_glows = {}


def phone_monitor(display, log=False):
    """The virtual phone output only. Never the laptop panel."""
    unnamed = None
    for i in range(display.get_n_monitors()):
        monitor = display.get_monitor(i)
        geo = monitor.get_geometry()
        model = monitor.get_model() or ""
        if log:
            print(
                f"monitor {i} model={model!r} {geo.x},{geo.y} {geo.width}x{geo.height}",
                flush=True,
            )
        name = model.lower()
        if "phone" in name or "virtual" in name:
            return (i, monitor, geo)
        if not name and unnamed is None:
            unnamed = (i, monitor, geo)
    return unnamed


PIN_JS = r"""
function phoneScreen() {
    var outs = workspace.screens;
    for (var s = 0; s < outs.length; s++) {
        var name = outs[s].name || "";
        if (name.indexOf("phone") !== -1) {
            return outs[s];
        }
    }
    return null;
}

function placeClock(w, screen) {
    w.noBorder = true;
    w.keepAbove = true;
    w.minimized = false;
    w.fullScreen = false;
    try { w.onAllDesktops = true; } catch (e) {}
    try { w.skipTaskbar = true; } catch (e) {}
    try { w.skipPager = true; } catch (e) {}
    try { w.skipSwitcher = true; } catch (e) {}
    try { w.output = screen; } catch (e) { print("CLOCK output " + e); }
    var g = screen.geometry;
    try { w.frameGeometry = Qt.rect(g.x, g.y, g.width, g.height); } catch (e) { print("CLOCK geo " + e); }
}

var screen = phoneScreen();
if (screen) {
    var wins = workspace.windowList();
    for (var i = 0; i < wins.length; i++) {
        var w = wins[i];
        if (w.caption === "phone-clock") {
            placeClock(w, screen);
            var g = w.frameGeometry;
            print("CLOCKPIN " + screen.name + " " + g.x + "," + g.y + " " + g.width + "x" + g.height);
        }
    }
}
"""


STAY_JS = r"""
function phoneScreen() {
    var outs = workspace.screens;
    for (var s = 0; s < outs.length; s++) {
        var name = outs[s].name || "";
        if (name.indexOf("phone") !== -1) {
            return outs[s];
        }
    }
    return null;
}

function placeClock(w, screen) {
    w.noBorder = true;
    w.keepAbove = true;
    w.minimized = false;
    w.fullScreen = false;
    try { w.onAllDesktops = true; } catch (e) {}
    try { w.skipTaskbar = true; } catch (e) {}
    try { w.skipPager = true; } catch (e) {}
    try { w.skipSwitcher = true; } catch (e) {}
    try { w.output = screen; } catch (e) { print("CLOCK output " + e); }
    var g = screen.geometry;
    try { w.frameGeometry = Qt.rect(g.x, g.y, g.width, g.height); } catch (e) { print("CLOCK geo " + e); }
}

function holdClock() {
    var screen = phoneScreen();
    if (!screen) {
        return;
    }
    var wins = workspace.windowList();
    for (var i = 0; i < wins.length; i++) {
        var w = wins[i];
        if (w.caption !== "phone-clock") {
            continue;
        }
        placeClock(w, screen);
        var g = w.frameGeometry;
        print("CLOCKHOLD " + screen.name + " " + g.x + "," + g.y);
    }
}

holdClock();
try { workspace.currentDesktopChanged.connect(holdClock); } catch (e) { print("CLOCKHOLD connect " + e); }
try { workspace.windowAdded.connect(holdClock); } catch (e) {}
"""

STAY_PATH = "/tmp/phone-clock-stay.js"


def _kwin(*args):
    return subprocess.call(
        ["qdbus6", "org.kde.KWin", *args],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def load_stay_script():
    """Keep the clock above every virtual desktop until this process exits."""
    with open(STAY_PATH, "w", encoding="utf-8") as handle:
        handle.write(STAY_JS)
    _kwin("/Scripting", "org.kde.kwin.Scripting.unloadScript", "phoneclockstay")
    try:
        ident = subprocess.check_output(
            [
                "qdbus6",
                "org.kde.KWin",
                "/Scripting",
                "org.kde.kwin.Scripting.loadScript",
                STAY_PATH,
                "phoneclockstay",
            ],
            text=True,
        ).strip()
        subprocess.check_call(
            [
                "qdbus6",
                "org.kde.KWin",
                f"/Scripting/Script{ident}",
                "org.kde.kwin.Script.run",
            ]
        )
    except subprocess.CalledProcessError as exc:
        print(f"could not hold clock across desktops: {exc}", file=sys.stderr)


def unload_stay_script():
    _kwin("/Scripting", "org.kde.kwin.Scripting.unloadScript", "phoneclockstay")


def pin_to_phone():
    path = tempfile.mktemp(prefix="phone-clock-pin-", suffix=".js")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(PIN_JS)
    try:
        ident = subprocess.check_output(
            [
                "qdbus6",
                "org.kde.KWin",
                "/Scripting",
                "org.kde.kwin.Scripting.loadScript",
                path,
                "phoneclockpin",
            ],
            text=True,
        ).strip()
        subprocess.check_call(
            [
                "qdbus6",
                "org.kde.KWin",
                f"/Scripting/Script{ident}",
                "org.kde.kwin.Script.run",
            ]
        )
        subprocess.call(
            [
                "qdbus6",
                "org.kde.KWin",
                f"/Scripting/Script{ident}",
                "org.kde.kwin.Script.stop",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        subprocess.call(
            [
                "qdbus6",
                "org.kde.KWin",
                "/Scripting",
                "org.kde.kwin.Scripting.unloadScript",
                "phoneclockpin",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except subprocess.CalledProcessError as exc:
        print(f"could not pin clock: {exc}", file=sys.stderr)
    finally:
        try:
            import os

            os.remove(path)
        except OSError:
            pass


def font(size, weight):
    key = (int(round(size)), int(weight))
    face = _fonts.get(key)
    if face is None:
        face = ImageFont.truetype(UBUNTU, key[0])
        face.set_variation_by_axes([100, key[1]])
        _fonts[key] = face
    return face


def glow_sprite(diameter):
    diameter = max(8, int(diameter))
    cached = _glows.get(diameter)
    if cached is not None:
        return cached
    image = Image.new("RGBA", (diameter, diameter), (0, 0, 0, 0))
    pixels = image.load()
    radius = diameter / 2
    for y in range(diameter):
        dy = y + 0.5 - radius
        for x in range(diameter):
            d = math.hypot(x + 0.5 - radius, dy) / radius
            if d >= 1:
                continue
            fade = (1 - d) ** 2.6
            pixels[x, y] = (245, 214, 184, int(42 * fade))
    _glows[diameter] = image
    return image


def text_width(text, face, tracking=0):
    if not text:
        return 0
    width = sum(face.getlength(ch) for ch in text)
    if tracking:
        width += tracking * (len(text) - 1)
    return width


def draw_tracked(draw, text, x, y, face, fill, tracking=0, anchor="lt"):
    for ch in text:
        draw.text((x, y), ch, font=face, fill=fill, anchor=anchor)
        x += face.getlength(ch) + tracking
    return x


def draw_tabular(draw, text, x, y, face, fill, anchor="lt"):
    cell = max(face.getlength(ch) for ch in "0123456789")
    cursor = x
    for ch in text:
        advance = face.getlength(ch)
        draw.text((cursor + (cell - advance) / 2, y), ch, font=face, fill=fill, anchor=anchor)
        cursor += cell
    return cell * len(text)


def drift(t, span):
    """Slow path across the free space. It lingers, then glides."""
    if span <= 0:
        return 0.0
    u = 0.5 + 0.34 * math.sin(t * 0.085) + 0.16 * math.sin(t * 0.027 + 0.7)
    return max(0.0, min(1.0, u)) * span


# One movement at a time. Points uses 8 by 4 places.
_motion = {"id": "drift", "secs": 10}
POINT_COLS = 8
POINT_ROWS = 4
POINT_COUNT = POINT_COLS * POINT_ROWS
POINT_GAP = 0.2


def apply_motion(style):
    _motion["id"] = str(style["motion"])
    _motion["secs"] = int(style["point_secs"])


def _deck(block):
    """A random order of the same 32 places. The places themselves never move."""
    order = list(range(POINT_COUNT))
    random.Random(9041 + block).shuffle(order)
    if block > 0:
        previous = list(range(POINT_COUNT))
        random.Random(9041 + block - 1).shuffle(previous)
        if order[0] == previous[-1]:
            order[0], order[1] = order[1], order[0]
    return order


def point_phase(t):
    """Stay at one fixed point for the chosen seconds, then blink to another."""
    secs = max(1, int(_motion["secs"]))
    cycle = secs + POINT_GAP
    step = int(t // cycle)
    visible = (t % cycle) < secs
    return _deck(step // POINT_COUNT)[step % POINT_COUNT], visible


def point_offset(t, span_x, span_y):
    index, _visible = point_phase(t)
    col = index % POINT_COLS
    row = index // POINT_COLS
    x = 0.0 if span_x <= 0 else span_x * col / (POINT_COLS - 1)
    y = 0.0 if span_y <= 0 else span_y * row / (POINT_ROWS - 1)
    return x, y


def motion_offset(t, span_x, span_y):
    if _motion["id"] == "points":
        return point_offset(t, span_x, span_y)
    return drift(t, span_x), drift(t * 0.73 + 18.0, span_y)


_with_reading = {"on": False}


def place(t, width, height, group_w, group_h, pad):
    span_x = max(width - group_w - pad * 2, 0)
    span_y = max(height - group_h - pad * 2, 0)
    x, y = motion_offset(t, span_x, span_y)
    return pad + x, pad + y


def _temperature_text():
    report = weather_report()
    if not report or report.get("temperature") is None:
        return None
    return f"{round(float(report['temperature']))}°"


def caption_text(now, hour12):
    text = f"{now.strftime('%A').upper()}  ·  {now.day} {now.strftime('%B').upper()}"
    if hour12:
        text += f"  ·  {now.strftime('%p')}"
    if _with_reading["on"]:
        reading = _temperature_text()
        if reading:
            text += f"  ·  {reading}"
    return text


def day_fraction(now):
    return (now.hour * 3600 + now.minute * 60 + now.second + now.microsecond / 1e6) / 86400


def composite_glow(image, cx, cy, diameter):
    sprite = glow_sprite(diameter)
    image.alpha_composite(
        sprite,
        (int(cx - sprite.width / 2), int(cy - sprite.height / 2)),
    )


def rounded_hand(draw, cx, cy, length, back, angle, width, fill):
    dx = math.cos(angle)
    dy = math.sin(angle)
    x0, y0 = cx - dx * back, cy - dy * back
    x1, y1 = cx + dx * length, cy + dy * length
    draw.line((x0, y0, x1, y1), fill=fill, width=width)
    radius = width / 2
    draw.ellipse((x0 - radius, y0 - radius, x0 + radius, y0 + radius), fill=fill)
    draw.ellipse((x1 - radius, y1 - radius, x1 + radius, y1 + radius), fill=fill)


def render_stack(width, height, now, t, hour12):
    """Hours over a much larger minute, with the second climbing a rail."""
    s = height / 540.0
    image = Image.new("RGBA", (width, height), (0, 0, 0, 255))
    draw = ImageDraw.Draw(image)
    hours = now.strftime("%I" if hour12 else "%H")
    minutes = now.strftime("%M")
    sec_frac = (now.second + now.microsecond / 1e6) / 60.0

    hour_face = font(68 * s, 340)
    minute_face = font(196 * s, 240)
    date_face = font(15 * s, 480)
    hour_cell = max(hour_face.getlength(ch) for ch in "0123456789")
    minute_cell = max(minute_face.getlength(ch) for ch in "0123456789")
    hour_w = hour_cell * 2
    minute_w = minute_cell * 2
    hour_box = hour_face.getbbox("8", anchor="ls")
    minute_box = minute_face.getbbox("8", anchor="ls")
    date = caption_text(now, hour12)
    date_track = 1.5 * s
    date_w = text_width(date, date_face, date_track)
    date_box = date_face.getbbox("H", anchor="ls")

    rail_w = max(4, int(round(5 * s)))
    rail_gap = 26 * s
    pair_w = minute_w + rail_gap + rail_w
    block_w = max(hour_w, pair_w, date_w)
    gap = 4 * s
    date_gap = 18 * s
    group_h = (
        (hour_box[3] - hour_box[1])
        + gap
        + (minute_box[3] - minute_box[1])
        + date_gap
        + (date_box[3] - date_box[1])
    )
    pad = 28 * s
    gx, gy = place(t, width, height, block_w, group_h, pad)

    hour_base = gy - hour_box[1]
    minute_base = hour_base + hour_box[3] + gap - minute_box[1]
    date_base = minute_base + minute_box[3] + date_gap - date_box[1]
    mx = gx + (block_w - pair_w) / 2
    hx = mx + (minute_w - hour_w) / 2
    dx = mx + (minute_w - date_w) / 2 if date_w <= minute_w else gx + (block_w - date_w) / 2

    mid = minute_base + (minute_box[1] + minute_box[3]) / 2
    composite_glow(image, mx + minute_w / 2, mid, (minute_box[3] - minute_box[1]) * 1.7)
    draw_tabular(draw, hours, hx, hour_base, hour_face, MUTED, anchor="ls")
    draw_tabular(draw, minutes, mx, minute_base, minute_face, INK, anchor="ls")

    rail_x = mx + minute_w + rail_gap
    top = minute_base + minute_box[1] + 6 * s
    bottom = minute_base + minute_box[3] - 4 * s
    draw.line((rail_x, top, rail_x, bottom), fill=TRACK, width=rail_w)
    fill_y = bottom - (bottom - top) * sec_frac
    if bottom - fill_y > 2:
        draw.line((rail_x, fill_y, rail_x, bottom), fill=INK, width=rail_w)
    bead = rail_w * 1.15
    draw.ellipse(
        (rail_x - bead, fill_y - bead, rail_x + bead, fill_y + bead),
        fill=INK,
    )
    draw_tracked(draw, date, dx, date_base, date_face, MUTED, date_track, anchor="ls")
    return image


def render_hands(width, height, now, t, hour12):
    """An analog dial. The hands are the time; the type underneath is only a caption."""
    s = height / 540.0
    image = Image.new("RGBA", (width, height), (0, 0, 0, 255))
    draw = ImageDraw.Draw(image)
    date_face = font(16 * s, 460)
    date = caption_text(now, hour12)
    digital = now.strftime("%I:%M" if hour12 else "%H:%M")
    line = f"{digital}   ·   {date}"
    track = 1.3 * s
    line_w = text_width(line, date_face, track)
    line_box = date_face.getbbox("H", anchor="ls")
    diameter = min(height * 0.62, width * 0.42)
    r = diameter / 2
    gap = 22 * s
    group_w = max(diameter, line_w)
    group_h = diameter + gap + (line_box[3] - line_box[1])
    pad = 24 * s
    gx, gy = place(t, width, height, group_w, group_h, pad)
    cx = gx + (group_w - diameter) / 2 + r
    cy = gy + r

    composite_glow(image, cx, cy, diameter * 1.25)
    for i in range(12):
        ang = math.radians(-90 + i * 30)
        outer = r - 6 * s
        length = 18 * s if i % 3 == 0 else 10 * s
        inner = outer - length
        draw.line(
            (
                cx + math.cos(ang) * inner,
                cy + math.sin(ang) * inner,
                cx + math.cos(ang) * outer,
                cy + math.sin(ang) * outer,
            ),
            fill=INK if i % 3 == 0 else TICK,
            width=max(2, int(round(2.6 * s if i % 3 == 0 else 2 * s))),
        )

    sec = now.second + now.microsecond / 1e6
    minute = now.minute + sec / 60.0
    hour = (now.hour % 12) + minute / 60.0
    rounded_hand(
        draw, cx, cy, r * 0.50, r * 0.07,
        math.radians(-90 + hour / 12 * 360),
        max(5, int(round(7 * s))), INK,
    )
    rounded_hand(
        draw, cx, cy, r * 0.74, r * 0.09,
        math.radians(-90 + minute / 60 * 360),
        max(3, int(round(3.6 * s))), INK,
    )
    sang = math.radians(-90 + sec / 60 * 360)
    rounded_hand(
        draw, cx, cy, r * 0.78, r * 0.18,
        sang, max(2, int(round(2 * s))), INK,
    )
    tip = r * 0.78
    tx = cx + math.cos(sang) * tip
    ty = cy + math.sin(sang) * tip
    dot = 4.2 * s
    draw.ellipse((tx - dot, ty - dot, tx + dot, ty + dot), fill=INK)
    cap = 5.5 * s
    draw.ellipse((cx - cap, cy - cap, cx + cap, cy + cap), fill=INK)

    line_x = gx + (group_w - line_w) / 2
    line_y = gy + diameter + gap - line_box[1]
    draw_tracked(draw, line, line_x, line_y, date_face, MUTED, track, anchor="ls")
    return image


def render_sweep(width, height, now, t, hour12):
    """One wide line of type, with the second drawn as a bar along the bottom."""
    s = height / 540.0
    image = Image.new("RGBA", (width, height), (0, 0, 0, 255))
    draw = ImageDraw.Draw(image)
    hours = now.strftime("%I" if hour12 else "%H")
    minutes = now.strftime("%M")
    seconds = now.strftime("%S")
    sec_frac = (now.second + now.microsecond / 1e6) / 60.0

    pad_x = max(36 * s, width * 0.06)
    target = (width - pad_x * 2) * 0.96
    probe = font(120, 240)
    cell = max(probe.getlength(ch) for ch in "0123456789")
    colon_w = probe.getlength(":")
    colon_gap = 8
    sample = cell * 4 + colon_w + colon_gap * 2
    size = min(120 * target / sample, height * 0.42)
    time_face = font(size, 240)
    cell = max(time_face.getlength(ch) for ch in "0123456789")
    colon_w = time_face.getlength(":")
    colon_gap = size * 0.06
    time_w = cell * 4 + colon_w + colon_gap * 2
    time_box = time_face.getbbox("8", anchor="ls")

    date_face = font(max(13, 15 * s), 480)
    meta_face = font(max(12, 13 * s), 560)
    date = caption_text(now, hour12)
    date_track = 1.4 * s
    date_w = text_width(date, date_face, date_track)
    date_box = date_face.getbbox("H", anchor="ls")
    sec_w = text_width(seconds, meta_face, 1.2 * s)

    bar_y = height - 26 * s
    block_top_room = 20 * s
    block_h = (date_box[3] - date_box[1]) + 14 * s + (time_box[3] - time_box[1])
    free = max(bar_y - 18 * s - block_h - block_top_room, 0)
    if _motion["id"] == "points":
        _x, y = point_offset(t, 0, free)
        gy = block_top_room + y
    else:
        gy = block_top_room + drift(t * 0.6, free)
    text_x = (width - time_w) / 2
    date_base = gy - date_box[1]
    time_y = date_base + date_box[3] + 14 * s - time_box[1]

    digit_mid = (time_box[1] + time_box[3]) / 2
    composite_glow(image, width / 2, time_y + digit_mid, time_box[3] - time_box[1])
    draw_tracked(draw, date, text_x, date_base, date_face, MUTED, date_track, anchor="ls")
    draw_tracked(
        draw,
        seconds,
        text_x + time_w - sec_w,
        date_base + (date_box[3] - date_box[1]) / 2,
        meta_face,
        QUIET,
        1.2 * s,
        anchor="lm",
    )

    colon_box = time_face.getbbox(":", anchor="ls")
    colon_shift = digit_mid - (colon_box[1] + colon_box[3]) / 2
    draw_tabular(draw, hours, text_x, time_y, time_face, INK, anchor="ls")
    colon_x = text_x + cell * 2 + colon_gap
    draw.text((colon_x, time_y + colon_shift), ":", font=time_face, fill=INK, anchor="ls")
    draw_tabular(draw, minutes, colon_x + colon_w + colon_gap, time_y, time_face, INK, anchor="ls")

    x0 = pad_x
    x1 = width - pad_x
    stroke = max(2, int(round(3 * s)))
    draw.line((x0, bar_y, x1, bar_y), fill=TRACK, width=stroke)
    tip = x0 + (x1 - x0) * sec_frac
    if tip - x0 > 1.5 * s:
        draw.line((x0, bar_y, tip, bar_y), fill=INK, width=stroke)
    bead = 5 * s
    draw.ellipse((tip - bead, bar_y - bead, tip + bead, bar_y + bead), fill=INK)
    return image


def fit_line(text, face, max_width):
    if text_width(text, face) <= max_width:
        return text
    ellipsis = "…"
    trimmed = text
    while trimmed and text_width(trimmed + ellipsis, face) > max_width:
        trimmed = trimmed[:-1]
    return (trimmed.rstrip() + ellipsis) if trimmed else ellipsis


def accent(value):
    text = str(value or "").lstrip("#")
    if len(text) != 6:
        return MUTED
    try:
        return tuple(int(text[i : i + 2], 16) for i in (0, 2, 4)) + (255,)
    except ValueError:
        return MUTED


def draw_tasks(image, todos):
    """Open tasks as a short numbered column. Done items stay off the clock."""
    if not isinstance(todos, list):
        return
    open_items = [
        (str(item["text"]), accent(item.get("color")))
        for item in todos
        if isinstance(item, dict) and item.get("text") and not item.get("done")
    ]
    if not open_items:
        return
    shown = open_items[:4]
    extra = len(open_items) - len(shown)
    width, height = image.size
    s = height / 540.0
    draw = ImageDraw.Draw(image)
    kicker_face = font(max(13, 14 * s), 600)
    num_face = font(max(15, 17 * s), 560)
    text_face = font(max(18, 22 * s), 450)
    pad = 32 * s
    column = min(width * 0.38, 400 * s)
    num_w = max(num_face.getlength(ch) for ch in "0123456789") * 2
    gap = 14 * s
    text_w = column - num_w - gap
    line = 36 * s

    kicker = "OPEN"
    count = f"{len(open_items):02d}"
    kicker_track = 1.8 * s
    draw_tracked(draw, kicker, pad, pad, kicker_face, QUIET, kicker_track, anchor="lt")
    draw_tracked(
        draw,
        count,
        pad + text_width(kicker, kicker_face, kicker_track) + 12 * s,
        pad,
        kicker_face,
        QUIET,
        1.2 * s,
        anchor="lt",
    )
    kicker_box = kicker_face.getbbox(kicker, anchor="lt")
    y = pad + (kicker_box[3] - kicker_box[1]) + 16 * s
    for index, (text, color) in enumerate(shown, start=1):
        cy = y + line / 2
        mark = max(2, int(round(3 * s)))
        draw.line((pad - 14 * s, cy - 8 * s, pad - 14 * s, cy + 8 * s), fill=color, width=mark)
        draw_tabular(draw, f"{index:02d}", pad, cy, num_face, color, anchor="lm")
        draw.text(
            (pad + num_w + gap, cy),
            fit_line(text, text_face, text_w),
            font=text_face,
            fill=INK,
            anchor="lm",
        )
        y += line
    if extra:
        more = f"+{extra}"
        draw_tracked(draw, more, pad + num_w + gap, y + 4 * s, kicker_face, QUIET, 1.2 * s, anchor="lt")


ACCENTS = (
    (226, 177, 90),
    (224, 138, 106),
    (143, 181, 154),
    (126, 176, 212),
    (196, 164, 212),
)

CALL_FILE = Path("/tmp/phone-screen.call")
_call_cache = None
_call_mtime = None


def active_call():
    """Read live call overlay state from CALL_FILE, cached by mtime."""
    global _call_cache, _call_mtime
    try:
        mtime = CALL_FILE.stat().st_mtime
    except OSError:
        _call_cache = None
        _call_mtime = None
        return None
    if mtime != _call_mtime:
        try:
            _call_cache = json.loads(CALL_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _call_cache = None
        _call_mtime = mtime
    return _call_cache


def draw_call_overlay(image, call):
    """Draw a minimal incoming/active/missed call indicator in the top-right corner."""
    if not isinstance(call, dict):
        return
    state = call.get("state") or "ringing"
    caller = str(call.get("caller") or "Call")
    detail = str(call.get("detail") or "")
    width, height = image.size
    s = height / 540.0
    draw = ImageDraw.Draw(image)
    kicker_face = font(max(13, 14 * s), 600)
    title_face = font(max(18, 23 * s), 560)
    sub_face = font(max(13, 15 * s), 440)
    pad = 32 * s
    max_w = min(width * 0.42, 420 * s)

    if state == "active":
        started = call.get("started_at")
        elapsed = ""
        if started:
            secs = max(0, int(time.time() - float(started)))
            elapsed = f" · {secs // 60:02d}:{secs % 60:02d}"
        kicker = f"ON CALL{elapsed}"
        bar_color = (143, 181, 154, 255)
    elif state == "missed":
        at = call.get("at")
        kicker = f"MISSED CALL · {at}" if at else "MISSED CALL"
        bar_color = (224, 138, 106, 255)
    elif state == "dialing":
        kicker = "DIALING"
        bar_color = (231, 211, 176, 255)
    else:
        kicker = "INCOMING CALL"
        bar_color = (231, 211, 176, 255)

    rx = width - pad
    kicker_track = 1.6 * s
    k_w = text_width(kicker, kicker_face, kicker_track)
    draw_tracked(draw, kicker, rx - k_w, pad, kicker_face, bar_color, kicker_track, anchor="lt")
    k_box = kicker_face.getbbox(kicker, anchor="lt")
    y = pad + (k_box[3] - k_box[1]) + 10 * s
    caller_line = fit_line(caller, title_face, max_w)
    draw.text((rx, y), caller_line, font=title_face, fill=INK, anchor="rt")
    t_box = title_face.getbbox(caller_line, anchor="lt")
    y2 = y + (t_box[3] - t_box[1]) + 6 * s
    if detail:
        draw.text((rx, y2), fit_line(detail, sub_face, max_w), font=sub_face, fill=MUTED, anchor="rt")
    bar_x = rx + 12 * s
    mark = max(2, int(round(3 * s)))
    draw.line((bar_x, pad, bar_x, y2 + (14 * s if detail else 0)), fill=bar_color, width=mark)


def blend(a, b, u):
    return tuple(int(a[i] + (b[i] - a[i]) * u) for i in range(3)) + (255,)


def palette_at(unit):
    unit = unit % 1.0
    pos = unit * len(ACCENTS)
    index = int(pos) % len(ACCENTS)
    nxt = (index + 1) % len(ACCENTS)
    return blend(ACCENTS[index], ACCENTS[nxt], pos - int(pos))


def render_hue(width, height, now, t, hour12):
    """A colored ring with the time sitting in the middle."""
    s = height / 540.0
    image = Image.new("RGBA", (width, height), (0, 0, 0, 255))
    draw = ImageDraw.Draw(image)
    hours = now.strftime("%I" if hour12 else "%H")
    minutes = now.strftime("%M")
    sec_frac = (now.second + now.microsecond / 1e6) / 60.0
    date = caption_text(now, hour12)
    date_face = font(15 * s, 460)
    date_track = 1.4 * s
    date_w = text_width(date, date_face, date_track)
    date_box = date_face.getbbox("H", anchor="ls")
    diameter = min(height * 0.70, width * 0.46)
    r = diameter / 2
    gap = 18 * s
    group_w = max(diameter, date_w)
    group_h = diameter + gap + (date_box[3] - date_box[1])
    gx, gy = place(t, width, height, group_w, group_h, 28 * s)
    cx = gx + (group_w - diameter) / 2 + r
    cy = gy + r

    composite_glow(image, cx, cy, diameter * 1.15)
    stroke = max(10, int(round(18 * s)))
    arc_r = r - 24 * s
    box = (cx - arc_r, cy - arc_r, cx + arc_r, cy + arc_r)
    steps = 96
    sweep = 360 / steps
    for i in range(steps):
        draw.arc(box, -90 + i * sweep, -90 + (i + 1) * sweep + 1.4, fill=palette_at(i / steps), width=stroke)
    ang = math.radians(-90 + sec_frac * 360)
    bx = cx + math.cos(ang) * arc_r
    by = cy + math.sin(ang) * arc_r
    bead = 6.5 * s
    draw.ellipse((bx - bead, by - bead, bx + bead, by + bead), fill=INK)

    time_face = font(62 * s, 280)
    cell = max(time_face.getlength(ch) for ch in "0123456789")
    colon_w = time_face.getlength(":")
    colon_gap = 6 * s
    time_w = cell * 4 + colon_w + colon_gap * 2
    time_box = time_face.getbbox("8", anchor="ls")
    digit_mid = (time_box[1] + time_box[3]) / 2
    time_y = cy - digit_mid
    text_x = cx - time_w / 2
    colon_box = time_face.getbbox(":", anchor="ls")
    colon_shift = digit_mid - (colon_box[1] + colon_box[3]) / 2
    draw_tabular(draw, hours, text_x, time_y, time_face, INK, anchor="ls")
    colon_x = text_x + cell * 2 + colon_gap
    draw.text((colon_x, time_y + colon_shift), ":", font=time_face, fill=INK, anchor="ls")
    draw_tabular(draw, minutes, colon_x + colon_w + colon_gap, time_y, time_face, INK, anchor="ls")

    line_x = gx + (group_w - date_w) / 2
    line_y = gy + diameter + gap - date_box[1]
    draw_tracked(draw, date, line_x, line_y, date_face, MUTED, date_track, anchor="ls")
    return image


def render_blocks(width, height, now, t, hour12):
    """Each figure on its own color. The second runs along the bar underneath."""
    s = height / 540.0
    image = Image.new("RGBA", (width, height), (0, 0, 0, 255))
    draw = ImageDraw.Draw(image)
    hours = now.strftime("%I" if hour12 else "%H")
    minutes = now.strftime("%M")
    digits = hours + minutes
    sec_frac = (now.second + now.microsecond / 1e6) / 60.0
    date = caption_text(now, hour12)
    date_face = font(15 * s, 480)
    date_track = 1.4 * s
    date_w = text_width(date, date_face, date_track)
    date_box = date_face.getbbox("H", anchor="ls")
    cell = 112 * s
    gap = 12 * s
    colon_w = 36 * s
    block_w = cell * 4 + gap * 2 + colon_w
    bar_h = 6 * s
    group_w = max(block_w, date_w)
    group_h = (date_box[3] - date_box[1]) + 16 * s + cell + 16 * s + bar_h
    gx, gy = place(t, width, height, group_w, group_h, 28 * s)

    date_x = gx + (group_w - date_w) / 2
    draw_tracked(draw, date, date_x, gy - date_box[1], date_face, MUTED, date_track, anchor="ls")
    top = gy + (date_box[3] - date_box[1]) + 16 * s
    origin = gx + (group_w - block_w) / 2
    slots = (
        origin,
        origin + cell + gap,
        origin + cell * 2 + gap + colon_w,
        origin + cell * 3 + gap * 2 + colon_w,
    )
    face = font(72 * s, 580)
    ink = (28, 22, 18, 255)
    radius = min(22 * s, cell / 2 - 2)
    for index, ch in enumerate(digits):
        x = slots[index]
        draw.rounded_rectangle(
            (x, top, x + cell, top + cell),
            radius=radius,
            fill=ACCENTS[index] + (255,),
        )
        draw.text((x + cell / 2, top + cell / 2), ch, font=face, fill=ink, anchor="mm")
    colon_x = origin + cell * 2 + gap + colon_w / 2
    colon_face = font(60 * s, 360)
    draw.text((colon_x, top + cell / 2), ":", font=colon_face, fill=INK, anchor="mm")

    bar_y = top + cell + 16 * s
    x0, x1 = origin, origin + block_w
    stroke = max(3, int(round(4 * s)))
    draw.line((x0, bar_y, x1, bar_y), fill=TRACK, width=stroke)
    tip = x0 + (x1 - x0) * sec_frac
    if tip - x0 > 2:
        draw.line((x0, bar_y, tip, bar_y), fill=ACCENTS[4] + (255,), width=stroke)
    bead = 5.5 * s
    draw.ellipse((tip - bead, bar_y - bead, tip + bead, bar_y + bead), fill=ACCENTS[4] + (255,))
    return image


PIXEL_GLYPHS = {
    "0": ("11111", "10001", "10001", "10001", "10001", "10001", "11111"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("11111", "00001", "00001", "11111", "10000", "10000", "11111"),
    "3": ("11111", "00001", "00001", "11111", "00001", "00001", "11111"),
    "4": ("10001", "10001", "10001", "11111", "00001", "00001", "00001"),
    "5": ("11111", "10000", "10000", "11111", "00001", "00001", "11111"),
    "6": ("11111", "10000", "10000", "11111", "10001", "10001", "11111"),
    "7": ("11111", "00001", "00001", "00010", "00100", "00100", "00100"),
    "8": ("11111", "10001", "10001", "11111", "10001", "10001", "11111"),
    "9": ("11111", "10001", "10001", "11111", "00001", "00001", "11111"),
    ":": ("0", "1", "1", "0", "1", "1", "0"),
}


def draw_pixels(draw, text, x, y, cell, gap, fill):
    """Chunky bitmap glyphs. Each lit cell is a tile, not a font."""
    cursor = x
    shadow = (0, 0, 0, 160)
    step = cell + gap
    for index, ch in enumerate(text):
        glyph = PIXEL_GLYPHS.get(ch, PIXEL_GLYPHS["0"])
        cols = len(glyph[0])
        for row, bits in enumerate(glyph):
            for col, bit in enumerate(bits):
                if bit != "1":
                    continue
                px = cursor + col * step
                py = y + row * step
                draw.rectangle((px + 1, py + 1, px + cell, py + cell), fill=shadow)
                draw.rectangle((px, py, px + max(cell - 1, 0), py + max(cell - 1, 0)), fill=fill)
        cursor += cols * step - gap
        if index != len(text) - 1:
            cursor += cell * 2
    return cursor - x


def stadium_point(unit, cx, cy, straight, radius):
    """A point on a racetrack, clockwise from the top-left corner."""
    unit = unit % 1.0
    length = 2 * straight + 2 * math.pi * radius
    dist = unit * length
    left = cx - straight / 2
    right = cx + straight / 2
    if dist <= straight:
        return left + dist, cy - radius
    dist -= straight
    bend = math.pi * radius
    if dist <= bend:
        angle = -math.pi / 2 + dist / radius
        return right + math.cos(angle) * radius, cy + math.sin(angle) * radius
    dist -= bend
    if dist <= straight:
        return right - dist, cy + radius
    dist -= straight
    angle = math.pi / 2 + dist / radius
    return left + math.cos(angle) * radius, cy + math.sin(angle) * radius


def render_arcade(width, height, now, t, hour12):
    """A cabinet score. Coins fill up as the minute's seconds pass."""
    s = height / 540.0
    image = Image.new("RGBA", (width, height), (0, 0, 0, 255))
    draw = ImageDraw.Draw(image)
    hours = now.strftime("%I" if hour12 else "%H")
    minutes = now.strftime("%M")
    sec_frac = (now.second + now.microsecond / 1e6) / 60.0
    amber = ACCENTS[0] + (255,)
    clay = ACCENTS[1] + (255,)
    label_face = font(max(12, 15 * s), 700)
    time_face = font(max(36, 96 * s), 650)
    date_face = font(max(11, 14 * s), 500)
    date = caption_text(now, hour12)
    date_track = 1.3 * s
    cell = max(time_face.getlength(ch) for ch in "0123456789")
    colon_w = time_face.getlength(":")
    colon_gap = 8 * s
    time_w = cell * 4 + colon_w + colon_gap * 2
    time_box = time_face.getbbox("8", anchor="ls")
    digit_h = time_box[3] - time_box[1]
    pad_x, pad_y = 26 * s, 16 * s
    well_w = time_w + pad_x * 2
    well_h = digit_h + pad_y * 2
    coins, coin, coin_gap = 10, max(8, 13 * s), 7 * s
    coin_w = coins * coin + (coins - 1) * coin_gap
    label = "1UP"
    label_w = text_width(label, label_face, 1.6 * s)
    date_w = text_width(date, date_face, date_track)
    label_box = label_face.getbbox("H", anchor="ls")
    date_box = date_face.getbbox("H", anchor="ls")
    group_w = max(well_w, coin_w, label_w, date_w)
    group_h = (
        (label_box[3] - label_box[1])
        + 12 * s
        + well_h
        + 16 * s
        + coin
        + 14 * s
        + (date_box[3] - date_box[1])
    )
    gx, gy = place(t, width, height, group_w, group_h, 28 * s)
    draw_tracked(
        draw,
        label,
        gx,
        gy - label_box[1],
        label_face,
        clay,
        1.6 * s,
        anchor="ls",
    )
    well_y = gy + (label_box[3] - label_box[1]) + 12 * s
    well_x = gx + (group_w - well_w) / 2
    draw.rounded_rectangle(
        (well_x, well_y, well_x + well_w, well_y + well_h),
        radius=min(18 * s, well_h / 3),
        fill=(18, 14, 10, 255),
    )
    text_x = well_x + pad_x
    text_y = well_y + pad_y - time_box[1]
    draw_tabular(draw, hours, text_x, text_y, time_face, amber, anchor="ls")
    colon_on = (now.microsecond // 500000) == 0
    colon_x = text_x + cell * 2 + colon_gap
    colon_box = time_face.getbbox(":", anchor="ls")
    colon_shift = (time_box[1] + time_box[3]) / 2 - (colon_box[1] + colon_box[3]) / 2
    if colon_on:
        draw.text((colon_x, text_y + colon_shift), ":", font=time_face, fill=amber, anchor="ls")
    draw_tabular(draw, minutes, colon_x + colon_w + colon_gap, text_y, time_face, amber, anchor="ls")

    lit = int(math.ceil(sec_frac * coins - 1e-6))
    row_y = well_y + well_h + 16 * s
    row_x = gx + (group_w - coin_w) / 2
    for index in range(coins):
        cx = row_x + index * (coin + coin_gap) + coin / 2
        cy = row_y + coin / 2
        if index < lit:
            draw.ellipse((cx - coin / 2, cy - coin / 2, cx + coin / 2, cy + coin / 2), fill=amber)
            hole = coin * 0.28
            draw.ellipse((cx - hole, cy - hole, cx + hole, cy + hole), fill=(18, 14, 10, 255))
        else:
            draw.ellipse(
                (cx - coin / 2, cy - coin / 2, cx + coin / 2, cy + coin / 2),
                outline=TRACK,
                width=max(2, int(round(2 * s))),
            )
    date_y = row_y + coin + 14 * s - date_box[1]
    draw_tracked(draw, date, gx + (group_w - date_w) / 2, date_y, date_face, MUTED, date_track, anchor="ls")
    return image


def render_radar(width, height, now, t, hour12):
    """A sweep display. The arm is the second, the figures sit in the hole."""
    s = height / 540.0
    image = Image.new("RGBA", (width, height), (0, 0, 0, 255))
    draw = ImageDraw.Draw(image)
    hours = now.strftime("%I" if hour12 else "%H")
    minutes = now.strftime("%M")
    sec_frac = (now.second + now.microsecond / 1e6) / 60.0
    phosphor = (132, 230, 168, 255)
    dim = (46, 92, 68, 255)
    date = caption_text(now, hour12)
    date_face = font(max(11, 14 * s), 500)
    date_track = 1.3 * s
    date_w = text_width(date, date_face, date_track)
    date_box = date_face.getbbox("H", anchor="ls")
    diameter = min(height * 0.62, width * 0.42)
    r = diameter / 2
    group_w = max(diameter, date_w)
    group_h = diameter + 14 * s + (date_box[3] - date_box[1])
    gx, gy = place(t, width, height, group_w, group_h, 28 * s)
    cx = gx + (group_w - diameter) / 2 + r
    cy = gy + r
    box = (cx - r, cy - r, cx + r, cy + r)
    sweep = -90 + sec_frac * 360
    draw.pieslice(box, -90, sweep if sweep > -89 else -89, fill=(90, 200, 130, 48))
    hole = r * 0.46
    draw.ellipse((cx - hole, cy - hole, cx + hole, cy + hole), fill=(0, 0, 0, 255))
    ring_w = max(2, int(round(2 * s)))
    for scale in (0.55, 0.78, 1.0):
        rr = r * scale
        draw.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), outline=dim, width=ring_w)
    arm = math.radians(sweep)
    draw.line(
        (
            cx + math.cos(arm) * hole,
            cy + math.sin(arm) * hole,
            cx + math.cos(arm) * r,
            cy + math.sin(arm) * r,
        ),
        fill=phosphor,
        width=max(2, int(round(3 * s))),
    )
    bead = 5 * s
    bx, by = cx + math.cos(arm) * r, cy + math.sin(arm) * r
    draw.ellipse((bx - bead, by - bead, bx + bead, by + bead), fill=ACCENTS[0] + (255,))
    for mark in range(12):
        ang = math.radians(-90 + mark * 30)
        inner, outer = r * 0.86, r * 0.98
        draw.line(
            (
                cx + math.cos(ang) * inner,
                cy + math.sin(ang) * inner,
                cx + math.cos(ang) * outer,
                cy + math.sin(ang) * outer,
            ),
            fill=dim,
            width=ring_w,
        )
    time_face = font(max(22, 40 * s), 500)
    cell = max(time_face.getlength(ch) for ch in "0123456789")
    colon_w = time_face.getlength(":")
    time_w = cell * 4 + colon_w
    time_box = time_face.getbbox("8", anchor="ls")
    text_x = cx - time_w / 2
    text_y = cy - (time_box[1] + time_box[3]) / 2
    draw_tabular(draw, hours, text_x, text_y, time_face, phosphor, anchor="ls")
    colon_box = time_face.getbbox(":", anchor="ls")
    shift = (time_box[1] + time_box[3]) / 2 - (colon_box[1] + colon_box[3]) / 2
    draw.text((text_x + cell * 2, text_y + shift), ":", font=time_face, fill=phosphor, anchor="ls")
    draw_tabular(draw, minutes, text_x + cell * 2 + colon_w, text_y, time_face, phosphor, anchor="ls")
    draw_tracked(
        draw,
        date,
        gx + (group_w - date_w) / 2,
        gy + diameter + 14 * s - date_box[1],
        date_face,
        dim,
        date_track,
        anchor="ls",
    )
    return image


def render_pixel(width, height, now, t, hour12):
    """Bitmap figures on a platform, with an inventory row for the second."""
    s = height / 540.0
    image = Image.new("RGBA", (width, height), (0, 0, 0, 255))
    draw = ImageDraw.Draw(image)
    hours = now.strftime("%I" if hour12 else "%H")
    minutes = now.strftime("%M")
    sec_frac = (now.second + now.microsecond / 1e6) / 60.0
    gold = ACCENTS[0] + (255,)
    clay = ACCENTS[1] + (255,)
    sky = ACCENTS[3] + (255,)
    cell = max(4, int(round(9 * s)))
    gap = max(1, int(round(2 * s)))
    step = cell + gap
    digit_w = 5 * step - gap
    colon_w = step - gap
    glyph_gap = cell * 2
    time_w = digit_w * 4 + colon_w + glyph_gap * 4
    time_h = 7 * step - gap
    slots = 8
    slot = max(cell * 2, 12 * s)
    slot_gap = gap * 2
    slot_w = slots * slot + (slots - 1) * slot_gap
    date = caption_text(now, hour12)
    date_face = font(max(11, 14 * s), 500)
    date_track = 1.2 * s
    date_w = text_width(date, date_face, date_track)
    date_box = date_face.getbbox("H", anchor="ls")
    group_w = max(time_w, slot_w, date_w)
    group_h = (date_box[3] - date_box[1]) + 12 * s + time_h + 16 * s + slot
    gx, gy = place(t, width, height, group_w, group_h, 28 * s)
    draw_tracked(
        draw,
        date,
        gx + (group_w - date_w) / 2,
        gy - date_box[1],
        date_face,
        MUTED,
        date_track,
        anchor="ls",
    )
    origin_y = gy + (date_box[3] - date_box[1]) + 12 * s
    origin_x = gx + (group_w - time_w) / 2
    cursor = origin_x
    colors = (gold, gold, clay, sky, sky)
    for ch, color in zip(hours + ":" + minutes, colors):
        draw_pixels(draw, ch, cursor, origin_y, cell, gap, color)
        glyph = PIXEL_GLYPHS[ch]
        cursor += len(glyph[0]) * step - gap + glyph_gap
    plat_y = origin_y + time_h + 8 * s
    draw.rectangle(
        (origin_x, plat_y, origin_x + time_w, plat_y + max(3, int(round(4 * s)))),
        fill=ACCENTS[2] + (255,),
    )
    lit = int(math.ceil(sec_frac * slots - 1e-6))
    row_x = gx + (group_w - slot_w) / 2
    row_y = plat_y + 12 * s
    for index in range(slots):
        x = row_x + index * (slot + slot_gap)
        fill = gold if index < lit else TRACK
        if index == lit - 1:
            fill = clay
        draw.rectangle((x, row_y, x + slot, row_y + slot), fill=fill)
    return image


def render_boss(width, height, now, t, hour12):
    """A nameplate and a health bar that drains across the minute."""
    s = height / 540.0
    image = Image.new("RGBA", (width, height), (0, 0, 0, 255))
    draw = ImageDraw.Draw(image)
    hours = now.strftime("%I" if hour12 else "%H")
    minutes = now.strftime("%M")
    sec_frac = (now.second + now.microsecond / 1e6) / 60.0
    remain = 1 - (now.minute + sec_frac) / 60.0
    gold = ACCENTS[0] + (255,)
    crimson = (214, 78, 68, 255)
    bar_color = blend(ACCENTS[2], crimson[:3], 1 - remain)
    time_face = font(max(40, 88 * s), 620)
    label_face = font(max(12, 15 * s), 700)
    date_face = font(max(11, 14 * s), 500)
    cell = max(time_face.getlength(ch) for ch in "0123456789")
    colon_w = time_face.getlength(":")
    time_w = cell * 4 + colon_w + 12 * s
    time_box = time_face.getbbox("8", anchor="ls")
    digit_h = time_box[3] - time_box[1]
    bar_h = max(14, 22 * s)
    ring = bar_h * 2.3
    plate_w = time_w + ring + 36 * s
    date = caption_text(now, hour12)
    date_track = 1.3 * s
    date_w = text_width(date, date_face, date_track)
    label_box = label_face.getbbox("H", anchor="ls")
    date_box = date_face.getbbox("H", anchor="ls")
    group_w = max(plate_w, date_w)
    group_h = (
        (label_box[3] - label_box[1])
        + 8 * s
        + digit_h
        + 16 * s
        + bar_h
        + 16 * s
        + (date_box[3] - date_box[1])
    )
    gx, gy = place(t, width, height, group_w, group_h, 28 * s)
    draw_tracked(draw, "HP", gx, gy - label_box[1], label_face, crimson, 1.8 * s, anchor="ls")
    text_y = gy + (label_box[3] - label_box[1]) + 8 * s - time_box[1]
    draw_tabular(draw, hours, gx, text_y, time_face, gold, anchor="ls")
    colon_x = gx + cell * 2 + 6 * s
    colon_box = time_face.getbbox(":", anchor="ls")
    shift = (time_box[1] + time_box[3]) / 2 - (colon_box[1] + colon_box[3]) / 2
    draw.text((colon_x, text_y + shift), ":", font=time_face, fill=gold, anchor="ls")
    draw_tabular(draw, minutes, colon_x + colon_w + 6 * s, text_y, time_face, gold, anchor="ls")

    bar_y = text_y + time_box[3] + 16 * s
    bar_x = gx
    bar_w = plate_w - ring - 16 * s
    radius = min(8 * s, bar_h / 2)
    draw.rounded_rectangle((bar_x, bar_y, bar_x + bar_w, bar_y + bar_h), radius=radius, fill=TRACK)
    filled = max(radius * 2, bar_w * remain)
    if remain > 0.02:
        draw.rounded_rectangle(
            (bar_x, bar_y, bar_x + filled, bar_y + bar_h),
            radius=radius,
            fill=bar_color,
        )
    segments = 18
    gap_w = max(2, int(round(3 * s)))
    for index in range(1, segments):
        cut = bar_x + bar_w * index / segments
        draw.line((cut, bar_y, cut, bar_y + bar_h), fill=(0, 0, 0, 255), width=gap_w)

    ring_c = (bar_x + bar_w + 16 * s + ring / 2, bar_y + bar_h / 2)
    ring_r = ring / 2
    stroke = max(4, int(round(6 * s)))
    ring_box = (ring_c[0] - ring_r, ring_c[1] - ring_r, ring_c[0] + ring_r, ring_c[1] + ring_r)
    draw.arc(ring_box, 0, 360, fill=TRACK, width=stroke)
    if sec_frac > 0.01:
        draw.arc(ring_box, -90, -90 + sec_frac * 360, fill=gold, width=stroke)

    draw_tracked(
        draw,
        date,
        gx,
        bar_y + bar_h + 16 * s - date_box[1],
        date_face,
        MUTED,
        date_track,
        anchor="ls",
    )
    return image


def render_lap(width, height, now, t, hour12):
    """A racetrack. The car is the second, and the time sits in the infield."""
    s = height / 540.0
    image = Image.new("RGBA", (width, height), (0, 0, 0, 255))
    draw = ImageDraw.Draw(image)
    hours = now.strftime("%I" if hour12 else "%H")
    minutes = now.strftime("%M")
    seconds = now.strftime("%S")
    sec_frac = (now.second + now.microsecond / 1e6) / 60.0
    sector = int(sec_frac * 3) % 3
    sector_color = ACCENTS[sector] + (255,)
    time_face = font(max(32, 64 * s), 560)
    sec_face = font(max(16, 28 * s), 600)
    date_face = font(max(11, 14 * s), 500)
    cell = max(time_face.getlength(ch) for ch in "0123456789")
    colon_w = time_face.getlength(":")
    time_w = cell * 4 + colon_w + 10 * s
    time_box = time_face.getbbox("8", anchor="ls")
    sec_w = sec_face.getlength(seconds)
    sec_box = sec_face.getbbox("00", anchor="ls")
    inline_w = time_w + 16 * s + sec_w
    stroke = max(5, int(round(10 * s)))
    digit_h = time_box[3] - time_box[1]
    radius = max(44 * s, digit_h * 0.78 + stroke)
    straight = inline_w + 36 * s
    track_w = straight + radius * 2
    track_h = radius * 2
    date = "LAP  " + caption_text(now, hour12)
    date_track = 1.2 * s
    date_w = text_width(date, date_face, date_track)
    date_box = date_face.getbbox("H", anchor="ls")
    group_w = max(track_w, date_w)
    group_h = track_h + 16 * s + (date_box[3] - date_box[1])
    gx, gy = place(t, width, height, group_w, group_h, 28 * s)
    cx = gx + group_w / 2
    cy = gy + radius
    steps = 96
    for index in range(steps):
        u0 = index / steps
        u1 = (index + 1) / steps
        color = ACCENTS[int(u0 * 3) % 3] + (255,)
        x0, y0 = stadium_point(u0, cx, cy, straight, radius - stroke / 2)
        x1, y1 = stadium_point(u1, cx, cy, straight, radius - stroke / 2)
        draw.line((x0, y0, x1, y1), fill=color, width=stroke)
    car = 7 * s
    sx, sy = stadium_point(sec_frac, cx, cy, straight, radius - stroke / 2)
    draw.ellipse((sx - car, sy - car, sx + car, sy + car), fill=INK)

    text_x = cx - inline_w / 2
    text_y = cy - (time_box[1] + time_box[3]) / 2
    draw_tabular(draw, hours, text_x, text_y, time_face, INK, anchor="ls")
    colon_x = text_x + cell * 2 + 5 * s
    colon_box = time_face.getbbox(":", anchor="ls")
    shift = (time_box[1] + time_box[3]) / 2 - (colon_box[1] + colon_box[3]) / 2
    draw.text((colon_x, text_y + shift), ":", font=time_face, fill=INK, anchor="ls")
    minute_x = colon_x + colon_w + 5 * s
    draw_tabular(draw, minutes, minute_x, text_y, time_face, INK, anchor="ls")
    sec_mid = (sec_box[1] + sec_box[3]) / 2
    draw.text(
        (minute_x + cell * 2 + 16 * s, text_y + (time_box[1] + time_box[3]) / 2 - sec_mid),
        seconds,
        font=sec_face,
        fill=sector_color,
        anchor="ls",
    )
    draw_tracked(
        draw,
        date,
        gx + (group_w - date_w) / 2,
        gy + track_h + 16 * s - date_box[1],
        date_face,
        MUTED,
        date_track,
        anchor="ls",
    )
    return image


RENDERERS = {
    "stack": render_stack,
    "hands": render_hands,
    "sweep": render_sweep,
    "hue": render_hue,
    "blocks": render_blocks,
    "arcade": render_arcade,
    "radar": render_radar,
    "pixel": render_pixel,
    "boss": render_boss,
    "lap": render_lap,
}


WEATHER_PATH = Path(__file__).resolve().parent / "weather.json"
_weather_cache = None
_weather_mtime = None


def weather_report():
    """Latest saved observation. None until a fetch has succeeded."""
    global _weather_cache, _weather_mtime
    try:
        mtime = WEATHER_PATH.stat().st_mtime
    except OSError:
        return None
    if _weather_cache is None or mtime != _weather_mtime:
        try:
            _weather_cache = json.loads(WEATHER_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            _weather_cache = None
        _weather_mtime = mtime
    return _weather_cache


def weather_stamp():
    report = weather_report()
    if not report:
        return None
    return (
        report.get("code"),
        report.get("temperature"),
        report.get("wind"),
        report.get("is_day"),
        report.get("fetched"),
    )


def _read_json(url):
    request = urllib.request.Request(url, headers={"User-Agent": "phone-screen"})
    with urllib.request.urlopen(request, timeout=6) as handle:
        return json.loads(handle.read().decode("utf-8"))


def _locate():
    for url in ("https://ipwho.is/", "https://ipapi.co/json/"):
        try:
            body = _read_json(url)
        except Exception:
            continue
        lat = body.get("latitude", body.get("lat"))
        lon = body.get("longitude", body.get("lon"))
        if lat is None or lon is None:
            continue
        place = str(body.get("city") or body.get("region") or "")
        return float(lat), float(lon), place
    return None


def refresh_weather():
    """Look up this place once, then the current conditions."""
    saved = weather_report() or {}
    lat = saved.get("latitude")
    lon = saved.get("longitude")
    place = str(saved.get("place") or "")
    if lat is None or lon is None:
        located = _locate()
        if located is None:
            return None
        lat, lon, place = located
    current = _read_json(
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat}&longitude={lon}"
        "&current=temperature_2m,weather_code,is_day,wind_speed_10m&timezone=auto"
    )["current"]
    payload = {
        "latitude": lat,
        "longitude": lon,
        "place": place,
        "temperature": current["temperature_2m"],
        "code": current["weather_code"],
        "is_day": current.get("is_day", 1),
        "wind": current.get("wind_speed_10m"),
        "fetched": time.time(),
    }
    WEATHER_PATH.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    global _weather_cache, _weather_mtime
    _weather_cache = None
    _weather_mtime = None
    return payload


def weather_case(code):
    """Every Open-Meteo weather code, grouped into one drawing."""
    code = int(code)
    if code == 0:
        return "clear", "Clear"
    if code == 1:
        return "fair", "Fair"
    if code == 2:
        return "cloud", "Partly cloudy"
    if code == 3:
        return "cloud", "Overcast"
    if code == 48:
        return "frost", "Rime"
    if code == 45:
        return "fog", "Fog"
    if code in (56, 57):
        return "ice", "Freezing drizzle"
    if code in (51, 53, 55):
        return "drizzle", "Drizzle"
    if code in (66, 67):
        return "ice", "Freezing rain"
    if code in (61, 63, 65, 80, 81, 82):
        return "rain", "Rain"
    if code in (71, 73, 75, 77, 85, 86):
        return "snow", "Snow"
    if code in (95, 96, 99):
        return "storm", "Storm"
    return "cloud", "Cloudy"


def _celsius(report):
    try:
        return float(report.get("temperature"))
    except (TypeError, ValueError):
        return None


def weather_scene(report):
    """Which animation to play for the saved observation."""
    if not report or report.get("code") is None:
        return "wait", "Weather", (168, 163, 154, 255)
    kind, label = weather_case(report["code"])
    day = bool(report.get("is_day", 1))
    try:
        windy = float(report.get("wind")) >= 25
    except (TypeError, ValueError):
        windy = False
    temp = _celsius(report)
    # Plains of India, where this place is. Cold day is 16° or below,
    # a cold wave is 10° or below, heat starts at 40°, and severe heat at 45°.
    degree = None if temp is None else round(temp)
    icy = temp is not None and temp <= 0
    if kind == "storm":
        return "storm", label, (186, 206, 255, 255)
    if kind == "snow":
        return "snow", label, (230, 236, 244, 255)
    if kind == "ice" or (icy and kind in ("rain", "drizzle")):
        return "ice", label if kind == "ice" else "Freezing rain", (198, 220, 236, 255)
    if kind == "frost" or (degree is not None and degree <= 10 and kind in ("clear", "fair", "cloud", "fog")):
        return "frost", label if kind == "frost" else "Cold wave", (186, 214, 232, 255)
    if kind == "rain":
        return "rain", label, (126, 186, 232, 255)
    if kind == "drizzle":
        return "drizzle", label, (168, 206, 228, 255)
    if kind == "fog":
        return "fog", label, (176, 180, 184, 255)
    if degree is not None and degree >= 45 and kind in ("clear", "fair", "cloud"):
        return "scorch", "Severe heat", (255, 228, 186, 255)
    if degree is not None and degree >= 40 and kind in ("clear", "fair", "cloud"):
        return "heat", "Heat", (255, 196, 120, 255)
    if degree is not None and degree <= 16 and kind in ("clear", "fair", "cloud"):
        return "cold", "Cold", (176, 206, 224, 255)
    if windy:
        return "wind", "Wind", (150, 214, 186, 255)
    if kind == "clear" and day:
        return "sun", label, (255, 196, 96, 255)
    if kind == "clear":
        return "moon", label, (220, 228, 242, 255)
    if kind == "fair":
        return "fair", label, (255, 186, 110, 255)
    return "cloud", label, (186, 196, 210, 255)


def _soft_disc(image, cx, cy, radius, rgb, peak=255):
    reach = int(math.ceil(radius)) + 1
    width, height = image.size
    x0 = max(int(cx) - reach, 0)
    y0 = max(int(cy) - reach, 0)
    x1 = min(int(cx) + reach + 1, width)
    y1 = min(int(cy) + reach + 1, height)
    if x1 <= x0 or y1 <= y0 or radius <= 0:
        return
    ys, xs = np.mgrid[y0:y1, x0:x1]
    dist = np.hypot(xs - cx, ys - cy) / radius
    alpha = np.clip(np.rint(np.clip(1.0 - dist, 0, 1) ** 1.7 * peak), 0, 255).astype(np.uint8)
    if not alpha.any():
        return
    layer = np.empty((y1 - y0, x1 - x0, 4), dtype=np.uint8)
    layer[..., 0] = rgb[0]
    layer[..., 1] = rgb[1]
    layer[..., 2] = rgb[2]
    layer[..., 3] = alpha
    image.alpha_composite(Image.fromarray(layer, "RGBA"), (x0, y0))


def _rays(draw, cx, cy, inner, outer, t, color, width):
    for index in range(16):
        angle = t * 0.12 + index * (math.pi * 2) / 16
        reach = outer * (0.72 if index % 2 else 1.0)
        draw.line(
            (
                cx + math.cos(angle) * inner,
                cy + math.sin(angle) * inner,
                cx + math.cos(angle) * reach,
                cy + math.sin(angle) * reach,
            ),
            fill=color,
            width=width,
        )


def _cloud(image, cx, cy, scale, rgb, alpha):
    layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    blobs = (
        (-1.05, 0.22, 0.62, 0.36),
        (-0.42, -0.12, 0.5, 0.46),
        (0.22, -0.02, 0.68, 0.44),
        (0.86, 0.2, 0.46, 0.32),
        (-0.08, 0.3, 1.15, 0.3),
    )
    fill = rgb + (alpha,)
    for dx, dy, rx, ry in blobs:
        draw.ellipse(
            (cx + (dx - rx) * scale, cy + (dy - ry) * scale, cx + (dx + rx) * scale, cy + (dy + ry) * scale),
            fill=fill,
        )
    image.alpha_composite(layer)


def _drift(t, width, speed, phase, size):
    span = width + size * 2
    return ((t * speed + phase) % span) - size


def _stars(draw, width, height, t, scale):
    picker = random.Random(11)
    slide_x = drift(t + 20, max(width, 1))
    slide_y = drift(t * 0.73 + 30, max(height * 0.4, 1))
    for index in range(28):
        x = (picker.randrange(max(width, 1)) + slide_x) % max(width, 1)
        y = (picker.randrange(max(int(height * 0.8), 1)) + slide_y) % max(int(height * 0.8), 1)
        size = 0.7 + (index % 5) * 0.4
        twinkle = 0.4 + 0.6 * (0.5 + 0.5 * math.sin(t * (1.1 + (index % 4) * 0.25) + index))
        alpha = int(70 + 170 * twinkle)
        radius = max(0.7, size * scale * 0.65)
        color = (228, 234, 244, alpha)
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=color)
        if index % 7 == 0:
            arm = radius * 3.4
            faint = (228, 234, 244, alpha // 2)
            draw.line((x - arm, y, x + arm, y), fill=faint, width=1)
            draw.line((x, y - arm, x, y + arm), fill=faint, width=1)


def _crescent(image, cx, cy, radius):
    layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=(224, 230, 240, 255))
    cut = radius * 0.9
    draw.ellipse((cx - radius * 0.08, cy - cut, cx + radius * 1.5, cy + cut), fill=(0, 0, 0, 0))
    image.alpha_composite(layer)


def _rain(draw, width, height, t, scale, heavy=False, rgb=None):
    count = max(28, width // (14 if heavy else 26))
    ink = rgb if rgb is not None else ((150, 178, 204) if heavy else (176, 204, 222))
    for index in range(count):
        depth = index % 3
        length = (12 + depth * 11) * scale * (1.35 if heavy else 1)
        speed = (1.15 if heavy else 0.85) + depth * 0.28
        x = (index * 97 + 19 + drift(t + 15, max(width, 1))) % max(width, 1)
        y = -length + ((t * speed + (index * 0.173) % 1) % 1) * (height + length)
        slant = length * (0.28 if heavy else 0.16)
        alpha = 70 + depth * 55
        draw.line((x, y, x - slant, y + length), fill=ink + (alpha,), width=1 if depth == 0 else max(1, int(scale)))


def _frost(draw, width, height, t, scale, dense=False):
    """Ice crystals. They drift so the same pixels are not lit for long."""
    count = max(14, width // (18 if dense else 36))
    slide_x = drift(t + 4, max(width, 1))
    slide_y = drift(t * 0.67 + 9, max(height * 0.55, 1))
    for index in range(count):
        x = (index * 89 + 13 + slide_x) % max(width, 1)
        y = (index * 53 + 7 + slide_y) % max(height, 1)
        arm = (2.4 + (index % 4)) * scale
        alpha = 80 + (index % 5) * 30
        color = (206, 226, 240, alpha)
        draw.line((x - arm, y, x + arm, y), fill=color, width=1)
        draw.line((x, y - arm, x, y + arm), fill=color, width=1)
        if dense or index % 2 == 0:
            tilt = arm * 0.72
            draw.line((x - tilt, y - tilt, x + tilt, y + tilt), fill=color, width=1)
            draw.line((x - tilt, y + tilt, x + tilt, y - tilt), fill=color, width=1)


def _heat_sun(image, draw, t, width, height, scale, severe):
    """Harsh noon sun. The field stays black; only the sun and the shimmer are lit."""
    radius = max(18, height * (0.14 if severe else 0.11))
    cx = radius * 2.1 + drift(t + 70, max(width - radius * 4.2, 1))
    cy = radius * 1.6 + drift(t * 0.73 + 20, max(height * 0.36 - radius * 1.6, 1))
    ray = (255, 236, 210, 210) if severe else (255, 210, 140, 180)
    _rays(draw, cx, cy, radius * 1.2, radius * (2.8 if severe else 2.3), t, ray, max(2, int(round((2.4 if severe else 1.8) * scale))))
    _soft_disc(image, cx, cy, radius * (2.4 if severe else 1.9), (255, 186, 90), peak=110 if severe else 70)
    _soft_disc(image, cx, cy, radius, (255, 244, 220) if severe else (255, 220, 150), peak=255)
    for index in range(7 if severe else 4):
        y = height * (0.62 + index * 0.045) + drift(t * 0.73 + index, height * 0.04)
        span = (90 + index * 28) * scale
        x = ((t * (18 + index * 6) + index * 120) % (width + span)) - span
        alpha = 50 + index * 12
        draw.arc((x, y, x + span, y + 16 * scale), 200, 340, fill=(255, 214, 160, alpha), width=max(1, int(round(scale))))


def _winter_light(image, draw, t, width, height, scale, day):
    """A low, pale sun or moon. Winter light, not a warm summer disc."""
    radius = max(12, height * 0.075)
    cx = radius * 2.3 + drift(t + 80, max(width - radius * 4.6, 1))
    cy = radius * 1.8 + drift(t * 0.73 + 36, max(height * 0.42 - radius * 1.8, 1))
    if day:
        _rays(draw, cx, cy, radius * 1.15, radius * 1.9, t, (176, 206, 224, 150), max(1, int(round(1.4 * scale))))
        _soft_disc(image, cx, cy, radius * 1.8, (150, 186, 210), peak=46)
        _soft_disc(image, cx, cy, radius * 0.72, (232, 240, 246), peak=230)
        return
    _stars(draw, width, height, t, scale)
    _soft_disc(image, cx, cy, radius * 2.0, (140, 164, 196), peak=40)
    _crescent(image, cx, cy, radius)


def _snow(draw, width, height, t, scale):
    count = max(18, width // 32)
    for index in range(count):
        depth = index % 3
        phase = (index * 0.217) % 1
        y = ((t * (0.08 + depth * 0.035) + phase) % 1) * height
        sway = math.sin(t * 0.7 + index) * (8 + depth * 4) * scale
        x = (index * 61 + sway + drift(t + 12, max(width, 1))) % max(width, 1)
        radius = max(0.8, (1.1 + depth * 0.9) * scale * 0.55)
        draw.ellipse(
            (x - radius, y - radius, x + radius, y + radius),
            fill=(236, 240, 244, 150 + depth * 35),
        )


def _mist(image, t, scale):
    width, height = image.size
    layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    for index in range(8):
        y = (index + 0.35) * height / 8 + math.sin(t * 0.22 + index) * 10 * scale + drift(t * 0.73 + 6, height * 0.16)
        thick = height * (0.07 + (index % 3) * 0.012)
        shift = math.sin(t * 0.16 + index * 0.8) * 28 * scale
        draw.rectangle((shift, y, width + shift, y + thick), fill=(206, 210, 212, 28 + (index % 4) * 10))
    image.alpha_composite(layer)


def _gusts(draw, width, height, t, scale):
    for index in range(11):
        y = (index + 0.5) * height / 11 + math.sin(t * 0.6 + index) * 5 * scale + drift(t * 0.73 + 7, height * 0.08)
        span = (80 + (index % 4) * 55) * scale
        x = ((t * (46 + index * 12) + index * 150) % (width + span)) - span
        alpha = 60 + (index % 3) * 35
        draw.line((x, y, x + span, y - 3 * scale), fill=(186, 202, 198, alpha), width=max(1, int(round(1.3 * scale))))
        draw.line(
            (x + span * 0.7, y - 2 * scale, x + span, y - 3 * scale),
            fill=(232, 238, 234, min(255, alpha + 50)),
            width=max(1, int(round(scale))),
        )


def _bolt(draw, x, height, scale, color, width):
    jag = max(18 * scale, height * 0.03)
    marks = (0.02, 0.2, 0.38, 0.55, 0.74, 0.96)
    spine = []
    for index, mark in enumerate(marks):
        side = -1 if index % 2 else 1
        spine.append((x + side * jag * (0.35 if index % 3 else 1), height * mark))
    draw.line(spine, fill=color, width=width)
    fork = spine[3]
    draw.line(
        [fork, (fork[0] - jag * 1.3, height * 0.74), (fork[0] - jag * 0.7, height * 0.96)],
        fill=color,
        width=max(1, width - 1),
    )


def paint_weather(image, t):
    """Animated weather across the whole frame, behind the clock."""
    width, height = image.size
    scale = max(0.35, height / 540.0)
    report = weather_report()
    kind = weather_scene(report)[0]
    day = bool((report or {}).get("is_day", 1))
    draw = ImageDraw.Draw(image)
    # Pure black leaves the unused AMOLED pixels off. Colour stays in the weather itself.
    image.paste((0, 0, 0, 255), (0, 0, width, height))
    if kind == "sun":
        radius = max(18, height * 0.11)
        cx = radius * 2.4 + drift(t + 90, max(width - radius * 4.8, 1))
        cy = radius * 2.2 + drift(t * 0.73 + 60, max(height * 0.7 - radius * 2.2, 1))
        _rays(draw, cx, cy, radius * 1.25, radius * 2.5, t, (255, 196, 110, 180), max(2, int(round(2 * scale))))
        _soft_disc(image, cx, cy, radius * 2.1, (255, 170, 70), peak=90)
        _soft_disc(image, cx, cy, radius, (255, 214, 140), peak=255)
    elif kind == "moon":
        _stars(draw, width, height, t, scale)
        radius = max(16, height * 0.1)
        cx = radius * 2.6 + drift(t + 70, max(width - radius * 5.2, 1))
        cy = radius * 2.4 + drift(t * 0.73 + 40, max(height * 0.62 - radius * 2.4, 1))
        _soft_disc(image, cx, cy, radius * 2.4, (150, 170, 210), peak=56)
        _crescent(image, cx, cy, radius)
    elif kind == "fair":
        radius = max(14, height * 0.08)
        cx = radius * 2.2 + drift(t + 50, max(width - radius * 4.4, 1))
        cy = radius * 2 + drift(t * 0.73 + 25, max(height * 0.45 - radius * 2, 1))
        _rays(draw, cx, cy, radius * 1.2, radius * 2.1, t, (255, 196, 120, 150), max(2, int(round(1.6 * scale))))
        _soft_disc(image, cx, cy, radius, (255, 206, 130), peak=255)
        _cloud(image, _drift(t, width, 18 * scale, 40, 90 * scale), height * 0.55 + drift(t * 0.73 + 8, height * 0.16), 78 * scale, (214, 206, 196), 200)
    elif kind == "cloud":
        _cloud(image, _drift(t, width, 14 * scale, 0, 110 * scale), height * 0.22 + drift(t * 0.73 + 4, height * 0.12), 100 * scale, (186, 194, 204), 210)
        _cloud(image, _drift(t, width, 22 * scale, 280, 80 * scale), height * 0.46 + drift(t * 0.73 + 14, height * 0.12), 72 * scale, (150, 160, 172), 170)
        _cloud(image, _drift(t, width, 10 * scale, 520, 130 * scale), height * 0.68 + drift(t * 0.73 + 22, height * 0.12), 120 * scale, (120, 130, 142), 140)
    elif kind == "fog":
        _mist(image, t, scale)
    elif kind == "drizzle":
        _rain(draw, width, height, t, scale, heavy=False)
    elif kind == "rain":
        _rain(draw, width, height, t * 1.15, scale, heavy=True)
    elif kind == "snow":
        _frost(draw, width, height, t, scale, dense=False)
        _snow(draw, width, height, t, scale)
    elif kind == "cold":
        _winter_light(image, draw, t, width, height, scale, day)
        _frost(draw, width, height, t, scale, dense=False)
    elif kind == "heat":
        _heat_sun(image, draw, t, width, height, scale, severe=False)
    elif kind == "scorch":
        _heat_sun(image, draw, t, width, height, scale, severe=True)
    elif kind == "frost":
        _winter_light(image, draw, t, width, height, scale, day)
        _frost(draw, width, height, t, scale, dense=True)
    elif kind == "ice":
        _rain(draw, width, height, t * 0.85, scale, heavy=True, rgb=(214, 228, 238))
        _frost(draw, width, height, t, scale, dense=True)
    elif kind == "storm":
        _cloud(image, _drift(t, width, 12 * scale, 30, 140 * scale), height * 0.12 + drift(t * 0.73 + 9, height * 0.16), 130 * scale, (28, 34, 48), 220)
        _rain(draw, width, height, t, scale, heavy=True)
        beat = t % 3.6
        if beat < 0.38:
            if beat < 0.1:
                flash = Image.new("RGBA", image.size, (0, 0, 0, 0))
                ImageDraw.Draw(flash).rectangle((0, 0, width, height), fill=(198, 214, 245, 48))
                image.alpha_composite(flash)
            anchor = width * 0.15 + drift(t + (4 if beat < 0.2 else 16), max(width * 0.7, 1))
            thick = max(2, int(round(4 * scale)))
            _bolt(draw, anchor, height, scale, (150, 186, 255, 255), thick + 2)
            _bolt(draw, anchor, height, scale, (255, 255, 255, 255), max(1, thick - 1))
    elif kind == "wind":
        _gusts(draw, width, height, t, scale)

def _weather_behind(clock, t):
    """Full-screen weather, with the clock figures kept on top."""
    weather = Image.new("RGBA", clock.size, (0, 0, 0, 255))
    paint_weather(weather, t)
    red, green, blue, alpha = clock.split()
    keep = ImageChops.lighter(ImageChops.lighter(red, green), blue).point(lambda p: 255 if p > 12 else 0)
    clock.putalpha(ImageChops.multiply(alpha, keep))
    weather.alpha_composite(clock)
    return weather


def render_clock(width, height, now, t, style=None):
    if style is None:
        style = clock_style()
    apply_motion(style)
    if _motion["id"] == "points" and not point_phase(t)[1]:
        if style.get("theme") == "weather":
            image = Image.new("RGBA", (width, height), (0, 0, 0, 255))
            paint_weather(image, t)
            return image
        return Image.new("RGBA", (width, height), (0, 0, 0, 255))
    _with_reading["on"] = style.get("theme") == "weather"
    face = style.get("face") or "orbit"
    hour12 = bool(style.get("hour12", False))
    render = RENDERERS.get(face)
    if render is not None:
        image = render(width, height, now, t, hour12)
        if style.get("theme") == "weather":
            image = _weather_behind(image, t)
        _with_reading["on"] = False
        draw_tasks(image, style.get("todos"))
        return image
    show_ring = True
    show_date = True
    show_day = True

    s = height / 540.0
    image = Image.new("RGBA", (width, height), (0, 0, 0, 255))
    draw = ImageDraw.Draw(image)

    ring = 292 * s if show_ring else 0
    gap = 46 * s if show_ring else 0
    pad = 20 * s
    time_face = font(132 * s, 250)
    second_face = font(50 * s, 250)
    date_face = font(16 * s, 460)
    meta_face = font(12 * s, 580)
    date_track = 1.5 * s
    meta_track = 1.4 * s

    hours = now.strftime("%I" if hour12 else "%H")
    minutes = now.strftime("%M")
    seconds = now.strftime("%S")
    parts = []
    if show_date:
        parts.append(f"{now.strftime('%A').upper()}  ·  {now.day} {now.strftime('%B').upper()}")
    if hour12:
        parts.append(now.strftime("%p"))
    if _with_reading["on"]:
        reading = _temperature_text()
        if reading:
            parts.append(reading)
    date = "   ·   ".join(parts)

    cell = max(time_face.getlength(ch) for ch in "0123456789")
    colon_w = time_face.getlength(":")
    colon_gap = 7 * s
    time_w = cell * 4 + colon_w + colon_gap * 2
    time_box = time_face.getbbox("8", anchor="ls")

    date_w = text_width(date, date_face, date_track) if date else 0
    date_box = date_face.getbbox("H", anchor="ls") if date else (0, 0, 0, 0)
    meta_box = meta_face.getbbox("DAY%", anchor="ls")
    meta_h = meta_box[3] - meta_box[1]

    day_frac = (
        now.hour * 3600 + now.minute * 60 + now.second + now.microsecond / 1e6
    ) / 86400
    pct = f"{round(day_frac * 100)}%"
    day_w = text_width("DAY", meta_face, meta_track)
    pct_w = text_width(pct, meta_face, meta_track)

    block_w = time_w
    if date:
        block_w = max(block_w, date_w)
    if show_day:
        block_w = max(block_w, day_w + pct_w + 72 * s)

    # With the ring, the figures sit on its center. Without it, they stack from the top.
    if show_ring:
        time_baseline = -(time_box[1] + time_box[3]) / 2 - 8 * s
    else:
        time_baseline = -time_box[1]
    cursor = time_baseline + time_box[3]
    date_baseline = None
    if date:
        date_baseline = cursor + 12 * s - date_box[1]
        cursor = date_baseline + date_box[3]
    row_local = None
    if show_day:
        row_local = cursor + 16 * s + meta_h / 2
        cursor = row_local + meta_h / 2
    text_top = time_baseline + time_box[1]
    if show_ring:
        top = min(-ring / 2, text_top)
        bottom = max(ring / 2, cursor + 4 * s)
    else:
        top = text_top
        bottom = cursor + 4 * s
    group_w = ring + gap + block_w
    group_h = bottom - top

    gx, gy = place(t, width, height, group_w, group_h, pad)
    cy = gy - top
    text_x = gx + ring + gap

    digit_mid = (time_box[1] + time_box[3]) / 2
    glow_at = (gx + ring * 0.85, cy) if show_ring else (text_x + block_w * 0.4, cy + time_baseline + digit_mid)
    sprite = glow_sprite((ring or block_w) * 1.6)
    image.alpha_composite(
        sprite,
        (int(glow_at[0] - sprite.width / 2), int(glow_at[1] - sprite.height / 2)),
    )

    if show_ring:
        cx = gx + ring / 2
        outer = ring / 2 - 8 * s
        arc_r = ring / 2 - 36 * s
        for i in range(12):
            ang = math.radians(-90 + i * 30)
            length = 18 * s if i % 3 == 0 else 11 * s
            inner = outer - length
            draw.line(
                (
                    cx + math.cos(ang) * inner,
                    cy + math.sin(ang) * inner,
                    cx + math.cos(ang) * outer,
                    cy + math.sin(ang) * outer,
                ),
                fill=INK if i % 3 == 0 else TICK,
                width=max(2, int(round(2.4 * s))),
            )
        box = (cx - arc_r, cy - arc_r, cx + arc_r, cy + arc_r)
        stroke = max(2, int(round(3.2 * s)))
        draw.arc(box, 0, 360, fill=TRACK, width=stroke)
        sec_frac = (now.second + now.microsecond / 1e6) / 60.0
        sweep = sec_frac * 360
        if sweep > 0.4:
            draw.arc(box, -90, -90 + sweep, fill=INK, width=stroke)
        theta = math.radians(-90 + sweep)
        dx = cx + math.cos(theta) * arc_r
        dy = cy + math.sin(theta) * arc_r
        dot = 5.0 * s
        halo = 14 * s
        draw.ellipse((dx - halo, dy - halo, dx + halo, dy + halo), fill=(242, 240, 235, 48))
        draw.ellipse((dx - dot, dy - dot, dx + dot, dy + dot), fill=INK)
        draw.text((cx, cy + time_baseline + digit_mid), seconds, font=second_face, fill=INK, anchor="mm")

    time_y = cy + time_baseline
    colon_box = time_face.getbbox(":", anchor="ls")
    colon_shift = digit_mid - (colon_box[1] + colon_box[3]) / 2
    draw_tabular(draw, hours, text_x, time_y, time_face, INK, anchor="ls")
    colon_x = text_x + cell * 2 + colon_gap
    draw.text((colon_x, time_y + colon_shift), ":", font=time_face, fill=INK, anchor="ls")
    draw_tabular(draw, minutes, colon_x + colon_w + colon_gap, time_y, time_face, INK, anchor="ls")

    if date_baseline is not None:
        draw_tracked(draw, date, text_x, cy + date_baseline, date_face, MUTED, date_track, anchor="ls")

    if row_local is not None:
        row_y = cy + row_local
        draw_tracked(draw, "DAY", text_x, row_y, meta_face, QUIET, meta_track, anchor="lm")
        draw_tracked(
            draw,
            pct,
            text_x + block_w - pct_w,
            row_y,
            meta_face,
            QUIET,
            meta_track,
            anchor="lm",
        )
        bar_x0 = text_x + day_w + 14 * s
        bar_x1 = text_x + block_w - pct_w - 14 * s
        if bar_x1 - bar_x0 > 24 * s:
            bar_w = max(2, int(round(3 * s)))
            draw.line((bar_x0, row_y, bar_x1, row_y), fill=TRACK, width=bar_w)
            fill_to = bar_x0 + (bar_x1 - bar_x0) * day_frac
            if fill_to - bar_x0 > 1.5 * s:
                draw.line((bar_x0, row_y, fill_to, row_y), fill=INK, width=bar_w)

    if style.get("theme") == "weather":
        image = _weather_behind(image, t)
    _with_reading["on"] = False
    draw_tasks(image, style.get("todos"))
    draw_call_overlay(image, style.get("call") if "call" in style else active_call())
    return image


def pil_to_pixbuf(image):
    rgb = image.convert("RGB")
    width, height = rgb.size
    raw = rgb.tobytes()
    stride = width * 3
    if stride % 4:
        pad = 4 - (stride % 4)
        stride += pad
        blank = b"\x00" * pad
        raw = b"".join(raw[y * width * 3 : (y + 1) * width * 3] + blank for y in range(height))
    data = GLib.Bytes.new(raw)
    pixbuf = GdkPixbuf.Pixbuf.new_from_bytes(
        data,
        GdkPixbuf.Colorspace.RGB,
        False,
        8,
        width,
        height,
        stride,
    )
    return pixbuf, data


class Clock(Gtk.Window):
    """Borderless surface on the phone output. Not a desktop window."""

    def __init__(self, monitor_index, geo):
        super().__init__(title="phone-clock")
        self.set_type_hint(Gdk.WindowTypeHint.SPLASHSCREEN)
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_keep_above(True)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_accept_focus(False)
        self.set_focus_on_map(False)
        self.set_app_paintable(True)
        self.set_default_size(geo.width, geo.height)
        self._monitor_index = monitor_index
        self._geo = geo
        self._origin = time.monotonic()
        self._frame = None
        self._hold = None

        css = Gtk.CssProvider()
        css.load_from_data(b"window, image { background-color: #000000; }")
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(),
            css,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

        self.view = Gtk.Image()
        self.view.set_size_request(geo.width, geo.height)
        self.add(self.view)
        self.connect("realize", self._on_realize)
        self.connect("destroy", self._on_destroy)

    def _on_destroy(self, _widget):
        unload_stay_script()
        Gtk.main_quit()

    def _load_weather(self):
        try:
            refresh_weather()
        except Exception as exc:
            print(f"weather: {exc}", file=sys.stderr)

    def _load_weather_later(self):
        threading.Thread(target=self._load_weather, daemon=True).start()
        return True

    def _pin(self):
        load_stay_script()
        pin_to_phone()
        return False

    def _on_realize(self, _widget):
        self.stick()
        self._place_on_phone()
        threading.Thread(target=self._load_weather, daemon=True).start()
        GLib.timeout_add(10 * 60 * 1000, self._load_weather_later)
        GLib.timeout_add(50, self._pin)
        GLib.timeout_add(400, self._pin)
        GLib.timeout_add(1000, self._stay_on_phone)
        GLib.timeout_add(FRAME_MS, self._tick)

    def _place_on_phone(self):
        found = phone_monitor(Gdk.Display.get_default())
        if found is None:
            return False
        index, _monitor, geo = found
        self._monitor_index = index
        self._geo = geo
        self.move(geo.x, geo.y)
        self.resize(geo.width, geo.height)
        self.fullscreen_on_monitor(Gdk.Screen.get_default(), index)
        return True

    def _stay_on_phone(self):
        found = phone_monitor(Gdk.Display.get_default())
        if found is None:
            return True
        index, _monitor, geo = found
        self._monitor_index = index
        self._geo = geo
        window = self.get_window()
        if window is None:
            return True
        x, y = window.get_root_origin()
        if abs(x - geo.x) > 40 or abs(y - geo.y) > 40:
            self._place_on_phone()
        return True

    def _tick(self):
        width = self.get_allocated_width()
        height = self.get_allocated_height()
        if width < 100 or height < 100:
            width = self._geo.width
            height = self._geo.height
        frame = render_clock(width, height, datetime.now(), time.monotonic() - self._origin, clock_style())
        pixbuf, hold = pil_to_pixbuf(frame)
        self._frame = frame
        self._hold = hold
        self.view.set_from_pixbuf(pixbuf)
        return True


def main():
    GLib.set_prgname("phone-clock")
    Gtk.Window.set_auto_startup_notification(False)
    display = Gdk.Display.get_default()
    found = phone_monitor(display, log=True)
    if found is None:
        print("Virtual phone output not found", file=sys.stderr)
        return 1
    index, _monitor, geo = found
    print(f"clock on monitor {index} {geo.x},{geo.y} {geo.width}x{geo.height}", flush=True)
    win = Clock(index, geo)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
