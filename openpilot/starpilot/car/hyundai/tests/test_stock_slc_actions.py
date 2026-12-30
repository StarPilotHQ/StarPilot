from types import SimpleNamespace
from unittest import mock

import pytest

from opendbc.can import CANPacker, CANParser
from opendbc.car import Bus
from opendbc.car.hyundai.hyundaicanfd import CanBus
from opendbc.car.hyundai.values import Buttons, CAR, HyundaiFlags
from opendbc.car.structs import CarControl, CarParams, CarState
from openpilot.starpilot.car.hyundai.stock_slc import Adjustment
from openpilot.starpilot.controllers import wheel_actions
from openpilot.starpilot.ui.wheel_feature import WheelFeature


def car_params(marked):
  return CarParams.new_message(
    brand='hyundai', carFingerprint=CAR.HYUNDAI_IONIQ_5, pcmCruise=True,
    flags=int(HyundaiFlags.CANFD | HyundaiFlags.CANFD_LKA_STEER_MSG | HyundaiFlags.EV),
    safetyConfigs=[{'safetyModel': 'hyundaiCanfd', 'safetyParam': 0x1811 if marked else 0x811}],
  )


class Subscriptions(dict):
  def __init__(self, now, limit):
    super().__init__(slcState=limit, controlsState=SimpleNamespace(forceDecel=False))
    self.logMonoTime = dict.fromkeys(self, now)
    self.recv_time = dict.fromkeys(self, now / 1e9)
    self.valid = self.alive = self.seen = dict.fromkeys(self, True)


def stock_slc_inputs(source, action, factory_active, below):
  now = 10_000_000_000
  target = 20. if below else 26.
  accepted = 0 if action == 'restored' else now - 50_000_000 if action == 'old' else now
  wheel = now - 20_000_000 if action.startswith('wheel') else 0
  limit = SimpleNamespace(enabled=True, displayOnly=False, sessionId='planner', frameMonoTime=now,
                          observationKind='valid', source=source, speedLimit=target, upcomingBoundaryId='',
                          acceptedIsPreview=False, hasAcceptedAdjustedLimit=True, hasPresentationAdjustedLimit=True,
                          acceptedSource=source, acceptedSpeedLimit=target, acceptedAdjustedLimit=target, presentationAdjustedLimit=target,
                          hasCeiling=action != 'accepted_while_off', acceptedMonoTime=accepted, wheelAdoptMonoTime=wheel,
                          wheelAdoptTargetMps=target - 1. if action == 'wheel_wrong_target' else target, sourceEpisode=0,
                          sourceProducerSessionId='')
  cp = car_params(True)
  packer = CANPacker('hyundai_canfd_generated')
  parser = CANParser('hyundai_canfd_generated', [
    ('SCC_CONTROL', 50), ('CRUISE_BUTTONS', 50), ('CRUISE_BUTTONS_ALT', float('nan')),
  ], 1)
  parser.update([(now, [
    packer.make_can_msg('SCC_CONTROL', 1, {'ACCMode': 1, 'VSetDis': 80}),
    packer.make_can_msg('CRUISE_BUTTONS', 1, {'COUNTER': 7}),
    packer.make_can_msg('CRUISE_BUTTONS_ALT', 1, {'DISTANCE_UNIT': 0}),
  ])])
  cs = CarState.new_message(canValid=True, gearShifter='drive', cruiseState={'available': True, 'enabled': factory_active})
  cc = CarControl.new_message(enabled=True)
  card = SimpleNamespace(CP=cp, slc_control_enabled=True, slc_source_floor_ns=now - 1_000_000_000,
                         slc_producer_session='card', sm=Subscriptions(now, limit),
                         CI=SimpleNamespace(CS=SimpleNamespace(is_metric=True), can_parsers={Bus.pt: parser},
                                            CC=SimpleNamespace(packer=packer, CAN=CanBus(cp))))
  return card, cs, cc, now


