#!/bin/bash
# Mojidori — double-click on macOS (or run ./START.command on Linux).
# The first run sets itself up; after that the app opens in your browser.

cd "$(dirname "$0")" || exit 1

pause_and_exit() {
    echo ""
    read -r -p "Press Enter to close this window..."
    exit "$1"
}

PYTHON_CMD=""
for candidate in python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 \
        && "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
        PYTHON_CMD="$candidate"
        break
    fi
done

if [ -z "$PYTHON_CMD" ]; then
    echo ""
    echo "  Mojidori needs Python 3.9 or newer, and it was not found."
    echo ""
    echo "  Install it from https://www.python.org/downloads/"
    echo "  then double-click this file again."
    pause_and_exit 1
fi

"$PYTHON_CMD" start.py "$@"
status=$?

if [ $status -ne 0 ]; then
    echo ""
    echo "  Something went wrong. The error is above."
    pause_and_exit $status
fi
