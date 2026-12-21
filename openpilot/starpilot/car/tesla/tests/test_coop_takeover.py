from dataclasses import replace

from opendbc.car import structs
from opendbc.car.tesla.screen_button import apply_modern_aol
from opendbc.car.tesla.tests.test_screen_button import screen_params
from opendbc.car.tesla.values import CAR, TeslaSafetyFlags
from openpilot.starpilot.aol.wire import PandaSlot, SafetyState, decode_safety, encode_safety
from openpilot.starpilot.car.tesla.aol import confirmed_coop_takeover


def test_coop_takeover_requires_fresh_native_edge_and_healthy_combined_denial():
  cp = screen_params(CAR.TESLA_MODEL_Y, harness=False, long=True)
  apply_modern_aol(cp, True, False, True)
  cp.safetyConfigs[0].safetyParam |= int(TeslaSafetyFlags.COOP_STEERING)
  cp.alternativeExperience = 32
  param = cp.safetyConfigs[0].safetyParam
  cs = structs.CarState(canValid=True, gearShifter='drive', steeringPressed=True, steeringTorque=-4.86)
  now = 10_000_000_000
  slot = PandaSlot(0, 'panda', 10, param, 32, True)
  state = SafetyState(1, True, now, now + 200_000_000, 10, param, False, False, True, True,
                      'panda', 'axis', now, (slot,), teslaCoopTakeover=True)
  native = decode_safety(encode_safety(state))
  assert native == state
  assert confirmed_coop_takeover(cp, cs, native, now + 8_000_000)
  for stamp in (now - 1, now + 30_000_001):
    assert not confirmed_coop_takeover(cp, cs, native, stamp)
  for invalid in (replace(state, teslaCoopTakeover=False), replace(state, lateralAllowed=True),
                  replace(state, longitudinalAllowed=True), replace(state, requestedLongitudinal=False),
                  replace(state, requestedLateral=False), replace(state, safetyParam=param ^ 256),
                  replace(state, pandaInventory=()), replace(state, pandaInventory=(slot, slot))):
    assert not confirmed_coop_takeover(cp, cs, invalid, now)
  for bad in (replace(slot, faults=1), replace(slot, heartbeatLost=True), replace(slot, safetyRxChecksInvalid=True)):
    assert not confirmed_coop_takeover(cp, cs, replace(state, pandaInventory=(bad,)), now)
  for field in ('canTimeout', 'steerFaultPermanent', 'steerFaultTemporary', 'accFaulted', 'vehicleSensorsInvalid',
                'steeringDisengage', 'steeringPressed', 'canValid'):
    setattr(cs, field, not getattr(cs, field))
    assert not confirmed_coop_takeover(cp, cs, native, now)
    setattr(cs, field, not getattr(cs, field))
