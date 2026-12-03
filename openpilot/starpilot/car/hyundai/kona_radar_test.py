import hashlib

from opendbc.car import structs
from opendbc.car.hyundai.values import CAR
from openpilot.starpilot.saved_document import commit_exact
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.vehicle_selection import read_selection


KEY = "KonaRadarTesting"
_TEST_DEVICE = "15aaf860da515b7e08cbda86a55d80ec84b5691f0ffa0ebc54af499e6828d113"
_RADAR_FW = b"\xf1\x00OSev SCC F-CUP      1.00 1.01 99110-K4000         "


def _test_device(params):
  device, readable = read_saved(params, "DongleId", 64)
  return readable and bool(device) and hashlib.sha256(device).hexdigest() == _TEST_DEVICE


def capture_requested(params):
  return read_saved(params, KEY, 8) == (b"1", True) and _test_device(params)


def prepare_capture(cp):
  cp.dashcamOnly = True
  cp.passive = True
  cp.openpilotLongitudinalControl = False
  cp.pcmCruise = True
  cp.safetyConfigs = [structs.CarParams.SafetyConfig(safetyModel=structs.CarParams.SafetyModel.noOutput)]
  return cp


def eligible(params, cp):
  if (cp is None or cp.carFingerprint != CAR.HYUNDAI_KONA_EV or cp.notCar or cp.fuzzyFingerprint or
      cp.fingerprintSource != structs.CarParams.FingerprintSource.fw):
    return False
  if not any(fw.ecu == structs.CarParams.Ecu.fwdRadar and fw.address == 0x7d0 and
             fw.fwVersion == _RADAR_FW for fw in cp.carFw):
    return False
  return _test_device(params)


def capability(owner):
  cp = owner.vehicle_params()
  if not owner._galaxy():
    return None
  if capture_requested(owner.params):
    return (str(CAR.HYUNDAI_KONA_EV), _TEST_DEVICE)
  if not eligible(owner.params, cp):
    return None
  selection = read_selection(owner.params)
  if selection.readable and selection.valid and selection.platform is None:
    return (str(cp.carFingerprint), _TEST_DEVICE)


def apply(owner, request):
  if not request.confirmation or request.value not in ("On", "Off") or request.dependencies:
    return False

  def authorized():
    return ((request.value == "Off" or eligible(owner.params, owner.vehicle_params())) and
            owner.authority("parked_preferences") and request.capability is not None and
            request.capability == capability(owner) and request.vehicle_fingerprint == owner.vehicle_fingerprint() and
            request.expected in (None, b"0", b"1"))

  return commit_exact(owner.params, key=KEY, max_bytes=8, expected=request.expected,
                      raw=b"1" if request.value == "On" else b"0", authorized=authorized,
                      temp_prefix=".kona-radar-").verified
