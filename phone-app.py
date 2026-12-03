#!/usr/bin/env python3
"""Desktop control for the phone display, its idle behavior, and the clock."""

import importlib.util
import os
import signal
import subprocess
import sys
import threading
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
STYLE = ROOT / "phone-screen.css"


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
    row = Gtk.Box(spacing=8)
    name = Gtk.Label(label=caption, xalign=0)
    name.get_style_context().add_class("quiet")
    name.set_valign(Gtk.Align.CENTER)
    row.pack_start(name, False, False, 0)
    row.pack_start(widget, False, False, 0)
    return row


class PreviewImage(Gtk.Image):
    """Shows the clock without letting the picture decide the window size."""

    def do_get_preferred_width(self):
        return (1, 1)

    def do_get_preferred_height(self):
        return (1, 1)

    def do_get_preferred_width_for_height(self, _height):
        return (1, 1)

    def do_get_preferred_height_for_width(self, _width):
        return (1, 1)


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


class _DesktopNotifier:
    """Actionable desktop notifications via org.freedesktop.Notifications, with notify-send fallback."""

    def __init__(self, on_action):
        self._on_action = on_action
        self._proxy = None
        self._ring_id = 0
        self._info_id = 0
        try:
            bus = SessionMessageBus()
            self._proxy = bus.get_proxy(
                "org.freedesktop.Notifications", "/org/freedesktop/Notifications"
            )
            self._proxy.ActionInvoked.connect(self._handle_action)
        except Exception:
            self._proxy = None

    def _handle_action(self, nid, action_key):
        if nid in (self._ring_id, self._info_id):
            GLib.idle_add(self._on_action, str(action_key))

    def notify_ringing(self, call):
        caller = call.get("caller") or "Incoming call"
        detail = call.get("detail") or "Incoming phone call"
        actions = (
            ["answer", "Answer", "silence", "Silence", "end", "Decline", "default", "Open"]
            if call.get("source") == "phone"
            else ["silence", "Silence", "default", "Open"]
        )
        if self._proxy is not None:
            try:
                self._ring_id = int(
                    self._proxy.Notify(
                        "Phone Screen",
                        self._ring_id,
                        "call-start",
                        f"Incoming call: {caller}",
                        detail,
                        actions,
                        {"urgency": Variant("y", 2)},
                        0,
                    )
                )
                return
            except Exception:
                pass
        self._fallback("call-start", f"Incoming call: {caller}", detail, critical=True)

    def close_ringing(self):
        if self._proxy is not None and self._ring_id:
            try:
                self._proxy.CloseNotification(self._ring_id)
            except Exception:
                pass
        self._ring_id = 0

    def notify_info(self, title, body, icon="dialog-information"):
        if self._proxy is not None:
            try:
                self._info_id = int(
                    self._proxy.Notify(
                        "Phone Screen",
                        self._info_id,
                        icon,
                        title,
                        body,
                        ["default", "Open"],
                        {"urgency": Variant("y", 1)},
                        5000,
                    )
                )
                return
            except Exception:
                pass
        self._fallback(icon, title, body, critical=False)

    def _fallback(self, icon, title, body, critical=False):
        cmd = ["notify-send", "-a", "Phone Screen", "-i", icon]
        if critical:
            cmd.extend(["-u", "critical"])
        cmd.extend([title, body])
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass


