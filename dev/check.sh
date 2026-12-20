#!/bin/sh
# all checks; output to a log, tail shown
cd "$(dirname "$0")/.." && { uv run ruff format && uv run ruff check && uv run pyright && uv run pytest -q; } > dev/check.log 2>&1; s=$?; tail -${1:-6} dev/check.log; exit $s
