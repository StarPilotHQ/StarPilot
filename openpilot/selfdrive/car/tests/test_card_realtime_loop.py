from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock, patch

import pytest

from openpilot.selfdrive.car.card import Car


def test_control_loop_avoids_temporary_sampling_and_preserves_shutdown():
  calls = []
  stop = RuntimeError('stop private loop')
  keepalive = Mock()
  startup = SimpleNamespace(check=lambda: calls.append('startup'))
  def monitor():
    calls.append('monitor')
    raise stop
  owner = SimpleNamespace(configure_conditional_settings_worker=lambda: calls.append('configure'),
                          params_thread=Mock(), vehicle_startup=startup,
                          step=lambda: calls.append('step'), rk=SimpleNamespace(monitor_time=monitor),
                          ioniq6_keepalive=keepalive, ioniq6_long_lost=False)
  with patch('openpilot.selfdrive.car.card.threading.Thread') as thread, \
       patch.dict('sys.modules', {'openpilot.starpilot.diagnostics.card_timing':
                                 SimpleNamespace(CardTiming=Mock(side_effect=AssertionError('realtime sampling')))}):
    with pytest.raises(RuntimeError) as error:
      Car.card_thread(cast(Car, owner))
    assert error.value is stop
    assert calls == ['configure', 'startup', 'step', 'monitor']
    event = thread.call_args.kwargs['args'][0]
    assert event.is_set()
    thread.return_value.start.assert_called_once_with()
    thread.return_value.join.assert_called_once_with()
  assert owner.ioniq6_long_lost
  keepalive.stop.assert_called_once_with()


def test_params_thread_keeps_cards_core_and_priority(tmp_path):
  # params_thread shares card's GIL: moved to the little cores at normal priority it stalled the 100 Hz loop 27-38 ms
  # and expired AOL's 30 ms carState lease (commIssue, routes 97/98). Handoff 0.43
  import os
  import threading
  from opendbc.car.structs import car
  from openpilot.common.params import Params
  from openpilot.selfdrive.car import card
  from openpilot.selfdrive.car.cruise import VCruiseHelper

  cp = car.CarParams(brand='volvo', carFingerprint='params-thread-test', openpilotLongitudinalControl=True)
  host = Car.__new__(Car)
  host.CP, host.params = cp, Params(str(tmp_path))
  host.CI = SimpleNamespace(CC=None)
  host.aol_card_intent = None
  host.v_cruise_helper = VCruiseHelper(cp)
  stop = threading.Event()
  with patch.object(os, 'sched_setaffinity', create=True) as affinity, \
       patch.object(os, 'sched_setscheduler', create=True) as scheduler, \
       patch.object(host, 'read_slc_configuration', return_value=None), \
       patch('openpilot.selfdrive.car.card.time.sleep', side_effect=lambda _: stop.set()):
    host.params_thread(stop)
  affinity.assert_not_called()
  scheduler.assert_not_called()
  assert not hasattr(card, 'PARAMS_THREAD_CORES')
  assert isinstance(host.is_metric, bool)  # the 1 Hz block still ran on the first pass
