#!/usr/bin/env bash
# macOS/Linux launcher (double-click in Finder, or run ./ghInstaller.command).
# Uses the first Python 3.8+ that has tkinter. Homebrew's Python often lacks it,
# so python.org's and Apple's built-in /usr/bin/python3 are tried as well.
cd "$(dirname "$0")"
export TK_SILENCE_DEPRECATION=1   # quiet Apple's "system Tk is deprecated" notice
CHECK='import sys, tkinter; sys.exit(0 if sys.version_info >= (3, 8) else 1)'
for py in python3 \
          /Library/Frameworks/Python.framework/Versions/Current/bin/python3 \
          /usr/local/bin/python3 /opt/homebrew/bin/python3 \
          /usr/bin/python3 python; do
    if command -v "$py" >/dev/null 2>&1 && "$py" -c "$CHECK" 2>/dev/null; then
        exec "$py" ghinstaller.py "$@"
    fi
done
echo "ghInstaller needs Python 3.8+ with tkinter."
echo "macOS: install Python from python.org (includes tkinter), or: brew install python-tk"
echo "Linux: sudo apt install python3-tk"
exit 1
