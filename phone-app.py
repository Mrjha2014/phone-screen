#!/usr/bin/env python3
"""Desktop control for the phone display, its idle behavior, and the clock."""

import importlib.util
import sys
import time
from datetime import datetime
from pathlib import Path

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk
from PIL import Image, ImageDraw

import session as engine
from session import Session
from settings import load, save

ROOT = Path(__file__).resolve().parent
ICON = ROOT / "phone-screen.png"
APP_DESKTOP = Path.home() / ".local" / "share" / "applications" / "phone-screen.desktop"
AUTOSTART_DESKTOP = Path.home() / ".config" / "autostart" / "phone-screen.desktop"

RESOLUTIONS = ("2400x1080", "1600x720", "1200x540")

CSS = b"""
window {
    background-color: #101010;
    color: #f2f0eb;
    font-family: "Ubuntu Sans", sans-serif;
}
scrolledwindow, viewport, box {
    background-color: #101010;
}
label { color: #f2f0eb; }
label.muted { color: #a39e96; }
label.quiet { color: #7a756d; font-size: 12px; }
label.section {
    color: #8a847c;
    font-size: 11px;
    font-weight: 600;
}
label.hero { font-size: 22px; }
label.live { color: #e7d3b0; }
label.bad { color: #e2a898; }
#preview {
    background-color: #000000;
}
button {
    background-image: none;
    background-color: #1c1c1c;
    color: #f2f0eb;
    border: 1px solid #2e2e2e;
    border-radius: 8px;
    padding: 8px 12px;
    box-shadow: none;
}
button:hover { background-color: #262626; }
button:disabled { color: #6e6a64; }
button.primary {
    background-color: #f2f0eb;
    color: #141414;
    border: none;
    padding: 11px 12px;
}
button.primary:hover { background-color: #ffffff; }
button.primary:disabled {
    background-color: #3a3a3a;
    color: #8a8a8a;
}
entry {
    background-color: #1a1a1a;
    color: #f2f0eb;
    border: 1px solid #2e2e2e;
    border-radius: 6px;
    padding: 4px 8px;
    box-shadow: none;
}
entry:focus { border-color: #8a847c; }
combobox button {
    background-color: #1a1a1a;
    border-radius: 6px;
}
scale {
    color: #f2f0eb;
}
scale trough {
    background-color: #2a2a2a;
    background-image: none;
    border: none;
    min-height: 4px;
    border-radius: 99px;
}
scale trough highlight,
scale highlight {
    background-color: #f2f0eb;
    background-image: none;
    border: none;
    border-radius: 99px;
}
scale slider {
    background-color: #f2f0eb;
    background-image: none;
    border: none;
    min-width: 14px;
    min-height: 14px;
    border-radius: 99px;
}
switch {
    background-color: #2c2c2c;
    border: none;
    border-radius: 99px;
    min-width: 40px;
    min-height: 22px;
}
switch slider {
    background-color: #c8c4bc;
    border-radius: 99px;
    min-width: 16px;
    min-height: 16px;
}
switch:checked { background-color: #f2f0eb; }
switch:checked slider { background-color: #161616; }
"""


def load_clock():
    spec = importlib.util.spec_from_file_location("phoneclock", ROOT / "phone-clock.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def format_wait(seconds):
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} seconds"
    minutes, rem = divmod(seconds, 60)
    if rem == 0:
        unit = "minute" if minutes == 1 else "minutes"
        return f"{minutes} {unit}"
    return f"{minutes} min {rem} sec"


