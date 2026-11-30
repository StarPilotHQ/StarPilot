"""Actual/target lead time: the live gap in profile seconds and the follow time the planner aims for."""

import math

from openpilot.starpilot.longitudinal.profile_document import active_personality_id

# The planner holds this on top of the follow time (long_mpc STOP_DISTANCE), so a settled gap measures
# follow_seconds * speed + STOP_DISTANCE_M. Removing it makes the live value comparable with the profile.
STOP_DISTANCE_M = 6.0
MIN_SPEED_MPS = 2.0
# get_T_FOLLOW defaults when no personality profile applies; traffic from the traffic follow table.
DEFAULT_FOLLOW_S = {'traffic': 0.75, 'aggressive': 1.25, 'standard': 1.45, 'relaxed': 1.75}
# Bands of live / target: on target within 15%, slightly close down to 70%, closer is too close.
TARGET_BAND = 0.15
CLOSE_RATIO = 0.7


def _finite(value) -> float | None:
  try:
    number = float(value)
  except (TypeError, ValueError, OverflowError):
    return None
  return number if math.isfinite(number) else None


def follow_time_s(distance_m, speed_mps) -> float | None:
  """Live follow time in profile seconds; None when stopped, crawling or without a usable gap."""
  distance, speed = _finite(distance_m), _finite(speed_mps)
  if distance is None or speed is None or distance <= 0.0 or speed < MIN_SPEED_MPS:
    return None
  return max(0.0, (distance - STOP_DISTANCE_M) / speed)


def follow_state(current: float | None, target: float | None) -> str:
  """'none', 'far', 'target', 'near' or 'close' for the live follow time against its target."""
  if current is None or target is None or not target > 0.0:
    return 'none'
  ratio = current / target
  if ratio > 1.0 + TARGET_BAND:
    return 'far'
  if ratio >= 1.0 - TARGET_BAND:
    return 'target'
  return 'near' if ratio >= CLOSE_RATIO else 'close'


class FollowTargetReader:
  """The follow time the planner is aiming for: the saved profile at this speed, else the personality default."""

  def __init__(self, params):
    self.params = params
    self._host = None

  def sample(self, now_ns: int, personality: int, speed_mps, cp, *, traffic_mode: bool) -> float | None:
    personality_id = active_personality_id(traffic_mode, personality)
    if personality_id is None:
      return None
    fallback = DEFAULT_FOLLOW_S[personality_id]
    speed = _finite(speed_mps)
    if cp is None or speed is None or speed < 0.0:
      return fallback
    try:
      if self._host is None:
        from openpilot.starpilot.longitudinal.profile_runtime import ProfileHost
        self._host = ProfileHost(self.params)
      tuning = self._host.sample(int(now_ns), personality, speed, cp, traffic_mode=traffic_mode)
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError, KeyError):
      tuning = None
    follow = _finite(tuning.follow_seconds) if tuning is not None else None
    return follow if follow is not None and follow > 0.0 else fallback
