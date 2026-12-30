#!/bin/sh
set -eu
cd "$(dirname "$0")"
if ! test -x .venv/bin/python; then
  echo "Откройте терминал в папке проекта и выполните uv sync --locked"
  exit 1
fi
exec .venv/bin/python -E -s -m tg_mcp setup
