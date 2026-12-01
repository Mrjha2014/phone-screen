#!/usr/bin/env python3
"""Ambient clock for the phone panel.

One instrument on a black field: a seconds ring, large light figures,
and how much of the day is already gone. The group drifts so the same
pixels are never lit for long.
"""

import math
import subprocess
import sys
import tempfile
import time
from datetime import datetime

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk
from PIL import Image, ImageDraw, ImageFont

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


def phone_monitor(display):
    found = None
    for i in range(display.get_n_monitors()):
        monitor = display.get_monitor(i)
        geo = monitor.get_geometry()
        model = monitor.get_model() or ""
        print(
            f"monitor {i} model={model!r} {geo.x},{geo.y} {geo.width}x{geo.height}",
            flush=True,
        )
        if "phone" in model.lower() or (found is None and geo.x != 0):
            found = (i, monitor, geo)
    return found


PIN_JS = r"""
function phoneScreen() {
    var outs = workspace.screens;
    var fallback = null;
    for (var s = 0; s < outs.length; s++) {
        var name = outs[s].name || "";
        var g = outs[s].geometry;
        if (name.indexOf("phone") !== -1) {
            return outs[s];
        }
        if (g.x !== 0 || g.y !== 0) {
            fallback = outs[s];
        }
    }
    return fallback;
}

var screen = phoneScreen();
if (screen) {
    var wins = workspace.windowList();
    for (var i = 0; i < wins.length; i++) {
        var w = wins[i];
        if (w.caption === "phone-clock") {
            w.noBorder = true;
            w.keepAbove = true;
            w.minimized = false;
            w.fullScreen = true;
            try { w.onAllDesktops = true; } catch (e) {}
            try { w.skipTaskbar = true; } catch (e) {}
            try { w.skipPager = true; } catch (e) {}
            try { w.skipSwitcher = true; } catch (e) {}
            try { workspace.raiseWindow(w); } catch (e) {}
            var g = w.frameGeometry;
            print("CLOCKPIN " + screen.name + " " + g.x + "," + g.y + " " + g.width + "x" + g.height
                + " all=" + w.onAllDesktops + " switcher=" + w.skipSwitcher);
        }
    }
}
"""


STAY_JS = r"""
function phoneScreen() {
    var outs = workspace.screens;
    var fallback = null;
    for (var s = 0; s < outs.length; s++) {
        var name = outs[s].name || "";
        var g = outs[s].geometry;
        if (name.indexOf("phone") !== -1) {
            return outs[s];
        }
        if (g.x !== 0 || g.y !== 0) {
            fallback = outs[s];
        }
    }
    return fallback;
}

function holdClock() {
    var wins = workspace.windowList();
    for (var i = 0; i < wins.length; i++) {
        var w = wins[i];
        if (w.caption !== "phone-clock") {
            continue;
        }
        w.noBorder = true;
        w.keepAbove = true;
        w.minimized = false;
        w.fullScreen = true;
        try { w.onAllDesktops = true; } catch (e) {}
        try { w.skipTaskbar = true; } catch (e) {}
        try { w.skipPager = true; } catch (e) {}
        try { w.skipSwitcher = true; } catch (e) {}
        try { workspace.raiseWindow(w); } catch (e) {}
        var g = w.frameGeometry;
        var screen = phoneScreen();
        print("CLOCKHOLD " + (screen ? screen.name : "?") + " " + g.x + "," + g.y
            + " all=" + w.onAllDesktops + " desk=" + (workspace.currentDesktop ? workspace.currentDesktop.name : "?"));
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


def place(t, width, height, group_w, group_h, pad):
    return (
        pad + drift(t, max(width - group_w - pad * 2, 0)),
        pad + drift(t * 0.73 + 18.0, max(height - group_h - pad * 2, 0)),
    )


def caption_text(now, hour12):
    text = f"{now.strftime('%A').upper()}  ·  {now.day} {now.strftime('%B').upper()}"
    if hour12:
        text += f"  ·  {now.strftime('%p')}"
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


def render_clock(width, height, now, t, style=None):
    if style is None:
        style = clock_style()
    face = style.get("face") or "orbit"
    hour12 = bool(style.get("hour12", False))
    if face == "stack":
        image = render_stack(width, height, now, t, hour12)
        draw_tasks(image, style.get("todos"))
        return image
    if face == "hands":
        image = render_hands(width, height, now, t, hour12)
        draw_tasks(image, style.get("todos"))
        return image
    if face == "sweep":
        image = render_sweep(width, height, now, t, hour12)
        draw_tasks(image, style.get("todos"))
        return image
    if face == "hue":
        image = render_hue(width, height, now, t, hour12)
        draw_tasks(image, style.get("todos"))
        return image
    if face == "blocks":
        image = render_blocks(width, height, now, t, hour12)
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

    gx = pad + drift(t, max(width - group_w - pad * 2, 0))
    gy = pad + drift(t * 0.73 + 18.0, max(height - group_h - pad * 2, 0))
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

    draw_tasks(image, style.get("todos"))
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

    def _pin(self):
        load_stay_script()
        pin_to_phone()
        return False

    def _on_realize(self, _widget):
        self.stick()
        self.resize(self._geo.width, self._geo.height)
        self.fullscreen_on_monitor(Gdk.Screen.get_default(), self._monitor_index)
        GLib.timeout_add(50, self._pin)
        GLib.timeout_add(400, self._pin)
        GLib.timeout_add(FRAME_MS, self._tick)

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
    found = phone_monitor(display)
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
