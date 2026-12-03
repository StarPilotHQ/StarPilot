import pytest

from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import CAR, niro_hda2_alpha_disables_bsm


@pytest.mark.parametrize('alpha', [True, False])
def test_niro_hda2_bsm_tracks_adas_ownership(alpha):
  fingerprint = gen_empty_fingerprint()
  fingerprint[1].update({0x1BA: 24, 0x1A0: 32, 0x130: 32, 0x1CF: 8})
  fingerprint[2].update({0x110: 32, 0x362: 32})
  firmware = [structs.CarParams.CarFw(ecu=structs.CarParams.Ecu.adas, address=0x730, bus=1)]
  cp = CarInterface.get_params(CAR.KIA_NIRO_EV_2ND_GEN, fingerprint, firmware, alpha, False, False)
  assert cp.deprecated.enableBsm and cp.openpilotLongitudinalControl == alpha
  assert niro_hda2_alpha_disables_bsm(cp) == alpha
  ci = CarInterface(cp)
  ecu = ci.can_parsers[Bus.pt]
  _ = ci.CS.update_canfd(ci.can_parsers)
  assert (0x1BA in ecu.message_states) != alpha
  assert 0x175 in ecu.message_states
