from types import SimpleNamespace as NS
from unittest.mock import patch

import pytest

from opendbc.car import gen_empty_fingerprint
from opendbc.car.honda.interface import CarInterface
from opendbc.car.honda.values import CAR, HondaFlags
from openpilot.selfdrive.selfdrived.alertmanager import AlertManager
from openpilot.selfdrive.selfdrived.events import ET, AlertStatus, AudibleAlert, EngagementAlert, ImmediateDisableAlert
from openpilot.starpilot.audio.speed_control_notice import ALERT_TYPE, SpeedControlNotice, notice_supported

MS = 1_000_000


def params(**kw):
  return NS(**({'brand': 'honda', 'flags': int(HondaFlags.BOSCH_CANFD), 'openpilotLongitudinalControl': True, 'passive': False} | kw))


def run(steps, cp=None):
  """steps: (milliseconds, enabled, steering); returns the times at which the notice was shown."""
  notice, now, shown = SpeedControlNotice(), 10_000 * MS, []
  start = now
  for duration, enabled, steering in steps:
    for _ in range(duration // 10):
      if notice.update(cp or params(), enabled=enabled, steering=steering, now_ns=now):
        shown.append((now - start) // MS)
      now += 10 * MS
  return shown


def test_shown_for_four_seconds_after_speed_control_ends_while_steering_stays_on():
  assert run([(1000, True, True), (10_000, False, True)]) == list(range(1600, 5600, 10))


def test_silent_without_a_previous_engagement_or_steering():
  assert not run([(5000, False, True)])
  assert not run([(1000, True, True), (5000, False, False)])
  # Steering switched off right after Cancel, as recorded on the car
  assert not run([(1000, True, True), (200, False, True), (5000, False, False)])


def test_silent_when_reengaged_at_once_and_removed_when_reengaged_later():
  assert not run([(1000, True, True), (500, False, True), (5000, True, True)])
  assert run([(1000, True, True), (1000, False, True), (5000, True, True)])[-1] == 1990


def test_ends_with_steering_and_does_not_come_back():
  assert run([(1000, True, True), (1000, False, True), (100, False, False), (5000, False, True)])[-1] == 1990


def test_every_disengagement_gets_its_own_notice():
  shown = run([(1000, True, True), (6000, False, True), (1000, True, True), (6000, False, True)])
  assert (shown[0], shown[-1]) == (1600, 12590)


@pytest.mark.parametrize('changes', [{'brand': 'toyota'}, {'flags': 0}, {'openpilotLongitudinalControl': False}, {'passive': True}])
def test_other_cars_and_stock_cruise_are_unchanged(changes):
  assert not run([(1000, True, True), (6000, False, True)], params(**changes))


@pytest.mark.parametrize('alpha', [False, True])
def test_real_car_params(alpha):
  cp = CarInterface.get_params(CAR.HONDA_ACCORD_11G, gen_empty_fingerprint(), [], alpha, False, False)
  assert notice_supported(cp) == alpha


def selfdrived():
  """The real update_alerts of SelfdriveD on the real CarParams, without its process setup."""
  from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
  cp = CarInterface.get_params(CAR.HONDA_ACCORD_11G, gen_empty_fingerprint(), [], True, False, False)
  return SelfdriveD(CP=cp)


def test_selfdrived_shows_the_notice_after_the_chime_and_below_warnings():
  from openpilot.common.prefix import OpenpilotPrefix
  from openpilot.starpilot.aol.runtime import AxisDecision
  with OpenpilotPrefix():
    sd = selfdrived()
    now = 10_000 * MS

    def tick(enabled, steering, extra=()):
      nonlocal now
      now += 10 * MS
      sd.sm.frame += 1
      sd.enabled = sd.active = enabled
      sd.aol_axis_decision = AxisDecision(desired_lateral=steering, lateral_active=steering, native_acknowledged=True)
      sd.events.clear()
      sd.state_machine.current_alert_types = [ET.PERMANENT]
      with (patch('openpilot.selfdrive.selfdrived.selfdrived.time.monotonic_ns', return_value=now),
            patch.object(sd.events, 'create_alerts', side_effect=lambda types, *_: list(extra) if ET.PERMANENT in types else [])):
        sd.update_alerts(NS(gearShifter='drive', steeringPressed=False, canValid=True, canTimeout=False, vEgo=25., standstill=False))
      return sd.AM.current_alert

    for _ in range(50):
      assert tick(True, True).alert_type != ALERT_TYPE
    chime = EngagementAlert(AudibleAlert.disengage)
    chime.alert_type, chime.event_type = 'pedalPressed/userDisable', ET.USER_DISABLE
    assert tick(False, True, [chime]).audible_alert == AudibleAlert.disengage
    seen = [tick(False, True) for _ in range(100)]
    first = next(i for i, alert in enumerate(seen) if alert.alert_type == ALERT_TYPE)
    assert 58 <= first <= 61 and all(alert.alert_type == ALERT_TYPE for alert in seen[first:])
    notice = seen[first]
    assert (notice.alert_text_1, notice.alert_text_2) == ("Speed Control Off", "Steering is still on")
    assert notice.audible_alert == AudibleAlert.none and notice.alert_status == AlertStatus.userPrompt

    critical = ImmediateDisableAlert("test")
    critical.alert_type, critical.event_type = 'test/immediateDisable', ET.IMMEDIATE_DISABLE
    assert tick(False, True, [critical]).alert_type == 'test/immediateDisable'
    sd.AM = AlertManager()
    assert tick(False, True).alert_type == ALERT_TYPE
    assert tick(True, True).alert_type != ALERT_TYPE
