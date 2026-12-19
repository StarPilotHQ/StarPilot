import pytest

from opendbc.can import CANPacker
from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.hyundai import carstate
from opendbc.car.hyundai.hyundaicanfd import CanBus
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import CAR, DBC


@pytest.mark.parametrize("car", (CAR.KIA_EV6, CAR.GENESIS_GV60_EV_1ST_GEN))
def test_alpha_projects_unused_signals_without_changing_state(monkeypatch, car):
  fp = gen_empty_fingerprint()
  hda2 = car == CAR.KIA_EV6
  if hda2:
    fp[2][0x50] = 16
  fp[int(hda2)].update({0x100: 32, 0x1CF: 8, 0x1BA: 24})
  fw = [structs.CarParams.CarFw(ecu='adas')] if hda2 else []
  cp = CarInterface.get_params(car, fp, fw, True, False, False)
  assert cp.openpilotLongitudinalControl and cp.safetyConfigs[-1].safetyParam == (0x15 if hda2 else 0x0D)
  projected = CarInterface(cp)
  original = carstate.CANParser

  def full_parser(*args, **kwargs):
    kwargs.pop('signals', None)
    return original(*args, **kwargs)

  with monkeypatch.context() as patch:
    patch.setattr(carstate, 'CANParser', full_parser)
    full = CarInterface(cp)

  parser = projected.can_parsers[Bus.pt]
  reference = full.can_parsers[Bus.pt]
  assert set(parser.addresses) == set(reference.addresses)
  assert len(parser.vl['MDPS']) < len(reference.vl['MDPS'])
  assert 'MDPS_LkaFailSta' in parser.vl['MDPS']

  buses = CanBus(cp)
  packer = CANPacker(DBC[cp.carFingerprint][Bus.pt])
  for tick in range(175):
    names = ('ACCELERATOR', 'ADAS_CMD_50_50ms', 'WHEEL_SPEEDS', 'STEERING_SENSORS', 'DOORS_SEATBELTS',
             'BLINKERS', 'CRUISE_BUTTONS_ALT', 'MANUAL_SPEED_LIMIT_ASSIST')
    frames = [packer.make_can_msg(name, buses.ECAN, {}) for name in names]
    frames.append(packer.make_can_msg('TCS', buses.ECAN, {'DriverBraking': tick == 12}))
    frames.append(packer.make_can_msg('CRUISE_BUTTONS', buses.ECAN, {'LDA_BTN': tick == 5}))
    frames.append(packer.make_can_msg('CAM_0x2a4', buses.CAM, {}))
    # GV60 learns the MDPS frequency from the first second of samples.
    if tick < (30 if hda2 else 120):
      frames.append(packer.make_can_msg('MDPS', buses.ECAN, {'MDPS_StrTqSnsrVal': tick, 'MDPS_LkaFailSta': tick == 8}))
    state = projected.update([(10_000_000_000 + tick * 10_000_000, frames)])
    expected = full.update([(10_000_000_000 + tick * 10_000_000, frames)])
    assert state.to_dict() == expected.to_dict()
    assert projected.CS.ev6_aol_samples == full.CS.ev6_aol_samples
    assert projected.CS.ev6_aol_source_healthy == full.CS.ev6_aol_source_healthy
    assert state.brakePressed == (tick == 12)
    if tick == 8:
      assert state.steerFaultTemporary
    if tick == 25:
      assert state.canValid
  assert not state.canValid


def test_gv60_button_layout_rechecks_configuration_and_live_timeout():
  fp = gen_empty_fingerprint()
  fp[0].update({0x100: 32, 0x1CF: 8, 0x1BA: 24})
  cp = CarInterface.get_params(CAR.GENESIS_GV60_EV_1ST_GEN, fp, [], True, False, False)
  cp.alternativeExperience = 32
  cp.safetyConfigs[0].safetyParam = 0x80D
  ci = CarInterface(cp)
  packer = CANPacker(DBC[cp.carFingerprint][Bus.pt])
  for tick in range(5):
    button = packer.make_can_msg('CRUISE_BUTTONS', 0, {'LDA_BTN': 1})
    ci.update([(10_000_000_000 + tick * 20_000_000, [button])])
    assert ci.CS.ev6_aol_source_healthy and ci.CS.ev6_aol_samples == ((0, 1, 0),)
  ci.update([(12_000_000_000, [])])
  assert not ci.CS.ev6_aol_source_healthy and not ci.CS.ev6_aol_samples
  for obj, field, value in ((cp, 'passive', True), (cp, 'pcmCruise', True), (cp, 'alternativeExperience', 0),
                            (cp.safetyConfigs[0], 'safetyParam', 0x0D), (cp.safetyConfigs[0], 'safetyModel', 'noOutput')):
    previous = getattr(obj, field)
    setattr(obj, field, value)
    assert not ci.CS._uses_aol_button_samples()
    setattr(obj, field, previous)
    assert ci.CS._uses_aol_button_samples()
