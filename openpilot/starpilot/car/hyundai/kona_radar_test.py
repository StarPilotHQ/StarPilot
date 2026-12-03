import hashlib

from opendbc.car import Bus, structs
from opendbc.car.can_definitions import CanData
from opendbc.car.hyundai.values import CAR
from openpilot.starpilot.saved_document import commit_exact
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.vehicle_selection import read_selection


KEY = "KonaRadarTesting"
_TEST_DEVICE = "15aaf860da515b7e08cbda86a55d80ec84b5691f0ffa0ebc54af499e6828d113"
_RADAR_FW = b"\xf1\x00OSev SCC F-CUP      1.00 1.01 99110-K4000         "


def eligible(params, cp):
  if (cp is None or cp.carFingerprint != CAR.HYUNDAI_KONA_EV or cp.notCar or cp.fuzzyFingerprint or
      cp.fingerprintSource != structs.CarParams.FingerprintSource.fw):
    return False
  if not any(fw.ecu == structs.CarParams.Ecu.fwdRadar and fw.address == 0x7d0 and
             fw.fwVersion == _RADAR_FW for fw in cp.carFw):
    return False
  device, readable = read_saved(params, "DongleId", 64)
  return readable and bool(device) and hashlib.sha256(device).hexdigest() == _TEST_DEVICE


def capability(owner):
  cp = owner.vehicle_params()
  if not owner._galaxy() or not eligible(owner.params, cp):
    return None
  selection = read_selection(owner.params)
  if selection.readable and selection.valid and selection.platform is None:
    return (str(cp.carFingerprint), _TEST_DEVICE)


def apply(owner, request):
  if not request.confirmation or request.value not in ("On", "Off") or request.dependencies:
    return False

  def authorized():
    return (owner.authority("parked_preferences") and request.capability is not None and
            request.capability == capability(owner) and request.vehicle_fingerprint == owner.vehicle_fingerprint() and
            request.expected in (None, b"0", b"1"))

  return commit_exact(owner.params, key=KEY, max_bytes=8, expected=request.expected,
                      raw=b"1" if request.value == "On" else b"0", authorized=authorized,
                      temp_prefix=".kona-radar-").verified


class KonaRadarTest:
  def __init__(self, emit):
    self.emit = emit
    self.phase = "baseline"
    self.parked_since = None
    self.deadline = 0.
    self.outcome = "not_started"
    self.radar_at = self.scc_at = -1.
    self.start_time = None

  def configure_passive_parser(self, ci):
    parser = ci.can_parsers[Bus.pt]
    _ = parser.vl["BCM_PO_11"]
    parser.message_states[0x391].ignore_alive = True

  @property
  def done(self):
    return self.phase == "done"

  def update(self, now, cs, batches, admit, send):
    messages = [msg for _, batch in batches for msg in batch]
    scc = [data for address, data, src in messages if src == 0 and address == 0x421 and len(data) == 8]
    if scc:
      self.scc_at = now
    if any(src == 1 and address == 0x601 and len(data) == 8 for address, data, src in messages):
      self.radar_at = now
    responses = {data[:3] for address, data, src in messages if src == 0 and address == 0x7d8 and len(data) == 8}
    parked = (cs.gearShifter == structs.CarState.GearShifter.park and cs.parkingBrake and
              cs.standstill and abs(cs.vEgo) < .1 and not cs.cruiseState.enabled)

    def request(payload, phase, wait=.35):
      if admit():
        send([CanData(0x7d0, payload.ljust(8, b"\0"), 0)])
        self.phase, self.deadline = phase, now + wait
        return
      self.phase = "done"
      self.emit("diagnostic_safety_lost", self.outcome)

    if self.phase == "baseline":
      if self.start_time is None:
        self.start_time = now
        self.emit("awaiting_parked_baseline", self.outcome)
      elif now - self.start_time >= 30.:
        self.phase = "done"
        self.emit("no_parked_baseline", self.outcome)
        return
      idle_scc = bool(scc) and all((data[1] >> 5) & 3 == 0 for data in scc)
      if not (parked and cs.canValid and not cs.canTimeout and now - self.radar_at < .2 and
              now - self.scc_at < .1) or (scc and not idle_scc):
        self.parked_since = None
      elif self.parked_since is None:
        self.parked_since = now
      elif now - self.parked_since >= 1. and idle_scc:
        self.emit("start", self.outcome)
        request(b"\x02\x10\x03", "session")
    elif self.phase == "session":
      if parked and any(reply[1:] == b"\x50\x03" for reply in responses):
        request(b"\x03\x28\x01\x01", "probe")
      elif not parked or now >= self.deadline:
        self.outcome = "session_unconfirmed"
        request(b"\x02\x10\x01", "default")
    elif self.phase == "probe":
      if parked and b"\x02\x68\x01" in responses:
        self.outcome = "probe_acknowledged"
        self.phase, self.deadline = "observe", now + 2.0
        self.emit("observe", self.outcome)
      elif not parked or now >= self.deadline:
        self.outcome = "probe_unconfirmed"
        request(b"\x03\x28\x00\x01", "restore")
    elif self.phase == "observe":
      if not parked or now >= self.deadline:
        request(b"\x03\x28\x00\x01", "restore")
    elif self.phase == "restore" and (b"\x02\x68\x00" in responses or now >= self.deadline):
      request(b"\x02\x10\x01", "default")
    elif self.phase == "default" and (any(reply[1:] == b"\x50\x01" for reply in responses) or now >= self.deadline):
      self.phase, self.deadline = "recover", now + 1.
    elif self.phase == "recover":
      if scc or now >= self.deadline:
        self.phase = "done"
        self.emit("factory_scc_seen" if scc else "factory_scc_unconfirmed", self.outcome)
