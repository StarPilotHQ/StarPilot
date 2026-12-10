#!/usr/bin/env bash
# Start the matching FastRPC listener for one offroad replay command.
set -eu
cd -- "$(dirname -- "$0")"
[[ $(cat /data/params/d/IsOffroad) == 1 ]] || { echo "Device must be offroad" >&2; exit 2; }
[[ $# -gt 0 ]] || { echo "usage: with_listener.sh command [args ...]" >&2; exit 2; }
export LD_LIBRARY_PATH="$PWD${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export ADSP_LIBRARY_PATH="$PWD;/;/dsp/cdsp"

python3 -c '
import ctypes
listener = ctypes.CDLL("./libcdsp_default_listener.so").adsp_default_listener_start
listener.argtypes = (ctypes.c_int, ctypes.POINTER(ctypes.c_char_p))
listener.restype = ctypes.c_int
raise SystemExit(listener(0, None) or 1)
' &
listener_pid=$!
trap 'kill "$listener_pid" 2>/dev/null || true; wait "$listener_pid" 2>/dev/null || true' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
sleep 1
kill -0 "$listener_pid"
"$@"
