"""Optional blind-spot presentation; never changes lane-change or control authority."""

import math

MIN_ADVISORY_SPEED = 20 / 3.6

KEYS = ("LoudBlindspotAlert", "LoudBlindspotAlertWhenDisengaged", "LoudBlindspotAlertMuteAtStandstill")
ALERT_TYPE = "blindSpotAdvisory/warning"
EVENT_TYPE = "blindSpotAdvisory"


def blindspot_alert(cs, sm, *, loud: bool, without_lateral: bool, lane_change_blocked: bool, now_ns: int,
                    car_ns: int, car_valid: bool, mute_at_standstill: bool = False, side_detector_only: bool = False,
                    visual_warning: tuple[bool, bool] = (False, False)):
  if not loud and not without_lateral:
    return None
  try:
    if not car_valid or not 0 < car_ns <= now_ns or now_ns - car_ns > 200_000_000:
      return None
    if not sm['deviceState'].started or not sm.all_checks(['deviceState', 'carControl']):
      return None
    if any(not 0 < int(sm.logMonoTime[key]) <= now_ns or now_ns - int(sm.logMonoTime[key]) > limit
           for key, limit in (('deviceState', 2_000_000_000), ('carControl', 200_000_000))):
      return None
    if not cs.canValid or cs.canTimeout:
      return None
    left_warning = cs.leftBlindspot or visual_warning[0]
    right_warning = cs.rightBlindspot or visual_warning[1]
    matching_signal = (bool(cs.leftBlinker) != bool(cs.rightBlinker) and
                       (cs.leftBlinker and left_warning or cs.rightBlinker and right_warning))
    speed = float(cs.vEgo)
    advisory_allowed = math.isfinite(speed) and speed >= MIN_ADVISORY_SPEED and not cs.standstill
    lateral_active = sm['carControl'].latActive
    signal_warning = (lateral_active or side_detector_only) and (lane_change_blocked or advisory_allowed)
    if not matching_signal or not (loud and signal_warning or
                                   without_lateral and not lateral_active and advisory_allowed):
      return None
  except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
    return None
  from openpilot.selfdrive.selfdrived.events import Alert, AlertSize, AlertStatus, AudibleAlert, Priority, VisualAlert
  alert = Alert("Car Detected in Blindspot", "", AlertStatus.userPrompt, AlertSize.small,
                Priority.LOW, VisualAlert.none, AudibleAlert.prompt, .1)
  # Keep the advisory eligible for delivery while steering assistance is off.
  alert.alert_type, alert.event_type = ALERT_TYPE, EVENT_TYPE
  return alert
