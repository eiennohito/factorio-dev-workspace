#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/../factorio-paths.env"

usage() {
  cat <<EOF
Usage:
  $(basename "$0") <mod-name>            Symlink mods/<mod-name> into Factorio's mods directory
  $(basename "$0") --unlink <mod-name>   Remove symlink from Factorio's mods directory
  $(basename "$0") --list                List workspace symlinks in Factorio's mods directory
EOF
}

if [[ $# -lt 1 ]]; then
  usage
  exit 1
fi

mkdir -p "${FACTORIO_MODS_DIR}"

case "$1" in
  -h|--help)
    usage
    exit 0
    ;;
  --list)
    echo "Workspace symlinks in ${FACTORIO_MODS_DIR}:"
    found=0
    for entry in "${FACTORIO_MODS_DIR}"/*; do
      if [[ -L "${entry}" ]]; then
        target="$(readlink -f "${entry}")"
        if [[ "${target}" == "${MODS_WORKSPACE_DIR}/"* ]]; then
          printf '  %s -> %s\n' "$(basename "${entry}")" "${target}"
          found=1
        fi
      fi
    done
    if [[ ${found} -eq 0 ]]; then
      echo "  (none)"
    fi
    exit 0
    ;;
  --unlink)
    if [[ $# -lt 2 ]]; then
      echo "Error: specify a mod name to unlink." >&2
      exit 1
    fi
    MOD_NAME="$2"
    DEST="${FACTORIO_MODS_DIR}/${MOD_NAME}"
    if [[ -L "${DEST}" ]]; then
      rm "${DEST}"
      echo "Unlinked ${DEST}"
    else
      echo "Error: ${DEST} is not a symlink." >&2
      exit 1
    fi
    exit 0
    ;;
  *)
    MOD_NAME="$1"
    SRC="${MODS_WORKSPACE_DIR}/${MOD_NAME}"
    DEST="${FACTORIO_MODS_DIR}/${MOD_NAME}"
    if [[ ! -d "${SRC}" || ! -f "${SRC}/info.json" ]]; then
      echo "Error: ${SRC} is not a valid mod directory (missing info.json)." >&2
      exit 1
    fi
    if [[ -e "${DEST}" && ! -L "${DEST}" ]]; then
      echo "Error: ${DEST} already exists and is not a symlink." >&2
      exit 1
    fi
    ln -sfn "${SRC}" "${DEST}"
    echo "Linked ${DEST} -> ${SRC}"
    ;;
esac
