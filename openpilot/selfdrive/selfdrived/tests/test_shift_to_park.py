import pytest

from opendbc.car.structs import car
from openpilot.cereal import log
from openpilot.selfdrive.selfdrived.events import ET, EmptyAlert, Events

Audible = log.SelfdriveState.AudibleAlert
Event = log.OnroadEvent.EventName
Gear = car.CarState.GearShifter


def alerts(name, kind, gear, standstill, frames=1):
  events = Events()
  cs = car.CarState.new_message(gearShifter=gear, standstill=standstill)
  for _ in range(frames):
    events.clear()
    events.add(name)
  return events.create_alerts([kind], [None, cs, None, False, 300, None])


def test_passing_reverse_while_stopped_is_a_normal_disengage():
  alert, = alerts(Event.reverseGear, ET.USER_DISABLE, Gear.reverse, True)
  assert alert.audible_alert == Audible.disengage and not alert.alert_text_1


def test_reverse_while_moving_still_warns():
  alert, = alerts(Event.reverseGear, ET.USER_DISABLE, Gear.reverse, False)
  assert alert.audible_alert == Audible.warningImmediate and alert.alert_text_1


@pytest.mark.parametrize('gear, standstill, frames, warns', [
  (Gear.neutral, True, 6, False), (Gear.neutral, True, 60, True), (Gear.neutral, False, 1, True), (Gear.park, True, 60, False)])
def test_gear_warning_waits_only_while_stopped(gear, standstill, frames, warns):
  found = alerts(Event.wrongGear, ET.SOFT_DISABLE, gear, standstill, frames)
  assert any(alert.audible_alert == Audible.warningSoft for alert in found) == warns
  assert not EmptyAlert.alert_type
