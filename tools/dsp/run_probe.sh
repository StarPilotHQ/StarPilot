#!/usr/bin/env bash
set -eu
cd -- "$(dirname -- "$0")"
[[ -x ./probe && -r dmonitoring_model_q.dlc && -r frame.raw ]]
exec ./with_listener.sh timeout -k 2 60 ./probe dmonitoring_model_q.dlc frame.raw
