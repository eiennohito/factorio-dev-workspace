#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/../factorio-paths.env"

usage() {
  cat <<EOF
Usage:
  $(basename "$0") [--profile <name> | --steam] <mod-name>            Symlink mods/<mod-name> into Factorio's mods directory
  $(basename "$0") [--profile <name> | --steam] --unlink <mod-name>   Remove symlink from Factorio's mods directory
  $(basename "$0") [--profile <name> | --steam] --list                List workspace symlinks in Factorio's mods directory
EOF
}

PROFILE=""
USE_STEAM=0
TARGET_MODS_DIR="${FACTORIO_MODS_DIR}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --profile)
      if [[ $# -lt 2 ]]; then
        echo "Error: --profile requires a profile name." >&2
        exit 1
      fi
      if [[ ${USE_STEAM} -eq 1 ]]; then
        echo "Error: --profile and --steam are mutually exclusive." >&2
        exit 1
      fi
      PROFILE="$2"
      shift 2
      if [[ ! "${PROFILE}" =~ ^[a-zA-Z0-9._-]+$ || "${PROFILE}" == "." || "${PROFILE}" == ".." ]]; then
        echo "Error: Invalid profile name '${PROFILE}'." >&2
        exit 1
      fi
      TARGET_MODS_DIR="${FACTORIO_PROFILES_DIR}/${PROFILE}/mods"
      ;;
    --steam)
      if [[ -n "${PROFILE}" ]]; then
        echo "Error: --profile and --steam are mutually exclusive." >&2
        exit 1
      fi
      USE_STEAM=1
      TARGET_MODS_DIR="${STEAM_FACTORIO_MODS_DIR}"
      shift
      ;;
    *)
      break
      ;;
  esac
done

if [[ $# -lt 1 ]]; then
  usage
  exit 1
fi

case "$1" in
  -h|--help)
    usage
    exit 0
    ;;
  --list)
    mkdir -p "${TARGET_MODS_DIR}"
    echo "Workspace symlinks in ${TARGET_MODS_DIR}:"
    found=0
    for entry in "${TARGET_MODS_DIR}"/*; do
      if [[ -L "${entry}" ]]; then
        target="$(readlink -f "${entry}")"
        if [[ "${target}" == "${MODS_WORKSPACE_DIR}/"* || "${target}" == "${DEV_MODS_WORKSPACE_DIR}/"* ]]; then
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
    DEST="${TARGET_MODS_DIR}/${MOD_NAME}"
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
    mkdir -p "${TARGET_MODS_DIR}"
    MOD_NAME="$1"
    SRC="${MODS_WORKSPACE_DIR}/${MOD_NAME}"
    if [[ ! -d "${SRC}" || ! -f "${SRC}/info.json" ]]; then
      SRC="${DEV_MODS_WORKSPACE_DIR}/${MOD_NAME}"
    fi
    DEST="${TARGET_MODS_DIR}/${MOD_NAME}"
    if [[ ! -d "${SRC}" || ! -f "${SRC}/info.json" ]]; then
      echo "Error: ${MOD_NAME} is not a valid mod directory in mods/ or dev-mods/ (missing info.json)." >&2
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
