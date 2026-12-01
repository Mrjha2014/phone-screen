#!/usr/bin/env python3
"""Desktop control for the phone display, its idle behavior, and the clock."""

import importlib.util
import os
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, Pango
from dasbus.connection import SessionMessageBus
from dasbus.server.interface import dbus_interface, dbus_signal, returns_multiple_arguments
from dasbus.typing import Bool, Byte, Int, List, ObjPath, Str, Structure, Tuple, UInt32, Variant
from PIL import Image, ImageDraw

import session as engine
from session import Session
from settings import load, save

ROOT = Path(__file__).resolve().parent
ICON = ROOT / "phone-screen.png"
APP_DESKTOP = Path.home() / ".local" / "share" / "applications" / "phone-screen.desktop"
AUTOSTART_DESKTOP = Path.home() / ".config" / "autostart" / "phone-screen.desktop"

CSS = b"""
window {
    background-color: #0c0c0c;
    color: #f4f1ea;
    font-family: "Ubuntu Sans", "Cantarell", sans-serif;
}
label { color: #f4f1ea; }
label.quiet { color: #8a847c; }
label.faint { color: #5e5a55; font-size: 11px; }
label.display { font-size: 26px; }
label.status { font-size: 14px; }
label.detail { color: #8a847c; font-size: 13px; }
label.live { color: #f4f1ea; }
label.bad { color: #e7b1a4; }
label.dot { font-size: 9px; }
label.dot.live { color: #e7d3b0; }
label.dot.bad { color: #e7b1a4; }
label.dot.off { color: #5e5a55; }

.card {
    background-color: #141414;
    border-radius: 18px;
}
.stage {
    background-color: #000000;
    border-radius: 20px;
}
scrolledwindow, viewport {
    background-color: transparent;
    border: none;
}

button {
    background-image: none;
    box-shadow: none;
    outline: none;
    border: none;
    min-height: 0;
}
button:focus { outline: none; box-shadow: none; }
button.primary {
    background-color: #f4f1ea;
    color: #141414;
    border-radius: 999px;
    padding: 10px 22px;
    font-weight: 600;
}
button.primary:hover { background-color: #ffffff; }
button.stop {
    background-color: transparent;
    color: #f4f1ea;
    border: 1px solid #3a3835;
    border-radius: 999px;
    padding: 10px 22px;
}
button.stop:hover { background-color: #1a1a1a; }
button.ghost {
    background-color: #1c1c1c;
    color: #f4f1ea;
    border-radius: 999px;
    padding: 7px 14px;
}
button.ghost:hover { background-color: #262626; }
button.link {
    background-color: transparent;
    color: #8a847c;
    padding: 4px 8px;
    border-radius: 8px;
}
button.link:hover { color: #f4f1ea; background-color: #1a1a1a; }
button.chip {
    background-color: transparent;
    color: #a39e96;
    border: 1px solid #2c2a28;
    border-radius: 999px;
    padding: 5px 12px;
}
button.chip label { color: #c8c2b8; }
button.chip:hover { border-color: #6a655e; }
button.chip:hover label { color: #f4f1ea; }
button.chip.on {
    background-color: #f4f1ea;
    color: #161616;
    border-color: #f4f1ea;
}
button.chip.on label { color: #161616; }
button.chip:disabled { color: #4a4744; border-color: #222; }
button:disabled { color: #6a655e; }

entry {
    background-color: #0e0e0e;
    color: #f4f1ea;
    border: 1px solid #2c2a28;
    border-radius: 10px;
    padding: 6px 10px;
    box-shadow: none;
    min-height: 0;
    caret-color: #f4f1ea;
}
entry:focus { border-color: #8a847c; }
entry:disabled { color: #5e5a55; }

scale { color: #f4f1ea; }
scale trough {
    background-color: #2a2826;
    background-image: none;
    border: none;
    min-height: 3px;
    border-radius: 99px;
}
scale trough highlight,
scale highlight {
    background-color: #f4f1ea;
    background-image: none;
    border: none;
}
scale slider {
    background-color: #f4f1ea;
    background-image: none;
    border: none;
    min-width: 12px;
    min-height: 12px;
    border-radius: 99px;
}
switch {
    background-color: #2a2826;
    border: none;
    border-radius: 99px;
    min-width: 36px;
    min-height: 20px;
}
switch slider {
    background-color: #c8c2b8;
    border-radius: 99px;
    min-width: 14px;
    min-height: 14px;
}
switch:checked { background-color: #f4f1ea; }
switch:checked slider { background-color: #161616; }
label.done { color: #6a655e; }
button.mark {
    min-width: 15px;
    min-height: 15px;
    padding: 0;
    border-radius: 99px;
    border: 1px solid #6a655e;
    background-color: transparent;
    background-image: none;
}
button.quiet-x {
    background-color: transparent;
    color: #8a847c;
    min-width: 22px;
    min-height: 22px;
    padding: 0;
    border-radius: 8px;
}
button.quiet-x label { color: #8a847c; }
button.quiet-x:hover { background-color: #1c1c1c; }
button.quiet-x:hover label { color: #f4f1ea; }
"""


