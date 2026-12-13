from unittest.mock import Mock

import pytest

from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import CAR, HyundaiFlags


@pytest.mark.parametrize('is_release', [False, True])
@pytest.mark.parametrize('hybrid_pedal', [False, True])
def test_carnival_hybrid_hda2_alternate_buttons_requires_hybrid_pedal(is_release, hybrid_pedal):
  fp = gen_empty_fingerprint()
  fp[1].update({0x1AA: 16, 0x130: 32, 0x35: 32, 0x175: 24, 0xA0: 24, 0xEA: 24, 0x1A0: 32, 0xFA: 8})
  fp[2].update({0x110: 32, 0x362: 32})
  fw = [structs.CarParams.CarFw(ecu='adas', address=0x730, bus=1)]
  if hybrid_pedal:
    fp[1][0x105] = 32
  candidate = CAR.KIA_CARNIVAL_HEV_4TH_GEN
  factory = CarInterface.get_params(candidate, fp, fw, False, is_release, False)
  with_saved_alpha = CarInterface.get_params(candidate, fp, fw, True, is_release, False)
  assert with_saved_alpha.flags & HyundaiFlags.CANFD_ALT_BUTTONS
  assert with_saved_alpha.flags & HyundaiFlags.CANFD_LKA_STEER_MSG_ALT
  if hybrid_pedal:
    from opendbc.car import Bus
    from opendbc.car.hyundai.generic_hda2_startup import GenericHDA2Startup
    assert factory.pcmCruise and not factory.openpilotLongitudinalControl
    assert with_saved_alpha.alphaLongitudinalAvailable and with_saved_alpha.openpilotLongitudinalControl
    assert with_saved_alpha.safetyConfigs[0].safetyParam == 0x20B6
    recv, send = Mock(), Mock()
    owner = CarInterface.startup_owner(with_saved_alpha, (recv, send), requested=True)
    assert isinstance(owner, GenericHDA2Startup)
    assert owner.stock_cp.to_dict() == factory.to_dict()
    parser = CarInterface(with_saved_alpha).can_parsers[Bus.pt]
    assert parser.message_states[0x105].frequency == 100
    assert parser.message_states[0x1AA].frequency == 50
    assert 0x100 not in parser.addresses and 0x1CF not in parser.addresses
    recv.assert_not_called()
    send.assert_not_called()
    return
  assert with_saved_alpha.to_dict() == factory.to_dict()
  assert with_saved_alpha.pcmCruise and not with_saved_alpha.openpilotLongitudinalControl
  assert not with_saved_alpha.alphaLongitudinalAvailable and not with_saved_alpha.dashcamOnly
  assert not CarInterface.startup_required(with_saved_alpha)
  recv, send = Mock(), Mock()
  assert CarInterface.startup_owner(with_saved_alpha, (recv, send), requested=True) is None
  recv.assert_not_called()
  send.assert_not_called()
