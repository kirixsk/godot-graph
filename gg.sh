#!/bin/sh
# Linux, macOS and Git Bash launcher. The check skips the Microsoft Store "python3" stub.
dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
for py in python3 python py; do
  if "$py" -c "import sys; sys.exit(sys.version_info < (3, 11, 5))" >/dev/null 2>&1; then
    exec "$py" "$dir/gg.py" "$@"
  fi
done
echo "godot-graph needs Python 3.11.5 or newer on PATH" >&2
exit 1