class _MediaPauser:
    """Pause active MPRIS2 desktop players when a call starts, and resume when it ends."""

    def __init__(self):
        self._paused = []
        self._lock = threading.Lock()

    def pause(self):
        with self._lock:
            if self._paused:
                return
            try:
                bus = SessionMessageBus()
                dbus = bus.get_proxy("org.freedesktop.DBus", "/org/freedesktop/DBus")
                names = [n for n in dbus.ListNames() if n.startswith("org.mpris.MediaPlayer2.")]
                for name in names:
                    try:
                        props = bus.get_proxy(name, "/org/mpris/MediaPlayer2", "org.freedesktop.DBus.Properties")
                        status = props.Get("org.mpris.MediaPlayer2.Player", "PlaybackStatus")
                        if str(status) == "Playing":
                            player = bus.get_proxy(name, "/org/mpris/MediaPlayer2", "org.mpris.MediaPlayer2.Player")
                            player.Pause()
                            self._paused.append(name)
                    except Exception:
                        continue
            except Exception:
                pass

    def resume(self):
        with self._lock:
            if not self._paused:
                return
            names = list(self._paused)
            self._paused.clear()
        try:
            bus = SessionMessageBus()
            for name in names:
                try:
                    player = bus.get_proxy(name, "/org/mpris/MediaPlayer2", "org.mpris.MediaPlayer2.Player")
                    player.Play()
                except Exception:
                    continue
        except Exception:
            pass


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
        self._call = None
        self._revision = 1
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

    def set_call(self, call):
        if call == self._call:
            return
        self._call = call
        self._revision += 1
        self.menu.LayoutUpdated.emit(self._revision, 0)

    def close(self):
        try:
            self.bus.disconnect()
        except Exception:
            pass

    def activate(self, item_id):
        if item_id == 1:
            self.open_window()
        elif item_id == 2:
            self.window._start()
        elif item_id == 3:
            self.window.session.stop()
        elif item_id == 4:
            self.window._quit()
        elif item_id == 10:
            self.window.session.call_action("answer")
        elif item_id == 11:
            self.window.session.call_action("silence")
        elif item_id == 12:
            self.window.session.call_action("end")
        elif item_id == 20:
            self.window.session.set_ringer("2")
        elif item_id == 21:
            self.window.session.set_ringer("0")

    def layout(self):
        entries = [(1, "Open")]
        call = self._call
        if call:
            state = call.get("state")
            is_cell = call.get("source") == "phone"
            if state == "ringing":
                if is_cell:
                    entries.append((10, "Answer call"))
                entries.append((11, "Silence ringer"))
                if is_cell:
                    entries.append((12, "Decline call"))
            elif is_cell:
                entries.append((12, "End call"))
        entries.extend([(2, "Start display"), (3, "Stop display"), (20, "Phone: Ring"), (21, "Phone: Silent"), (4, "Quit")])
        children = []
        for item_id, label in entries:
            props = {"label": Variant("s", label), "enabled": Variant("b", True)}
            children.append(Variant("(ia{sv}av)", (item_id, props, [])))
        return self._revision, (0, {"children-display": Variant("s", "submenu")}, children)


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

    @dbus_signal
    def LayoutUpdated(self, revision: UInt32, parent: Int):
        pass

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
        css.load_from_data(STYLE.read_bytes() + color_css(self.settings["task_colors"]))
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
        self._pulse_id = 0
        self._minute_id = 0
        self._destroyed = False
        self._quitting = False
        self._prepare_window_size()
        self._loading = True
        self._hold = None
        self._preview_pixbuf = None
        self._bright_hold = 0
        self._default_bright = self.settings.get("brightness")
        self._phone_guard = False
        self._phone_hold = 0
        self._last_call_key = None
        self._last_missed_key = None
        self._last_otp_key = None
        self._log_loading = False
        self._log_timer = 0
        self._latest_otp_code = ""
        self._media_paused = False
        self._notifier = _DesktopNotifier(self._on_notif_action)
        self._media = _MediaPauser()
        self._external = False
        self._pulse_n = 0
        self._preview_style = None
        self._preview_size = None
        self._placed = False
        self._resolution = self.settings["resolution"]
        self._mode = self.settings["mode"]
        self._idle_secs = int(self.settings["idle_secs"])
        self._face = self.settings["face"]
        self._motion = self.settings["motion"]
        self._point_secs = int(self.settings["point_secs"])
        self._theme = self.settings["theme"]
        self._todos = [dict(item) for item in self.settings["todos"]]

        shell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        shell.set_margin_start(16)
        shell.set_margin_end(16)
        shell.set_margin_top(12)
        shell.set_margin_bottom(12)
        shell.pack_start(self._build_header(), False, False, 0)
        shell.pack_start(self._build_call_banner(), False, False, 0)

        self.stack = Gtk.Stack()
        self.stack.set_hexpand(True)
        self.stack.set_vexpand(True)
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_transition_duration(120)
        self.stack.add_named(self._build_screen_view(), "screen")
        self.stack.add_named(self._build_phone_view(), "phone")
        self.stack.add_named(self._build_todo_view(), "todo")
        self.stack.add_named(self._build_setup_view(), "setup")
        shell.pack_start(self.stack, True, True, 0)
        self._show_view("screen")
        self.add(shell)

        install_autostart(self.settings["autostart"])
        self.tray = None
        self._draw_preview()
        self._paint()
        self.connect("delete-event", self._on_close)
        self.connect("destroy", self._on_destroy)
        self.connect("map-event", lambda *_: self._place_on_desk())
        self.connect("size-allocate", self._on_window_size)
        self._tray()
        self._pulse_id = GLib.timeout_add(250, self._pulse)
        self._schedule_minute()
        self.show_all()
        GLib.timeout_add(200, self._shown)

    def _build_header(self):
        header = Gtk.Box(spacing=8)
        nav = self._build_nav()
        nav.set_valign(Gtk.Align.CENTER)
        header.pack_start(nav, False, False, 0)

        gap = Gtk.Box()
        gap.set_hexpand(True)
        header.pack_start(gap, True, True, 0)

        self.primary = Gtk.Button()
        self.primary.get_style_context().add_class("primary")
        self.primary.set_valign(Gtk.Align.CENTER)
        inside = Gtk.Box(spacing=6)
        self.action_icon = Gtk.Image.new_from_icon_name("media-playback-start-symbolic", Gtk.IconSize.MENU)
        self.state_label = Gtk.Label(label="Start", xalign=0)
        self.state_label.get_style_context().add_class("status")
        self.state_label.set_valign(Gtk.Align.CENTER)
        inside.pack_start(self.action_icon, False, False, 0)
        inside.pack_start(self.state_label, False, False, 0)
        self.primary.add(inside)
        self.primary.connect("clicked", self._on_primary)
        header.pack_start(self.primary, False, False, 0)
        return header

    def _build_nav(self):
        row = Gtk.Box(spacing=4)
        self._nav_buttons = {}
        for name, title in (
            ("screen", "Screen"),
            ("phone", "Phone"),
            ("todo", "To do"),
            ("setup", "Setup"),
        ):
            button = Gtk.Button(label=title)
            button.set_relief(Gtk.ReliefStyle.NONE)
            button.get_style_context().add_class("nav")
            button.connect("clicked", lambda _button, key=name: self._show_view(key))
            self._nav_buttons[name] = button
            row.pack_start(button, False, False, 0)
        return row

    def _show_view(self, name):
        self.stack.set_visible_child_name(name)
        if name == "phone":
            self._refresh_log()
            if not self._log_timer:
                self._log_timer = GLib.timeout_add_seconds(30, self._log_tick)
        for key, button in self._nav_buttons.items():
            context = button.get_style_context()
            if key == name:
                context.add_class("on")
            else:
                context.remove_class("on")

    def _build_screen_view(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        page.set_valign(Gtk.Align.START)

        clock_row = Gtk.Box(spacing=10)
        clock_row.pack_start(self._build_stage(), True, True, 0)
        clock_row.pack_start(self._build_clock_controls(), True, True, 0)
        page.pack_start(clock_row, False, False, 0)

        display_row = Gtk.Box(spacing=10)
        brightness = self._build_brightness()
        idle = self._build_idle()
        brightness.set_valign(Gtk.Align.START)
        idle.set_valign(Gtk.Align.START)
        display_row.pack_start(brightness, True, True, 0)
        display_row.pack_start(idle, True, True, 0)
        page.pack_start(display_row, False, False, 0)
        return page

    def _fact(self, caption):
        box = Gtk.Box(spacing=8)
        box.pack_start(kicker(caption), False, False, 0)
        value = Gtk.Label(label="—", xalign=0)
        value.get_style_context().add_class("quiet")
        value.set_ellipsize(Pango.EllipsizeMode.END)
        value.set_max_width_chars(28)
        box.pack_start(value, False, False, 0)
        return box, value

    def _labeled_row(self, title, options, selected, on_pick):
        row = Gtk.Box(spacing=8)
        name = kicker(title)
        name.set_valign(Gtk.Align.CENTER)
        chips, buttons, _choose = choice_row(options, selected, on_pick)
        row.pack_start(name, False, False, 0)
        row.pack_start(chips, False, False, 0)
        return row, buttons

    def _build_call_banner(self):
        self._call_card = Gtk.Box(spacing=12)
        self._call_card.get_style_context().add_class("call-card")
        self._call_card.set_margin_top(2)
        self._call_card.set_margin_bottom(2)

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        info.set_margin_start(14)
        info.set_margin_top(10)
        info.set_margin_bottom(10)
        info.set_hexpand(True)

        self._call_badge = Gtk.Label(label="Incoming call", xalign=0)
        self._call_badge.get_style_context().add_class("call-badge")
        self._call_caller = Gtk.Label(label="—", xalign=0)
        self._call_caller.get_style_context().add_class("call-title")
        self._call_caller.set_ellipsize(Pango.EllipsizeMode.END)
        self._call_detail = Gtk.Label(label="", xalign=0)
        self._call_detail.get_style_context().add_class("detail")
        self._call_detail.set_ellipsize(Pango.EllipsizeMode.END)

        info.pack_start(self._call_badge, False, False, 0)
        info.pack_start(self._call_caller, False, False, 0)
        info.pack_start(self._call_detail, False, False, 0)
        self._call_card.pack_start(info, True, True, 0)

        actions = Gtk.Box(spacing=6)
        actions.set_valign(Gtk.Align.CENTER)
        actions.set_margin_end(14)

        self._btn_silence = Gtk.Button(label="Silence")
        self._btn_silence.get_style_context().add_class("ghost")
        self._btn_silence.connect("clicked", lambda *_: self.session.call_action("silence"))

        self._btn_answer = Gtk.Button(label="Answer")
        self._btn_answer.get_style_context().add_class("primary")
        self._btn_answer.connect("clicked", lambda *_: self.session.call_action("answer"))

        self._btn_end = Gtk.Button(label="Decline")
        self._btn_end.get_style_context().add_class("call-end")
        self._btn_end.connect("clicked", lambda *_: self.session.call_action("end"))

        self._btn_dismiss = Gtk.Button(label="Dismiss")
        self._btn_dismiss.get_style_context().add_class("ghost")
        self._btn_dismiss.connect("clicked", lambda *_: self.session.clear_missed_call())

        actions.pack_start(self._btn_silence, False, False, 0)
        actions.pack_start(self._btn_answer, False, False, 0)
        actions.pack_start(self._btn_end, False, False, 0)
        actions.pack_start(self._btn_dismiss, False, False, 0)
        self._call_card.pack_start(actions, False, False, 0)

        self._call_card.show_all()
        self._call_card.hide()
        self._call_card.set_no_show_all(True)
        for widget in (
            self._call_detail,
            self._btn_silence,
            self._btn_answer,
            self._btn_end,
            self._btn_dismiss,
        ):
            widget.set_no_show_all(True)
        return self._call_card

    def _build_phone_view(self):
        card, box = self._card()
        battery, self._battery_label = self._fact("Battery")
        sim, self._sim_label = self._fact("SIM")
        call_fact, self._call_fact_label = self._fact("Call")
        conn_fact, self._conn_label = self._fact("Link")
        facts = Gtk.Box(spacing=18)
        facts.pack_start(battery, False, False, 0)
        facts.pack_start(sim, False, False, 0)
        facts.pack_start(call_fact, False, False, 0)
        facts.pack_start(conn_fact, False, False, 0)
        box.pack_start(facts, False, False, 0)

        sound, self._sound_chips = self._labeled_row("Sound", self._labeled("sounds"), None, self._pick_sound)
        quiet, self._dnd_chips = self._labeled_row("Quiet", self._labeled("dnd"), None, self._pick_dnd)
        limit, self._limit_chips = self._labeled_row(
            "Charge",
            self._labeled("charge_limits"),
            "0",
            self._pick_limit,
        )
        box.pack_start(sound, False, False, 0)
        box.pack_start(quiet, False, False, 0)
        box.pack_start(limit, False, False, 0)

        msg_row = Gtk.Box(spacing=8)
        msg_kicker = kicker("Latest")
        msg_kicker.set_valign(Gtk.Align.CENTER)
        self._msg_label = Gtk.Label(label="—", xalign=0)
        self._msg_label.get_style_context().add_class("quiet")
        self._msg_label.set_ellipsize(Pango.EllipsizeMode.END)
        self._msg_label.set_hexpand(True)
        self._otp_copy_btn = Gtk.Button(label="Copy OTP")
        self._otp_copy_btn.get_style_context().add_class("ghost")
        self._otp_copy_btn.connect("clicked", lambda *_: self._copy_otp(self._latest_otp_code))
        msg_row.pack_start(msg_kicker, False, False, 0)
        msg_row.pack_start(self._msg_label, True, True, 0)
        msg_row.pack_start(self._otp_copy_btn, False, False, 0)
        self._otp_copy_btn.hide()
        self._otp_copy_btn.set_no_show_all(True)

        switches = Gtk.Box(spacing=16)
        self.phone_lock = Gtk.Switch()
        self.phone_lock.set_active(bool(self.settings.get("phone_lock")))
        self.phone_lock.set_valign(Gtk.Align.CENTER)
        self.phone_lock.connect("notify::active", self._on_phone_lock)
        lock_box = Gtk.Box(spacing=8)
        lock_box.pack_start(Gtk.Label(label="Keep phone on this screen", xalign=0), False, False, 0)
        lock_box.pack_start(self.phone_lock, False, False, 0)

        self.pause_media = Gtk.Switch()
        self.pause_media.set_active(bool(self.settings.get("pause_media", True)))
        self.pause_media.set_valign(Gtk.Align.CENTER)
        self.pause_media.connect("notify::active", self._on_switch)
        media_box = Gtk.Box(spacing=8)
        media_box.pack_start(Gtk.Label(label="Pause media on call", xalign=0), False, False, 0)
        media_box.pack_start(self.pause_media, False, False, 0)

        self.auto_copy_otp = Gtk.Switch()
        self.auto_copy_otp.set_active(bool(self.settings.get("auto_copy_otp", True)))
        self.auto_copy_otp.set_valign(Gtk.Align.CENTER)
        self.auto_copy_otp.connect("notify::active", self._on_switch)
        otp_box = Gtk.Box(spacing=8)
        otp_box.pack_start(Gtk.Label(label="Auto-copy OTP", xalign=0), False, False, 0)
        otp_box.pack_start(self.auto_copy_otp, False, False, 0)

        switches.pack_start(lock_box, False, False, 0)
        switches.pack_start(media_box, False, False, 0)
        switches.pack_start(otp_box, False, False, 0)
        box.pack_start(switches, False, False, 0)

        wifi_card, wifi_box = self._card()
        wifi_row = Gtk.Box(spacing=8)
        wifi_kicker = kicker("Wi-Fi ADB")
        wifi_kicker.set_valign(Gtk.Align.CENTER)
        self._wifi_entry = Gtk.Entry()
        self._wifi_entry.set_placeholder_text("Phone IP (e.g. 192.168.1.50)")
        self._wifi_entry.set_width_chars(22)
        self._wifi_enable_btn = Gtk.Button(label="Enable over USB")
        self._wifi_enable_btn.get_style_context().add_class("ghost")
        self._wifi_enable_btn.connect("clicked", lambda *_: self.session.enable_wireless_adb())
        self._wifi_connect_btn = Gtk.Button(label="Connect")
        self._wifi_connect_btn.get_style_context().add_class("ghost")
        self._wifi_connect_btn.connect(
            "clicked", lambda *_: self.session.connect_wireless(self._wifi_entry.get_text())
        )
        self._wifi_disconnect_btn = Gtk.Button(label="Disconnect")
        self._wifi_disconnect_btn.get_style_context().add_class("ghost")
        self._wifi_disconnect_btn.connect("clicked", lambda *_: self.session.disconnect_wireless())
        wifi_row.pack_start(wifi_kicker, False, False, 0)
        wifi_row.pack_start(self._wifi_entry, True, True, 0)
        wifi_row.pack_start(self._wifi_enable_btn, False, False, 0)
        wifi_row.pack_start(self._wifi_connect_btn, False, False, 0)
        wifi_row.pack_start(self._wifi_disconnect_btn, False, False, 0)
        self._wifi_status_label = Gtk.Label(
            label="Plug in USB and click Enable over USB to keep call alerts working wirelessly.",
            xalign=0,
        )
        self._wifi_status_label.get_style_context().add_class("detail")
        self._wifi_status_label.set_ellipsize(Pango.EllipsizeMode.END)
        wifi_box.pack_start(wifi_row, False, False, 0)
        wifi_box.pack_start(self._wifi_status_label, False, False, 0)

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        page.set_valign(Gtk.Align.START)
        page.pack_start(card, False, False, 0)
        page.pack_start(wifi_card, False, False, 0)
        page.pack_start(self._build_log_view(), False, False, 0)
        return page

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
        self._phone_hold = time.monotonic() + 1.6
        self.persist()
        self.session.set_phone_lock(switch.get_active())

    def _pick_limit(self, value):
        if self._loading or self._phone_guard:
            return
        self._phone_hold = time.monotonic() + 1.6
        self.session.set_charge_limit(int(value))

    def _build_stage(self):
        self.stage = Gtk.EventBox()
        self.stage.get_style_context().add_class("stage")
        self.stage.set_size_request(320, 200)
        self.stage.set_hexpand(True)
        self.stage.set_vexpand(True)
        self.preview = PreviewImage()
        self.preview.set_hexpand(True)
        self.preview.set_vexpand(True)
        self.stage.add(self.preview)
        return self.stage

    def _build_todos(self):
        card, box = self._card()
        head = Gtk.Box(spacing=8)
        head.pack_start(kicker("To do"), False, False, 0)
        self._todo_count = Gtk.Label(xalign=1)
        self._todo_count.get_style_context().add_class("quiet")
        head.pack_start(self._todo_count, False, False, 0)
        self._clear_done = Gtk.Button(label="Clear")
        self._clear_done.get_style_context().add_class("link")
        self._clear_done.set_no_show_all(True)
        self._clear_done.connect("clicked", self._clear_finished)
        head.pack_start(self._clear_done, False, False, 0)
        box.pack_start(head, False, False, 0)

        self._add_row = Gtk.Box(spacing=6)
        self._todo_entry = Gtk.Entry()
        self._todo_entry.set_placeholder_text("Add a task")
        self._todo_entry.set_hexpand(True)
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
        scroll.set_propagate_natural_height(True)
        scroll.set_min_content_height(0)
        scroll.set_max_content_height(460)
        scroll.add(self._todo_rows)
        scroll.set_no_show_all(True)
        box.pack_start(scroll, False, False, 0)
        self._todo_scroll = scroll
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
            self._todo_count.set_text("")
        self._clear_done.set_visible(done_n > 0)
        self._todo_scroll.set_visible(bool(self._todos))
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

    def _todo_key(self, _entry, event):
        if event.keyval == Gdk.KEY_Escape:
            self._todo_entry.set_text("")
            return True
        return False

    def _add_todo(self, *_args):
        text = " ".join(self._todo_entry.get_text().split())
        if not text:
            return
        self._todos.append({"text": text[:120], "done": False, "color": self._next_color()})
        self._todo_entry.set_text("")
        self._todo_entry.grab_focus()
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
        return tuple((name[:1].upper() + name[1:], rows) for name, rows in groups.items())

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

    def _build_display(self):
        display, display_box = self._card()
        display_box.pack_start(kicker("Resolution"), False, False, 0)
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
        self.port.set_size_request(88, -1)
        self.port.connect("focus-out-event", self._commit_text)

        secret = Gtk.Box(spacing=4)
        self.password = Gtk.Entry()
        self.password.set_visibility(False)
        self.password.set_text(self.settings["password"])
        self.password.set_size_request(140, -1)
        self.password.connect("focus-out-event", self._commit_text)
        self._reveal = Gtk.Button(label="Show")
        self._reveal.get_style_context().add_class("link")
        self._reveal.connect("clicked", self._toggle_password)
        secret.pack_start(self.password, True, True, 0)
        secret.pack_start(self._reveal, False, False, 0)
        pair = Gtk.Box(spacing=16)
        pair.pack_start(field("Port", self.port), False, False, 0)
        pair.pack_start(field("Password", secret), False, False, 0)
        display_box.pack_start(pair, False, False, 0)

        login = Gtk.Box(spacing=8)
        login_name = Gtk.Label(label="Open when you log in", xalign=0)
        self.autostart = Gtk.Switch()
        self.autostart.set_active(self.settings["autostart"])
        self.autostart.set_valign(Gtk.Align.CENTER)
        self.autostart.connect("notify::active", self._on_switch)
        login.pack_start(login_name, False, False, 0)
        login.pack_start(self.autostart, False, False, 0)
        display_box.pack_start(login, False, False, 0)
        return display

    def _build_idle(self):
        idle, idle_box = self._card()
        idle_box.pack_start(kicker("When you leave"), False, False, 0)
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
        stay_name = Gtk.Label(label="Stay awake", xalign=0)
        self.stay = Gtk.Switch()
        self.stay.set_active(self.settings["stay_awake"])
        self.stay.set_valign(Gtk.Align.CENTER)
        self.stay.connect("notify::active", self._on_switch)
        stay_row.pack_start(stay_name, False, False, 0)
        stay_row.pack_start(self.stay, False, False, 0)
        idle_box.pack_start(stay_row, False, False, 0)
        return idle

    def _build_brightness(self):
        card, box = self._card()
        head = Gtk.Box(spacing=8)
        name = Gtk.Label(label="Brightness", xalign=0)
        name.get_style_context().add_class("quiet")
        self.bright_value = Gtk.Label(label="—", xalign=0)
        head.pack_start(name, False, False, 0)
        head.pack_start(self.bright_value, False, False, 0)
        box.pack_start(head, False, False, 0)
        self._bright_max = 4095
        if self._default_bright:
            self._bright_max = max(self._bright_max, int(self._default_bright))
        self.bright = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, self._bright_max, 1)
        self.bright.set_value(self._default_bright or 0)
        self.bright.set_draw_value(False)
        self.bright.connect("value-changed", self._on_bright_slide)
        self.bright.connect("button-press-event", self._hold_bright)
        self.bright.connect("button-release-event", self._commit_bright)
        box.pack_start(self.bright, False, False, 0)
        actions = Gtk.Box(spacing=8)
        self.dim_button = Gtk.Button(label="Dim")
        self.wake_button = Gtk.Button(label="Wake")
        for button in (self.dim_button, self.wake_button):
            button.get_style_context().add_class("ghost")
            button.set_hexpand(True)
        self.dim_button.connect("clicked", lambda *_: self.session.dim_now())
        self.wake_button.connect("clicked", lambda *_: self.session.wake_now())
        actions.pack_start(self.dim_button, True, True, 0)
        actions.pack_start(self.wake_button, True, True, 0)
        box.pack_start(actions, False, False, 0)
        return card

    def _build_clock_controls(self):
        card, box = self._card()
        card.set_valign(Gtk.Align.START)
        theme_name = kicker("Theme")
        theme_name.set_size_request(54, -1)
        theme_name.set_valign(Gtk.Align.CENTER)
        theme, self._theme_chips, _choose_theme = choice_row(
            [(str(item["label"]), str(item["id"])) for item in self.settings["themes"]],
            self._theme,
            self._pick_theme,
        )
        theme_row = Gtk.Box(spacing=6)
        theme_row.pack_start(theme_name, False, False, 0)
        theme_row.pack_start(theme, False, False, 0)
        box.pack_start(theme_row, False, False, 0)
        faces, self._face_chips, _choose_face = linked_choice_rows(
            self._face_groups(),
            self._face,
            self._pick_face,
        )
        box.pack_start(faces, False, False, 0)
        move_name = kicker("Move")
        move_name.set_size_request(54, -1)
        move_name.set_valign(Gtk.Align.CENTER)
        move, self._motion_chips, _choose_motion = choice_row(
            [(str(item["label"]), str(item["id"])) for item in self.settings["motions"]],
            self._motion,
            self._pick_motion,
        )
        move_row = Gtk.Box(spacing=6)
        move_row.pack_start(move_name, False, False, 0)
        move_row.pack_start(move, False, False, 0)
        box.pack_start(move_row, False, False, 0)
        hold_name = kicker("Time")
        hold_name.set_size_request(54, -1)
        hold_name.set_valign(Gtk.Align.CENTER)
        hold, self._point_chips, _choose_point = choice_row(
            [(str(item["label"]), int(item["secs"])) for item in self.settings["point_choices"]],
            self._point_secs,
            self._pick_point,
        )
        self._hold_row = Gtk.Box(spacing=6)
        self._hold_row.set_no_show_all(True)
        self._hold_row.pack_start(hold_name, False, False, 0)
        self._hold_row.pack_start(hold, False, False, 0)
        box.pack_start(self._hold_row, False, False, 0)
        tools = Gtk.Box(spacing=8)
        self.show_clock = self._toggle("Show clock", self.settings["clock"])
        self.hour12 = self._toggle("12-hour", self.settings["hour12"])
        tools.pack_start(self.show_clock, False, False, 0)
        tools.pack_start(self.hour12, False, False, 0)
        box.pack_start(tools, False, False, 0)
        return card

    def _build_log_view(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        top = Gtk.Box(spacing=8)
        self._log_status = Gtk.Label(label="", xalign=0)
        self._log_status.get_style_context().add_class("faint")
        top.pack_start(self._log_status, True, True, 0)
        refresh = Gtk.Button(label="Refresh")
        refresh.get_style_context().add_class("link")
        refresh.connect("clicked", lambda *_: self._refresh_log())
        top.pack_end(refresh, False, False, 0)
        page.pack_start(top, False, False, 0)
        columns = Gtk.Box(spacing=12, homogeneous=True)
        self._log_calls = self._log_column(columns, "CALL LOG")
        self._log_notifs = self._log_column(columns, "NOTIFICATIONS")
        page.pack_start(columns, True, True, 0)
        return page

    def _log_column(self, parent, title):
        shell, box = self._card()
        box.pack_start(kicker(title), False, False, 0)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)
        scroll.set_min_content_height(260)
        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        scroll.add(rows)
        box.pack_start(scroll, True, True, 0)
        parent.pack_start(shell, True, True, 0)
        return rows

    def _log_tick(self):
        if self._destroyed or self.stack.get_visible_child_name() != "phone":
            self._log_timer = 0
            return False
        self._refresh_log()
        return True

    def _refresh_log(self):
        if self._log_loading:
            return
        self._log_loading = True
        self._log_status.set_text("Reading from phone…")
        self.session.fetch_phone_log(self._on_phone_log)

    @staticmethod
    def _log_time(ms):
        if not ms:
            return ""
        stamp = datetime.fromtimestamp(ms / 1000)
        if stamp.date() == datetime.now().date():
            return stamp.strftime("%H:%M")
        return stamp.strftime("%d %b %H:%M")

    @staticmethod
    def _log_row(icon, heading, detail, when):
        row = Gtk.Box(spacing=8)
        image = Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.MENU)
        image.set_valign(Gtk.Align.START)
        row.pack_start(image, False, False, 0)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        top = Gtk.Box(spacing=6)
        title = Gtk.Label(label=heading, xalign=0)
        title.set_ellipsize(Pango.EllipsizeMode.END)
        top.pack_start(title, True, True, 0)
        stamp = Gtk.Label(label=when, xalign=1)
        stamp.get_style_context().add_class("faint")
        top.pack_end(stamp, False, False, 0)
        text.pack_start(top, False, False, 0)
        if detail:
            sub = Gtk.Label(label=detail, xalign=0)
            sub.get_style_context().add_class("faint")
            sub.set_line_wrap(True)
            sub.set_lines(2)
            sub.set_ellipsize(Pango.EllipsizeMode.END)
            sub.set_max_width_chars(40)
            text.pack_start(sub, False, False, 0)
        row.pack_start(text, True, True, 0)
        return row

    @staticmethod
    def _log_fill(box, rows, empty):
        for child in box.get_children():
            box.remove(child)
        if not rows:
            label = Gtk.Label(label=empty, xalign=0)
            label.get_style_context().add_class("faint")
            box.pack_start(label, False, False, 0)
        for row in rows:
            box.pack_start(row, False, False, 0)
        box.show_all()

    def _on_phone_log(self, result):
        self._log_loading = False
        if self._destroyed:
            return False
        icons = {
            "Incoming": "call-incoming-symbolic",
            "Outgoing": "call-outgoing-symbolic",
            "Missed": "call-missed-symbolic",
            "Rejected": "call-stop-symbolic",
            "Blocked": "action-unavailable-symbolic",
        }
        calls = []
        for call in result["calls"]:
            who = call["name"] or call["number"] or "Unknown"
            detail = call["type"]
            if call["name"] and call["number"]:
                detail += f"  ·  {call['number']}"
            if call["duration"]:
                minutes, seconds = divmod(call["duration"], 60)
                detail += f"  ·  {minutes}:{seconds:02d}"
            calls.append(self._log_row(icons.get(call["type"], "call-start-symbolic"), who, detail, self._log_time(call["date_ms"])))
        notifs = []
        for item in result["notifications"]:
            heading = f"{item['app']}: {item['title']}" if item["title"] else item["app"]
            notifs.append(self._log_row("preferences-system-notifications-symbolic", heading, item["text"], self._log_time(item["time_ms"])))
        self._log_fill(self._log_calls, calls, "No calls found.")
        self._log_fill(self._log_notifs, notifs, "No notifications on the phone.")
        status = result["error"] or f"Updated {datetime.now().strftime('%H:%M:%S')}"
        self._log_status.set_text(status)
        return False

    def _build_todo_view(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        page.set_valign(Gtk.Align.START)
        page.pack_start(self._build_todos(), False, False, 0)
        return page

    def _build_setup_view(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        page.set_valign(Gtk.Align.START)
        page.pack_start(self._build_display(), False, False, 0)
        quit_row = Gtk.Box()
        quit_button = Gtk.Button(label="Quit")
        quit_button.get_style_context().add_class("link")
        quit_button.set_halign(Gtk.Align.START)
        quit_button.connect("clicked", lambda *_: self._quit())
        quit_row.pack_start(quit_button, False, False, 0)
        page.pack_start(quit_row, False, False, 0)
        return page

    def _card(self):
        shell = Gtk.EventBox()
        shell.get_style_context().add_class("card")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_start(12)
        box.set_margin_end(12)
        box.set_margin_top(10)
        box.set_margin_bottom(10)
        shell.add(box)
        return shell, box

    def _toggle(self, text, active):
        chip = Toggle(text, active)
        chip.connect("clicked", lambda *_: self._on_switch())
        return chip

    def _shown(self):
        if self._destroyed:
            return False
        self._place_on_desk()
        self._loading = False
        self._draw_preview()
        self._sync_hold()
        self._refresh_weather()
        GLib.timeout_add(10 * 60 * 1000, self._refresh_weather)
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
            self._placed = True
            return False
        work = None
        display = Gdk.Display.get_default()
        if display is not None:
            for i in range(display.get_n_monitors()):
                monitor = display.get_monitor(i)
                geo = monitor.get_geometry()
                if geo.x == desk.x and geo.y == desk.y:
                    work = monitor.get_workarea()
                    break
        if work is not None:
            width, height = self.get_size()
            limit_w = max(640, work.width - 24)
            limit_h = max(420, work.height - 16)
            if width > limit_w or height > limit_h:
                self.resize(min(width, limit_w), min(height, limit_h))
            self.move(work.x + 16, work.y + 8)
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

    def _on_destroy(self, *_args):
        self._destroyed = True
        for attr in ("_pulse_id", "_minute_id", "_size_timer"):
            source = getattr(self, attr, 0)
            if source:
                GLib.source_remove(source)
                setattr(self, attr, 0)

    def _quit(self):
        if self._quitting:
            return
        self._quitting = True
        self.hide()
        self._on_destroy()
        self._notifier.close_ringing()
        if self._media_paused:
            self._media_paused = False
            self._media.resume()
        if self.tray is not None:
            self.tray.close()

        def finish():
            try:
                self.session.shutdown()
            finally:
                app = self.get_application()
                if app is not None:
                    GLib.idle_add(app.quit)

        threading.Thread(target=finish, daemon=False).start()

    def _toggle_password(self, _button):
        show = not self.password.get_visibility()
        self.password.set_visibility(show)
        self._reveal.set_label("Hide" if show else "Show")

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

    def _pick_theme(self, value):
        ids = {str(item["id"]) for item in self.settings["themes"]}
        self._theme = value if value in ids else self.settings["theme"]
        self.persist()
        if self._theme == "weather":
            self._refresh_weather()

    def _refresh_weather(self):
        def work():
            try:
                self.clock.refresh_weather()
            except Exception:
                pass
            GLib.idle_add(self._after_weather)

        threading.Thread(target=work, daemon=True).start()
        return True

    def _after_weather(self):
        if self._destroyed:
            return False
        self._preview_style = None
        self._draw_preview()
        return False

    def _pick_face(self, value):
        self._face = value if value in self._face_ids() else self.settings["face"]
        self.persist()

    def _sync_hold(self):
        if self._motion == "points":
            self._hold_row.set_no_show_all(False)
            self._hold_row.show_all()
        else:
            self._hold_row.hide()
            self._hold_row.set_no_show_all(True)

    def _pick_motion(self, value):
        ids = {str(item["id"]) for item in self.settings["motions"]}
        self._motion = value if value in ids else self.settings["motion"]
        self._sync_hold()
        self.persist()

    def _pick_point(self, value):
        choices = {int(item["secs"]) for item in self.settings["point_choices"]}
        self._point_secs = int(value) if int(value) in choices else int(self.settings["point_secs"])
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
            "pause_media": self.pause_media.get_active(),
            "auto_copy_otp": self.auto_copy_otp.get_active(),
            "autostart": self.autostart.get_active(),
            "hour12": self.hour12.get_active(),
            "face": self._face,
            "motion": self._motion,
            "point_secs": int(self._point_secs),
            "theme": self._theme,
            "todos": [dict(item) for item in self._todos],
            "brightness": self._default_bright,
        }

    def _style(self):
        data = self._collect()
        return {
            "face": data["face"],
            "hour12": data["hour12"],
            "todos": data["todos"],
            "motion": data["motion"],
            "point_secs": int(data["point_secs"]),
            "theme": data["theme"],
        }

    def persist(self):
        if self._loading:
            return
        self.settings = save(self._collect())
        self.session.configure(self.settings)
        install_autostart(self.settings["autostart"])

    def _commit_text(self, *_args):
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
        if self._destroyed:
            return False
        self._paint(payload)
        return False

    def _set_dot(self, kind):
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
        status = {
            "stopped": "On" if self._external else "Off",
            "starting": "Starting",
            "running": "On",
            "stopping": "Stopping",
            "error": "Problem",
        }
        if state == "starting":
            action = "Cancel"
        elif state in ("running", "stopping") or (state == "stopped" and self._external):
            action = "Stop"
        else:
            action = "Start"
        self.state_label.set_text(action)
        base_status = status.get(state, state)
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
            icon = "media-playback-stop-symbolic"
            context.add_class("stop")
        elif state in ("running", "starting") or (state == "stopped" and self._external):
            icon = "media-playback-stop-symbolic"
            context.add_class("stop")
        else:
            icon = "media-playback-start-symbolic"
            context.add_class("primary")
        self.action_icon.set_from_icon_name(icon, Gtk.IconSize.MENU)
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
        auto = bool(payload.get("auto_brightness"))
        self.bright.set_sensitive(not auto)
        self.bright.set_tooltip_text("Auto-brightness is on. Turn it off on the phone to set brightness here." if auto else None)
        bright = payload.get("brightness")
        if auto and not payload.get("idle"):
            if bright is not None:
                self._loading = True
                self.bright.set_value(max(0, min(max(1, int(self._bright_max)), int(bright))))
                self._loading = False
            self.bright_value.set_text("Auto")
        elif bright is not None and time.monotonic() >= self._bright_hold:
            if not payload.get("idle") and int(bright) > 30:
                self._default_bright = int(bright)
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
        if time.monotonic() >= self._phone_hold and "phone_lock" in payload:
            locked_on_phone = bool(payload["phone_lock"])
            if self.phone_lock.get_active() != locked_on_phone:
                self._phone_guard = True
                self.phone_lock.set_active(locked_on_phone)
                self.settings["phone_lock"] = locked_on_phone
                self._phone_guard = False
        self._paint_call(payload.get("call"), payload.get("missed_call"), base_status)
        self._paint_messages_and_wireless(payload)

    def _on_notif_action(self, action_key):
        if action_key == "default":
            self.show()
            self.deiconify()
            self.present()
        elif action_key in ("answer", "silence", "end"):
            self.session.call_action(action_key)

    def _copy_otp(self, code):
        if not code:
            return
        clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        if clipboard is not None:
            clipboard.set_text(str(code), -1)
            clipboard.store()

    def _paint_call(self, call, missed_call, base_status):
        card_ctx = self._call_card.get_style_context()
        badge_ctx = self._call_badge.get_style_context()
        if self.tray is not None:
            self.tray.set_call(call)

        if not call:
            self._notifier.close_ringing()
            self._last_call_key = None
            if self._media_paused:
                self._media_paused = False
                threading.Thread(target=self._media.resume, daemon=True).start()
            card_ctx.remove_class("ringing")
            if missed_call:
                card_ctx.add_class("missed")
                badge_ctx.add_class("missed")
                at = missed_call.get("at")
                badge = f"Missed call · {at}" if at else "Missed call"
                caller = missed_call.get("caller") or "Unknown"
                detail = missed_call.get("detail") or ""
                self._call_badge.set_text(badge)
                self._call_caller.set_text(caller)
                self._call_detail.set_text(detail)
                self._call_detail.set_visible(bool(detail))
                self._btn_silence.set_visible(False)
                self._btn_answer.set_visible(False)
                self._btn_end.set_visible(False)
                self._btn_dismiss.set_visible(True)
                self._call_card.show()
                self._call_fact_label.set_text(f"Missed · {caller}")
                if self.tray is not None:
                    self.tray.set_detail(f"Missed call: {caller}")
                mkey = missed_call.get("key")
                if mkey and mkey != self._last_missed_key:
                    self._last_missed_key = mkey
                    self._notifier.notify_info(
                        f"Missed call: {caller}",
                        detail or f"Missed at {at}" if at else "Missed phone call",
                        icon="call-missed",
                    )
            else:
                card_ctx.remove_class("missed")
                badge_ctx.remove_class("missed")
                self._call_card.hide()
                self._call_fact_label.set_text("Idle" if self._battery_label.get_text() != "—" else "—")
                if self.tray is not None:
                    self.tray.set_detail(base_status)
            return

        card_ctx.remove_class("missed")
        badge_ctx.remove_class("missed")
        self._last_missed_key = None

        call_state = call.get("state") or "ringing"
        badge_map = {
            "ringing": "Incoming call",
            "dialing": "Dialing",
            "active": "On call",
        }
        badge = badge_map.get(call_state, "Call")
        if call_state == "active" and call.get("started_at"):
            secs = max(0, int(time.time() - float(call["started_at"])))
            badge = f"On call · {secs // 60:02d}:{secs % 60:02d}"

        caller = " ".join(str(call.get("caller") or "Unknown").split())
        detail = " ".join(str(call.get("detail") or "").split())
        is_cellular = call.get("source") == "phone"

        if call_state == "ringing":
            card_ctx.add_class("ringing")
        else:
            card_ctx.remove_class("ringing")
            self._notifier.close_ringing()

        self._call_badge.set_text(badge)
        self._call_caller.set_text(caller)
        self._call_detail.set_text(detail)
        self._call_detail.set_visible(bool(detail))

        ringing = call_state == "ringing"
        self._btn_silence.set_visible(ringing)
        self._btn_answer.set_visible(ringing and is_cellular)
        self._btn_end.set_label("Decline" if ringing else "End")
        self._btn_end.set_visible(is_cellular)
        self._btn_dismiss.set_visible(False)
        self._call_card.show()

        self._call_fact_label.set_text(f"{badge} · {caller}")
        if self.tray is not None:
            self.tray.set_detail(f"{badge}: {caller}")

        if self.pause_media.get_active() and not self._media_paused:
            self._media_paused = True
            threading.Thread(target=self._media.pause, daemon=True).start()

        key = call.get("key")
        if ringing and key and key != self._last_call_key:
            self._last_call_key = key
            self._notifier.notify_ringing(call)

    def _paint_messages_and_wireless(self, payload):
        otp = payload.get("otp")
        messages = payload.get("messages") or []
        if otp and otp.get("code"):
            code = str(otp["code"])
            self._latest_otp_code = code
            self._msg_label.set_text(f"OTP {code}  ·  {otp.get('sender') or otp.get('app')}")
            self._otp_copy_btn.set_visible(True)
            okey = otp.get("key")
            if okey and okey != self._last_otp_key:
                self._last_otp_key = okey
                if self.auto_copy_otp.get_active():
                    self._copy_otp(code)
                    self._notifier.notify_info(
                        f"OTP copied: {code}",
                        f"From {otp.get('sender') or otp.get('app')}",
                    )
        elif messages:
            latest = messages[0]
            self._latest_otp_code = ""
            self._otp_copy_btn.set_visible(False)
            sender = " ".join(str(latest.get("sender") or "").split())
            app_name = " ".join(str(latest.get("app") or "").split())
            text = " ".join(str(latest.get("text") or "").split())
            self._msg_label.set_text(f"{sender} ({app_name}): {text}")
        else:
            self._latest_otp_code = ""
            self._otp_copy_btn.set_visible(False)
            self._msg_label.set_text("—")

        wireless = payload.get("wireless") or {}
        mode = wireless.get("mode") or "none"
        target = wireless.get("target") or ""
        status = wireless.get("status") or ""
        mode_labels = {"usb": "USB", "wifi": f"Wi-Fi ({target})" if target else "Wi-Fi", "none": "Offline"}
        self._conn_label.set_text(mode_labels.get(mode, mode))
        if target and not self._wifi_entry.get_text().strip() and not self._wifi_entry.has_focus():
            self._wifi_entry.set_text(target)
        self._wifi_enable_btn.set_sensitive(mode == "usb")
        self._wifi_disconnect_btn.set_sensitive(mode == "wifi" or bool(target))
        if status:
            self._wifi_status_label.set_text(status)

    def _draw_preview(self):
        try:
            width = self.preview.get_allocated_width()
            height = self.preview.get_allocated_height()
            if width < 80 or height < 80:
                return
            style = self._style()
            todos = tuple(
                (item.get("text"), bool(item.get("done")), item.get("color"))
                for item in style.get("todos") or []
            )
            now = datetime.now().replace(second=0, microsecond=0)
            style_key = (
                now.strftime("%Y%m%d%H%M"),
                style.get("face"),
                bool(style.get("hour12")),
                todos,
                style["motion"],
                int(style["point_secs"]),
                style["theme"],
                self.clock.weather_stamp() if style["theme"] == "weather" else None,
            )
            size = self._preview_size
            size_changed = (
                size is None
                or abs(width - size[0]) > 8
                or abs(height - size[1]) > 8
            )
            if not size_changed and style_key == self._preview_style:
                return
            frame = self.clock.render_clock(width, height, now, 0, style)
            pixbuf, hold = self.clock.pil_to_pixbuf(frame)
            self.preview.set_from_pixbuf(pixbuf)
            self._hold = (pixbuf, hold)
            self._preview_style = style_key
            self._preview_size = (width, height)
        except Exception:
            return

    def _schedule_minute(self):
        if self._destroyed:
            return
        now = datetime.now()
        wait = (60 - now.second) * 1000 - now.microsecond // 1000 + 40
        if wait < 40:
            wait = 40
        self._minute_id = GLib.timeout_add(wait, self._on_minute)

    def _on_minute(self):
        self._minute_id = 0
        if self._destroyed:
            return False
        self._preview_style = None
        self._draw_preview()
        self._schedule_minute()
        return False

    def _pulse(self):
        if self._destroyed:
            self._pulse_id = 0
            return False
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

    def _on_signal():
        if app.window is not None:
            app.window._quit()
        else:
            app.quit()
        return False

    for sig in (signal.SIGINT, signal.SIGTERM):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, _on_signal)
    return app.run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
