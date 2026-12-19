"""Explicit UI manual-cycle requests; the planner remains the intent owner."""

import math
import re

from openpilot.starpilot.conditional_mode.status import CHOICES


LIFETIME_NS = 100_000_000
SOURCE_MAX_AGE_NS = 250_000_000
_SESSION = re.compile(r'[0-9a-f]{32}\Z')
_FINGERPRINT = re.compile(r'[0-9a-f]{64}\Z')
_CHOICES = {wire: choice for choice, wire in CHOICES.items()}


def fresh_service(sm, name: str, drive_id: int, now_ns: int, max_age_ns: int = SOURCE_MAX_AGE_NS) -> bool:
  try:
    producer, receipt = sm.logMonoTime[name], sm.recv_time[name]
    if type(producer) is not int or type(receipt) not in (int, float) or not math.isfinite(receipt):
      return False
    receipt_ns = int(receipt * 1e9)
    return bool(sm.seen[name] and sm.alive[name] and sm.valid[name] and
                drive_id < producer <= now_ns and drive_id < receipt_ns <= now_ns and
                now_ns - producer <= max_age_ns and now_ns - receipt_ns <= max_age_ns)
  except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
    return False


def current_authority(sm, cp, drive_id: int, now_ns: int) -> bool:
  try:
    return bool(type(now_ns) is int and type(drive_id) is int and 0 < drive_id < now_ns and
                cp.openpilotLongitudinalControl and not cp.passive and not cp.dashcamOnly and not cp.notCar and
                all(fresh_service(sm, name, drive_id, now_ns) for name in ('carState', 'carControl', 'selfdriveState')) and
                fresh_service(sm, 'deviceState', drive_id, now_ns, 1_000_000_000) and
                sm['deviceState'].started and sm['deviceState'].startedMonoTime == drive_id and
                sm['carState'].canValid and not sm['carState'].canTimeout and
                sm['carControl'].enabled and sm['carControl'].longActive and sm['selfdriveState'].enabled)
  except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
    return False
