#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/../factorio-paths.env"

usage() {
  cat <<EOF
Usage:
  $(basename "$0")                 Launch Factorio (Steam install)
  $(basename "$0") --check-data    Run headless prototype load check (--dump-data --check-unused-prototype-data)
  $(basename "$0") --log [N]       Show last N lines of factorio-current.log (default: 80)
  $(basename "$0") -- <args...>    Pass arbitrary CLI arguments directly to factorio
EOF
}

case "${1:-}" in
  -h|--help)
    usage
    exit 0
    ;;
  --log)
    LINES="${2:-80}"
    if [[ ! -f "${FACTORIO_LOG_FILE}" ]]; then
      echo "Log file not found: ${FACTORIO_LOG_FILE}" >&2
      exit 1
    fi
    tail -n "${LINES}" "${FACTORIO_LOG_FILE}"
    exit 0
    ;;
  --check-data)
    echo "Running Factorio prototype load check..."
    exec "${FACTORIO_BIN}" --dump-data --check-unused-prototype-data
    ;;
  --)
    shift
    exec "${FACTORIO_BIN}" "$@"
    ;;
  *)
    exec "${FACTORIO_BIN}" "$@"
    ;;
esac
