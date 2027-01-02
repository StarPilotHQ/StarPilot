from contextlib import ExitStack
from dataclasses import replace
from unittest import mock

import pytest
from opendbc.car.ford.values import CAR
from openpilot.cereal import log, messaging
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.selfdrive.selfdrived import selfdrived as selfdrived_module
from openpilot.starpilot.aol.tests import test_ioniq_availability as fixture
from openpilot.starpilot.aol.tests.test_ford_source_deadline import profile
from openpilot.starpilot.aol.tests.test_ordinary_source_availability import settings
from openpilot.starpilot.aol.wire import decode_intent, encode_intent

BASE, SOURCE, TICK = 10_000_000_000, 10_020_000_000, 10_000_000
MISMATCH = log.OnroadEvent.EventName.controlsMismatch


class Truck:
  def __init__(self, cleanup, cruise, pedal, platform=CAR.FORD_F_150_LIGHTNING_MK1):
    case = fixture.IoniqAvailabilityTests(methodName='runTest')
    cleanup.callback(case.doCleanups)
    cleanup.enter_context(OpenpilotPrefix())
    self.cruise, self.engaged = cruise, cruise == 'setting'
    self.state = {'available': cruise != 'off', 'gas': pedal == 'gas', 'brake': pedal == 'brake'}
    self.sd, _, self.step = case._authority_callers(self.engaged, cp=profile(True, platform=platform), genuine_events=True)
    for tick in range(3):
      self.drive(tick, BASE + tick * TICK, tick + 1, offset=5_000_000 * (tick == 2), granted=not self.engaged)
    self.sd.car_state_poller = mock.Mock()
    self.sd.car_state_poller.poll.return_value = []

  def drive(self, tick, source, sequence, *, offset=0, granted=True, clock_step=0, buttons=(), car=(), disarm=False, native=(), **kwargs):
    state = {**self.state, **kwargs.pop('state', {})}
    cs = fixture.car_state(brake=state['brake'])
    cs.gasPressed, cs.cruiseState.available, cs.cruiseState.enabled = state['gas'], state['available'], self.engaged
    cs.buttonEvents = [{'type': button, 'pressed': True} for button in buttons]
    for name, value in dict(car).items():
      setattr(cs, name, value)
    message = messaging.new_message('carState', valid=True, logMonoTime=source)
    message.carState = cs
    options = settings('combined' if self.engaged else 'lateral_only', source, sequence)
    if not granted:
      options.update(native_request_lat=False, native_request_long=False, allowed=False)
    if disarm:
      wire = options['intent_message']
      wire.aolIntentWire = encode_intent(replace(decode_intent(wire.aolIntentWire), allowedLatch=False, lateralArmed=False))
      options['latched'] = False
    options.update(native)
    clock = selfdrived_module.time.monotonic_ns
    if clock_step:
      now = [BASE + tick * TICK + offset]
      def advance():
        now[0] += clock_step
        return now[0]
      clock.side_effect = advance
    try:
      return self.step(tick, car_state_message=message, offset_ns=offset, long_allowed=self.engaged and not state['gas'],
                       panda_controls_allowed=self.engaged, **options, **kwargs)
    finally:
      clock.side_effect = None

  def late(self, age=31_200_000, **kwargs):
    return self.drive(5, SOURCE, 3, offset=age - 30_000_000, **{'timeout': True, 'granted': not self.engaged, **kwargs})

  def faulted(self):
    return self.sd.aol_authority_lost or MISMATCH in self.sd.events.names


STATES = [(cruise, pedal) for cruise in ('off', 'standby') for pedal in ('none', 'gas', 'brake')] + [('setting', 'none'), ('setting', 'gas')]


@pytest.fixture
def cleanup():
  with ExitStack() as stack:
    yield stack