@pytest.mark.parametrize(('source', 'action', 'factory_active', 'expected'), (
  ('map', 'automatic', True, Buttons.RES_ACCEL),
  ('map', 'old', True, None),
  ('map', 'restored', True, None),
  ('map', 'accepted_while_off', True, None),
  ('map', 'wheel', True, Buttons.RES_ACCEL),
  ('map', 'wheel', False, None),
  ('map', 'wheel_wrong_target', True, None),
  ('online', 'automatic', True, None),
))
@pytest.mark.parametrize("below", (False, True))
def test_stock_slc_starts_only_from_current_qualified_acceptance(source, action, factory_active, expected, below):
  card, cs, cc, now = stock_slc_inputs(source, action, factory_active, below)
  controller = Adjustment()
  body = bytes.fromhex("7b80022000000000" if below else "b180012000000000")
  expected_frame = (0x1CF, body, 1) if expected is not None else None
  assert controller.update(card, cs, cc, now) == expected_frame
  assert controller.update(card, cs, cc, now + 1) is None


def test_factory_cruise_buttons_cannot_adopt_and_another_button_can(tmp_path):
  params = SimpleNamespace(get_param_path=lambda key: tmp_path / key)
  (tmp_path / 'SLCCruiseAdjustments').write_bytes(b'1')
  owner = SimpleNamespace(vehicle_params=lambda: car_params(True), params=params, configuration_vehicle=lambda: False,
                          configuration_longitudinal=lambda: False, longitudinal_available=lambda: False)
  feature = WheelFeature(owner)
  policy = SimpleNamespace(settings_supported=False, runtime_supported=False, fixed_cruise_buttons=False, lkas_button_supported=True,
                           auxiliary_lkas_supported=False, distance_pause_only=False)
  with mock.patch.object(feature, '_policy', return_value=policy):
    for key in wheel_actions.FACTORY_CRUISE_KEYS:
      assert 'Adopt speed limit' not in feature.choices(key)
      assert not wheel_actions.factory_button_adopt_allowed(car_params(True), key)
    assert 'Adopt speed limit' in feature.choices('LKASButtonControl')
    assert wheel_actions.factory_button_adopt_allowed(car_params(True), 'LKASButtonControl')
    owner.vehicle_params = lambda: car_params(False)
    owner.longitudinal_available = lambda: True
    (tmp_path / 'SLCCruiseAdjustments').write_bytes(b'0')
    assert 'Adopt speed limit' in feature.choices('MainCruiseButtonControl')
    for key in wheel_actions.FACTORY_CRUISE_KEYS:
      assert 'Adopt speed limit' in feature.choices(key)
      assert wheel_actions.factory_button_adopt_allowed(car_params(False), key)


@pytest.mark.parametrize('target,button', [(65, Buttons.RES_ACCEL), (55, Buttons.SET_DECEL)])
def test_stock_slc_waits_for_next_button_frame_without_losing_acceptance(target, button):
  controller = Adjustment()
  now = 10_000_000_000
  identity = ('new limit',)
  assert controller.step(now, identity, now, 60, target, send_window=False) is None
  assert controller.step(now + 10_000_000, identity, 0, 60, target) == button
  assert controller.step(now + 220_000_000, identity, 0, 60, target) is None
  assert controller.step(now + 230_000_000, None, 0, 60, target, send_window=False) is None
  assert controller.step(now + 240_000_000, identity, 0, 60, target) is None


def test_new_acceptance_does_not_send_while_a_step_is_unacknowledged():
  controller = Adjustment()
  first = 10_000_000_000
  assert controller.step(first, ('first',), first, 60, 65) == Buttons.RES_ACCEL
  second = first + 250_000_000
  assert controller.step(second, ('second',), second, 60, 50) is None
  assert controller.step(second + 50_000_000, ('second',), second, 61, 50) is None
  third = first + 500_000_000
  assert controller.step(third, ('third',), third, 61, 50) == Buttons.SET_DECEL


