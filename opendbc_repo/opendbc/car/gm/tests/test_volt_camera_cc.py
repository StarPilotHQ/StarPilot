"""The recorded 2018 camera-harness Volt uses conventional stock cruise."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from opendbc.can import CANPacker
from opendbc.car import Bus, structs
from opendbc.car.gm import gmcan
from opendbc.car.gm.aol import qualified_gm
from opendbc.car.gm.interface import CarInterface
from opendbc.car.gm.tests.test_volt_camera_automatic import discover
from opendbc.car.gm.tests.test_volt_cc_f1 import tick
from opendbc.car.gm.values import CAR, DBC, VOLT_CAMERA_CC_WORD
from opendbc.safety.tests.libsafety import libsafety_py


def recorded_camera_cc_fingerprint():
  path = Path(__file__).parent / "testdata" / "volt_2018_camera_cc_fingerprint.json"
  return {int(bus): {int(addr): size for addr, size in messages.items()} for bus, messages in json.loads(path.read_text()).items()}


@pytest.fixture
def fingerprint():
  return recorded_camera_cc_fingerprint()


@pytest.mark.parametrize("release", [False, True])
def test_recorded_discovery_and_distinct_manual_profiles(fingerprint, release):
  candidate, observed = discover(fingerprint)
  assert candidate == CAR.CHEVROLET_VOLT_CAMERA_CC
  cp = CarInterface.get_params(candidate, observed, [], True, release, False)
  assert cp.networkLocation == structs.CarParams.NetworkLocation.fwdCamera
  assert not cp.dashcamOnly and cp.pcmCruise and not cp.openpilotLongitudinalControl and not cp.alphaLongitudinalAvailable
  assert cp.safetyConfigs[0].safetyParam == VOLT_CAMERA_CC_WORD
  assert qualified_gm(cp)
  old = CarInterface.get_params(CAR.CHEVROLET_VOLT_CC, observed, [], True, release, False, auto_pedal=False)
  assert old.carFingerprint == CAR.CHEVROLET_VOLT_CC and old.dashcamOnly


@pytest.mark.parametrize("bus, address, length", [
  (2, 0x180, None), (2, 0x320, None), (0, 0xF1, 5), (0, 0x3D1, None),
  (0, 0x201, 6), (2, 0x370, 6), (0, 0x2FF, 4), (1, 0x460, 8),
])
def test_incomplete_or_different_layouts_remain_unqualified(fingerprint, bus, address, length):
  if length is None:
    del fingerprint[bus][address]
  else:
    fingerprint.setdefault(bus, {})[address] = length
  assert discover(fingerprint)[0] != CAR.CHEVROLET_VOLT_CAMERA_CC
  cp = CarInterface.get_params(CAR.CHEVROLET_VOLT_CAMERA_CC, fingerprint, [], True, False, False)
  assert cp.dashcamOnly and cp.safetyConfigs[0].safetyModel == structs.CarParams.SafetyModel.noOutput


@pytest.mark.parametrize("driver", ["none", "brake", "f1", "paddle", "reverse", "cancel"])
def test_stock_cruise_parser_and_native_steering(fingerprint, driver):
  cp = CarInterface.get_params(CAR.CHEVROLET_VOLT_CAMERA_CC, fingerprint, [], False, True, False)
  ci = CarInterface(cp)
  packer = CANPacker(DBC[cp.carFingerprint][Bus.pt])
  safety = libsafety_py.libsafety
  safety.set_alternative_experience(0)
  assert safety.set_safety_hooks(structs.CarParams.SafetyModel.gm, VOLT_CAMERA_CC_WORD) == 0
  safety.init_tests()
  for i in range(50):
    now = 10_000_000_000 + i * 10_000_000
    safety.set_timer(now // 1000)
    active = not (driver == "cancel" and i >= 40)
    _, frames = tick(SimpleNamespace(update=lambda _: None), packer, now, counter=i % 4, active=active,
                     brake=driver == "brake" and i >= 40, analog=6 if driver == "f1" and i >= 40 else 0,
                     regen=driver == "paddle" and i >= 40)
    if driver == "reverse" and i >= 40:
      frames = [frame for frame in frames if frame[0] != 0x1F5]
      frames.append(packer.make_can_msg("ECMPRDNL2", 0, {"PRNDL2": 2}))
    frames += [gmcan.create_steering_control(packer, 2, 0, i % 4, False), packer.make_can_msg("AEBCmd", 2, {})]
    cs = ci.update([(now, frames)])
    for addr, data, bus in frames:
      assert safety.safety_rx_hook(libsafety_py.make_CANPacket(addr, bus, data))
    safety.safety_tick()
  assert cs.canValid and not cs.accFaulted and not cs.cruiseState.nonAdaptive and cs.cruiseState.enabled == active
  assert cs.cruiseState.speed == pytest.approx(60. / 3.6)
  assert cs.brakePressed == (driver in ("brake", "f1"))
  assert cs.regenBraking == (driver == "paddle")
  assert safety.safety_config_valid()
  ci.CC.frame = 20
  control = structs.CarControl(enabled=True, latActive=True, actuators={"torque": .03})
  _, frames = ci.apply(control.as_reader(), now + 2)
  assert all(frame[0] != 0x184 for frame in frames)
  steering = next(frame for frame in frames if frame[0] == 0x180)
  addr, data, bus = steering
  assert bus == 0 and bool(data[0] & 8) == (driver == "none")
  addr, data, bus = gmcan.create_steering_control(packer, 0, 3, 0, True)
  assert bool(safety.safety_tx_hook(libsafety_py.make_CANPacket(addr, bus, data))) == (driver == "none")
  for addr, size in ((0x200, 6), (0x2CB, 8), (0x315, 5), (0x370, 6)):
    assert not safety.safety_tx_hook(libsafety_py.make_CANPacket(addr, 0, bytes(size)))
  assert safety.safety_fwd_hook(2, 0x180) == -1
  assert safety.safety_fwd_hook(2, 0x320) == 0
  if driver == "none":
    safety.set_timer(now // 1000 + 1_100_000)
    addr, data, bus = gmcan.create_steering_control(packer, 0, 3, 1, True)
    assert not safety.safety_tx_hook(libsafety_py.make_CANPacket(addr, bus, data))
