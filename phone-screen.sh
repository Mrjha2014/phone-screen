#!/bin/bash
# Phone as second screen: krfb virtual monitor over USB (adb)
# Cursor away from the phone screen -> dim. Cursor back -> restore brightness.

RES="2400x1080"      # use 1600x720 if it lags
PORT=5900
PASS="yourpass"      # change this
IDLE_SECS=120        # seconds the cursor must be away before the phone dims
MODE="dim"           # "dim" = never locks | "sleep" = screen fully off, but may lock
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BRIGHT_FILE="/tmp/phone-screen.brightness"
KWIN_ID_FILE="/tmp/phone-screen.kwinscript"
WATCH_JS="$DIR/phonewatch.js"
CLOCK_PY="$DIR/phone-clock.py"
CLOCK_PID_FILE="/tmp/phone-screen.clock"

stop_phonewatch() {
    if [ -f "$KWIN_ID_FILE" ]; then
        qdbus6 org.kde.KWin /Scripting/Script"$(cat "$KWIN_ID_FILE")" org.kde.kwin.Script.stop >/dev/null 2>&1 || true
        rm -f "$KWIN_ID_FILE"
    fi
    qdbus6 org.kde.KWin /Scripting org.kde.kwin.Scripting.unloadScript phonewatch >/dev/null 2>&1 || true
}

start_phonewatch() {
    stop_phonewatch
    local id
    id=$(qdbus6 org.kde.KWin /Scripting org.kde.kwin.Scripting.loadScript "$WATCH_JS" phonewatch)
    if [ -z "$id" ] || [ "$id" -lt 0 ] 2>/dev/null; then
        echo "Could not load $WATCH_JS (KWin script id=$id)" >&2
        return 1
    fi
    echo "$id" > "$KWIN_ID_FILE"
    qdbus6 org.kde.KWin /Scripting/Script"$id" org.kde.kwin.Script.run
}

stop_clock() {
    if [ -f "$CLOCK_PID_FILE" ]; then
        kill "$(cat "$CLOCK_PID_FILE")" 2>/dev/null || true
        rm -f "$CLOCK_PID_FILE"
    fi
    pkill -f "$CLOCK_PY" 2>/dev/null || true
}

start_clock() {
    stop_clock
    python3 "$CLOCK_PY" >/tmp/phone-clock.log 2>&1 &
    echo $! > "$CLOCK_PID_FILE"
}

cleanup() {
    echo "Stopping..."
    pkill -P $WATCHER 2>/dev/null
    kill $WATCHER 2>/dev/null
    stop_clock
    stop_phonewatch
    pkill -f krfb-virtualmonitor
    adb reverse --remove-all 2>/dev/null
    adb shell svc power stayon false 2>/dev/null
    if [ -s "$BRIGHT_FILE" ]; then
        adb shell settings put system screen_brightness "$(tr -d '\r\n' < "$BRIGHT_FILE")"
    elif [ -n "$SAVED_BRIGHT" ]; then
        adb shell settings put system screen_brightness "$SAVED_BRIGHT"
    fi
    [ -n "$SAVED_MODE" ] && adb shell settings put system screen_brightness_mode "$SAVED_MODE"
    rm -f "$BRIGHT_FILE"
    exit 0
}
trap cleanup INT TERM

# Remember the level we should return to. Ignore the dim floor (the panel minimum is ~12).
remember_brightness() {
    local cur
    cur=$(adb shell settings get system screen_brightness | tr -d '\r\n')
    if [ "$cur" -gt 30 ] 2>/dev/null; then
        SAVED_BRIGHT=$cur
        printf '%s\n' "$cur" > "$BRIGHT_FILE"
    fi
}

phone_idle() {
    remember_brightness
    if [ "$MODE" = "sleep" ]; then
        adb shell input keyevent KEYCODE_SLEEP
    else
        local dim
        dim=$(tr -d '\r\n' < "$BRIGHT_FILE" 2>/dev/null || echo 4000)
        dim=$(( dim / 2 ))
        [ "$dim" -lt 1500 ] && dim=1500
        adb shell settings put system screen_brightness_mode 0
        adb shell settings put system screen_brightness "$dim"
        start_clock
    fi
    echo "Phone idle: moving clock (will restore ${SAVED_BRIGHT:-unknown})"
}

