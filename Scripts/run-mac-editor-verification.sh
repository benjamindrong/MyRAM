#!/bin/bash
set -euo pipefail
if [[ "${1:-}" == --help ]]; then
  printf 'Usage: %s [--recover-only]\n' "$0"
  exit 0
fi
if [[ $# -ne 0 && ( $# -ne 1 || "$1" != --recover-only ) ]]; then exit 2; fi
here=$(cd "$(dirname "$0")" && pwd -P)
exec python3 -B "$here/native-host-ownership.py" --retire-worktree "$here/retire-verification-worktree.py" --evidence MyRAM/UI-Automation --run-prefix installed-mac-editor- \
  --working-prefix myram-editor-mac. --lock myram-desktop --bundle com.northsignalstudio.myram.mac.automated.verification \
  --launcher derived/Build/Products/Debug/MyRAMMac.app/Contents/MacOS/MyRAMMac \
  "$@" "$here/run-mac-editor-verification-worker.sh"
