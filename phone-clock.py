#!/usr/bin/env python3
"""Black phone screen with a digital clock that glides to a new spot every 3 seconds."""

import random
import subprocess
import sys
import tempfile
from datetime import datetime

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk

HOP_MS = 3000
STEP_MS = 40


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
var wins = workspace.windowList();
for (var i = 0; i < wins.length; i++) {
    var w = wins[i];
    if (w.caption === "phone-clock") {
        var outs = workspace.screens;
        for (var s = 0; s < outs.length; s++) {
            if (outs[s].name.indexOf("phone") !== -1) {
                var g = outs[s].geometry;
                w.noBorder = true;
                w.keepAbove = true;
                w.fullScreen = false;
                var geo = w.frameGeometry;
                geo.x = g.x;
                geo.y = g.y;
                geo.width = g.width;
                geo.height = g.height;
                w.frameGeometry = geo;
                w.fullScreen = true;
                print("CLOCKPIN " + outs[s].name + " " + g.width + "x" + g.height);
            }
        }
    }
}
"""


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


class Clock(Gtk.Window):
    def __init__(self, monitor_index, geo):
        super().__init__(title="phone-clock")
        self.set_decorated(False)
        self.set_keep_above(True)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.screen_w = geo.width
        self.screen_h = geo.height

        css = Gtk.CssProvider()
        css.load_from_data(
            b"""
            window { background-color: #000000; }
            #time { color: #e8e8e8; font-family: "Noto Sans Mono"; font-size: 72px; }
            #date { color: #8f8f8f; font-family: "Noto Sans"; font-size: 18px; }
            """
        )
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(),
            css,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

        self.fixed = Gtk.Fixed()
        self.add(self.fixed)
        block = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.time = Gtk.Label(label="00:00:00")
        self.time.set_name("time")
        self.date = Gtk.Label(label="")
        self.date.set_name("date")
        block.add(self.time)
        block.add(self.date)
        self.block = block
        self.fixed.put(block, 24, 24)

        self.x = 24.0
        self.y = 24.0
        self.sx = 24.0
        self.sy = 24.0
        self.tx = 24.0
        self.ty = 24.0
        self.elapsed = HOP_MS
        self.bw = 420
        self.bh = 110

        self.connect("realize", self._on_realize, monitor_index)
        self.connect("destroy", Gtk.main_quit)

    def _on_realize(self, _widget, monitor_index):
        self.fullscreen_on_monitor(self.get_screen(), monitor_index)
        self.update_text()
        self.block.show_all()
        alloc = self.block.get_allocation()
        if alloc.width > 1:
            self.bw = alloc.width
            self.bh = alloc.height
        GLib.timeout_add(200, pin_to_phone)
        GLib.timeout_add(STEP_MS, self.step)

    def update_text(self):
        now = datetime.now()
        self.time.set_text(now.strftime("%H:%M:%S"))
        self.date.set_text(now.strftime("%A, %d %b"))

    def pick(self):
        margin = 20
        w = max(self.screen_w - self.bw - margin, margin)
        h = max(self.screen_h - self.bh - margin, margin)
        return random.randint(margin, w), random.randint(margin, h)

    def step(self):
        self.elapsed += STEP_MS
        if self.elapsed >= HOP_MS:
            alloc = self.block.get_allocation()
            if alloc.width > 1:
                self.bw = alloc.width
                self.bh = alloc.height
            self.sx, self.sy = self.x, self.y
            self.tx, self.ty = self.pick()
            if abs(self.tx - self.sx) + abs(self.ty - self.sy) < min(self.screen_w, self.screen_h) / 3:
                self.tx, self.ty = self.pick()
            self.elapsed = 0
            self.update_text()
        t = self.elapsed / HOP_MS
        # smoothstep so it eases in and out over the 3 seconds
        t = t * t * (3 - 2 * t)
        self.x = self.sx + (self.tx - self.sx) * t
        self.y = self.sy + (self.ty - self.sy) * t
        self.fixed.move(self.block, int(self.x), int(self.y))
        if int(self.elapsed / STEP_MS) % 25 == 0:
            self.update_text()
        return True


def main():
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