def build_icon(path, size=128):
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    pad = size * 0.06
    draw.rounded_rectangle(
        (pad, pad, size - pad, size - pad),
        radius=size * 0.24,
        fill=(14, 14, 14, 255),
    )
    cx, cy, radius = size * 0.36, size * 0.55, size * 0.2
    stroke = max(2, size // 28)
    box = (cx - radius, cy - radius, cx + radius, cy + radius)
    draw.arc(box, 0, 360, fill=(70, 68, 64, 255), width=stroke)
    draw.arc(box, 200, 340, fill=(242, 240, 235, 255), width=stroke + 1)
    dot = size * 0.035
    dx, dy = cx + radius * 0.78, cy - radius * 0.62
    draw.ellipse((dx - dot, dy - dot, dx + dot, dy + dot), fill=(242, 240, 235, 255))
    text_x = size * 0.62
    draw.rounded_rectangle(
        (text_x, size * 0.40, size * 0.86, size * 0.47),
        radius=2,
        fill=(242, 240, 235, 255),
    )
    draw.rounded_rectangle(
        (text_x, size * 0.54, size * 0.78, size * 0.59),
        radius=2,
        fill=(168, 163, 154, 255),
    )
    image.save(path)


def desktop_file(exec_args, icon):
    return (
        "[Desktop Entry]\n"
        "Version=1.0\n"
        "Type=Application\n"
        "Name=Phone Screen\n"
        "GenericName=Phone as a second screen\n"
        "Comment=Start the phone display and control its clock and idle behavior\n"
        f"Exec={exec_args}\n"
        f"Icon={icon}\n"
        "Terminal=false\n"
        "Categories=Utility;Settings;\n"
        "StartupNotify=true\n"
        "StartupWMClass=phone-screen\n"
    )


def install_launcher():
    if not ICON.exists():
        build_icon(ICON)
    APP_DESKTOP.parent.mkdir(parents=True, exist_ok=True)
    script = ROOT / "phone-app.py"
    APP_DESKTOP.write_text(desktop_file(f"{sys.executable} {script}", ICON), encoding="utf-8")


def install_autostart(enabled):
    if not enabled:
        try:
            AUTOSTART_DESKTOP.unlink()
        except OSError:
            pass
        return
    AUTOSTART_DESKTOP.parent.mkdir(parents=True, exist_ok=True)
    script = ROOT / "phone-app.py"
    AUTOSTART_DESKTOP.write_text(
        desktop_file(f"{sys.executable} {script} --start", ICON),
        encoding="utf-8",
    )


def split_row(title, widget):
    line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
    label = Gtk.Label(label=title, xalign=0)
    label.set_halign(Gtk.Align.START)
    label.set_hexpand(True)
    widget.set_halign(Gtk.Align.END)
    line.pack_start(label, True, True, 0)
    line.pack_start(widget, False, False, 0)
    return line


class ControlWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Phone Screen")
        self.set_default_size(460, 660)
        install_launcher()
        try:
            self.set_icon_from_file(str(ICON))
        except Exception:
            pass

        css = Gtk.CssProvider()
        css.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(),
            css,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

        self.clock = load_clock()
        self.settings = load()
        self.session = Session(self._on_session)
        self.session.configure(self.settings)
        self._loading = True
        self._hold = None
        self._bright_hold = 0
        self._external = False
        self._pulse_n = 0

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroll = scroll
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        page.set_margin_start(22)
        page.set_margin_end(22)
        page.set_margin_top(20)
        page.set_margin_bottom(24)
        scroll.add(page)
        root.pack_start(scroll, True, True, 0)
        self.add(root)

        title = Gtk.Label(label="Phone", xalign=0)
        title.get_style_context().add_class("hero")
        page.pack_start(title, False, False, 0)
        sub = Gtk.Label(label="Second screen, idle behavior, and clock", xalign=0)
        sub.get_style_context().add_class("muted")
        sub.set_margin_bottom(16)
        page.pack_start(sub, False, False, 0)

        self.state_label = Gtk.Label(label="Display off", xalign=0)
        page.pack_start(self.state_label, False, False, 0)
        self.detail_label = Gtk.Label(label="Plug in the phone, then start.", xalign=0)
        self.detail_label.set_line_wrap(True)
        self.detail_label.set_xalign(0)
        self.detail_label.set_max_width_chars(42)
        self.detail_label.get_style_context().add_class("muted")
        self.detail_label.set_margin_bottom(14)
        page.pack_start(self.detail_label, False, False, 0)

        self.primary = Gtk.Button(label="Start display")
        self.primary.get_style_context().add_class("primary")
        self.primary.connect("clicked", self._on_primary)
        page.pack_start(self.primary, False, False, 0)

        display = self._section(page, "Display")
        self.resolution = Gtk.ComboBoxText()
        for item in RESOLUTIONS:
            self.resolution.append(item, item.replace("x", " × "))
        if self.settings["resolution"] not in RESOLUTIONS:
            value = self.settings["resolution"]
            self.resolution.append(value, value.replace("x", " × "))
        self.resolution.set_active_id(self.settings["resolution"])
        self.resolution.connect("changed", self._on_choice)
        self.resolution.set_size_request(150, -1)
        display.pack_start(split_row("Resolution", self.resolution), False, False, 0)

        self.port = Gtk.SpinButton.new_with_range(1, 65535, 1)
        self.port.set_value(self.settings["port"])
        self.port.set_numeric(True)
        self.port.connect("value-changed", self._on_choice)
        display.pack_start(split_row("Port", self.port), False, False, 0)

        pass_row = Gtk.Box(spacing=8)
        self.password = Gtk.Entry()
        self.password.set_visibility(False)
        self.password.set_text(self.settings["password"])
        self.password.set_width_chars(12)
        self.password.connect("changed", self._on_choice)
        reveal = Gtk.Button(label="Show")
        reveal.connect("clicked", self._toggle_password)
        self._reveal = reveal
        pass_row.pack_start(self.password, False, False, 0)
        pass_row.pack_start(reveal, False, False, 0)
        display.pack_start(split_row("Password", pass_row), False, False, 0)

        vnc = Gtk.Box(spacing=8)
        self.vnc_label = Gtk.Label(xalign=0)
        self.vnc_label.get_style_context().add_class("quiet")
        copy = Gtk.Button(label="Copy")
        copy.connect("clicked", self._copy_vnc)
        vnc.pack_start(self.vnc_label, False, False, 0)
        vnc.pack_end(copy, False, False, 0)
        vnc.set_margin_top(2)
        display.pack_start(vnc, False, False, 0)
        self._paint_vnc()

        behavior = self._section(page, "When you leave")
        idle_line = Gtk.Box(spacing=12)
        idle_name = Gtk.Label(label="Wait", xalign=0)
        idle_name.set_hexpand(True)
        self.idle_value = Gtk.Label(label=format_wait(self.settings["idle_secs"]))
        self.idle_value.get_style_context().add_class("muted")
        idle_line.pack_start(idle_name, True, True, 0)
        idle_line.pack_start(self.idle_value, False, False, 0)
        behavior.pack_start(idle_line, False, False, 0)
        self.idle = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 15, 600, 15)
        self.idle.set_value(self.settings["idle_secs"])
        self.idle.set_draw_value(False)
        self.idle.set_hexpand(True)
        self.idle.connect("value-changed", self._on_idle)
        self.idle.connect("button-release-event", self._commit_idle)
        behavior.pack_start(self.idle, False, False, 0)

        self.mode = Gtk.ComboBoxText()
        self.mode.append("dim", "Dim and show the clock")
        self.mode.append("sleep", "Turn the screen off")
        self.mode.set_active_id(self.settings["mode"])
        self.mode.connect("changed", self._on_choice)
        self.mode.set_size_request(210, -1)
        behavior.pack_start(split_row("Then", self.mode), False, False, 0)

        self.stay = Gtk.Switch()
        self.stay.set_active(self.settings["stay_awake"])
        self.stay.connect("notify::active", self._on_switch)
        behavior.pack_start(split_row("Stay awake on USB", self.stay), False, False, 0)

        bright_line = Gtk.Box(spacing=12)
        bright_name = Gtk.Label(label="Brightness", xalign=0)
        bright_name.set_hexpand(True)
        self.bright_value = Gtk.Label(label="—")
        self.bright_value.get_style_context().add_class("muted")
        bright_line.pack_start(bright_name, True, True, 0)
        bright_line.pack_start(self.bright_value, False, False, 0)
        behavior.pack_start(bright_line, False, False, 0)
        self.bright = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 4095, 50)
        self.bright.set_value(self.settings.get("saved") or 2000)
        self.bright.set_draw_value(False)
        self.bright.connect("value-changed", self._on_bright_slide)
        self.bright.connect("button-press-event", self._hold_bright)
        self.bright.connect("button-release-event", self._commit_bright)
        behavior.pack_start(self.bright, False, False, 0)

        actions = Gtk.Box(spacing=8)
        self.dim_button = Gtk.Button(label="Dim now")
        self.wake_button = Gtk.Button(label="Wake")
        self.dim_button.set_hexpand(True)
        self.wake_button.set_hexpand(True)
        self.dim_button.connect("clicked", lambda *_: self.session.dim_now())
        self.wake_button.connect("clicked", lambda *_: self.session.wake_now())
        actions.pack_start(self.dim_button, True, True, 0)
        actions.pack_start(self.wake_button, True, True, 0)
        behavior.pack_start(actions, False, False, 0)

        clock = self._section(page, "Clock")
        self.preview = Gtk.Image()
        self.preview.set_name("preview")
        self.preview.set_halign(Gtk.Align.CENTER)
        clock.pack_start(self.preview, False, False, 0)

        self.show_clock = self._switch(clock, "Show when the screen idles", self.settings["clock"])
        self.show_ring = self._switch(clock, "Seconds ring", self.settings["show_ring"])
        self.show_date = self._switch(clock, "Date", self.settings["show_date"])
        self.show_day = self._switch(clock, "Day progress", self.settings["show_day"])
        self.hour12 = self._switch(clock, "12-hour time", self.settings["hour12"])

        system = self._section(page, "App")
        self.autostart = Gtk.Switch()
        self.autostart.set_active(self.settings["autostart"])
        self.autostart.connect("notify::active", self._on_switch)
        system.pack_start(split_row("Open when I log in", self.autostart), False, False, 0)
        note = Gtk.Label(
            label="Closing this window leaves the display running. Quit stops it.",
            xalign=0,
        )
        note.set_line_wrap(True)
        note.set_max_width_chars(42)
        note.get_style_context().add_class("quiet")
        system.pack_start(note, False, False, 0)
        quit_button = Gtk.Button(label="Quit")
        quit_button.set_halign(Gtk.Align.START)
        quit_button.connect("clicked", lambda *_: self._quit())
        system.pack_start(quit_button, False, False, 0)

        install_autostart(self.settings["autostart"])
        self._draw_preview()
        self._paint()
        self.connect("delete-event", self._on_close)
        self.connect("map-event", lambda *_: self._place_on_desk())
        self._tray()
        GLib.timeout_add(250, self._pulse)
        self.show_all()
        GLib.timeout_add(200, self._reveal_top)

    def _reveal_top(self):
        self._place_on_desk()
        adjustment = self.scroll.get_vadjustment()
        if adjustment is not None:
            adjustment.set_value(0)
        self._loading = False
        return False

    def _place_on_desk(self, *_args):
        """Keep the control window on the desk, never on the phone output."""
        self.unmaximize()
        display = Gdk.Display.get_default()
        desk = None
        if display is not None:
            for i in range(display.get_n_monitors()):
                monitor = display.get_monitor(i)
                geo = monitor.get_geometry()
                model = (monitor.get_model() or "").lower()
                if "phone" in model or geo.x != 0:
                    continue
                desk = geo
                break
        if desk is None:
            self.move(48, 32)
            return False
        width, height = self.get_size()
        width = min(width, desk.width - 80)
        height = min(height, max(480, desk.height - 80))
        self.resize(width, height)
        self.move(desk.x + 48, desk.y + 32)
        return False

    def _section(self, page, title):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(22)
        label = Gtk.Label(label=title.upper(), xalign=0)
        label.get_style_context().add_class("section")
        box.pack_start(label, False, False, 0)
        page.pack_start(box, False, False, 0)
        return box

    def _switch(self, parent, title, active):
        switch = Gtk.Switch()
        switch.set_active(active)
        switch.connect("notify::active", self._on_switch)
        parent.pack_start(split_row(title, switch), False, False, 0)
        return switch

    def _tray(self):
        self.tray = None
        try:
            self.tray = Gtk.StatusIcon.new_from_file(str(ICON))
            self.tray.set_tooltip_text("Phone Screen")
            self.tray.connect("activate", lambda *_: self.present())
            self.tray.connect("popup-menu", self._tray_menu)
        except Exception:
            self.tray = None

    def _tray_menu(self, icon, button, when):
        menu = Gtk.Menu()
        for label, handler in (
            ("Open", lambda *_: self.present()),
            ("Start display", lambda *_: self._start()),
            ("Stop display", lambda *_: self.session.stop()),
            ("Quit", lambda *_: self._quit()),
        ):
            item = Gtk.MenuItem(label=label)
            item.connect("activate", handler)
            menu.append(item)
        menu.show_all()
        menu.popup(None, None, icon.position_menu, icon, button, when)

    def _on_close(self, *_args):
        self.hide()
        return True

    def _quit(self):
        self.session.stop()
        self.get_application().quit()

    def _toggle_password(self, _button):
        show = not self.password.get_visibility()
        self.password.set_visibility(show)
        self._reveal.set_label("Hide" if show else "Show")

    def _copy_vnc(self, _button):
        text = f"localhost:{int(self.port.get_value())}"
        Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(text, -1)
        self.vnc_label.set_text(f"Copied {text}")

    def _paint_vnc(self):
        self.vnc_label.set_text(f"bVNC  localhost:{int(self.port.get_value())}")

    def _collect(self):
        resolution = self.resolution.get_active_id() or self.settings["resolution"]
        return {
            "resolution": resolution,
            "port": int(self.port.get_value()),
            "password": self.password.get_text(),
            "idle_secs": int(self.idle.get_value()),
            "mode": self.mode.get_active_id() or "dim",
            "clock": self.show_clock.get_active(),
            "stay_awake": self.stay.get_active(),
            "autostart": self.autostart.get_active(),
            "hour12": self.hour12.get_active(),
            "show_ring": self.show_ring.get_active(),
            "show_date": self.show_date.get_active(),
            "show_day": self.show_day.get_active(),
        }

    def _style(self):
        data = self._collect()
        return {
            "hour12": data["hour12"],
            "show_ring": data["show_ring"],
            "show_date": data["show_date"],
            "show_day": data["show_day"],
        }

    def persist(self):
        if self._loading:
            return
        self.settings = save(self._collect())
        self.session.configure(self.settings)
        install_autostart(self.settings["autostart"])

    def _on_choice(self, *_args):
        self._paint_vnc()
        self.persist()

    def _on_switch(self, *_args):
        self.persist()
        self._draw_preview()

    def _on_idle(self, scale):
        seconds = int(scale.get_value())
        self.idle_value.set_text(format_wait(seconds))
        if not self._loading:
            self.session.configure(self._collect())

    def _commit_idle(self, *_args):
        self.persist()
        return False

    def _on_bright_slide(self, scale):
        self.bright_value.set_text(str(int(scale.get_value())))

    def _hold_bright(self, *_args):
        self._bright_hold = time.monotonic() + 30
        return False

    def _commit_bright(self, *_args):
        if self._loading:
            return False
        self._bright_hold = time.monotonic() + 1.4
        self.session.set_brightness(self.bright.get_value())
        return False

    def _start(self):
        self.persist()
        self.session.configure(self.settings)
        self.session.start()

    def _on_primary(self, *_args):
        state = self.session.snapshot()["state"]
        if state in ("running", "starting", "stopping") or self._external:
            self.session.stop()
            self._external = False
        else:
            self._start()

    def _on_session(self, payload):
        self._paint(payload)
        return False

    def _paint(self, payload=None):
        if payload is None:
            payload = self.session.snapshot()
        state = payload["state"]
        detail = payload["detail"]
        if state == "running" and not payload["pointer"] and not payload["idle"]:
            remain = int(self.idle.get_value() - (time.monotonic() - payload["left_at"]))
            if remain >= 0:
                detail = f"Pointer is away · idle in {format_wait(max(remain, 0))}"
        elif state == "running" and payload["pointer"]:
            detail = "Pointer is on the phone"
        context = self.state_label.get_style_context()
        for name in ("live", "bad"):
            context.remove_class(name)
        if state == "stopped":
            self._external = engine._krfb_alive()
            if self._external:
                detail = "A display is already running. Stop it here, then start again."
        title = {
            "stopped": "Display already on" if self._external else "Display off",
            "starting": "Starting",
            "running": "Display on",
            "stopping": "Stopping",
            "error": "Something failed",
        }.get(state, state)
        self.state_label.set_text(title)
        if state == "running" or (state == "stopped" and self._external):
            context.add_class("live")
        elif state == "error":
            context.add_class("bad")
        self.detail_label.set_text(detail)

        primary = self.primary.get_style_context()
        if state in ("running", "stopping") or (state == "stopped" and self._external):
            self.primary.set_label("Stop display" if state != "stopping" else "Stopping")
            primary.remove_class("primary")
        elif state == "starting":
            self.primary.set_label("Cancel")
            primary.remove_class("primary")
        else:
            self.primary.set_label("Start display")
            primary.add_class("primary")
        self.primary.set_sensitive(state != "stopping")
        locked = state in ("starting", "running", "stopping")
        for widget in (self.resolution, self.port, self.password):
            widget.set_sensitive(not locked)

        bright = payload.get("brightness")
        if bright is not None and time.monotonic() >= self._bright_hold:
            self._loading = True
            self.bright.set_value(max(0, min(4095, int(bright))))
            self._loading = False
            self.bright_value.set_text(str(int(bright)))
        elif bright is None and state != "running":
            self.bright_value.set_text("—")

    def _draw_preview(self):
        try:
            frame = self.clock.render_clock(
                800,
                360,
                datetime.now(),
                time.monotonic(),
                self._style(),
            )
            pixbuf, hold = self.clock.pil_to_pixbuf(frame)
            scaled = pixbuf.scale_simple(416, 187, GdkPixbuf.InterpType.BILINEAR)
            self.preview.set_from_pixbuf(scaled)
            self._hold = (pixbuf, hold, scaled)
        except Exception:
            return

    def _pulse(self):
        self._pulse_n += 1
        self.session.tick()
        self._paint()
        if self.get_visible() and self._pulse_n % 2 == 0:
            self._draw_preview()
        if self._pulse_n % 12 == 0:
            self.session.poll_brightness()
        return True


class PhoneApp(Gtk.Application):
    def __init__(self):
        super().__init__(
            application_id="com.ashu.phonescreen",
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )
        self.window = None
        self.start_now = False

    def do_command_line(self, command_line):
        self.start_now = "--start" in command_line.get_arguments()[1:]
        self.activate()
        return 0

    def do_activate(self):
        if self.window is None:
            self.window = ControlWindow(self)
            if self.start_now:
                self.window._start()
                self.start_now = False
        self.window.present()


def main():
    GLib.set_prgname("phone-screen")
    settings = Gtk.Settings.get_default()
    if settings is not None:
        settings.set_property("gtk-application-prefer-dark-theme", True)
    app = PhoneApp()
    return app.run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
