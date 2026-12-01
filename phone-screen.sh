#!/bin/bash
# Opens the Phone Screen desktop app.
# The app starts the virtual display, the idle behavior, and the clock.
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec python3 "$DIR/phone-app.py" "$@"
