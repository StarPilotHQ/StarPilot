import pytest

from opendbc.can import CANPacker
from opendbc.car import structs
from opendbc.car.hyundai.hyundaicanfd import CanBus, create_acc_control
from opendbc.car.hyundai.radar_interface import CAMERA_RADAR_DBC, CAMERA_RADAR_PLATFORMS, RadarInterface, camera_radar_track_family
from opendbc.car.hyundai.values import CAR, HyundaiFlags


def params(car=CAR.KIA_EV6, fw=b'\xf1\x00CV1_ RDR 1.0'):
  cp = structs.CarParams()
  cp.carFingerprint = car
  cp.safetyConfigs = [{"safetyModel": "hyundaiCanfd"}]
  cp.flags = int(HyundaiFlags.CANFD | HyundaiFlags.CANFD_CAMERA_SCC)
  cp.carFw = [{'ecu': 'fwdRadar', 'fwVersion': fw}]
  return cp


@pytest.mark.parametrize('car', sorted(CAMERA_RADAR_PLATFORMS))
@pytest.mark.parametrize('family,start,count,width', [(1, 0x210, 16, 32), (2, 0x3A5, 32, 24)])
def test_admit_only_complete_bank_on_its_bus(car, family, start, count, width):
  cp = params(car)
  bank = dict.fromkeys(range(start, start + count), width)
  assert camera_radar_track_family(cp, {0: bank, 1: {}, 2: {}}, cp.carFw) == 0
  assert camera_radar_track_family(cp, {0: {}, 1: bank, 2: {}}, []) == 0
  assert camera_radar_track_family(cp, {0: {}, 1: bank, 2: {}}, cp.carFw) == family
  bank.pop(start)
  assert camera_radar_track_family(cp, {0: {}, 1: bank, 2: {}}, cp.carFw) == 0
  bank[start] = width
  cp.flags |= int(HyundaiFlags.CANFD_LKA_STEER_MSG)
  assert camera_radar_track_family(cp, {0: {}, 1: bank, 2: {}}, cp.carFw) == 0


@pytest.mark.parametrize('family,start,count,slot,state', [(1, 0x210, 16, '1_', 2), (2, 0x3A5, 32, '', 3)])
@pytest.mark.parametrize('fw,sign', [(b'\xf1\x00CV1_ RDR 1.0', 1), (b'\xf1\x00NX4__ 1.0', -1)])
def test_actual_parser(family, start, count, slot, state, fw, sign):
  cp = params(fw=fw)
  bank = dict.fromkeys(range(start, start + count), 32 if family == 1 else 24)
  selected = camera_radar_track_family(cp, {0: {}, 1: bank, 2: {}}, cp.carFw)
  assert selected == family
  radar = RadarInterface(cp.as_reader(), camera_family=selected)
  assert radar.rcp.bus == 1
  packer = CANPacker(CAMERA_RADAR_DBC[family])
  signal = 'STATE_ALT' if family == 1 else 'STATE'
  for counter in range(8):
    frames = []
    for addr in range(start, start + count):
      values = {'COUNTER': counter}
      if addr == start:
        values.update({slot + signal: state, slot + 'LONG_DIST': 45, slot + 'LAT_DIST': -1.35, slot + 'REL_SPEED': -3.2})
      frames.append(packer.make_can_msg(addr, 1, values))
    msg = radar.update([(1_000_000_000 + counter * 50_000_000, frames)])
  assert not msg.errors.canError
  assert len(msg.points) == 1
  assert (msg.points[0].dRel, msg.points[0].yRel, msg.points[0].vRel) == pytest.approx((45, -1.35 * sign, -3.2))
  valid_id = msg.points[0].trackId
  frames = [packer.make_can_msg(addr, 1, {'COUNTER': 8}) for addr in range(start, start + count)]
  msg = radar.update([(1_400_000_000, frames)])
  assert not msg.points
  assert valid_id >= 0


def test_camera_scc_brake_fields_unchanged():
  cp = params()
  control = structs.CarControl()
  packer = CANPacker('hyundai_canfd_generated')
  can = CanBus(cp)
  args = (packer, can, True, 0.0, -1.0, False, False, 55.0, control.hudControl)
  _, stock, _ = create_acc_control(*args)
  addr, camera, bus = create_acc_control(*args, camera_scc=True)
  assert (addr, bus) == (0x1A0, 0)
  assert stock[16:22] == camera[16:22]
  assert stock[14:16] != camera[14:16]


def test_camera_radar_rejects_corrupt_track():
  cp = params()
  radar = RadarInterface(cp.as_reader(), camera_family=1)
  packer = CANPacker(CAMERA_RADAR_DBC[1])
  for count in range(10):
    frames = [packer.make_can_msg(addr, 1, {'COUNTER': count}) for addr in range(0x210, 0x220)]
    high = {'COUNTER': count, '1_STATE_ALT': 2, '1_LONG_DIST': 30.0}
    addr, data, bus = packer.make_can_msg(0x210, 1, high)
    frames[0] = addr, bytes([data[0] ^ 1]) + data[1:], bus
    sample = radar.update([(1_000_000_000 + count * 50_000_000, frames)])
    assert not sample.points
