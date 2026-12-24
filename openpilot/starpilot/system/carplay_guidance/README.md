# CarPlay turn guidance

Reads live turn-by-turn directions from a paired iPhone and hands them to StarPilot's phone guidance. The iPhone
treats the comma as a wireless CarPlay screen; nothing is displayed and no sound is played. `navigationd` still
decides whether the directions are shown or used.

**This has never been tested with a real iPhone.** It has only run against a simulated one. Expect the first real
connection to need changes. Off by default.

## What you need

- The comma hotspot turned on in Galaxy, and an iPhone paired with the comma over Bluetooth.
- Your own accessory key and certificate. None are included, and the feature waits without them:
  - a P-256 private key, PEM or DER, without a password
  - its certificate, PKCS#7 or X.509 in PEM or DER, holding exactly that one certificate

## Setup in Galaxy

Navigation > Setup > Apple Maps and Waze from iPhone walks through the files, hotspot, pairing and switch, and shows
the live state. The files are write-only there: Galaxy never sends them back.

## Commands

The same from a terminal. Run these on the comma, from the openpilot directory:

```
python -m openpilot.starpilot.system.carplay_guidance install my.key my.p7b
python -m openpilot.starpilot.system.carplay_guidance enable
python -m openpilot.starpilot.system.carplay_guidance status
python -m openpilot.starpilot.system.carplay_guidance disable
```

`install` checks that the two files belong together and copies them into `/data/starpilot/carplay_guidance/accessory`
with mode 0600. Delete your source copies afterwards.

## Reading status

`now` is the running process and `lastConnection` is the last attempt, which survives a reboot. Both list:

- `state` and `detail`: for example `noKey`, `hotspotOff`, `bluetoothOff`, `noPhone`, `phoneAway`, `connecting`,
  `joining`, `connected`, `disconnected`
- `stages`: every step reached, with seconds since Bluetooth connected
- `messages`: accessory message numbers the phone sent on each link
- `refused`: identification parameters the phone did not accept (`24.3` is item 3 inside parameter 24)
- `sourceApp`, `sourceSupportsGuidance`, `maneuverTypes`: which app guided, and the maneuver numbers it used

No keys, passwords, destinations or serial numbers are included.

## Code

- `config.py`: everything the comma claims about itself. Change this first when an iPhone refuses something.
- `link.py`, `messages.py`, `accessory.py`: the accessory link and its conversation, without I/O
- `srp.py`, `pairing.py`, `secure.py`, `store.py`: pairing, encryption and saved identities
- `rtsp.py`, `info.py`, `tunnel.py`, `airplay.py`: the AirPlay control session and its sockets
- `guidance.py`: route messages to published guidance
- `bluetooth.py`, `daemon.py`: finding the phone, and the process
- `diagnostics.py`, `report.py`, `settings.py`, `credentials.py`, `__main__.py`: status, storage and the command line
- `galaxy/carplay_setup.py`, `galaxy/web/js/carplay-guidance.js`: the Galaxy setup
