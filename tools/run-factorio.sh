#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/../factorio-paths.env"

exec python3 "${SCRIPT_DIR}/run-factorio.py" "$@"
