"""Which bus the pedal interceptor's 0x552 feedback is on (pre-AP Model S only). Display only, like BogPilot's
PedalDetected flag (bog tesla_ap1/preap/carstate.py `_mirror_pedal_status`): nothing that drives the car reads it.

card hands every CAN batch to `observe`. A checksum-valid 6-byte 0x552 frame on bus 0 or 2 marks that bus as seen. The
result is written once per card start, on the first sighting; after that, or after SCAN_BATCHES CAN batches (about
30 s) without one, nothing is scanned:
  SEEN_NOW  (cleared on manager start): the bus seen since this start;
  SEEN_LAST (persistent): {"version": 1, "bus": N}, the last bus it was ever seen on.
It is observed whatever the pedal setting, so the settings screen can show the interceptor before it is enabled.
"""
import json

from opendbc.car.tesla.values import CAR
from opendbc.car.tesla.preap.pedal_contract import checksum

SEEN_NOW = "TeslaPreAPPedalSeenNow"
SEEN_LAST = "TeslaPreAPPedalSeen"
ADDRESS = 0x552
BUSES = (0, 2)
SCAN_BATCHES = 3000  # card drains CAN at about 100 Hz


def decode_last(raw: bytes | None) -> int | None:
  try:
    value = json.loads(raw) if raw is not None else None
    if isinstance(value, dict) and set(value) == {"bus", "version"} and value["version"] == 1 and \
        type(value["bus"]) is int and value["bus"] in BUSES:
      return value["bus"]
  except (TypeError, ValueError, UnicodeDecodeError):
    pass
  return None


class PedalPresence:
  def __init__(self, params):
    self.params = params
    self.bus = None
    self.batches = 0

  def observe(self, can_list):
    if self.bus is not None or self.batches >= SCAN_BATCHES:
      return
    self.batches += 1
    try:
      for _, frames in can_list:
        for address, data, src in frames:
          if address == ADDRESS and src in BUSES and len(data) == 6 and checksum(ADDRESS, bytes(data[:5])) == data[5]:
            self.bus = src
            self.params.put(SEEN_NOW, src)
            self.params.put(SEEN_LAST, {"bus": src, "version": 1})
            return
    except Exception:
      pass  # Display only: a failure here can never affect card.


def install(cp, params):
  """The observer for this car, or None for any other car."""
  try:
    if cp.brand == "tesla" and cp.carFingerprint == CAR.TESLA_MODEL_S_PREAP and not cp.notCar:
      return PedalPresence(params)
  except Exception:
    pass
  return None
