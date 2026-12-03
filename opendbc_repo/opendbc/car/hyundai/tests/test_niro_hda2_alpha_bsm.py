import pytest

from opendbc.can import CANPacker
from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import CAR, niro_hda2_alpha_disables_bsm


def niro_interface(alpha):
  fingerprint = gen_empty_fingerprint()
  fingerprint[1].update({0x1BA: 24, 0x1A0: 32, 0x130: 32, 0x1CF: 8})
  fingerprint[2].update({0x110: 32, 0x362: 32})
  firmware = [structs.CarParams.CarFw(ecu=structs.CarParams.Ecu.adas, address=0x730, bus=1)]
  return CarInterface(CarInterface.get_params(CAR.KIA_NIRO_EV_2ND_GEN, fingerprint, firmware, alpha, False, False))


@pytest.mark.parametrize('alpha', [True, False])
def test_niro_hda2_bsm_tracks_adas_ownership(alpha):
  ci = niro_interface(alpha)
  cp = ci.CP
  assert cp.deprecated.enableBsm and cp.openpilotLongitudinalControl == alpha
  assert niro_hda2_alpha_disables_bsm(cp) == alpha
  ecu = ci.can_parsers[Bus.pt]
  ci.CS.update_canfd(ci.can_parsers)
  assert (0x1BA in ecu.message_states) != alpha
  assert (0x36A in ecu.message_states) == alpha
  assert 0x175 in ecu.message_states


@pytest.mark.parametrize('side_state,detection', [(0x12, (True, False)), (0x0A, (False, True)), (0x1A, (True, True))])
def test_niro_alpha_warns_only_from_fresh_side_packet(side_state, detection):
  ci = niro_interface(True)
  ecs = ci.can_parsers[Bus.pt]
  packer = CANPacker(ecs.dbc_name)
  ts = 10_000_000_000
  frame = packer.make_can_msg("BLINDSPOTS_FRONT_CORNER_2", ecs.bus, {"COUNTER": 2, "SIDE_DETECT_STATE": side_state})
  broken = bytearray(frame[1])
  broken[0] ^= 0x01

  def read(time, can_frame):
    ecs.update([(time, [can_frame])])
    state = ci.CS.update_canfd(ci.can_parsers)
    return state.leftBlindspot, state.rightBlindspot

  assert read(ts - 2, (frame[0], frame[1], ecs.bus + 1)) == (False, False)
  assert read(ts - 1, (frame[0], bytes(broken), ecs.bus)) == (False, False)
  assert read(ts, frame) == detection
  unrelated = packer.make_can_msg("TCS", ecs.bus, {"COUNTER": 1})
  assert read(ts + 100_000_001, unrelated) == (False, False)
