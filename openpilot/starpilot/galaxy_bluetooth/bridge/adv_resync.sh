#!/bin/sh
# Keeps comma advertising while a phone is connected over LE, so more phones can find it. Runs as root.
# Kernel 4.9 won't advertise during any LE link, but the controller can; drive it directly when links change.
# Every 1.0-1.2 s (0x0640-0x0780 x 0.625 ms), not 100-150 ms: Bluetooth music and every other link share this
# radio's airtime, and a phone looking for comma still finds it within a scan or two.
hci() { hcitool cmd 0x08 "$@" >/dev/null 2>&1 || true; }

advertise() {
  hci 0x000a 00
  hci 0x0006 40 06 80 07 00 00 00 00 00 00 00 00 00 07 00
  hci 0x000a 01
}

watch_links() {
  known=none
  trap 'hci 0x000a 00; exit 0' TERM INT
  while kill -0 "$1" 2>/dev/null; do
    links=$(hcitool con 2>/dev/null | awk '$2 == "LE" {print $5}' | sort | tr '\n' ' ')
    [ "$links" != "$known" ] && advertise
    known=$links
    sleep 2
  done
  hci 0x000a 00
}

watch_links "${1:?usage: $0 <bridge pid>}" >/dev/null 2>&1 &
