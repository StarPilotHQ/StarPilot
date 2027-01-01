from collections import defaultdict
from types import SimpleNamespace
from unittest.mock import patch

from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.can_definitions import CanData
from opendbc.car.car_helpers import fingerprint
from opendbc.car.gwm.carstate import CarState
from opendbc.car.gwm.discovery import LAYOUT, normal_bus_topology
from opendbc.car.gwm.fingerprints import FW_VERSIONS
from opendbc.car.gwm.gwmcan import checksum
from opendbc.car.gwm.interface import CarInterface
from opendbc.car.gwm.values import CAR
from opendbc.car.vin import VIN_UNKNOWN


def test_haval_discovery():
  frames = []
  for (bus, addr), size in LAYOUT.items():
    data = bytearray(size)
    if addr in (0xA1, 0x13B):
      data[0] = checksum(data[1:8], 0x2D if addr == 0xA1 else 0x7F)
    frames.append(CanData(addr, bytes(data), bus))
  for i, frame in enumerate(frames):
    assert not normal_bus_topology([frames[:i] + frames[i + 1:]])
    assert not normal_bus_topology([frames + [frame._replace(dat=b'')]])
  assert not normal_bus_topology([frames + [frames[0]._replace(dat=bytes(8))]])
  ((ecu, address, _), versions), = FW_VERSIONS[CAR.GWM_HAVAL_H6].items()
  fw = structs.CarParams.CarFw(ecu=ecu, address=address, bus=0, brand='gwm', fwVersion=versions[0])
  switches = []
  with patch.dict('os.environ', {}, clear=True), \
       patch('opendbc.car.car_helpers.get_vin', return_value=(-1, -1, VIN_UNKNOWN)) as vin, \
       patch('opendbc.car.car_helpers.get_fw_versions', return_value=[fw]) as query, \
       patch('opendbc.car.car_helpers.can_fingerprint', return_value=(None, {})):
    result = fingerprint(lambda wait_for_one=False: [frames], lambda frames: None, switches.append, None)
  assert switches and not any(switches)
  assert vin.call_args.args[2] == (0,)
  assert query.call_args.kwargs == {'query_brand': 'gwm', 'query_bus': 0}
  assert result[0] == CAR.GWM_HAVAL_H6 and result[5]


def test_haval_driver_restart():
  cp = CarInterface.get_params(CAR.GWM_HAVAL_H6, gen_empty_fingerprint(), [], True, False, False)
  assert cp.openpilotLongitudinalControl and not cp.autoResumeSng
  cs = CarState(cp)
  data = defaultdict(lambda: defaultdict(int))
  parser = SimpleNamespace(vl=data)
  parsers = {Bus.pt: parser, Bus.cam: parser}
  stalk = data['STEER_AND_AP_STALK']
  data['ACC']['CRUISE_STATE_2'] = 2
  assert cs.update(parsers).cruiseState.standstill
  data['ACC']['CRUISE_STATE_2'] = 3
  assert cs.update(parsers).cruiseState.standstill
  stalk['AP_ENABLE_COMMAND'] = 1
  cs.update(parsers)
  stalk['AP_ENABLE_COMMAND'] = 0
  stalk['AP_CANCEL_COMMAND'] = 1
  assert not cs.update(parsers).cruiseState.enabled
  stalk['AP_CANCEL_COMMAND'] = 0
  stalk['AP_ENABLE_COMMAND'] = 1
  cs.update(parsers)
  stalk['AP_ENABLE_COMMAND'] = 0
  out = cs.update(parsers)
  assert out.cruiseState.enabled and not out.cruiseState.standstill
  data['RX_STEER_RELATED']['EPS_FAULT_PERMANENT'] = 1
  out = cs.update(parsers)
  assert out.steerFaultPermanent and not out.cruiseState.enabled


