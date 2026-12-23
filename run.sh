#!/bin/sh
# One command to run the app: ./run.sh   (or ./run.sh test)
set -e
cd "$(dirname "$0")"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "Python 3.11 or newer is needed."; exit 1; }
if ! cmp -s requirements.txt .venv/installed.txt; then
  python3 -m venv .venv
  .venv/bin/pip install -q --disable-pip-version-check -r requirements.txt
  cp requirements.txt .venv/installed.txt
fi
if [ "$1" = "test" ]; then shift; exec .venv/bin/python -m pytest "$@"; fi
echo "Open http://${HOST:-127.0.0.1}:${PORT:-8000}"
exec .venv/bin/python -m uvicorn app.main:app --host "${HOST:-127.0.0.1}" --port "${PORT:-8000}"
