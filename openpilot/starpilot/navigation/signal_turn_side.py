"""Corolla: a signal toward a side with no lane while slowing is a turn, not a lane change."""

import math

from openpilot.starpilot.longitudinal.toyota_output_policy import corolla_eligible

MIN_LANE_ROOM_M = 2.0
MAX_SPEED_MPS = 14.0
MAX_ACCEL = -0.3
CONFIRM_FRAMES = 10


def supported(cp) -> bool:
  return corolla_eligible(cp)


def side_room(model, direction: int) -> float | None:
  """Lateral room between our lane line and the road edge on the signaled side (direction -1 left, 1 right)."""
  try:
    line = model.laneLines[1 if direction < 0 else 2].y[0]
    edge = model.roadEdges[0 if direction < 0 else 1].y[0]
    room = (edge - line) * direction
    return room if math.isfinite(room) else None
  except (AttributeError, IndexError, TypeError, ValueError):
    return None


class SideTurn:
  def __init__(self):
    self.frames = 0

  def update(self, model, v_ego: float, a_ego: float, left_blinker: bool, right_blinker: bool, standstill: bool) -> bool:
    direction = -1 if left_blinker and not right_blinker else 1 if right_blinker and not left_blinker else 0
    room = side_room(model, direction) if direction else None
    if (room is None or standstill or not (math.isfinite(v_ego) and math.isfinite(a_ego)) or
        v_ego >= MAX_SPEED_MPS or a_ego > MAX_ACCEL or room >= MIN_LANE_ROOM_M):
      self.frames = 0
      return False
    self.frames = min(self.frames + 1, CONFIRM_FRAMES)
    return self.frames >= CONFIRM_FRAMES