def test_no_synthetic_resume():
  from opendbc.car.gwm.carcontroller import CarController
  from opendbc.car.gwm.values import DBC
  cp = CarInterface.get_params(CAR.GWM_HAVAL_H6, gen_empty_fingerprint(), [], True, False, False)
  ctrl = CarController(DBC[CAR.GWM_HAVAL_H6], cp)
  cs = CarState(cp)
  data = defaultdict(lambda: defaultdict(int))
  parser = SimpleNamespace(vl=data)
  data["ACC"]["CRUISE_STATE_2"] = 2
  cc = structs.CarControl(enabled=True, longActive=True)
  cc.actuators.accel = 1.
  for i in range(30):
    if i == 10:
      data["STEER_AND_AP_STALK"]["AP_ENABLE_COMMAND"] = 1
      cc.cruiseControl.cancel = True
      cc.enabled = cc.longActive = False
    cs.out = cs.update({Bus.pt: parser, Bus.cam: parser})
    out, sent = ctrl.update(cc.as_reader(), cs, i * 10_000_000)
    if cc.longActive:
      assert out.accel <= cp.stopAccel
    stalk = next(dat for addr, dat, bus in sent if addr == 0xA1 and bus == 2)
    assert stalk[5] >> 6 == int(cc.cruiseControl.cancel)
    assert all(addr != 0x147 for addr, _, _ in sent)


class SngRig:
  def __init__(self):
    from opendbc.car.gwm.carcontroller import CarController
    from opendbc.car.gwm.values import DBC
    self.cp = CarInterface.get_params(CAR.GWM_HAVAL_H6, gen_empty_fingerprint(), [], True, False, False)
    self.ctrl = CarController(DBC[CAR.GWM_HAVAL_H6], self.cp)
    self.cs = CarState(self.cp)
    self.data = defaultdict(lambda: defaultdict(int))
    self.stalk = self.data["STEER_AND_AP_STALK"]
    self.n = 0

  def speed(self, kph):
    for w in ("FRONT_LEFT", "FRONT_RIGHT", "REAR_LEFT", "REAR_RIGHT"):
      self.data["WHEEL_SPEEDS"][f"{w}_WHEEL_SPEED"] = kph

  def run(self, frames=1, accel=1., **cc_args):
    pulls = 0
    parser = SimpleNamespace(vl=self.data)
    for _ in range(frames):
      self.cs.out = self.cs.update({Bus.pt: parser, Bus.cam: parser})
      active = self.cs.out.cruiseState.enabled
      cc_args.setdefault("orientationNED", [0., 0., 0.])
      cc = structs.CarControl(enabled=active, longActive=active, **cc_args)
      cc.actuators.accel = accel
      self.output, sent = self.ctrl.update(cc.as_reader(), self.cs, self.n * 10_000_000)
      self.sent = sent
      self.n += 1
      pulls += next(dat for addr, dat, bus in sent if addr == 0xA1 and bus == 2)[5] >> 7
    return pulls

  def stop_with_acc(self):
    self.data["ACC"]["CRUISE_STATE_2"] = 4
    self.speed(30)
    self.run()
    self.stalk["AP_ENABLE_COMMAND"] = 1
    self.run()
    self.stalk["AP_ENABLE_COMMAND"] = 0
    self.run(5)
    assert self.cs.out.cruiseState.enabled and not self.cs.out.cruiseState.standstill
    self.speed(0)
    self.data["ACC"]["CRUISE_STATE_2"] = 2
    assert self.run(200, accel=-0.75) == 0


def test_stop_and_go_restarts_after_acc_stop():
  rig = SngRig()
  rig.stop_with_acc()
  assert not rig.cs.out.cruiseState.standstill
  assert rig.run(20) == 20
  assert rig.run(49) == 0  # pause before retrying
  assert rig.run(21) == 20
  rig.data["ACC"]["CRUISE_STATE_2"] = 4  # the ECU is back
  assert rig.run(100) == 0
  rig.speed(5)
  assert rig.run(100) == 0 and not rig.cs.out.cruiseState.standstill


def test_stop_and_go_needs_the_driver_otherwise():
  def brake(rig):
    rig.data["BRAKE2"]["PEDAL_BRAKE_PRESSED"] = 1
    rig.run()
    rig.data["BRAKE2"]["PEDAL_BRAKE_PRESSED"] = 0

  def cancel(rig):
    rig.stalk["AP_CANCEL_COMMAND"] = 1
    rig.run()
    rig.stalk["AP_CANCEL_COMMAND"] = 0

  def fault(rig):
    rig.data["RX_STEER_RELATED"]["EPS_FAULT_PERMANENT"] = 1

  def timeout(rig):
    rig.run(12000, accel=-0.75)

  for close in (brake, cancel, fault, timeout):
    rig = SngRig()
    rig.stop_with_acc()
    close(rig)
    assert rig.run(100) == 0, close.__name__
    assert rig.cs.out.cruiseState.standstill, close.__name__

  rig = SngRig()
  rig.stop_with_acc()
  assert rig.run(100, driverMonitoringEscalation=True) == 0


