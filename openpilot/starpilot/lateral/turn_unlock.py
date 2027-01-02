"""Private turn-assist admission state; speed never commands steering."""
import math

from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_CTRL
from openpilot.starpilot.lateral.model_turn_assist import (
  CURVATURE_HOLD_CONFIRM_MIN, CURVATURE_HOLD_HARD_SPEED, CURVATURE_HOLD_RELEASE_SPEED, CURVATURE_HOLD_SWEPT_EXIT,
  TURN_LEAD_MODEL_OPPOSE, _plan_circle_curvature, _plan_dual_probe, _plan_positions_are_finite, get_plan_reach,
)
from openpilot.starpilot.lateral.signal_turn import rolling_path_speed

CRAWL_SPEED = 2 * CV.MPH_TO_MS


class TurnUnlock:
  def __init__(self):
    self.reset()

  def reset(self):
    self.direction = 0
    self.unlocked = False
    self.rolling_turn = False
    self.rolling_used = False
    self.coasting = False
    self.last_frame = None
    self.confirmations = 0
    self.driver_initiated = False
    self.ended = False
    self.swept = 0.0
    self.slow_turn = False
    self.measured_turn = False
    self.resume_demand = 0.
    self.resume_frame = None
    self.resume_count = 0
    self.initiating = False
    self.departure = False
    self.departure_demand = 0.

  def sample(self, cs, *, valid, driver_confirmed=False, lateral_active=True, curvature=0.0, ended=False):
    self.measured_turn = False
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
    if not lateral_active or cs.vEgo >= CURVATURE_HOLD_RELEASE_SPEED:
      self.slow_turn = False
    elif cs.vEgo <= CURVATURE_HOLD_HARD_SPEED:
      self.slow_turn = True
    if (self.unlocked or self.rolling_turn) and math.isfinite(curvature):
      self.swept += max(cs.vEgo * curvature * direction, 0.0) * DT_CTRL
      if self.swept > CURVATURE_HOLD_SWEPT_EXIT and abs(curvature) < CURVATURE_HOLD_CONFIRM_MIN:
        self.ended = True
        self.unlocked = self.driver_initiated = False
        return False
    # A rolling turn needs measured steering into the signal. Speed alone only arms a crawl.
    self.measured_turn = (lateral_active and 1.5 < cs.vEgo < CURVATURE_HOLD_RELEASE_SPEED and
                          math.isfinite(curvature) and curvature * direction > CURVATURE_HOLD_CONFIRM_MIN)
    self.rolling_turn = bool(not self.unlocked and self.measured_turn and (not self.rolling_used or self.departure_demand > 0.))
    if self.rolling_turn:
      self.departure = True
    elif cs.vEgo <= CRAWL_SPEED:
      self.rolling_used = False
      self.departure_demand = 0.
      self.unlocked = True
      self.departure = lateral_active
    elif not self.unlocked or not lateral_active or cs.vEgo >= 3.:
      self.confirmations = 0
      self.departure = False
      self.departure_demand = 0.
    if not lateral_active:
      self.driver_initiated = False
    elif driver_confirmed:
      self.driver_initiated = True
    return self.unlocked or self.rolling_turn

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
    rolling = self.rolling_turn
    confirmations = self.confirmations
    self.confirmations = 0
    limit = CURVATURE_HOLD_RELEASE_SPEED if rolling else 3.
    if prior or (not admitted and cs.vEgo > CRAWL_SPEED):
      self.departure = False
    if (not admitted or not eligible or not direction or cs.standstill or cs.steeringDisengage or
        not 1.5 < cs.vEgo < limit or not math.isfinite(cs.aEgo) or cs.aEgo <= -.02 or
        model.meta.laneChangeState != log.LaneChangeState.off or not 0. < demand < .017 or
        (not rolling and not prior and demand >= CURVATURE_HOLD_CONFIRM_MIN) or
        not _plan_positions_are_finite(model) or get_plan_reach(model) < (7. if rolling else 3.)):
      return requested

    confidence = self.turn_confidence(model)
    support = (_plan_dual_probe(model, 4., 7.) if rolling else _plan_dual_probe(model, 1.5, 3.)) * direction
    # A tightening turn can start shallow at four meters. Require a strong forecast and a tighter far arc.
    tightening = (rolling and confidence >= (1.8 if prior else 2.4) and .012 <= support < .03 and support >= 2. * demand and
                  _plan_circle_curvature(model.position.x, model.position.y, 7.) * direction >= .07)
    if cs.aEgo <= 0. and not (prior and tightening and not self.coasting):
      return requested
    if rolling and demand < CURVATURE_HOLD_CONFIRM_MIN and not (prior and tightening):
      return requested
    if confidence < 1.5 or not math.isfinite(support) or (support < .03 and not tightening) or support <= demand:
      return requested

    if rolling:
      # Only start while the request has room for the bounded ramp.
      if not prior and (demand > .011 or confidence < 2.4 or cs.aEgo < .2):
        return requested
      # Count distinct model frames, not repeated controls ticks.
      self.confirmations = confirmations + int(model.frameId != self.last_frame)
      self.last_frame = model.frameId
      if self.confirmations < 3:
        return requested
      self.rolling_used = True

    self.departure = True
    self.coasting = cs.aEgo <= 0.
    self.departure_demand = self.ramp(demand, prior, support, limit - cs.vEgo, .017)
    if self.coasting:
      self.departure_demand = max(demand, min(prior, self.departure_demand))
    return direction * self.departure_demand

  def turn_confidence(self, model):
    direction = self.direction
    # Check the forecast rather than the injected turn desire.
    forecast = tuple(model.meta.desirePrediction)
    if len(forecast) != 32 or not all(0. <= p <= 1. for p in forecast):
      return 0.
    turn, opposite = (log.Desire.turnRight, log.Desire.turnLeft) if direction > 0 else (log.Desire.turnLeft, log.Desire.turnRight)
    confidence = 0.
    for start in (0, 8, 16):
      frame = forecast[start:start + 8]
      if (abs(sum(frame) - 1.) > .01 or frame[turn] < .4 or frame[opposite] > .2 or
          frame[log.Desire.laneChangeLeft] + frame[log.Desire.laneChangeRight] > .2):
        return 0.
      confidence += frame[turn]
    return confidence

  def resume_curvature(self, cs, model, requested, *, admitted):
    # Remember the slowdown, never a steering angle or a previous path.
    prior, count = self.resume_demand, self.resume_count
    self.resume_demand = self.resume_count = 0
    continuing, self.initiating = self.initiating, False
    demand = requested * self.direction
    # A rolling approach can miss the crawl latch. Start only on a matching
    # model request, then use the same neutral band as the turn lead.
    onset = (self.slow_turn and not self.unlocked and not self.driver_initiated and
             1.5 < cs.vEgo < 3. and -TURN_LEAD_MODEL_OPPOSE < demand < .017 and (demand > 0. or continuing and prior > 0.))
    if (not admitted or not (self.slow_turn or self.measured_turn) or self.ended or cs.standstill or cs.steeringDisengage or
        not .5 < cs.vEgo < CURVATURE_HOLD_RELEASE_SPEED or not math.isfinite(cs.aEgo) or cs.aEgo <= 0. or
        model.meta.laneChangeState != log.LaneChangeState.off or not (onset or .017 <= demand < .06) or
        not _plan_positions_are_finite(model) or get_plan_reach(model) < 7.):
      return requested
    support = _plan_dual_probe(model, 4., 7.) * self.direction
    confidence = self.turn_confidence(model)
    paused = self.slow_turn and support >= .07 and confidence >= 1.8
    rolling = self.measured_turn and support >= max(.05, 2. * demand) and confidence >= 2.4
    if onset:
      turn = log.Desire.turnRight if self.direction > 0 else log.Desire.turnLeft
      state = getattr(model.meta, "desireState", ())
      if (len(state) != 8 or not .9 <= state[turn] <= 1. or confidence < 1.8 or cs.steeringPressed or cs.brakePressed or
          model.action.shouldStop or model.frameAge > 1 or rolling_path_speed(model, self.direction) <= 3.):
        return requested
      support = min(support, _plan_dual_probe(model, 1.5, 3.) * self.direction)
      if not math.isfinite(support) or support < .006 or support <= demand:
        return requested
      self.initiating = True
    elif not math.isfinite(support) or support <= demand or not (paused or rolling):
      return requested
    if continuing != onset or (onset and model.frameId not in (self.resume_frame, (self.resume_frame or 0) + 1)):
      count = prior = 0
    self.resume_count = count + int(model.frameId != self.resume_frame)
    self.resume_frame = model.frameId
    if self.resume_count < 3:
      return requested

    if onset:
      # Bound the correction by both arcs, the existing ramp and the low-speed handoff.
      cap = .006 * min(1., (3. - cs.vEgo) * 2.)
      self.resume_demand = max(demand, min((prior or demand) + .025 * DT_CTRL, support * .5, demand + cap))
      return self.direction * self.resume_demand
    self.resume_demand = self.ramp(demand, prior, support, CURVATURE_HOLD_RELEASE_SPEED - cs.vEgo, .06)
    return self.direction * self.resume_demand

  @staticmethod
  def ramp(demand, prior, support, speed_margin, ceiling):
    # Ramp the combined request so each model update takes over the extra curvature as it catches up.
    ramp = (prior or demand) + .025 * DT_CTRL
    cap = .006 * min(1., speed_margin * 2.)
    extra = max(0., min(cap, demand, (support - demand) * .5, min(ceiling, ramp) - demand))
    return demand + extra
