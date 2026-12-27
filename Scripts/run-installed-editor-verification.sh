#!/bin/bash
set -euo pipefail
if [[ "${1:-}" == --help ]]; then
  printf 'Usage: %s EXISTING_IOS_SIMULATOR_UDID\n' "$0"
  exit 0
fi
extra=
if [[ "${1:-}" == --recover-only ]]; then extra=--recover-only; shift; fi
[[ $# == 1 ]]
here=$(cd "$(dirname "$0")" && pwd -P)
exec python3 -B "$here/native-simulator-ownership.py" --project MyRAM ${extra:+"$extra"} "$here/run-installed-session.sh" "$1"