def test_hold_until_acc_acknowledges_restart():
  rig = SngRig()
  rig.stop_with_acc()
  assert rig.run(20) == 20
  assert rig.output.accel <= rig.cp.stopAccel
  rig.data["ACC"]["CRUISE_STATE_2"] = 4
  assert rig.run(2) == 0
  assert rig.output.accel > 0

  for veto in ({"driverMonitoringEscalation": True}, {"cruiseControl": {"cancel": True}},
               {"orientationNED": []}, {"orientationNED": [0., 0.06, 0.]}):
    rig = SngRig()
    rig.stop_with_acc()
    assert rig.run(2, **veto) == 0
    rig.data["ACC"]["CRUISE_STATE_2"] = 4
    assert rig.run(2) == 0 and rig.output.accel <= rig.cp.stopAccel


def test_driver_override_both_directions():
  for torque in (-101, -100, -99, 99, 100, 101):
    rig = SngRig()
    rig.data["RX_STEER_RELATED"]["B_RX_DRIVER_TORQUE"] = torque
    parser = SimpleNamespace(vl=rig.data)
    rig.cs.out = rig.cs.update({Bus.pt: parser, Bus.cam: parser})
    cc = structs.CarControl(enabled=True, latActive=True)
    cc.actuators.torque = 0.25
    out, sent = rig.ctrl.update(cc.as_reader(), rig.cs, 0)
    steer = next(dat for addr, dat, bus in sent if addr == 0x12B and bus == 0)
    assert bool(steer[15] & 32) == (abs(torque) < 100)
    if abs(torque) >= 100:
      assert out.torqueOutputCan == 0
    assert all(addr != 0x147 for addr, _, _ in sent)


def test_acc_double_pull_keeps_camera_in_acc_only():
  for gap in (10, 13, 40):
    rig = SngRig()
    rig.speed(30)
    rig.data["ACC"]["CRUISE_STATE_2"] = 2
    rig.stalk["AP_ENABLE_COMMAND"] = 1
    assert rig.run(9) == 9
    rig.stalk["AP_ENABLE_COMMAND"] = 0
    assert rig.run(gap) == 0
    assert rig.cs.out.cruiseState.enabled
    rig.stalk["AP_ENABLE_COMMAND"] = 1
    rig.stalk["AP_INCREASE_DISTANCE_COMMAND"] = 1
    assert rig.run(50) == (0 if gap < 40 else 50)
    assert rig.cs.is_activation_lever_pulled
    dat = next(dat for addr, dat, bus in rig.sent if addr == 0xA1 and bus == 2)
    assert dat[0] == checksum(dat[1:], 0x2D) and dat[5] & 0x20
    rig.stalk["AP_CANCEL_COMMAND"] = 1
    assert rig.run() == 0
    dat = next(dat for addr, dat, bus in rig.sent if addr == 0xA1 and bus == 2)
    assert dat[5] >> 4 == 4 and not rig.cs.out.cruiseState.enabled


def test_rapid_repull_after_brake_and_at_stop():
  for brake in (True, False):
    rig = SngRig()
    rig.speed(30)
    rig.stalk["AP_ENABLE_COMMAND"] = 1
    assert rig.run(10) == 10
    rig.stalk["AP_ENABLE_COMMAND"] = 0
    rig.run(5)
    if brake:
      rig.data["BRAKE2"]["PEDAL_BRAKE_PRESSED"] = 1
      rig.run()
      rig.data["BRAKE2"]["PEDAL_BRAKE_PRESSED"] = 0
    else:
      rig.speed(0)
      rig.run()
    rig.stalk["AP_ENABLE_COMMAND"] = 1
    assert rig.run(10) == 10


def test_stock_acc_keeps_both_pulls_and_camera_warnings():
  rig = SngRig()
  rig.cp.openpilotLongitudinalControl = False
  rig.speed(30)
  for level in (1, 2, 3):
    rig.data["LATERAL_STATE"]["BY_PASSME"] = level << 31
    rig.stalk["AP_ENABLE_COMMAND"] = 1
    assert rig.run(10) == 10
    rig.stalk["AP_ENABLE_COMMAND"] = 0
    assert rig.run(10) == 0
    rig.run(1 if level == 1 else 5)
    dat = next(dat for addr, dat, bus in rig.sent if addr == 0x23D and bus == 0)
    assert (dat[19] >> 3) & 3 == level
