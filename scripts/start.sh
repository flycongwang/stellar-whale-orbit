#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PID_FILE="${PROJECT_DIR}/data/stellar-orbit.pid"
LOG_FILE="${PROJECT_DIR}/data/stellar-orbit.log"

mkdir -p "${PROJECT_DIR}/data"

if [[ -f "$PID_FILE" ]]; then
  OLD_PID="$(cat "$PID_FILE")"
  if [[ -n "$OLD_PID" ]] && kill -0 "$OLD_PID" 2>/dev/null; then
    echo "stellar-whale-orbit is already running (PID ${OLD_PID})"
    exit 0
  fi
  rm -f "$PID_FILE"
fi

ARGS=("$@")
if [[ ${#ARGS[@]} -eq 0 ]]; then
  ARGS=(web)
fi

nohup setsid bash -c 'echo $$ > "$1"; shift; exec "$@"' _ "$PID_FILE" "${PROJECT_DIR}/scripts/run.sh" "${ARGS[@]}" >> "$LOG_FILE" 2>&1 < /dev/null &
sleep 2

NEW_PID="$(cat "$PID_FILE" 2>/dev/null || true)"
if [[ -n "$NEW_PID" ]] && kill -0 "$NEW_PID" 2>/dev/null; then
  echo "stellar-whale-orbit started (PID ${NEW_PID}), log: ${LOG_FILE}"
else
  echo "stellar-whale-orbit failed to start; recent log:" >&2
  tail -n 30 "$LOG_FILE" >&2 || true
  rm -f "$PID_FILE"
  exit 1
fi
