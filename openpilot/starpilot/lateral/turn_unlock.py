"""Private turn-assist admission state; speed never commands steering."""
import math

from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_CTRL
from openpilot.starpilot.lateral.model_turn_assist import (
  CURVATURE_HOLD_CONFIRM_MIN, CURVATURE_HOLD_SWEPT_EXIT, _plan_dual_probe, _plan_positions_are_finite, get_plan_reach,
)

UNLOCK_SPEED = 2 * CV.MPH_TO_MS


class TurnUnlock:
  def __init__(self):
    self.reset()

  def reset(self):
    self.direction = 0
    self.unlocked = False
    self.driver_initiated = False
    self.ended = False
    self.swept = 0.0
    self.departure = False
    self.departure_demand = 0.

  def sample(self, cs, *, valid, driver_confirmed=False, lateral_active=True, curvature=0.0, ended=False):
    direction = int(cs.rightBlinker) - int(cs.leftBlinker)
    if direction != self.direction or direction == 0:
      self.reset()
      self.direction = direction
    if direction == 0:
      return False
    if ended:
      self.ended = True
      self.unlocked = self.driver_initiated = False
    if not valid or self.ended or not math.isfinite(cs.vEgo) or cs.vEgo < 0:
      return False
    if self.unlocked and math.isfinite(curvature):
      self.swept += max(cs.vEgo * curvature * direction, 0.0) * DT_CTRL
      if self.swept > CURVATURE_HOLD_SWEPT_EXIT and abs(curvature) < CURVATURE_HOLD_CONFIRM_MIN:
        self.ended = True
        self.unlocked = self.driver_initiated = False
        return False
    if cs.vEgo <= UNLOCK_SPEED:
      self.departure_demand = 0.
      self.unlocked = True
      self.departure = lateral_active
    elif not lateral_active or cs.vEgo >= 3.:
      self.departure = False
      self.departure_demand = 0.
    if not lateral_active:
      self.driver_initiated = False
    elif driver_confirmed:
      self.driver_initiated = True
    return self.unlocked

  def permits(self, *, unlocked, automatic, lateral_ready, stopping, driver_braking, blindspot):
    return bool(unlocked and lateral_ready and (self.driver_initiated or automatic) and
                not stopping and not driver_braking and not blindspot)

  def departure_curvature(self, cs, model, requested, *, admitted):
    direction = self.direction
    demand = requested * direction
    prior = self.departure_demand
    self.departure_demand = 0.
    # A broken sequence must return to a crawl before it can build again.
    eligible = self.departure
    if prior or (not admitted and cs.vEgo > UNLOCK_SPEED):
      self.departure = False
    if (not admitted or not eligible or not direction or cs.standstill or cs.steeringDisengage or
        not 1.5 < cs.vEgo < 3. or not math.isfinite(cs.aEgo) or cs.aEgo <= 0. or
        model.meta.laneChangeState != log.LaneChangeState.off or not 0. < demand < .017 or
        (not prior and demand >= CURVATURE_HOLD_CONFIRM_MIN) or
        not _plan_positions_are_finite(model) or get_plan_reach(model) < 3.):
      return requested

    # Check the forecast rather than the injected turn desire.
    forecast = tuple(model.meta.desirePrediction)
    if len(forecast) != 32 or not all(0. <= p <= 1. for p in forecast):
      return requested
    turn, opposite = (log.Desire.turnRight, log.Desire.turnLeft) if direction > 0 else (log.Desire.turnLeft, log.Desire.turnRight)
    confidence = 0.
    for start in (0, 8, 16):
      frame = forecast[start:start + 8]
      if (abs(sum(frame) - 1.) > .01 or frame[turn] < .4 or frame[opposite] > .2 or
          frame[log.Desire.laneChangeLeft] + frame[log.Desire.laneChangeRight] > .2):
        return requested
      confidence += frame[turn]
    support = _plan_dual_probe(model, 1.5, 3.) * direction
    if confidence < 1.5 or not math.isfinite(support) or support < .03 or support <= demand:
      return requested

    # Ramp the combined request so each model update takes over the extra curvature as it catches up.
    ramp = (prior or demand) + .025 * DT_CTRL
    cap = .006 * min(1., (3. - cs.vEgo) * 2.)
    extra = max(0., min(cap, demand, (support - demand) * .5, min(.017, ramp) - demand))
    self.departure = True
    self.departure_demand = demand + extra
    return direction * self.departure_demand
