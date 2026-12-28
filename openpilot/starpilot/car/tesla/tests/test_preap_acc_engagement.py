from types import SimpleNamespace

import pytest

from opendbc.car import structs
from opendbc.car.tesla.interface import CarInterface
from opendbc.car.tesla.tests.preap_stream import PreAPStream
from opendbc.car.tesla.tests.test_preap_stock import params
from openpilot.selfdrive.controls.controlsd import cruise_cancel_requested
from openpilot.starpilot.car.tesla.preap_card import lateral_authorized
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


def test_full_engagement_steers_through_gas_override_but_never_without_permission():
  ci = CarInterface(prepare_stock(params(), True, no_pedal_acc=True))
  stream = PreAPStream()
  intent = SimpleNamespace(allowed_latch=False, pause_lateral=False)
  native = SimpleNamespace(requestedLateral=True, lateralAllowed=True)
  engagement = ci.CS.preap.engagement
  for tick in range(120):
    now = 1_000_000_000 + tick * 10_000_000
    lever = 2 if tick in (40, 60) else 1 if tick == 110 else 0
    frames = stream.frames(tick, lever=lever, cruise=2 if tick >= 65 else 1)
    frames = [frame for frame in frames if frame[0] not in (0x108, 0x368)]
    frames.append(stream.packer.make_can_msg("DI_torque1", 0, {"DI_pedalPos": 20}))
    frames.append(stream.packer.make_can_msg("DI_state", 0, {"DI_cruiseState": 2 if tick >= 65 else 1,
                  "DI_speedUnits": 1, "DI_cruiseSet": 39, "DI_digitalSpeed": 80}))
    cs = ci.update([(now, frames)])
    native.lateralAllowed = tick != 90
    native.requestedLateral = tick != 92
    intent.pause_lateral = tick == 94
    ci.CS.preap_lateral_authorized = lateral_authorized(cs, engagement, intent, None if tick == 96 else native,
                                                       tick >= 60 and tick != 98, tick == 100)
    cc = structs.CarControl(enabled=tick >= 60, latActive=tick >= 60, longActive=False)
    cc.actuators.steeringAngleDeg = 5
    _, tx = ci.apply(cc.as_reader(), now)
    if tick >= 70:
      assert cs.gasPressed
      assert cs.vEgoCluster * 3.6 == pytest.approx(78)
      assert ci.CS.preap.v_cruise_actual_kph == pytest.approx(80)
      assert not any(addr == 0x45 and data[0] & 63 in (4, 8, 16, 32) for addr, data, _ in tx)
      if tick % 2 == 0:
        assert [data[2] >> 6 for addr, data, _ in tx if addr == 0x488] == [int(tick < 110 and not 90 <= tick <= 100)]


@pytest.mark.parametrize("metric, setting, speed", [(False, 50, 84.), (True, 80, 83.5)])
def test_preap_override_grace_and_release(metric, setting, speed):
  ci = CarInterface(prepare_stock(params(), True, no_pedal_acc=True))
  stream = PreAPStream()

  def update(tick, target, pedal=20, state=2):
    frames = [f for f in stream.frames(tick, speed=speed) if f[0] not in (0x108, 0x368)]
    frames.append(stream.packer.make_can_msg("DI_state", 0, {"DI_cruiseState": state, "DI_speedUnits": int(metric),
                  "DI_digitalSpeed": target}))
    frames.append(stream.packer.make_can_msg("DI_torque1", 0, {"DI_pedalPos": pedal, "DI_torque1Counter": tick % 8}))
    return ci.update([(1_000_000_000 + tick * 10_000_000, frames)]).gasPressed

  assert not update(0, setting, pedal=0, state=1)
  for tick in range(1, 401):
    assert not update(tick, setting + 1 if tick <= 100 else setting)
  assert update(401, setting)
  assert update(402, setting + 5)  # Moving the setpoint cannot clear a real override.
  assert not update(403, setting, pedal=0)
  assert update(404, setting, pedal=0, state=4)
  assert update(405, 0)
  assert update(406, setting, state=1)


def test_preap_stock_without_no_pedal_acc_keeps_raw_gas():
  ci = CarInterface(params())
  stream = PreAPStream()
  frames = [f for f in stream.frames(1, cruise=2) if f[0] != 0x108]
  frames.append(stream.packer.make_can_msg("DI_torque1", 0, {"DI_pedalPos": 16}))
  assert ci.update([(1_000_000_000, frames)]).gasPressed


@pytest.mark.parametrize("word", [8, 10, 14])
def test_pedalless_brake_handoff_withdraws_request_without_auto_resume(word):
  from openpilot.selfdrive.car.car_events import CarEvents, EventName
  from openpilot.selfdrive.selfdrived.state import State, StateMachine
  from openpilot.starpilot.car.tesla.stock_events import stock_alert

  cp = prepare_stock(params(), True, no_pedal_acc=True)
  cp.safetyConfigs[0].safetyParam = word
  cp.radarUnavailable = word == 8
  car_events = CarEvents(cp)
  on = structs.CarState(canValid=True, gearShifter='drive')
  on.cruiseState.available = on.cruiseState.enabled = True
  off = on.as_reader().as_builder()
  off.cruiseState.enabled = False
  sm = StateMachine()
  sm.state = State.enabled
  assert EventName.pcmDisable not in car_events.create_common_events(on, on).names
  events = car_events.create_common_events(off, on)
  assert EventName.pcmDisable in events.names
  assert sm.update(events) == (False, False)
  assert stock_alert('brakeHandoff').event_type in sm.current_alert_types
  assert EventName.pcmDisable not in car_events.create_common_events(off, off).names
  assert sm.update(car_events.create_common_events(on, off)) == (False, False)
  off.steerFaultPermanent = True
  assert EventName.steerUnavailable in car_events.create_common_events(off, on).names
  stock = prepare_stock(params(), True)
  assert not CarEvents(stock).preap_no_pedal
