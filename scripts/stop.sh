#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PID_FILE="${PROJECT_DIR}/data/stellar-orbit.pid"

if [[ ! -f "$PID_FILE" ]]; then
  echo "stellar-whale-orbit is not running (no PID file)"
  exit 0
fi

PID="$(cat "$PID_FILE")"
if [[ -n "$PID" ]] && kill -0 "$PID" 2>/dev/null; then
  kill "$PID"
  for _ in {1..15}; do
    if ! kill -0 "$PID" 2>/dev/null; then
      break
    fi
    sleep 0.5
  done
  if kill -0 "$PID" 2>/dev/null; then
    kill -9 "$PID" || true
  fi
  echo "stellar-whale-orbit stopped (PID ${PID})"
else
  echo "stellar-whale-orbit process ${PID} was not running"
fi
rm -f "$PID_FILE"
