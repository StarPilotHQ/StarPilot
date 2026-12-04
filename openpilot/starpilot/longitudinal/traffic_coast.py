"""Corolla TSS2 Traffic Mode: coast behind a slowing lead while the gap can absorb it."""

import math

from opendbc.car.toyota.values import CAR

COAST_ACCEL = -0.25
MAX_SPEED = 16.0
MAX_LEAD_DISTANCE = 45.0
LIFT_LIMIT = -1.5
MODEL_AGREEMENT = 0.3

HOLD_SECONDS = 1.0
STOP_GAP = 6.0
GAP_FLOOR = 5.0
GAP_FLOOR_SECONDS = 0.3
EASY_DECEL = 0.8
COMFORT_DECEL = 1.5

REACTION_SECONDS = 0.8
HARD_DECEL = 3.5
HARD_MARGIN = 2.0

FADE_IN_RATE = 2.0
FADE_OUT_RATE = 4.0


def supported(cp) -> bool:
  return bool(getattr(cp, 'carFingerprint', None) == CAR.TOYOTA_COROLLA_TSS2 and getattr(cp, 'openpilotLongitudinalControl', False))


def _advance(v: float, a: float, t: float) -> tuple[float, float]:
  if a < 0.0 and v + a * t < 0.0:
    return 0.0, v * v / (-2.0 * a)
  return v + a * t, v * t + 0.5 * a * t * t


def required_decel(gap: float, v_ego: float, v_lead: float, a_lead: float) -> float:
  """Steady braking the planner would still need after coasting for HOLD_SECONDS."""
  a_lead = min(a_lead, 0.0)
  v1, x_ego = _advance(v_ego, COAST_ACCEL, HOLD_SECONDS)
  vl1, x_lead = _advance(v_lead, a_lead, HOLD_SECONDS)
  gap1 = gap + x_lead - x_ego
  if gap1 < GAP_FLOOR + GAP_FLOOR_SECONDS * v1:
    return math.inf
  need = 0.0
  if a_lead < -0.1:
    room = gap1 + vl1 * vl1 / (-2.0 * a_lead) - STOP_GAP
    need = v1 * v1 / (2.0 * max(room, 0.1))
  if v1 > vl1:
    room = gap1 - (GAP_FLOOR + GAP_FLOOR_SECONDS * vl1)
    need = max(need, (v1 - vl1) ** 2 / (2.0 * max(room, 0.1)))
  return need


def hard_stop_clear(gap: float, v_ego: float, v_lead: float) -> bool:
  """Room to stop if the lead brakes hard right now while we are coasting."""
  ego = v_ego * REACTION_SECONDS + v_ego * v_ego / (2.0 * HARD_DECEL)
  lead = v_lead * v_lead / (2.0 * HARD_DECEL)
  return gap + lead - ego >= HARD_MARGIN


class TrafficCoast:
  def __init__(self, dt: float = 0.05):
    self.dt = dt
    self.weight = 0.0

  def reset(self) -> None:
    self.weight = 0.0

  def _target_weight(self, leads, v_ego: float) -> float:
    need = 0.0
    found = False
    for present, gap, v_lead, a_lead in leads:
      if not present or not all(math.isfinite(x) for x in (gap, v_lead, a_lead)) or gap > MAX_LEAD_DISTANCE:
        continue
      found = True
      if not hard_stop_clear(gap, v_ego, v_lead):
        return 0.0
      need = max(need, required_decel(gap, v_ego, v_lead, a_lead))
    if not found:
      return 0.0
    return min(max((COMFORT_DECEL - need) / (COMFORT_DECEL - EASY_DECEL), 0.0), 1.0)

  def update(self, target: float, *, active: bool, leads, v_ego: float, mpc_target: float, model_target: float | None, cruise_target: float) -> float:
    goal = 0.0
    if (active and 0.0 < v_ego <= MAX_SPEED and target >= LIFT_LIMIT and
        (model_target is None or model_target >= mpc_target - MODEL_AGREEMENT)):
      goal = self._target_weight(leads, v_ego)
    if goal > self.weight:
      self.weight = min(goal, self.weight + FADE_IN_RATE * self.dt)
    else:
      self.weight = max(goal, self.weight - FADE_OUT_RATE * self.dt)
    if self.weight <= 0.0 or target >= COAST_ACCEL:
      return target
    floor = min(COAST_ACCEL, cruise_target)
    return max(target, target + self.weight * (floor - target))
