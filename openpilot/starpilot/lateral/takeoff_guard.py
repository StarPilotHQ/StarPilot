"""Stop the wheel from twitching while pulling away straight from a stop.

The model turns lateral-acceleration noise into curvature by dividing by speed squared,
so a small wobble becomes a large steering request at crawl speed.
"""
import math

from openpilot.starpilot.lateral.model_turn_assist import _plan_circle_curvature, _plan_positions_are_finite, get_plan_reach

SUPPORTED = ("FORD_F_150_LIGHTNING_MK1",)

ARM_SPEED = 0.3  # m/s
FULL_SPEED = 5.0  # m/s
OFF_SPEED = 7.0  # m/s
NEAR_M = 7.0
MID_M = 12.0
FAR_M = 20.0
PLAN_RATIO = 1.5
FLOOR = 0.0005  # 1/m
# near-path curvature where a real bend starts to release the guard, and ends it until the next stop
BEND = (0.006, 0.014)  # 1/m


def _fade(x: float, lo: float, hi: float) -> float:
  return min(max((hi - x) / (hi - lo), 0.0), 1.0)


class TakeoffGuard:
  def __init__(self, CP):
    self.supported = str(CP.carFingerprint) in SUPPORTED
    self.armed = False
    self._model = None
    self._plan: tuple[float, float] | None = None

  def _read_plan(self, model) -> tuple[float, float] | None:
    if model is not self._model:
      self._model = model
      self._plan = None
      if _plan_positions_are_finite(model) and get_plan_reach(model) >= FAR_M:
        near, mid, far = (_plan_circle_curvature(model.position.x, model.position.y, d) for d in (NEAR_M, MID_M, FAR_M))
        agreed = math.copysign(min(abs(mid), abs(far)), far) if mid * far > 0.0 else 0.0
        self._plan = (near, agreed)
    return self._plan

  def update(self, model, curvature: float, v_ego: float, *, active: bool, standstill: bool, blinker: bool, steering_pressed: bool) -> float:
    if not self.supported or not math.isfinite(v_ego) or not math.isfinite(curvature):
      self.armed = False
      return curvature
    if standstill or abs(v_ego) <= ARM_SPEED:
      self.armed = True
    if blinker or v_ego >= OFF_SPEED:
      self.armed = False
    if not (self.armed and active) or steering_pressed:
      return curvature
    plan = self._read_plan(model)
    if plan is None:
      return curvature
    near, agreed = plan
    if abs(near) >= BEND[1]:
      self.armed = False
      return curvature
    low = min(0.0, PLAN_RATIO * agreed) - FLOOR
    high = max(0.0, PLAN_RATIO * agreed) + FLOOR
    weight = _fade(v_ego, FULL_SPEED, OFF_SPEED) * _fade(abs(near), *BEND)
    return curvature + (min(max(curvature, low), high) - curvature) * weight
