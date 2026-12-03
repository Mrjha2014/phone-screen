# Phone Screen

A Linux desktop app that turns an Android phone into a secondary display with an ambient clock. It runs on KDE Plasma. It creates a virtual display through `krfb` (VNC), watches whether the pointer is on the phone, dims the phone when idle, and shows a clock, to-do list, weather and call notifications on the phone panel.

## Requirements

- Linux with KDE Plasma (the app calls `qdbus6` and a KWin script, `phonewatch.js`).
- `krfb` for the virtual display and VNC server.
- `adb` with USB debugging enabled on the phone. The app reads battery, ringer, SIM and network state through `adb shell`.
- `notify-send` for desktop notifications.
- Python 3 with these packages:
  - PyGObject (GTK 3, Gdk, GdkPixbuf)
  - `dasbus`
  - `Pillow`
  - `numpy`
- The Ubuntu Sans font at `/usr/share/fonts/truetype/ubuntu/UbuntuSans[wdth,wght].ttf`, used by the clock.
- Internet access for weather (`api.open-meteo.com`) and location lookup (`ipwho.is`, `ipapi.co`).

## Run

```bash
./phone-screen.sh
```

The script starts `phone-app.py`, which opens the control window and starts the virtual display, idle behavior and clock.

Enable autostart from the app's settings. It writes `~/.config/autostart/phone-screen.desktop` and `~/.local/share/applications/phone-screen.desktop`.

## Files

| File | Purpose |
| --- | --- |
| `phone-screen.sh` | Launcher. |
| `phone-app.py` | GTK control window, D-Bus notification service, app entry point. |
| `session.py` | Virtual display session: `krfb`, `adb` polling, idle dimming, phone lock and brightness sync. |
| `phone-clock.py` | Clock rendered on the phone panel. |
| `phonewatch.js` | KWin script that reports whether the pointer is on the output named `phone`. |
| `settings.py` | Reads and writes `settings.json`. |
| `phone-screen.css` | Styling for the control window. |

## Settings

Settings live in `settings.json` next to the code, and the app edits them from its window. Main keys:

- `resolution`, `port`, `password`: virtual display size and VNC port and password.
- `idle_secs`, `brightness`, `dim_floor`, `stay_awake`, `phone_lock`: idle and brightness behavior.
- `face`, `hour12`, `show_ring`, `show_date`, `show_day`, `motion`, `theme`: clock appearance.
- `todos`, `task_colors`: to-do list on the clock.
- `dnd`, `sounds`, `charge_limits`, `pause_media`, `auto_copy_otp`: phone integration.
- `autostart`: start with the desktop session.

`settings.json` contains the VNC password and is written with mode `0600`. Do not commit it. It is listed in `.gitignore`, but if it was committed earlier, run `git rm --cached settings.json weather.json` and change the password.

## Development

There are no automated tests yet. A syntax check:

```bash
python3 -m py_compile phone-app.py phone-clock.py session.py settings.py
```