@pytest.mark.parametrize('marked', (False, True))
def test_cancel_adoption_receipt_respects_stock_acc_mode(tmp_path, marked):
  from openpilot.cereal import messaging
  from openpilot.starpilot.controllers.tests.test_wheel_actions import DRIVE, NOW, TYPE, Publisher, services, state

  key = 'CancelButtonControl'
  (tmp_path / key).write_bytes(b'10')
  params = SimpleNamespace(get_param_path=lambda name: tmp_path / name)
  cp = car_params(marked)
  publisher = wheel_actions.WheelPublisher()
  publisher.observe(params, cp, state(), now_ns=NOW, drive_id=DRIVE)
  publisher.observe(params, cp, state(True, button=TYPE.cancel), now_ns=NOW + 10_000_000, drive_id=DRIVE)
  released = publisher.observe(params, cp, state(False, button=TYPE.cancel), now_ns=NOW + 20_000_000, drive_id=DRIVE)
  assert tuple((key, code) for key, code in released if code) == (() if marked else ((key, 10),))

  sink = Publisher()
  publisher.publish(((key, 10),), cp, sink, now_ns=NOW, drive_id=DRIVE, source_car_ns=NOW, source_control_ns=NOW)
  event = messaging.log_from_bytes(sink.events[0][1])
  accepted = wheel_actions.WheelConsumer().accept(event, params, cp, services(cp), now_ns=NOW)
  assert (accepted is not None) == (not marked)


@pytest.mark.parametrize(('target', 'button'), ((64, Buttons.RES_ACCEL), (56, Buttons.SET_DECEL)))
def test_ioniq_5_retries_one_missed_step_with_fresh_evidence(target, button):
  adjustment = Adjustment(retry_missed_step=True)
  start = 10_000_000_000
  identity = ('accepted', target)
  assert adjustment.step(start, identity, start, 60, target) == button
  assert adjustment.step(start + 450_000_000, identity, 0, 60, target) is None
  assert adjustment.step(start + 460_000_000, identity, 0, 60, target, send_window=False) is None
  assert adjustment.step(start + 470_000_000, identity, 0, 60, target) == button
  assert adjustment.step(start + 930_000_000, identity, 0, 60, target) is None


@pytest.mark.parametrize(('identity', 'target', 'speed'), ((None, 64, 60), (('accepted',), 61, 60),
                                                         (('accepted',), 64, 61)))
def test_ioniq_5_missed_step_does_not_retry_after_ownership_loss_or_near_target(identity, target, speed):
  adjustment = Adjustment(retry_missed_step=True)
  start = 10_000_000_000
  assert adjustment.step(start, ('accepted',), start, 60, target) == Buttons.RES_ACCEL
  assert adjustment.step(start + 460_000_000, identity, 0, speed, target) is None
  assert adjustment.step(start + 500_000_000, ('accepted',), 0, 60, target) is None


@pytest.mark.parametrize('direction, button', [(1, Buttons.RES_ACCEL), (-1, Buttons.SET_DECEL)])
def test_ioniq_5_retry_is_per_confirmed_speed_step(direction, button):
  adjustment = Adjustment(retry_missed_step=True)
  start = 10_000_000_000
  target = 80 + direction * 3
  identity = ('accepted', target)

  def step(ms, speed):
    return adjustment.step(start + ms * 1_000_000, identity, start, speed, target)

  assert step(0, 80) == button
  assert step(460, 80) == button
  assert step(530, 80 + direction) is None
  assert step(670, 80 + direction) == button
  assert step(1130, 80 + direction) == button
  assert step(1590, 80 + direction) is None
  assert step(1800, 80 + direction) is None