def load_clock():
    spec = importlib.util.spec_from_file_location("phoneclock", ROOT / "phone-clock.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def color_css(colors):
    rules = []
    for index, color in enumerate(colors):
        rules.append(f"button.mark.c{index} {{ border-color: {color}; }}")
        rules.append(
            f"button.mark.c{index}.on {{ background-color: {color}; border-color: {color}; }}"
        )
    return ("\n".join(rules) + "\n").encode()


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
    draw.rounded_rectangle((text_x, size * 0.40, size * 0.86, size * 0.47), radius=2, fill=(242, 240, 235, 255))
    draw.rounded_rectangle((text_x, size * 0.54, size * 0.78, size * 0.59), radius=2, fill=(168, 163, 154, 255))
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


def kicker(text):
    label = Gtk.Label(label=text, xalign=0)
    label.get_style_context().add_class("faint")
    return label


def field(caption, widget):
    row = Gtk.Box(spacing=10)
    name = Gtk.Label(label=caption, xalign=0)
    name.get_style_context().add_class("quiet")
    name.set_size_request(84, -1)
    name.set_halign(Gtk.Align.START)
    row.pack_start(name, False, False, 0)
    row.pack_start(widget, True, True, 0)
    return row


class Choice(Gtk.Button):
    """One option in a pill group. Selecting it clears the others."""

    def __init__(self, text, value):
        super().__init__(label=text)
        self.value = value
        self.get_style_context().add_class("chip")
        self.set_relief(Gtk.ReliefStyle.NONE)

    def mark(self, selected):
        context = self.get_style_context()
        if selected:
            context.add_class("on")
        else:
            context.remove_class("on")


class Toggle(Gtk.Button):
    """A pill that stays on or off by itself."""

    def __init__(self, text, active=False):
        super().__init__(label=text)
        self._active = bool(active)
        self.get_style_context().add_class("chip")
        self.set_relief(Gtk.ReliefStyle.NONE)
        self._paint()
        self.connect("clicked", self._flip)

    def _flip(self, *_args):
        self._active = not self._active
        self._paint()

    def _paint(self):
        context = self.get_style_context()
        if self._active:
            context.add_class("on")
        else:
            context.remove_class("on")

    def get_active(self):
        return self._active


def linked_choice_rows(groups, selected, on_pick):
    """Several labeled rows that share one selected value."""
    buttons = []

    def choose(value, notify=True):
        for button in buttons:
            button.mark(button.value == value)
        if notify:
            on_pick(value)

    column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    for label, options in groups:
        row = Gtk.Box(spacing=6)
        name = kicker(label)
        name.set_size_request(54, -1)
        name.set_valign(Gtk.Align.CENTER)
        row.pack_start(name, False, False, 0)
        for text, value in options:
            button = Choice(text, value)
            button.mark(value == selected)
            button.connect("clicked", lambda b: choose(b.value))
            row.pack_start(button, False, False, 0)
            buttons.append(button)
        column.pack_start(row, False, False, 0)
    return column, buttons, choose


def choice_row(options, selected, on_pick):
    row = Gtk.Box(spacing=6)
    buttons = []

    def choose(value, notify=True):
        for button in buttons:
            button.mark(button.value == value)
        if notify:
            on_pick(value)

    for text, value in options:
        button = Choice(text, value)
        button.mark(value == selected)
        button.connect("clicked", lambda b: choose(b.value))
        row.pack_start(button, False, False, 0)
        buttons.append(button)
    return row, buttons, choose


def tray_pixmaps(path):
    """ARGB icons for the system tray, at the sizes Plasma asks for."""
    icons = []
    for size in (22, 44):
        pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_size(str(path), size, size)
        if not pixbuf.get_has_alpha():
            pixbuf = pixbuf.add_alpha(False, 0, 0, 0)
        width, height = pixbuf.get_width(), pixbuf.get_height()
        stride = pixbuf.get_rowstride()
        raw = pixbuf.get_pixels()
        argb = []
        for y in range(height):
            row = y * stride
            for x in range(width):
                i = row + x * 4
                red, green, blue, alpha = raw[i], raw[i + 1], raw[i + 2], raw[i + 3]
                argb.extend((alpha, red, green, blue))
        icons.append((width, height, argb))
    return icons


class PhoneTray:
    """Status icon shown the whole time this app is running."""

    ENTRIES = (
        (1, "Open"),
        (2, "Start display"),
        (3, "Stop display"),
        (4, "Quit"),
    )

    def __init__(self, window):
        self.window = window
        self.detail = "Phone Screen"
        self.icons = tray_pixmaps(ICON)
        self.bus = SessionMessageBus()
        self.item = TrayItem(self)
        self.menu = TrayMenu(self)
        self.bus.publish_object("/StatusNotifierItem", self.item)
        self.bus.publish_object("/StatusNotifierItem/menu", self.menu)
        service = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
        self.bus.register_service(service)
        watcher = self.bus.get_proxy("org.kde.StatusNotifierWatcher", "/StatusNotifierWatcher")
        watcher.RegisterStatusNotifierItem(service)
        self.item.NewIcon.emit()
        self.item.NewStatus.emit()

    def open_window(self):
        self.window.show()
        self.window.deiconify()
        self.window.present()

    def set_detail(self, text):
        text = str(text or "Phone Screen")
        if text == self.detail:
            return
        self.detail = text
        self.item.NewToolTip.emit()

    def activate(self, item_id):
        if item_id == 1:
            self.open_window()
        elif item_id == 2:
            self.window._start()
        elif item_id == 3:
            self.window.session.stop()
        elif item_id == 4:
            self.window._quit()

    def layout(self):
        children = []
        for item_id, label in self.ENTRIES:
            props = {"label": Variant("s", label), "enabled": Variant("b", True)}
            children.append(Variant("(ia{sv}av)", (item_id, props, [])))
        return 1, (0, {"children-display": Variant("s", "submenu")}, children)


@dbus_interface("org.kde.StatusNotifierItem")
class TrayItem:
    def __init__(self, tray):
        self.tray = tray

    def Activate(self, x: Int, y: Int) -> None:
        GLib.idle_add(self.tray.open_window)

    def SecondaryActivate(self, x: Int, y: Int) -> None:
        GLib.idle_add(self.tray.open_window)

    def ContextMenu(self, x: Int, y: Int) -> None:
        return None

    def Scroll(self, delta: Int, orientation: Str) -> None:
        return None

    @dbus_signal
    def NewIcon(self):
        pass

    @dbus_signal
    def NewToolTip(self):
        pass

    @dbus_signal
    def NewStatus(self):
        pass

    @property
    def Category(self) -> Str:
        return "ApplicationStatus"

    @property
    def Id(self) -> Str:
        return "phone-screen"

    @property
    def Title(self) -> Str:
        return "Phone Screen"

    @property
    def Status(self) -> Str:
        return "Active"

    @property
    def IconName(self) -> Str:
        return ""

    @property
    def IconPixmap(self) -> List[Tuple[Int, Int, List[Byte]]]:
        return self.tray.icons

    @property
    def ToolTip(self) -> Tuple[Str, List[Tuple[Int, Int, List[Byte]]], Str, Str]:
        return ("", [], "Phone Screen", self.tray.detail)

    @property
    def Menu(self) -> ObjPath:
        return ObjPath("/StatusNotifierItem/menu")

    @property
    def ItemIsMenu(self) -> Bool:
        return False


@dbus_interface("com.canonical.dbusmenu")
class TrayMenu:
    def __init__(self, tray):
        self.tray = tray

    @returns_multiple_arguments
    def GetLayout(self, parentId: Int, recursionDepth: Int, propertyNames: List[Str]) -> Tuple[UInt32, Tuple[Int, Structure, List[Variant]]]:
        return self.tray.layout()

    def GetGroupProperties(self, ids: List[Int], propertyNames: List[Str]) -> List[Tuple[Int, Structure]]:
        return []

    def Event(self, id: Int, eventId: Str, data: Variant, timestamp: UInt32) -> None:
        if eventId == "clicked":
            GLib.idle_add(self.tray.activate, int(id))

    def AboutToShow(self, id: Int) -> Bool:
        return False

    @property
    def Version(self) -> UInt32:
        return 3

    @property
    def Status(self) -> Str:
        return "normal"


class ControlWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Phone Screen")
        self.set_resizable(True)
        install_launcher()
        try:
            self.set_icon_from_file(str(ICON))
        except Exception:
            pass

        self.settings = load()
        css = Gtk.CssProvider()
        css.load_from_data(CSS + color_css(self.settings["task_colors"]))
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(),
            css,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

        self.clock = load_clock()
        self.session = Session(self._on_session)
        self.session.configure(self.settings)
        self._size_ready = False
        self._size_timer = 0
        self._prepare_window_size()
        self._loading = True
        self._hold = None
        self._bright_hold = 0
        self._default_bright = self.settings.get("brightness")
        self._phone_guard = False
        self._phone_hold = 0
        self._external = False
        self._pulse_n = 0
        self._preview_style = None
        self._preview_size = None
        self._placed = False
        self._resolution = self.settings["resolution"]
        self._mode = self.settings["mode"]
        self._idle_secs = int(self.settings["idle_secs"])
        self._face = self.settings["face"]
        self._todos = [dict(item) for item in self.settings["todos"]]

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        page.set_margin_start(22)
        page.set_margin_end(22)
        page.set_margin_top(18)
        page.set_margin_bottom(16)
        page.pack_start(self._build_header(), False, False, 0)

        body = Gtk.Box(spacing=16)
        body.set_vexpand(True)
        page.pack_start(body, True, True, 0)
        body.pack_start(self._build_left(), True, True, 0)
        body.pack_start(self._build_side(), False, False, 0)

        page.pack_start(self._build_footer(), False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.set_propagate_natural_width(False)
        scroll.set_propagate_natural_height(False)
        scroll.add(page)
        self.add(scroll)

        install_autostart(self.settings["autostart"])
        self.tray = None
        self._draw_preview()
        self._paint()
        self.connect("delete-event", self._on_close)
        self.connect("map-event", lambda *_: self._place_on_desk())
        self.connect("size-allocate", self._on_window_size)
        self._tray()
        GLib.timeout_add(250, self._pulse)
        self.show_all()
        GLib.timeout_add(200, self._shown)

    def _build_header(self):
        header = Gtk.Box(spacing=16)
        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        titles.set_hexpand(True)
        title = Gtk.Label(label="Phone", xalign=0)
        title.get_style_context().add_class("display")
        titles.pack_start(title, False, False, 0)

        status = Gtk.Box(spacing=8)
        self.dot = Gtk.Label(label="●", xalign=0)
        self.dot.get_style_context().add_class("dot")
        self.dot.get_style_context().add_class("off")
        self.state_label = Gtk.Label(label="Off", xalign=0)
        self.state_label.get_style_context().add_class("status")
        status.pack_start(self.dot, False, False, 0)
        status.pack_start(self.state_label, False, False, 0)
        titles.pack_start(status, False, False, 0)
        facts = self._build_phone_facts()
        facts.set_margin_top(8)
        titles.pack_start(facts, False, False, 0)
        header.pack_start(titles, True, True, 0)

        self.primary = Gtk.Button(label="Start")
        self.primary.get_style_context().add_class("primary")
        self.primary.set_size_request(132, 40)
        self.primary.set_valign(Gtk.Align.CENTER)
        self.primary.connect("clicked", self._on_primary)
        header.pack_start(self.primary, False, False, 0)
        return header

    def _fact(self, caption):
        box = Gtk.Box(spacing=8)
        box.pack_start(kicker(caption), False, False, 0)
        value = Gtk.Label(label="—", xalign=0)
        value.get_style_context().add_class("quiet")
        value.set_ellipsize(Pango.EllipsizeMode.END)
        value.set_max_width_chars(28)
        box.pack_start(value, False, False, 0)
        return box, value

    def _build_phone_facts(self):
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        info = Gtk.Box(spacing=22)
        battery, self._battery_label = self._fact("BATTERY")
        sim, self._sim_label = self._fact("SIM")
        info.pack_start(battery, False, False, 0)
        info.pack_start(sim, False, False, 0)
        column.pack_start(info, False, False, 0)

        controls = Gtk.Box(spacing=8)
        sound_name = kicker("SOUND")
        sound_name.set_valign(Gtk.Align.CENTER)
        controls.pack_start(sound_name, False, False, 0)
        sound_row, self._sound_chips, _choose_sound = choice_row(
            self._labeled("sounds"),
            None,
            self._pick_sound,
        )
        controls.pack_start(sound_row, False, False, 0)
        gap = Gtk.Box()
        gap.set_size_request(12, -1)
        controls.pack_start(gap, False, False, 0)
        dnd_name = kicker("DND")
        dnd_name.set_valign(Gtk.Align.CENTER)
        controls.pack_start(dnd_name, False, False, 0)
        dnd_row, self._dnd_chips, _choose_dnd = choice_row(
            self._labeled("dnd"),
            None,
            self._pick_dnd,
        )
        controls.pack_start(dnd_row, False, False, 0)
        column.pack_start(controls, False, False, 0)

        charge = Gtk.Box(spacing=8)
        limit_name = kicker("LIMIT")
        limit_name.set_valign(Gtk.Align.CENTER)
        charge.pack_start(limit_name, False, False, 0)
        limit_row, self._limit_chips, _choose_limit = choice_row(
            self._labeled("charge_limits"),
            "0",
            self._pick_limit,
        )
        charge.pack_start(limit_row, False, False, 0)
        gap = Gtk.Box()
        gap.set_size_request(12, -1)
        charge.pack_start(gap, False, False, 0)
        lock_name = kicker("LOCK")
        lock_name.set_valign(Gtk.Align.CENTER)
        charge.pack_start(lock_name, False, False, 0)
        self.phone_lock = Gtk.Switch()
        self.phone_lock.set_active(bool(self.settings.get("phone_lock")))
        self.phone_lock.set_valign(Gtk.Align.CENTER)
        self.phone_lock.connect("notify::active", self._on_phone_lock)
        charge.pack_start(self.phone_lock, False, False, 0)
        column.pack_start(charge, False, False, 0)
        return column

    def _show_profile(self, ringer, zen):
        for chip in self._sound_chips:
            chip.mark(chip.value == ringer)
        for chip in self._dnd_chips:
            chip.mark(chip.value == zen)

    def _pick_sound(self, value):
        if self._loading or self._phone_guard:
            return
        self._phone_hold = time.monotonic() + 1.6
        ringer, zen = engine.paired_ringer(value)
        self._show_profile(ringer, zen)
        self.session.set_ringer(value)

    def _pick_dnd(self, value):
        if self._loading or self._phone_guard:
            return
        self._phone_hold = time.monotonic() + 1.6
        ringer, zen = engine.paired_zen(value)
        self._show_profile(ringer, zen)
        self.session.set_dnd(value)

    def _on_phone_lock(self, switch, *_args):
        if self._loading or self._phone_guard:
            return
        self.persist()
        self.session.set_phone_lock(switch.get_active())

    def _pick_limit(self, value):
        if self._loading or self._phone_guard:
            return
        self._phone_hold = time.monotonic() + 1.6
        self.session.set_charge_limit(int(value))

    def _build_left(self):
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        left.pack_start(self._build_stage(), True, True, 0)
        left.pack_start(self._build_idle(), False, False, 0)
        return left

    def _build_stage(self):
        self.stage = Gtk.EventBox()
        self.stage.get_style_context().add_class("stage")
        self.stage.set_size_request(420, 88)
        self.preview = Gtk.Image()
        frame = Gtk.ScrolledWindow()
        frame.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.NEVER)
        frame.set_shadow_type(Gtk.ShadowType.NONE)
        frame.set_propagate_natural_width(False)
        frame.set_propagate_natural_height(False)
        frame.set_hexpand(True)
        frame.set_vexpand(True)
        frame.add(self.preview)
        self.stage.add(frame)
        return self.stage

    def _build_todos(self):
        card, box = self._card()
        head = Gtk.Box(spacing=8)
        head.pack_start(kicker("TO DO"), False, False, 0)
        self._todo_count = Gtk.Label(xalign=1)
        self._todo_count.get_style_context().add_class("quiet")
        self._todo_count.set_hexpand(True)
        head.pack_start(self._todo_count, True, True, 0)
        self._clear_done = Gtk.Button(label="Clear")
        self._clear_done.get_style_context().add_class("link")
        self._clear_done.set_no_show_all(True)
        self._clear_done.connect("clicked", self._clear_finished)
        head.pack_start(self._clear_done, False, False, 0)
        self._add_todo_btn = Gtk.Button(label="Add")
        self._add_todo_btn.get_style_context().add_class("link")
        self._add_todo_btn.connect("clicked", self._toggle_todo_entry)
        head.pack_start(self._add_todo_btn, False, False, 0)
        box.pack_start(head, False, False, 0)

        self._add_row = Gtk.Box(spacing=6)
        self._add_row.set_no_show_all(True)
        self._todo_entry = Gtk.Entry()
        self._todo_entry.set_placeholder_text("Add a task")
        self._todo_entry.connect("activate", self._add_todo)
        self._todo_entry.connect("key-press-event", self._todo_key)
        save = Gtk.Button(label="Add")
        save.get_style_context().add_class("ghost")
        save.connect("clicked", self._add_todo)
        self._add_row.pack_start(self._todo_entry, True, True, 0)
        self._add_row.pack_start(save, False, False, 0)
        box.pack_start(self._add_row, False, False, 0)

        self._todo_rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_shadow_type(Gtk.ShadowType.NONE)
        scroll.set_min_content_height(120)
        scroll.set_vexpand(True)
        scroll.add(self._todo_rows)
        box.pack_start(scroll, True, True, 0)
        card.set_vexpand(True)
        self._fill_todos()
        return card

    def _fill_todos(self):
        for child in self._todo_rows.get_children():
            self._todo_rows.remove(child)
        order = sorted(range(len(self._todos)), key=lambda i: bool(self._todos[i].get("done")))
        for index in order:
            self._todo_rows.pack_start(self._todo_row(index, self._todos[index]), False, False, 0)
        open_n = sum(1 for item in self._todos if not item.get("done"))
        done_n = len(self._todos) - open_n
        if open_n:
            self._todo_count.set_text("1 open" if open_n == 1 else f"{open_n} open")
        elif done_n:
            self._todo_count.set_text("All done")
        else:
            self._todo_count.set_text("All clear")
        self._clear_done.set_visible(done_n > 0)
        self._todo_rows.show_all()

    def _todo_row(self, index, item):
        row = Gtk.Box(spacing=10)
        row.set_margin_top(5)
        row.set_margin_bottom(5)
        done = bool(item.get("done"))
        mark = Gtk.Button()
        mark.set_relief(Gtk.ReliefStyle.NONE)
        mark.get_style_context().add_class("mark")
        mark.get_style_context().add_class(self._color_class(item.get("color")))
        if done:
            mark.get_style_context().add_class("on")
        mark.set_valign(Gtk.Align.CENTER)
        mark.connect("clicked", lambda _button, i=index: self._toggle_todo(i, not self._todos[i].get("done")))
        label = Gtk.Label(label=item["text"], xalign=0)
        label.set_hexpand(True)
        label.set_halign(Gtk.Align.START)
        label.set_ellipsize(Pango.EllipsizeMode.END)
        if done:
            label.get_style_context().add_class("done")
            attrs = Pango.AttrList()
            attrs.insert(Pango.attr_strikethrough_new(True))
            label.set_attributes(attrs)
        remove = Gtk.Button(label="×")
        remove.set_relief(Gtk.ReliefStyle.NONE)
        remove.get_style_context().add_class("quiet-x")
        remove.set_valign(Gtk.Align.CENTER)
        remove.connect("clicked", lambda *_args, i=index: self._remove_todo(i))
        row.pack_start(mark, False, False, 0)
        row.pack_start(label, True, True, 0)
        row.pack_start(remove, False, False, 0)
        return row

    def _toggle_todo_entry(self, *_args):
        show = not self._add_row.get_visible()
        self._add_row.set_visible(show)
        if show:
            self._todo_entry.grab_focus()
        else:
            self._todo_entry.set_text("")

    def _todo_key(self, _entry, event):
        if event.keyval == Gdk.KEY_Escape:
            self._add_row.set_visible(False)
            self._todo_entry.set_text("")
            return True
        return False

    def _add_todo(self, *_args):
        text = " ".join(self._todo_entry.get_text().split())
        if not text:
            return
        self._todos.append({"text": text[:120], "done": False, "color": self._next_color()})
        self._todo_entry.set_text("")
        self._add_row.set_visible(False)
        self._fill_todos()
        self.persist()
        self._draw_preview()

    def _toggle_todo(self, index, done):
        if not 0 <= index < len(self._todos):
            return
        self._todos[index]["done"] = bool(done)
        self._fill_todos()
        self.persist()
        self._draw_preview()

    def _remove_todo(self, index):
        if not 0 <= index < len(self._todos):
            return
        del self._todos[index]
        self._fill_todos()
        self.persist()
        self._draw_preview()

    def _labeled(self, key):
        return [(str(item["label"]), str(item["id"])) for item in self.settings[key]]

    def _face_groups(self):
        groups = {}
        for item in self.settings["faces"]:
            groups.setdefault(str(item["group"]), []).append((str(item["label"]), str(item["id"])))
        return tuple((name.upper(), rows) for name, rows in groups.items())

    def _face_ids(self):
        return {str(item["id"]) for item in self.settings["faces"]}

    def _color_class(self, color):
        colors = [str(item).lower() for item in self.settings["task_colors"]]
        try:
            return f"c{colors.index(str(color or '').lower())}"
        except ValueError:
            return "c0"

    def _next_color(self):
        colors = [str(item).lower() for item in self.settings["task_colors"]]
        used = {str(item.get("color") or "").lower() for item in self._todos}
        for color in colors:
            if color not in used:
                return color
        return colors[len(self._todos) % len(colors)]

    def _clear_finished(self, *_args):
        self._todos = [item for item in self._todos if not item.get("done")]
        self._fill_todos()
        self.persist()
        self._draw_preview()

    def _build_side(self):
        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        side.set_size_request(390, -1)
        side.set_vexpand(True)
        side.pack_start(self._build_todos(), True, True, 0)
        side.pack_start(self._build_display(), False, False, 0)
        return side

    def _build_display(self):
        display, display_box = self._card()
        display_box.pack_start(kicker("DISPLAY"), False, False, 0)
        options = [(item.replace("x", "×"), item) for item in self.settings["resolutions"]]
        if self._resolution not in self.settings["resolutions"]:
            options.append((self._resolution.replace("x", "×"), self._resolution))
        row, self._res_chips, _choose = choice_row(options, self._resolution, self._pick_resolution)
        display_box.pack_start(row, False, False, 0)

        self.port = Gtk.Entry()
        self.port.set_text(str(self.settings["port"]))
        self.port.set_width_chars(6)
        self.port.set_max_length(5)
        self.port.set_alignment(1)
        self.port.set_input_purpose(Gtk.InputPurpose.DIGITS)
        self.port.set_halign(Gtk.Align.END)
        self.port.set_size_request(88, -1)
        self.port.connect("changed", lambda *_: self._paint_vnc())
        self.port.connect("focus-out-event", self._commit_text)
        display_box.pack_start(field("Port", self.port), False, False, 0)

        secret = Gtk.Box(spacing=4)
        self.password = Gtk.Entry()
        self.password.set_visibility(False)
        self.password.set_text(self.settings["password"])
        self.password.set_halign(Gtk.Align.END)
        self.password.set_size_request(140, -1)
        self.password.connect("focus-out-event", self._commit_text)
        self._reveal = Gtk.Button(label="Show")
        self._reveal.get_style_context().add_class("link")
        self._reveal.connect("clicked", self._toggle_password)
        secret.pack_end(self._reveal, False, False, 0)
        secret.pack_end(self.password, False, False, 0)
        display_box.pack_start(field("Password", secret), False, False, 0)

        vnc = Gtk.Box(spacing=6)
        self.vnc_label = Gtk.Label(xalign=0)
        self.vnc_label.get_style_context().add_class("quiet")
        self.vnc_label.set_hexpand(True)
        self.copy_btn = Gtk.Button(label="Copy")
        self.copy_btn.get_style_context().add_class("link")
        self.copy_btn.connect("clicked", self._copy_vnc)
        vnc.pack_start(self.vnc_label, True, True, 0)
        vnc.pack_end(self.copy_btn, False, False, 0)
        display_box.pack_start(vnc, False, False, 0)
        self._paint_vnc()
        return display

    def _build_idle(self):
        idle, idle_box = self._card()
        idle_box.pack_start(kicker("WHEN YOU LEAVE"), False, False, 0)
        idle_row, self._idle_chips, _choose_idle = choice_row(
            [(item["label"], int(item["secs"])) for item in self.settings["idle_choices"]],
            self._idle_secs,
            self._pick_idle,
        )
        idle_box.pack_start(idle_row, False, False, 0)
        mode_row, self._mode_chips, _choose_mode = choice_row(
            self._labeled("modes"),
            self._mode,
            self._pick_mode,
        )
        idle_box.pack_start(mode_row, False, False, 0)

        stay_row = Gtk.Box(spacing=8)
        stay_name = Gtk.Label(label="Stay awake on USB", xalign=0)
        stay_name.set_hexpand(True)
        self.stay = Gtk.Switch()
        self.stay.set_active(self.settings["stay_awake"])
        self.stay.set_valign(Gtk.Align.CENTER)
        self.stay.connect("notify::active", self._on_switch)
        stay_row.pack_start(stay_name, True, True, 0)
        stay_row.pack_start(self.stay, False, False, 0)
        idle_box.pack_start(stay_row, False, False, 0)

        bright_head = Gtk.Box(spacing=8)
        bright_name = Gtk.Label(label="Brightness", xalign=0)
        bright_name.get_style_context().add_class("quiet")
        bright_name.set_hexpand(True)
        self.bright_value = Gtk.Label(label="—", xalign=1)
        bright_head.pack_start(bright_name, True, True, 0)
        bright_head.pack_start(self.bright_value, False, False, 0)
        idle_box.pack_start(bright_head, False, False, 0)
        self._bright_max = 4095
        if self._default_bright:
            self._bright_max = max(self._bright_max, int(self._default_bright))
        self.bright = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, self._bright_max, 1)
        self.bright.set_value(self._default_bright or 0)
        self.bright.set_draw_value(False)
        self.bright.connect("value-changed", self._on_bright_slide)
        self.bright.connect("button-press-event", self._hold_bright)
        self.bright.connect("button-release-event", self._commit_bright)
        idle_box.pack_start(self.bright, False, False, 0)

        actions = Gtk.Box(spacing=8)
        self.dim_button = Gtk.Button(label="Dim now")
        self.wake_button = Gtk.Button(label="Wake")
        for button in (self.dim_button, self.wake_button):
            button.get_style_context().add_class("ghost")
            button.set_hexpand(True)
        self.dim_button.connect("clicked", lambda *_: self.session.dim_now())
        self.wake_button.connect("clicked", lambda *_: self.session.wake_now())
        actions.pack_start(self.dim_button, True, True, 0)
        actions.pack_start(self.wake_button, True, True, 0)
        idle_box.pack_start(actions, False, False, 0)
        return idle

    def _build_footer(self):
        footer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        faces, self._face_chips, _choose_face = linked_choice_rows(
            self._face_groups(),
            self._face,
            self._pick_face,
        )
        footer.pack_start(faces, False, False, 0)

        tools = Gtk.Box(spacing=8)
        self.show_clock = self._toggle("On idle", self.settings["clock"])
        self.hour12 = self._toggle("12-hour", self.settings["hour12"])
        for chip in (self.show_clock, self.hour12):
            tools.pack_start(chip, False, False, 0)
        gap = Gtk.Box()
        gap.set_hexpand(True)
        tools.pack_start(gap, True, True, 0)
        login = Gtk.Label(label="At login")
        login.get_style_context().add_class("quiet")
        tools.pack_start(login, False, False, 0)
        self.autostart = Gtk.Switch()
        self.autostart.set_active(self.settings["autostart"])
        self.autostart.set_valign(Gtk.Align.CENTER)
        self.autostart.connect("notify::active", self._on_switch)
        tools.pack_start(self.autostart, False, False, 0)
        quit_button = Gtk.Button(label="Quit")
        quit_button.get_style_context().add_class("link")
        quit_button.connect("clicked", lambda *_: self._quit())
        tools.pack_start(quit_button, False, False, 0)
        footer.pack_start(tools, False, False, 0)
        return footer

    def _card(self):
        shell = Gtk.EventBox()
        shell.get_style_context().add_class("card")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_start(16)
        box.set_margin_end(16)
        box.set_margin_top(14)
        box.set_margin_bottom(14)
        shell.add(box)
        return shell, box

    def _toggle(self, text, active):
        chip = Toggle(text, active)
        chip.connect("clicked", lambda *_: self._on_switch())
        return chip

    def _shown(self):
        self._place_on_desk()
        self._loading = False
        self._draw_preview()
        if self.settings["phone_lock"]:
            self.session.set_phone_lock(True)
        self._size_ready = True
        self._on_window_size()
        return False

    def _prepare_window_size(self):
        width = self.settings.get("window_width")
        height = self.settings.get("window_height")
        if not width or not height:
            width, height = 960, 660
            self.settings = save({"window_width": width, "window_height": height})
            self.session.configure(self.settings)
        self._saved_size = (int(width), int(height))
        self.set_default_size(*self._saved_size)
        geometry = Gdk.Geometry()
        geometry.min_width = 640
        geometry.min_height = 420
        self.set_geometry_hints(None, geometry, Gdk.WindowHints.MIN_SIZE)

    def _on_window_size(self, *_args):
        if not self._size_ready:
            return False
        width, height = self.get_size()
        if width < 200 or height < 200 or (width, height) == self._saved_size:
            return False
        self._saved_size = (width, height)
        if self._size_timer:
            GLib.source_remove(self._size_timer)
        self._size_timer = GLib.timeout_add(400, self._save_window_size)
        return False

    def _save_window_size(self):
        self._size_timer = 0
        width, height = self._saved_size
        self.settings = save({"window_width": width, "window_height": height})
        self.session.configure(self.settings)
        return False

    def _place_on_desk(self, *_args):
        if self._placed:
            return False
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
            self.move(40, 28)
        else:
            self.move(desk.x + 36, desk.y + 24)
        self._placed = True
        return False

    def _tray(self):
        self.tray = None
        try:
            self.tray = PhoneTray(self)
        except Exception:
            traceback.print_exc()
            self.tray = None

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
        text = f"localhost:{self._port_value()}"
        Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(text, -1)
        self.copy_btn.set_label("Copied")
        GLib.timeout_add(1200, self._reset_copy)
        return False

    def _reset_copy(self):
        self.copy_btn.set_label("Copy")
        return False

    def _paint_vnc(self):
        self.vnc_label.set_text(f"localhost:{self._port_value()}")

    def _port_value(self):
        try:
            value = int(self.port.get_text().strip())
        except ValueError:
            return int(self.settings["port"])
        return min(65535, max(1, value))

    def _pick_resolution(self, value):
        self._resolution = value
        self.persist()

    def _pick_mode(self, value):
        self._mode = value
        self.persist()

    def _pick_face(self, value):
        self._face = value if value in self._face_ids() else self.settings["face"]
        self.persist()

    def _pick_idle(self, value):
        self._idle_secs = int(value)
        if not self._loading:
            self.session.configure(self._collect())
        self.persist()

    def _collect(self):
        return {
            "resolution": self._resolution,
            "port": self._port_value(),
            "password": self.password.get_text(),
            "idle_secs": int(self._idle_secs),
            "mode": self._mode,
            "clock": self.show_clock.get_active(),
            "stay_awake": self.stay.get_active(),
            "phone_lock": self.phone_lock.get_active(),
            "autostart": self.autostart.get_active(),
            "hour12": self.hour12.get_active(),
            "face": self._face,
            "todos": [dict(item) for item in self._todos],
            "brightness": self._default_bright,
        }

    def _style(self):
        data = self._collect()
        return {
            "face": data["face"],
            "hour12": data["hour12"],
            "todos": data["todos"],
        }

    def persist(self):
        if self._loading:
            return
        self.settings = save(self._collect())
        self.session.configure(self.settings)
        install_autostart(self.settings["autostart"])

    def _commit_text(self, *_args):
        self._paint_vnc()
        self.persist()
        return False

    def _on_switch(self, *_args):
        self.persist()
        self._draw_preview()

    def _bright_text(self, value):
        span = max(1, int(self._bright_max))
        percent = int(round(100 * int(value) / span))
        return f"{max(0, min(100, percent))}%"

    def _apply_bright_max(self, maximum):
        maximum = int(maximum)
        if maximum < 255 or maximum == self._bright_max:
            return
        self._bright_max = maximum
        self.bright.set_range(0, maximum)
        step = max(1, maximum // 100)
        self.bright.set_increments(step, step * 10)

    def _on_bright_slide(self, scale):
        self.bright_value.set_text(self._bright_text(scale.get_value()))

    def _hold_bright(self, *_args):
        self._bright_hold = time.monotonic() + 30
        return False

    def _commit_bright(self, *_args):
        if self._loading:
            return False
        value = int(self.bright.get_value())
        self._default_bright = value
        self._bright_hold = time.monotonic() + 1.4
        self.persist()
        self.session.set_brightness(value)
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

    def _set_dot(self, kind):
        context = self.dot.get_style_context()
        for name in ("live", "bad", "off"):
            context.remove_class(name)
        context.add_class(kind)
        state_context = self.state_label.get_style_context()
        for name in ("live", "bad"):
            state_context.remove_class(name)
        if kind == "bad":
            state_context.add_class("bad")
        elif kind == "live":
            state_context.add_class("live")

    def _paint(self, payload=None):
        if payload is None:
            payload = self.session.snapshot()
        state = payload["state"]
        if state == "stopped":
            self._external = engine._krfb_alive()
        titles = {
            "stopped": "Already on" if self._external else "Off",
            "starting": "Starting",
            "running": "On",
            "stopping": "Stopping",
            "error": "Problem",
        }
        self.state_label.set_text(titles.get(state, state))
        if self.tray is not None:
            self.tray.set_detail(self.state_label.get_text())
        if state == "error":
            self._set_dot("bad")
        elif state in ("running", "starting") or self._external:
            self._set_dot("live")
        else:
            self._set_dot("off")

        context = self.primary.get_style_context()
        context.remove_class("primary")
        context.remove_class("stop")
        if state == "stopping":
            self.primary.set_label("Stopping")
            context.add_class("stop")
        elif state in ("running", "starting") or (state == "stopped" and self._external):
            self.primary.set_label("Cancel" if state == "starting" else "Stop")
            context.add_class("stop")
        else:
            self.primary.set_label("Start")
            context.add_class("primary")
        self.primary.set_sensitive(state != "stopping")

        locked = state in ("starting", "running", "stopping")
        self.port.set_sensitive(not locked)
        self.password.set_sensitive(not locked)
        self._reveal.set_sensitive(not locked)
        for chip in self._res_chips:
            chip.set_sensitive(not locked)

        bright_max = payload.get("bright_max")
        if bright_max:
            self._apply_bright_max(bright_max)
        bright = payload.get("brightness")
        if bright is not None and time.monotonic() >= self._bright_hold:
            self._loading = True
            ceiling = max(1, int(self._bright_max))
            self.bright.set_value(max(0, min(ceiling, int(bright))))
            self._loading = False
            self.bright_value.set_text(self._bright_text(bright))
        elif self._default_bright and time.monotonic() >= self._bright_hold:
            ceiling = max(1, int(self._bright_max))
            chosen = max(0, min(ceiling, int(self._default_bright)))
            self._loading = True
            self.bright.set_value(chosen)
            self._loading = False
            self.bright_value.set_text(self._bright_text(chosen))
        elif bright is None and not self._default_bright and time.monotonic() >= self._bright_hold:
            self.bright_value.set_text("—")
        phone = payload.get("phone") or {}
        if phone:
            self._battery_label.set_text(phone.get("battery") or "—")
            self._sim_label.set_text(phone.get("sim") or "—")
            if time.monotonic() >= self._phone_hold:
                ringer = str(phone.get("ringer") or "")
                self._phone_guard = True
                if ringer in ("0", "1", "2"):
                    for chip in self._sound_chips:
                        chip.mark(chip.value == ringer)
                zen = str(phone.get("zen") or "0")
                for chip in self._dnd_chips:
                    chip.mark(chip.value == zen)
                limit = str(phone.get("limit_level") or 0) if phone.get("limit_on") else "0"
                for chip in self._limit_chips:
                    chip.mark(chip.value == limit)
                self._phone_guard = False

    def _draw_preview(self):
        try:
            width = self.stage.get_allocated_width()
            height = self.stage.get_allocated_height()
            if width < 80 or height < 80:
                return
            style = self._style()
            todos = tuple(
                (item.get("text"), bool(item.get("done")), item.get("color"))
                for item in style.get("todos") or []
            )
            style_key = (
                datetime.now().strftime("%Y%m%d%H%M"),
                style.get("face"),
                bool(style.get("hour12")),
                todos,
            )
            size = self._preview_size
            size_changed = (
                size is None
                or abs(width - size[0]) > 8
                or abs(height - size[1]) > 8
            )
            if not size_changed and style_key == self._preview_style:
                return
            frame = self.clock.render_clock(
                width,
                height,
                datetime.now(),
                time.monotonic(),
                style,
            )
            pixbuf, hold = self.clock.pil_to_pixbuf(frame)
            self.preview.set_from_pixbuf(pixbuf)
            self._hold = (pixbuf, hold)
            self._preview_style = style_key
            self._preview_size = (width, height)
        except Exception:
            return

    def _pulse(self):
        self._pulse_n += 1
        self.session.tick()
        self._paint()
        if self.get_visible():
            self._draw_preview()
        if self._pulse_n == 1 or self._pulse_n % 12 == 0:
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