phone_wake() {
    local target now
    stop_clock
    target=$(tr -d '\r\n' < "$BRIGHT_FILE" 2>/dev/null || true)
    [ -z "$target" ] && target="${SAVED_BRIGHT:-4000}"
    if [ "$MODE" = "sleep" ]; then
        adb shell input keyevent KEYCODE_WAKEUP
        echo "Phone woken"
        return
    fi
    adb shell settings put system screen_brightness_mode 0
    adb shell settings put system screen_brightness "$target"
    sleep 0.2
    now=$(adb shell settings get system screen_brightness | tr -d '\r\n')
    # ColorOS sometimes keeps the dim floor after a single write. Write again if it stuck.
    if [ "$now" -le 30 ] 2>/dev/null && [ "$target" -gt 30 ] 2>/dev/null; then
        adb shell settings put system screen_brightness "$target"
        now=$(adb shell settings get system screen_brightness | tr -d '\r\n')
    fi
    echo "Phone brightness restored to $target (panel $now)"
}

# Cursor arrived on the phone output. Raise brightness if we dimmed it, or if the
# panel is still sitting on the dim floor.
enter_phone() {
    local now target
    now=$(adb shell settings get system screen_brightness | tr -d '\r\n')
    target=$(tr -d '\r\n' < "$BRIGHT_FILE" 2>/dev/null || true)
    if [ "$idle" -eq 1 ] || { [ "$now" -le 30 ] 2>/dev/null && { [ -z "$target" ] || [ "$target" -gt 30 ] 2>/dev/null; }; }; then
        phone_wake
        idle=0
    fi
}

pkill -f krfb-virtualmonitor 2>/dev/null
sleep 1

echo "Waiting for phone (USB debugging on)..."
adb wait-for-device

SAVED_BRIGHT=$(adb shell settings get system screen_brightness | tr -d '\r\n')
SAVED_MODE=$(adb shell settings get system screen_brightness_mode | tr -d '\r\n')
remember_brightness
# Already on the dim floor (a previous run never restored). Keep a usable target.
if [ ! -s "$BRIGHT_FILE" ]; then
    SAVED_BRIGHT=4000
    printf '%s\n' "$SAVED_BRIGHT" > "$BRIGHT_FILE"
fi
echo "Saved brightness $(tr -d '\r\n' < "$BRIGHT_FILE")"

adb reverse tcp:$PORT tcp:$PORT
adb shell svc power stayon usb 2>/dev/null

echo "Starting virtual monitor $RES on port $PORT"
krfb-virtualmonitor --name phone --resolution $RES --password "$PASS" --port $PORT 2>/dev/null &
sleep 1
start_phonewatch

# Cursor-on-phone-screen watcher. phonewatch.js prints PHONEWATCH_* to the journal.
(
    exec 3< <(journalctl --user -f -n 0 -o cat | grep --line-buffered PHONEWATCH)
    on=0; idle=0; since=$(date +%s)
    while true; do
        if read -t 1 -u 3 line; then
            case "$line" in
                *PHONEWATCH_STATE\ on*|*PHONEWATCH_ON*)
                    if [ "$on" -eq 0 ]; then enter_phone; fi
                    on=1 ;;
                *PHONEWATCH_STATE\ off*|*PHONEWATCH_OFF*)
                    if [ "$on" -eq 1 ]; then since=$(date +%s); echo "Cursor left the phone screen"; fi
                    on=0 ;;
            esac
        fi
        if [ "$on" -eq 0 ] && [ "$idle" -eq 0 ] && [ $(( $(date +%s) - since )) -ge "$IDLE_SECS" ]; then
            phone_idle; idle=1
        fi
    done
) &
WATCHER=$!

echo "Connect bVNC to localhost:$PORT"
echo "Mode: $MODE. After ${IDLE_SECS}s away, the phone shows a clock that moves every 3s. Cursor back restores the screen and brightness. Ctrl+C stops everything."
wait