@pytest.mark.parametrize('direction', (1, -1))
@pytest.mark.parametrize('ioniq_5', (True, False))
@pytest.mark.parametrize('shared_batch', (True, False))
def test_stock_slc_button_cadence(direction, ioniq_5, shared_batch):
  card, cs, cc, start = stock_slc_inputs('map', 'automatic', True, direction < 0)
  controller = Adjustment(retry_missed_step=ioniq_5)
  parser = card.CI.can_parsers[Bus.pt]
  packer = card.CI.CC.packer
  sent = []
  for frame in range(101, 260):
    card.CI.CC.frame = frame
    now = start + (frame - 101) * 10_000_000
    limit = card.sm['slcState']
    limit.frameMonoTime = now
    card.sm = Subscriptions(now, limit)
    parser.update([(now if shared_batch else now - 10_000_000, [
      packer.make_can_msg('SCC_CONTROL', 1, {'ACCMode': 1, 'VSetDis': 80 + direction * len(sent)}),
    ]), (now, [
      packer.make_can_msg('CRUISE_BUTTONS', 1, {'COUNTER': frame % 15}),
      packer.make_can_msg('CRUISE_BUTTONS_ALT', 1, {'DISTANCE_UNIT': 0}),
    ])])
    if controller.update(card, cs, cc, now) is not None:
      sent.append(frame)
  if shared_batch and ioniq_5 and direction < 0:
    assert sent == [107, 134, 162, 189, 216, 244]
    return
  assert sent == ([101, 122, 144, 165, 186, 208, 229, 250] if ioniq_5 else list(range(101, 260, 20)))


@pytest.mark.parametrize('split_after, expected', [(1, 1), (2, 2), (None, 3)])
def test_ioniq_5_set_prefers_separate_button_sample(split_after, expected):
  controller = Adjustment(retry_missed_step=True)
  start = 10_000_000_000
  for i in range(expected + 1):
    result = controller.step(start + i * 20_000_000, 'limit', start, 91, 50, shared_batch=i != split_after)
    assert result == (Buttons.SET_DECEL if i == expected else None)


def test_ioniq_5_deferred_set_stops_on_lost_authority():
  controller = Adjustment(retry_missed_step=True)
  start = 10_000_000_000
  assert controller.step(start, 'limit', start, 91, 50, shared_batch=True) is None
  assert controller.step(start + 10_000_000, None, 0, 91, 50) is None
  assert controller.step(start + 20_000_000, 'limit', 0, 91, 50) is None


@pytest.mark.parametrize('interruption', ['brief', 'stale', 'expired', 'brake', 'gas', 'cancel', 'changed', 'pending',
                                          'manual', 'override', 'unconfirmed', 'other_car', 'disabled', 'missing_ack'])
def test_map_gap_never_sends_until_same_action_is_revalidated(interruption):
  card, cs, cc, start = stock_slc_inputs('map', 'automatic', True, False)
  controller = Adjustment(retry_missed_step=interruption != 'other_car')
  limit = card.sm['slcState']
  limit.hasAccepted, limit.hasPending, limit.driverOverrideActive = True, False, False
  packer = card.CI.CC.packer
  parser = card.CI.can_parsers[Bus.pt]

  counters = iter((8, 9, 10, 11))

  def update(ms, speed):
    now = start + ms * 1_000_000
    card.CI.CC.frame = ms // 10
    card.sm = Subscriptions(now, limit)
    limit.frameMonoTime = now
    parser.update([(now, [packer.make_can_msg('SCC_CONTROL', 1, {'ACCMode': 1, 'VSetDis': speed}),
                          packer.make_can_msg('CRUISE_BUTTONS', 1, {'COUNTER': next(counters)}),
                          packer.make_can_msg('CRUISE_BUTTONS_ALT', 1, {'DISTANCE_UNIT': 0})])])
    return controller.update(card, cs, cc, now)

  assert update(0, 80)[1][2] == Buttons.RES_ACCEL
  limit.source, limit.observationKind = 'none', 'stale' if interruption == 'stale' else 'unknown'
  limit.hasPresentationAdjustedLimit = False
  cs.brakePressed = interruption == 'brake'
  cs.gasPressed = interruption == 'gas'
  cc.cruiseControl.cancel = interruption == 'cancel'
  limit.hasPending = interruption == 'pending'
  card.slc_control_enabled = interruption != 'disabled'
  assert update(250, {'manual': 83, 'missing_ack': 80}.get(interruption, 81)) is None
  cs.brakePressed = cs.gasPressed = cc.cruiseControl.cancel = limit.hasPending = False
  card.slc_control_enabled = True
  assert update(700, 80 if interruption == 'missing_ack' else 81) is None
  limit.source, limit.observationKind, limit.hasPresentationAdjustedLimit = 'map', 'valid', True
  limit.driverOverrideActive = interruption == 'override'
  limit.hasCeiling = interruption != 'unconfirmed'
  if interruption == 'changed':
    limit.acceptedMonoTime += 1
  msg = update(1800 if interruption == 'expired' else 1250, 81)
  assert (msg is not None) == (interruption == 'brief')
  if msg:
    assert msg[1][2] == Buttons.RES_ACCEL


