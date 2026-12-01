from contextlib import ExitStack
from unittest import mock

import pytest
from openpilot.cereal import log
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.starpilot.aol.tests import test_ioniq_availability as fixture
from openpilot.starpilot.aol.tests.test_forte_intent import params as forte_params
from openpilot.starpilot.aol.tests.test_ordinary_source_availability import settings

SOURCE = 10_020_000_000


@pytest.mark.parametrize('scenario', ('held_brake_fresh_state', 'held_gas_timeout', 'held_gas_expired', 'held_gas_native_fault'))
def test_forte_cruise_off_lateral_deadline(scenario):
  case = fixture.IoniqAvailabilityTests(methodName='runTest')
  with ExitStack() as cleanup:
    cleanup.callback(case.doCleanups)
    cleanup.enter_context(OpenpilotPrefix())
    sd, controls, drive = case._authority_callers(False, cp=forte_params(), genuine_events=True)
    brake = scenario == 'held_brake_fresh_state'
    gas = not brake
    for tick in (0, 1, 2):
      stamp = SOURCE + (tick - 2) * 10_000_000
      old, state, command = drive(tick, state_stamp=stamp, offset_ns=5_100_000 if tick == 2 else 0,
        brake=brake, gas=gas, long_allowed=False, **settings('lateral_only', stamp, tick+1))
    assert old.lateralActive and command.latActive and not state.enabled and not command.longActive
    sd.car_state_poller = mock.Mock()
    sd.car_state_poller.poll.return_value = []
    if brake:
      stamp = SOURCE + 49_000_000
      axis, state, command = drive(7, state_stamp=stamp, offset_ns=2_000_000,
        brake=True, long_allowed=False, **settings('lateral_only', stamp, 4))
      assert log.OnroadEvent.EventName.pedalPressed in sd.events.names
      assert log.OnroadEvent.EventName.pcmDisable in sd.events.names
      assert log.OnroadEvent.EventName.controlsMismatch not in sd.events.names
      assert axis.lateralActive and command.latActive and axis.sourceCarStateMonoTime == stamp
    else:
      expired = scenario == 'held_gas_expired'
      fault = scenario == 'held_gas_native_fault'
      old_data = old.to_dict()
      axis, state, command = drive(5, state_stamp=SOURCE, offset_ns=6_000_000 if expired else 450_000,
        timeout=True, gas=True, long_allowed=False, panda_fault=fault, **settings('lateral_only', SOURCE, 3))
      if expired or fault:
        assert not sd.aol_axis_publication_deferred
        assert not command.latActive
      else:
        assert sd.aol_axis_publication_deferred
        assert axis.to_dict() == old_data
        assert log.OnroadEvent.EventName.controlsMismatch not in sd.events.names
        with mock.patch('openpilot.selfdrive.controls.controlsd.time.monotonic_ns', return_value=old.validUntilMonoTime + 1):
          expired_command, _ = controls.state_control()
        assert not expired_command.latActive
        stamp = SOURCE + 37_000_000
        axis, state, command = drive(6, state_stamp=stamp, gas=True,
          long_allowed=False, **settings('lateral_only', stamp, 4))
        assert axis.lateralActive and command.latActive
    assert not state.enabled and not command.longActive