@pytest.mark.parametrize('cruise,pedal', STATES)
@pytest.mark.parametrize('age,clock_step', [(31_200_000, 0)] + [(age, 150_000) for age in range(27_600_000, 30_400_001, 400_000)])
def test_briefly_late_truck_data_does_not_drop_control(cleanup, cruise, pedal, age, clock_step):
  truck = Truck(cleanup, cruise, pedal)
  deadline = truck.sd.pm.messages['aolAxisState'].aolAxisState.validUntilMonoTime
  axis, _, command = truck.late(age, clock_step=clock_step)
  assert not truck.faulted() and truck.sd.aol_fault_reason == 'none'
  assert not command.longActive and (command.latActive or cruise == 'setting')
  if truck.sd.aol_axis_publication_deferred:
    assert axis.validUntilMonoTime == deadline
  truck.drive(6, SOURCE + 36_000_000, 4, granted=cruise != 'setting')
  axis, state, command = truck.drive(7, SOURCE + 46_000_000, 5)
  assert not truck.faulted() and state.enabled == truck.engaged
  assert axis.lateralActive and command.latActive and command.longActive == (truck.engaged and pedal == 'none')


FAULTS = {
  'cancel': {'buttons': ('cancel',), 'timeout': False},
  'steering_fault': {'car': {'steerFaultPermanent': True}, 'timeout': False},
  'bad_can': {'car': {'canValid': False}, 'timeout': False},
  'door': {'car': {'doorOpen': True}, 'timeout': False},
  'panda_fault': {'panda_fault': True},
  'relay': {'relay_fault': True},
  'panda_message_invalid': {'native_valid': False},
  'lease_expired': {'age': 35_100_000},
}


@pytest.mark.parametrize('cruise,pedal', [('off', 'none'), ('off', 'gas'), ('setting', 'none')])
@pytest.mark.parametrize('fault', [*FAULTS, 'new_brake', 'cruise_switched_off', 'steering_denied'])
def test_late_truck_data_does_not_hide_a_change(cleanup, cruise, pedal, fault):
  if (fault, cruise) in (('cruise_switched_off', 'off'), ('steering_denied', 'setting')):
    pytest.skip('already in that state')
  truck = Truck(cleanup, cruise, pedal)
  change = FAULTS.get(fault) or {
    'new_brake': {'state': {'brake': True, 'gas': False}, 'timeout': False},
    'cruise_switched_off': {'state': {'available': False}, 'timeout': False},
    'steering_denied': {'native': {'allowed': False}},
  }[fault]
  _, _, command = truck.late(**change)
  assert not truck.sd.aol_axis_publication_deferred
  assert not command.latActive and not command.longActive


@pytest.mark.parametrize('cruise,pedal', STATES)
def test_late_truck_data_does_not_hide_a_disarm(cleanup, cruise, pedal):
  truck = Truck(cleanup, cruise, pedal)
  wire = settings('combined' if truck.engaged else 'lateral_only', SOURCE, 4)['intent_message'].copy()
  wire.logMonoTime = SOURCE + 31_000_000
  wire.aolIntentWire = encode_intent(replace(decode_intent(wire.aolIntentWire), allowedLatch=False, lateralArmed=False,
    observedMonoTime=wire.logMonoTime, validUntilMonoTime=wire.logMonoTime + 200_000_000))
  pending, receive = [wire.as_reader()], messaging.recv_one_or_none
  def deliver(sock):
    if sock is truck.sd.aol_intent_companion.sock:
      return pending.pop(0) if pending else None
    return receive(sock)
  with mock.patch('openpilot.cereal.messaging.recv_one_or_none', side_effect=deliver):
    _, _, command = truck.late()
  assert not pending and not truck.sd.aol_axis_publication_deferred
  assert not command.latActive and not command.longActive


def test_second_late_tick_in_a_row_is_not_held(cleanup):
  truck = Truck(cleanup, 'off', 'gas')
  truck.late(30_500_000)
  assert truck.sd.aol_axis_publication_deferred
  _, _, command = truck.late(34_000_000)
  assert not truck.sd.aol_axis_publication_deferred
  assert not command.latActive


@pytest.mark.parametrize('change', ['cancel', 'new_brake', 'disarmed', 'steering_denied'])
def test_change_in_the_next_reading_still_ends_steering(cleanup, change):
  truck = Truck(cleanup, 'off', 'gas')
  truck.late()
  assert truck.sd.aol_axis_publication_deferred
  options = {
    'cancel': {'buttons': ('cancel',), 'disarm': True},
    'new_brake': {'state': {'brake': True, 'gas': False}, 'native': {'allowed': False}},
    'disarmed': {'disarm': True},
    'steering_denied': {'native': {'allowed': False}},
  }[change]
  _, _, command = truck.drive(6, SOURCE + 36_000_000, 4, **options)
  assert not command.latActive and not command.longActive