@pytest.mark.parametrize('interruption', ['none', 'pending', 'brake', 'gas', 'cancel', 'manual', 'override', 'disabled', 'other_car',
                                          'expired', 'session', 'changed', 'floor', 'episode', 'unconfirmed', 'different_limit'])
def test_ioniq_5_map_to_dashboard_during_retry(interruption):
  card, cs, cc, start = stock_slc_inputs('map', 'automatic', True, False)
  a = Adjustment(retry_missed_step=interruption != 'other_car')
  limit = card.sm['slcState']
  limit.hasAccepted, limit.hasPending, limit.driverOverrideActive = True, False, False
  limit.speedLimit = limit.acceptedSpeedLimit = limit.presentationAdjustedLimit = limit.acceptedAdjustedLimit = 100 / 3.6
  pack = card.CI.CC.packer
  parser = card.CI.can_parsers[Bus.pt]

  counters = iter((8, 9, 10, 11))
  def update(ms, speed):
    now = start + ms * 1_000_000
    card.CI.CC.frame = ms // 10
    card.sm = Subscriptions(now, limit)
    limit.frameMonoTime = now
    parser.update([(now, [pack.make_can_msg('SCC_CONTROL', 1, {'ACCMode': 1, 'VSetDis': speed}),
                          pack.make_can_msg('CRUISE_BUTTONS', 1, {'COUNTER': next(counters)}),
                          pack.make_can_msg('CRUISE_BUTTONS_ALT', 1, {'DISTANCE_UNIT': 0})])])
    return a.update(card, cs, cc, now)

  assert update(0, 50)[1][2] == Buttons.RES_ACCEL
  if interruption == 'other_car':
    assert update(70, 51) is None
  else:
    assert update(460, 50)[1][2] == Buttons.RES_ACCEL
  limit.source, limit.sourceProducerSessionId, limit.sourceEpisode = 'dashboard', 'card', 6
  limit.sourceObservedMonoTime = start + 480_000_000
  limit.sourceValidUntilMonoTime = start + (600_000_000 if interruption == 'expired' else 1_480_000_000)
  if interruption == 'different_limit':
    limit.speedLimit = limit.presentationAdjustedLimit = 90 / 3.6
  obs = SimpleNamespace(status='valid', episode=6, observed_ns=limit.sourceObservedMonoTime,
                        valid_until_ns=limit.sourceValidUntilMonoTime, speed_mps=limit.speedLimit)
  card.CI.CS.dashboard_limit = SimpleNamespace(observation=obs)
  assert update(500, 51 if interruption == 'other_car' else 50) is None
  limit.hasPending = interruption == 'pending'
  limit.driverOverrideActive = interruption == 'override'
  limit.hasCeiling = interruption != 'unconfirmed'
  cs.brakePressed = interruption == 'brake'
  cs.gasPressed = interruption == 'gas'
  cc.cruiseControl.cancel = interruption == 'cancel'
  card.slc_control_enabled = interruption != 'disabled'
  if interruption == 'episode':
    limit.sourceEpisode = obs.episode = 7
  if interruption == 'session':
    limit.sessionId = 'different'
  if interruption == 'changed':
    limit.acceptedMonoTime += 1
  if interruption == 'floor':
    card.slc_source_floor_ns += 1
  msg = update(700, 55 if interruption == 'manual' else 51)
  assert (msg is not None) == (interruption == 'none')
  if msg:
    assert msg[1][2] == Buttons.RES_ACCEL
    assert a.last_action == start


