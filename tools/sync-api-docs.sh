#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/../factorio-paths.env"

usage() {
  cat <<EOF
Usage:
  $(basename "$0")                    Sync API docs from active standalone install
  $(basename "$0") --version <id>     Sync API docs from a specific installed standalone version
  $(basename "$0") --steam            Sync API docs from Steam Factorio install
EOF
}

DOCS_DIR="${FACTORIO_DOCS_DIR}"
BIN_PATH="${FACTORIO_BIN}"
USE_STEAM=0
REQ_VERSION=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --steam)
      USE_STEAM=1
      shift
      ;;
    --version)
      if [[ $# -lt 2 ]]; then
        echo "Error: --version requires a version ID." >&2
        exit 1
      fi
      REQ_VERSION="$2"
      shift 2
      ;;
    *)
      echo "Error: Unknown argument '$1'" >&2
      usage >&2
      exit 1
      ;;
  esac
done

if [[ ${USE_STEAM} -eq 1 ]]; then
  DOCS_DIR="${STEAM_FACTORIO_DOCS_DIR}"
  BIN_PATH="${STEAM_FACTORIO_BIN}"
elif [[ -n "${REQ_VERSION}" ]]; then
  TARGET_DIR=""
  if [[ -d "${FACTORIO_VERSIONS_DIR}/${REQ_VERSION}" ]]; then
    TARGET_DIR="${FACTORIO_VERSIONS_DIR}/${REQ_VERSION}"
  else
    matches=( "${FACTORIO_VERSIONS_DIR}"/*-"${REQ_VERSION}" )
    if [[ ${#matches[@]} -eq 1 && -d "${matches[0]}" ]]; then
      TARGET_DIR="${matches[0]}"
    elif [[ ${#matches[@]} -gt 1 ]]; then
      echo "Error: Version '${REQ_VERSION}' is ambiguous in ${FACTORIO_VERSIONS_DIR}." >&2
      exit 1
    else
      echo "Error: Standalone version '${REQ_VERSION}' not found in ${FACTORIO_VERSIONS_DIR}." >&2
      exit 1
    fi
  fi
  DOCS_DIR="${TARGET_DIR}/doc-html"
  BIN_PATH="${TARGET_DIR}/bin/x64/factorio"
fi

mkdir -p "${API_CACHE_DIR}"

if [[ ! -f "${DOCS_DIR}/runtime-api.json" ]]; then
  echo "Error: runtime-api.json not found at ${DOCS_DIR}" >&2
  echo "Install standalone Factorio first: ./tools/factorio-install.py install experimental --use" >&2
  echo "Or sync from the Steam install:     ./tools/sync-api-docs.sh --steam" >&2
  exit 1
fi

cp "${DOCS_DIR}/runtime-api.json" "${API_CACHE_DIR}/runtime-api.json"
cp "${DOCS_DIR}/prototype-api.json" "${API_CACHE_DIR}/prototype-api.json"

VERSION="$("${BIN_PATH}" --version 2>/dev/null | head -n 1 || echo "unknown")"
printf '%s\n' "${VERSION}" > "${API_CACHE_DIR}/VERSION"

python3 "${SCRIPT_DIR}/gen-lua-stubs.py"

echo "Synced Factorio API docs to ${API_CACHE_DIR}"
echo "Factorio ${VERSION}"
