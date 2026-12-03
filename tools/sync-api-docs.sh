#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/../factorio-paths.env"

mkdir -p "${API_CACHE_DIR}"

if [[ ! -f "${FACTORIO_DOCS_DIR}/runtime-api.json" ]]; then
  echo "Error: runtime-api.json not found at ${FACTORIO_DOCS_DIR}" >&2
  exit 1
fi

cp "${FACTORIO_DOCS_DIR}/runtime-api.json" "${API_CACHE_DIR}/runtime-api.json"
cp "${FACTORIO_DOCS_DIR}/prototype-api.json" "${API_CACHE_DIR}/prototype-api.json"

VERSION="$("${FACTORIO_BIN}" --version 2>/dev/null | head -n 1 || echo "unknown")"
printf '%s\n' "${VERSION}" > "${API_CACHE_DIR}/VERSION"

echo "Synced Factorio API docs to ${API_CACHE_DIR}"
echo "Factorio ${VERSION}"