@pytest.mark.parametrize('initial,target,button', [(50, 100, Buttons.RES_ACCEL), (100, 50, Buttons.SET_DECEL)])
def test_ioniq_5_large_adjustment_with_factory_acknowledgments(initial, target, button):
  card, cs, cc, start = stock_slc_inputs('map', 'automatic', True, target < initial)
  a = Adjustment(retry_missed_step=True)
  limit = card.sm['slcState']
  limit.speedLimit = limit.acceptedSpeedLimit = limit.presentationAdjustedLimit = limit.acceptedAdjustedLimit = target / 3.6
  pack = card.CI.CC.packer
  parser = card.CI.can_parsers[Bus.pt]
  speed, sent = initial, []
  for frame in range(1501):
    now = start + frame * 10_000_000
    card.CI.CC.frame = frame
    card.sm = Subscriptions(now, limit)
    limit.frameMonoTime = now
    if sent and now - sent[-1] == 80_000_000:
      speed += 1 if target > initial else -1
    parser.update([(now, [pack.make_can_msg('SCC_CONTROL', 1, {'ACCMode': 1, 'VSetDis': speed}),
                          pack.make_can_msg('CRUISE_BUTTONS', 1, {'COUNTER': frame % 15}),
                          pack.make_can_msg('CRUISE_BUTTONS_ALT', 1, {'DISTANCE_UNIT': 0})])])
    msg = a.update(card, cs, cc, now)
    if msg:
      assert msg[1][2] == button
      assert not sent or now - sent[-1] >= 210_000_000
      sent.append(now)
  assert len(sent) == 50 and speed == target
  assert a.identity is None


def test_large_adjustment_deadline_does_not_slide():
  a = Adjustment(retry_missed_step=True)
  start = 10_000_000_000
  for i in range(61):
    now = start + 250_000_000 * i
    assert a.step(now, ('same',), start if not i else 0, 40 + i, 120) == Buttons.RES_ACCEL
  assert a.step(start + 15_250_000_000, ('same',), 0, 101, 120) is None
  assert a.identity is None


@pytest.mark.parametrize('below', (False, True))
@pytest.mark.parametrize('case', ('later', 'fallback', 'brake', 'cancel', 'ack', 'stale'))
def test_ioniq_5_dashboard_retry_phase(below, case):
  card, cs, cc, start = stock_slc_inputs('dashboard', 'automatic', True, below)
  limit = card.sm['slcState']
  limit.sourceEpisode, limit.sourceProducerSessionId = 1, 'card'
  parser, packer = card.CI.can_parsers[Bus.pt], card.CI.CC.packer
  adjustment = Adjustment(retry_missed_step=True)

  def tick(ms, age, speed=80):
    now = start + ms * 1_000_000
    card.CI.CC.frame = ms // 10
    limit.frameMonoTime = limit.sourceObservedMonoTime = now
    limit.sourceValidUntilMonoTime = now + 250_000_000
    card.CI.CS.dashboard_limit = SimpleNamespace(observation=SimpleNamespace(
      status='valid', episode=1, observed_ns=now, valid_until_ns=limit.sourceValidUntilMonoTime, speed_mps=limit.speedLimit))
    card.sm = Subscriptions(now, limit)
    parser.update([(now - (18_000_000 if age >= 8 else 15_000_000), [packer.make_can_msg('SCC_CONTROL', 1, {'ACCMode': 1, 'VSetDis': speed})]),
                   (now - age * 1_000_000, [packer.make_can_msg('CRUISE_BUTTONS', 1, {'COUNTER': ms // 20 % 15}),
                                            packer.make_can_msg('CRUISE_BUTTONS_ALT', 1, {'DISTANCE_UNIT': 0})])])
    return adjustment.update(card, cs, cc, now)

  button = Buttons.SET_DECEL if below else Buttons.RES_ACCEL
  assert tick(0, 6)[1][2] == button
  assert tick(460, 6) is None
  cs.brakePressed = case == 'brake'
  cc.cruiseControl.cancel = case == 'cancel'
  if case == 'ack':
    assert tick(480, 8, 79 if below else 81) is None
    return
  if case == 'fallback':
    assert tick(600, 6)[1][2] == button
  elif case == 'later':
    assert tick(480, 8)[1][2] == button
  else:
    assert tick(480, 11 if case == 'stale' else 8) is None
  assert tick(1080, 8) is None
