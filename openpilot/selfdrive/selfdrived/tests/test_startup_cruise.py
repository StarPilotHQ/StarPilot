import pytest

from openpilot.selfdrive.selfdrived import selfdrived
from openpilot.selfdrive.selfdrived.events import EventName
from openpilot.selfdrive.selfdrived.tests.test_jetlink_event_faults import events_drive


@pytest.mark.parametrize('cruise,enable,replay', [(True, False, False), (False, False, False), (True, True, False), (True, False, True)])
def test_startup_cruise_chime_once_on_valid_can(monkeypatch, cruise, enable, replay):
  monkeypatch.setattr(selfdrived, 'REPLAY', replay)
  drive, cs = events_drive()
  drive.enabled = drive.active = False
  cs.cruiseState.enabled = cruise
  for valid, timeout in ((False, False), (True, True)):
    cs.canValid, cs.canTimeout = valid, timeout
    drive.update_events(cs)
    assert EventName.startupCruiseCanceled not in drive.events.names

  if enable:
    drive._update_car_event_sample = lambda sample, previous: drive.events.add(EventName.pcmEnable)
  cs.canValid, cs.canTimeout = True, False
  drive.update_events(cs)
  assert (EventName.startupCruiseCanceled in drive.events.names) == (cruise and not enable and not replay)

  cs.cruiseState.enabled = True
  drive._update_car_event_sample = lambda sample, previous: None
  drive.update_events(cs)
  assert EventName.startupCruiseCanceled not in drive.events.names
