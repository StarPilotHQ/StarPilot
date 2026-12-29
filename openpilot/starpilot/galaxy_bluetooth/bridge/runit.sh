#!/bin/sh
# What the two .service files here do, for AGNOS 21's runit. Runs as root: "register" links both services until
# reboot, and runit calls the rest.
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
action=$1 name=${2:-}

register() {
  for name in galaxy-ble-fork galaxy-lan-discovery; do
    [ ! -e "/run/service/$name" ] || continue
    dir=/run/starpilot-services/$name
    mkdir -p "$dir/log"
    printf '#!/bin/sh\nexec "%s" run %s 2>&1\n' "$here/runit.sh" "$name" > "$dir/run"
    printf '#!/bin/sh\n[ "$2" = 15 ] && code=0 || code=$1\necho "$code" > exit\n' > "$dir/finish"
    printf '#!/bin/sh\nexec logger --size 8192 -t %s\n' "$name" > "$dir/log/run"
    chmod 755 "$dir/run" "$dir/finish" "$dir/log/run"
    touch "$dir/down"
    ln -s "$dir" "/run/service/$name"
  done
  for name in galaxy-ble-fork galaxy-lan-discovery; do  # runsvdir looks every 5 s
    for _ in $(seq 1 100); do [ ! -p "/run/service/$name/supervise/ok" ] || continue 2; sleep 0.1; done
    exit 1
  done
}

background() {
  echo $$ > /dev/cpusets/background/cgroup.procs || true
  ionice -c idle -p $$ || true
}

as_comma() {
  cd "$here"
  umask 077
  export HOME=/home/comma USER=comma LOGNAME=comma
  exec setpriv --reuid=comma --regid=comma --init-groups --no-new-privs ./run.sh "$@"
}

run() {
  # the wait after a crash is here and not in finish, so it never holds up a stop or a shutdown
  if [ "$(cat exit 2> /dev/null || echo 0)" != 0 ]; then rm -f exit; sleep "$1"; fi
}

case "$action $name" in
  "register ") register ;;
  "run galaxy-ble-fork")
    run 10
    if ! sv status bluetooth | grep -q ^run || [ ! -e /data/galaxy-ble/pairing.json ]; then
      exec sv down "$name"
    fi
    background
    "$here/classic_gatt.sh" strip $$
    "$here/adv_resync.sh" $$
    as_comma server.py --key-file /data/galaxy-ble/pairing.json ;;
  "run galaxy-lan-discovery")
    run 30
    background
    as_comma lan_discovery.py ;;
  *) echo "usage: $0 register" >&2; exit 2 ;;
esac
