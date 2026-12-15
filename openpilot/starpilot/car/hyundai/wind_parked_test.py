import hashlib
import time

from opendbc.car.hyundai.ccnc_ev_stock import ev6_hda2_profile
from opendbc.car.hyundai.hyundaicanfd import hkg_can_fd_checksum
from opendbc.car.hyundai.ioniq5pe_ready import PEReadySource
from opendbc.car.hyundai.ioniq6_handoff import query_ioniq6_adas
from opendbc.car.hyundai.torque_ev_scc import clock_boot_ns
from opendbc.car.hyundai.values import EV6_2026_HDA2_CAMERA_FW, EV6_2026_HDA2_RADAR_FW
from openpilot.starpilot.car.hyundai.kona_radar_test import KEY
from openpilot.starpilot.saved_document import commit_exact
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.vehicle_selection import read_selection


TEST_DEVICE = "c8e7c60e63dc6f4d0b5ac6f5df7d4a9972c06719e39bce97b74cb920845f142c"
AGE_NS = 100_000_000


def eligible(params, cp):
  dongle, readable = read_saved(params, "DongleId", 64)
  if not readable or not dongle or hashlib.sha256(dongle).hexdigest() != TEST_DEVICE:
    return False
  if (cp is None or not ev6_hda2_profile(cp) or cp.notCar or cp.passive or cp.dashcamOnly or
      cp.fuzzyFingerprint or
      not cp.pcmCruise or cp.openpilotLongitudinalControl):
    return False
  expected = {("fwdCamera", 0x7c4, EV6_2026_HDA2_CAMERA_FW),
              ("fwdRadar", 0x7d0, EV6_2026_HDA2_RADAR_FW),
              ("adas", 0x730, b"\xf1\x00CV1 FBL6 1.00 1.03 250923")}
  return expected <= {(str(fw.ecu), fw.address, bytes(fw.fwVersion)) for fw in cp.carFw if fw.subAddress == 0}


def capability(owner):
  cp = owner.vehicle_params()
  selection = read_selection(owner.params)
  if (owner._galaxy() and not owner.params.get_bool("IsReleaseBranch") and eligible(owner.params, cp) and
      selection.readable and selection.valid and selection.platform in (None, str(cp.carFingerprint))):
    return (str(cp.carFingerprint), TEST_DEVICE)


def apply(owner, request):
  if not request.confirmation or request.value not in ("On", "Off") or request.dependencies:
    return False

  def authorized():
    return (owner.authority("parked_preferences") and request.capability is not None and
            request.capability == capability(owner) and request.vehicle_fingerprint == owner.vehicle_fingerprint() and
            request.expected in (None, b"0", b"1"))

  return commit_exact(owner.params, key=KEY, max_bytes=8, raw=b"1" if request.value == "On" else b"0",
                      expected=request.expected, authorized=authorized, temp_prefix=".wind-handoff-").verified


def requested(params, cp):
  return eligible(params, cp) and read_saved(params, KEY, 8) == (b"1", True)


def probe(can_recv, can_send, admit, *, clock=clock_boot_ns, exchange=query_ioniq6_adas, sleep=time.sleep):
  ready = PEReadySource()
  samples = {}
  motion = {}
  all_frames = {}

  def receive(wait_for_one=False):
    batches = can_recv(wait_for_one)
    now = clock()
    for batch in batches:
      stamp = getattr(batch, "log_mono_time_ns", 0)
      if not 0 < stamp <= now:
        continue
      ready.update([(stamp, batch)], now)
      for address, data, bus in batch:
        if bus not in (0, 1, 2):
          continue
        all_frames[(bus, address)] = max(stamp, all_frames.get((bus, address), 0))
        if bus != 1 or len(data) != {0x35: 32, 0xa0: 24, 0x1a0: 32}.get(address):
          continue
        if stamp <= samples.get(address, 0):
          continue
        samples[address] = stamp
        valid = int.from_bytes(data[:2], "little") == hkg_can_fd_checksum(address, None, bytearray(data))
        if address == 0x35:
          motion[address] = valid and (data[24] & 7) == 0 and data[5] == 0
        elif address == 0xa0:
          motion[address] = valid and not any(int.from_bytes(data[offset:offset + 2], "little") & 0x3fff
                                              for offset in (8, 10, 12, 14))
        else:
          motion[address] = valid and (data[8] >> 4 & 7) in (0, 4)
    return batches

  def parked(baseline=False):
    now = clock()
    required = (0x35, 0xa0, 0x1a0) if baseline else (0x35, 0xa0)
    return (ready.current(now, 0, AGE_NS) is False and
            all(motion.get(address) and 0 < now - samples[address] <= AGE_NS for address in required))

  def window(duration_ns, stop):
    deadline = clock() + duration_ns
    while clock() < deadline:
      receive()
      if stop():
        return True
      sleep(.001)
    return False

  def query(request, response, *, require_park=False):
    def send(frames):
      receive()
      if not admit() or require_park and not parked(baseline=True):
        raise RuntimeError("Wind diagnostic admission withdrawn")
      can_send(frames)

    return exchange(receive, send, request, response, ecan_bus=1)

  result = {"phase": "noParkedBaseline", "accepted": False, "quiet": False, "restored": False, "resumed": False}
  if not window(3_000_000_000, lambda: parked(baseline=True)) or not admit():
    return result
  result["phase"] = "sessionRejected"
  attempted_handoff = False
  try:
    if query(b"\x10\x03", b"\x50\x03", require_park=True):
      attempted_handoff = True
      result["phase"] = "handoffRejected"
      result["accepted"] = query(b"\x28\x01\x01", b"\x68\x01", require_park=True)
      if result["accepted"]:
        result["phase"] = "handoffObserved"
        floor = clock()
        result["quiet"] = (not window(200_000_000, lambda: not parked() or
                                      all_frames.get((1, 0x1a0), 0) > floor) and parked())
        result["liveAfterAck"] = [f"{bus}:{address:x}" for (bus, address), stamp in sorted(all_frames.items())
                                  if stamp > floor and address in
                                  (0x35, 0xa0, 0x100, 0xcb, 0x160, 0x1a0, 0x1ba, 0x1da, 0x200, 0x3a5, 0x3c4)]
  finally:
    enabled = query(b"\x28\x00\x01", b"\x68\x00") if attempted_handoff else False
    default = query(b"\x10\x01", b"\x50\x01")
    result["restored"] = default and (enabled or not attempted_handoff)
    floor = clock()
    result["resumed"] = window(300_000_000, lambda: samples.get(0x1a0, 0) > floor and motion.get(0x1a0))
  return result
