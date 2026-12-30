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
