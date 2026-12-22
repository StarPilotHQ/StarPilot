import pytest

from opendbc.car import structs
from opendbc.car.tesla.interface import CarInterface
from opendbc.car.tesla.tests.preap_stream import PreAPStream
from opendbc.car.tesla.tests.test_preap_stock import params
from openpilot.selfdrive.controls.controlsd import cruise_cancel_requested
from openpilot.starpilot.car.tesla.preap_preferences import prepare_stock


@pytest.mark.parametrize("brake_tick", [None, 40, 50, 60])
def test_only_second_uninterrupted_pull_requests_no_pedal_acc(brake_tick):
  cp = prepare_stock(params(), True, no_pedal_acc=True)
  ci = CarInterface(cp)
  stream = PreAPStream()
  enabled = []
  for tick in range(90):
    lever = 2 if 40 <= tick < 45 or 60 <= tick < 74 else 0
    frames = stream.frames(tick, lever=lever, brake=2 if tick == brake_tick else 1, cruise=2 if tick >= 65 else 1)
    cs = ci.update([(1_000_000_000 + tick * 10_000_000, frames)])
    if cs.buttonEnable:
      enabled.append(tick)
  assert enabled == ([60] if brake_tick is None else [])
  assert cs.cruiseState.enabled == (brake_tick is None)


@pytest.mark.parametrize("word", [8, 10, 14])
def test_no_pedal_uses_stock_cruise_and_preserves_cancellation(word):
  cp = prepare_stock(params(), True, no_pedal_acc=True)
  cp.safetyConfigs[0].safetyParam = word
  cp.radarUnavailable = word == 8
  cs = structs.CarState(canValid=True, gearShifter='drive')
  cs.cruiseState.enabled = True
  cc = structs.CarControl(enabled=True, longActive=True)
  assert not cruise_cancel_requested(cp, cs, cc)
  cc.longActive = False
  assert cruise_cancel_requested(cp, cs, cc)
  cs.gasPressed = True
  assert not cruise_cancel_requested(cp, cs, cc)
  for field in ('brakePressed', 'canTimeout', 'steeringDisengage', 'accFaulted', 'steerFaultPermanent',
                'steerFaultTemporary', 'doorOpen', 'seatbeltUnlatched'):
    setattr(cs, field, True)
    assert cruise_cancel_requested(cp, cs, cc)
    setattr(cs, field, False)
  cc.enabled = False
  assert cruise_cancel_requested(cp, cs, cc)
  cc.enabled = True
  cp.safetyConfigs[0].safetyParam = 3
  assert cruise_cancel_requested(cp, cs, cc)
  cp.brand = 'other'
  assert cruise_cancel_requested(cp, cs, cc)
  cp.pcmCruise = True
  assert not cruise_cancel_requested(cp, cs, cc)
  cc.enabled = False
  assert cruise_cancel_requested(cp, cs, cc)
  cs.cruiseState.enabled = False
  assert not cruise_cancel_requested(cp, cs, cc)


def test_no_pedal_adjusts_factory_cruise_then_cancels_on_disable():
  cp = prepare_stock(params(), True, no_pedal_acc=True)
  ci = CarInterface(cp)
  stream = PreAPStream()
  enabled = False
  sends = []
  for tick in range(205):
    now = 1_000_000_000 + tick * 10_000_000
    lever = 2 if 40 <= tick < 45 or 60 <= tick < 74 else 0
    frames = stream.frames(tick, lever=lever, cruise=2 if tick >= 65 else 1, speed=80)
    cs = ci.update([(now, frames)])
    enabled = (enabled or cs.buttonEnable) and tick < 165
    cc = structs.CarControl(enabled=enabled, longActive=enabled and cs.cruiseState.enabled)
    cc.actuators.accel = -0.7
    cc.cruiseControl.cancel = cruise_cancel_requested(cp, cs, cc)
    _, tx = ci.apply(cc.as_reader(), now)
    sends.extend((tick, data[0] & 63) for addr, data, _ in tx if addr == 0x45)
  assert any(65 <= tick < 165 and button in (8, 32) for tick, button in sends), sends
  assert not any(60 <= tick < 165 and button == 1 for tick, button in sends)
  assert any(tick >= 165 and button == 1 for tick, button in sends)
