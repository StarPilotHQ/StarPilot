"""Source-bound turn forecasts distinguish slowing intersections from lane changes."""
import math

from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.starpilot.lateral.auto_lane_change import boottime_ns
from openpilot.starpilot.lateral.model_turn_assist import CURVATURE_HOLD_CONFIRM_MIN, _plan_dual_probe, _plan_positions_are_finite, get_plan_reach

MAX_AGE_NS = 150_000_000
CONFIRM_NS = 100_000_000
MAX_SPEED_MPS = 14.
FORECAST_TURN_PROB = .5
SLOWING_SPEED = 14.
SLOWING_ACCEL = -.5


def slowing_signal(cs) -> bool:
  """Slowing at city speed with the signal on reads as a turn or a turn lane."""
  try:
    return bool(0 <= cs.vEgo < SLOWING_SPEED and (cs.brakePressed or cs.aEgo < SLOWING_ACCEL))
  except (AttributeError, TypeError):
    return False


def forecast_turn(model, direction: int) -> bool:
  """The model expects to turn toward the signalled side, so the signal is not asking for a lane."""
  try:
    prediction = tuple(model.meta.desirePrediction)
    if direction not in (-1, 1) or len(prediction) != 32 or not all(math.isfinite(x) and 0 <= x <= 1 for x in prediction):
      return False
    turn = int(log.Desire.turnLeft if direction == -1 else log.Desire.turnRight)
    return any(prediction[offset + turn] >= FORECAST_TURN_PROB for offset in range(0, 32, 8))
  except (AttributeError, TypeError, ValueError, OverflowError):
    return False


def rolling_path_speed(model, direction: int) -> float:
  # Check the predicted path independently of the turn probabilities.
  try:
    speed = model.velocity.x
    if (len(speed) == 33 and all(math.isfinite(v) and v > .5 for v in speed) and
        len(model.position.x) == 33 and _plan_positions_are_finite(model) and get_plan_reach(model) >= 7. and
        direction * model.position.y[-1] >= 1. and direction * _plan_dual_probe(model, 4., 7.) > CURVATURE_HOLD_CONFIRM_MIN):
      return speed[-1]
  except (AttributeError, IndexError, TypeError, ValueError):
    pass
  return 0.


def rolling_approach(car, model, side: int) -> bool:
  # A widening unmarked approach can corroborate a forecast, never create one.
  if not (3. <= car.vEgo < 20 * CV.MPH_TO_MS and car.aEgo <= SLOWING_ACCEL and
          not (car.steeringPressed or car.steeringDisengage or car.brakePressed)):
    return False
  if len(model.roadEdges) != 2 or len(model.laneLineProbs) != 4:
    return False
  edge = model.roadEdges[int(side > 0)].y
  lines = (0, 1) if side < 0 else (2, 3)
  return (all(0 <= model.laneLineProbs[i] < .2 for i in lines) and
          len(edge) == 33 and 0. < side * edge[0] < side * edge[10] < side * edge[14] < math.inf and
          side * (edge[14] - edge[0]) >= 1. and
          len(model.velocity.x) == 33 and all(math.isfinite(v) and v > 3. for v in model.velocity.x) and
          len(model.position.x) == 33 and _plan_positions_are_finite(model) and get_plan_reach(model) >= 7. and
          side * model.position.y[-1] > 0 and side * _plan_dual_probe(model, 4., 7.) > 0)


class SignalTurnEvidence:
  def __init__(self):
    self.reset()

  def reset(self):
    self.approach_ns = self.approach_frames = 0
    self.key = None
    self.since_ns = self.model_ns = self.eof_ns = 0
    self.ready = self.opening = False
    self.path_speed = 0.
    self.bend_since = self.bend_frames = 0
    self.bend_speed = 0.

  @staticmethod
  def context(sm, now_ns):
    try:
      car, control, device, plan = (sm[name] for name in ('carState', 'carControl', 'deviceState', 'longitudinalPlan'))
      drive = device.startedMonoTime
      for name, age in (('carState', 100_000_000), ('carControl', 100_000_000),
                        ('deviceState', 2_000_000_000), ('longitudinalPlan', MAX_AGE_NS)):
        stamp, received = sm.logMonoTime[name], int(sm.recv_time[name] * 1e9)
        if (not sm.valid[name] or not sm.alive[name] or not 0 < drive <= stamp <= now_ns <= stamp + age or
            not drive <= received <= now_ns <= received + age):
          return None
      direction = -1 if car.leftBlinker and not car.rightBlinker else 1 if car.rightBlinker and not car.leftBlinker else 0
      if (not device.started or not control.latActive or not car.canValid or car.canTimeout or car.standstill or
          car.steerFaultTemporary or car.steerFaultPermanent or str(car.gearShifter) != 'drive' or not direction or
          car.leftBlindspot and direction == -1 or car.rightBlindspot and direction == 1 or
          not math.isfinite(car.vEgo) or not .1 < car.vEgo < MAX_SPEED_MPS or
          not math.isfinite(car.aEgo) or (car.vEgo >= 20 * CV.MPH_TO_MS and car.aEgo > -.5) or plan.shouldStop or
          not drive <= plan.modelMonoTime <= sm.logMonoTime['longitudinalPlan']):
        return None
      return int(drive), direction
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
      return None

  def current(self, sm, now_ns, *, now_boot_ns=None, opening=False):
    boot = boottime_ns() if now_boot_ns is None else now_boot_ns
    return bool((self.opening if opening else self.ready) and self.key == self.context(sm, now_ns) and
                0 < self.model_ns <= now_ns <= self.model_ns + MAX_AGE_NS and
                0 < self.eof_ns <= boot <= self.eof_ns + MAX_AGE_NS)

  def current_bend(self, sm, now_ns):
    return (self.bend_speed > 5. and self.bend_frames >= 3 and self.model_ns - self.bend_since >= CONFIRM_NS and
            self.key == self.context(sm, now_ns) and 0 < self.model_ns <= now_ns <= self.model_ns + MAX_AGE_NS and
            0 < self.eof_ns <= boottime_ns() <= self.eof_ns + MAX_AGE_NS)

  def observe(self, sm, model, *, model_ns, now_ns, now_boot_ns, valid, enabled, clock_skew_ns=0, lane_change_state=None):
    key = self.context(sm, now_ns) if enabled else None
    try:
      if (key is None or not valid or not 0 <= clock_skew_ns <= 1_000_000 or
          not 0 < model_ns <= now_ns <= model_ns + MAX_AGE_NS or
          not 0 < model.timestampEof <= now_boot_ns <= model.timestampEof + MAX_AGE_NS or model.action.shouldStop):
        self.reset()
        return False
      prediction = tuple(model.meta.desirePrediction)
      if len(prediction) != 32 or not all(math.isfinite(x) and 0 <= x <= 1 for x in prediction):
        self.reset()
        return False
      direction = int(log.Desire.turnLeft if key[1] == -1 else log.Desire.turnRight)
      opposite = int(log.Desire.turnRight if key[1] == -1 else log.Desire.turnLeft)
      for offset in range(0, 32, 8):
        if abs(sum(prediction[offset:offset + 8]) - 1.) > .01:
          self.reset()
          return False
      # Forecasts, rather than desireState, avoid reusing an injected desire as evidence.
      if any(prediction[offset + int(log.Desire.laneChangeLeft)] + prediction[offset + int(log.Desire.laneChangeRight)] > .2
             for offset in (0, 8, 16)):
        self.reset()
        return False
      state = model.meta.laneChangeState if lane_change_state is None else lane_change_state
      ongoing = state in (log.LaneChangeState.laneChangeStarting, log.LaneChangeState.laneChangeFinishing)
      if ongoing and not self.ready:
        self.reset()
        return False
      if key != self.key or model_ns < self.model_ns or model_ns > self.model_ns + MAX_AGE_NS:
        self.reset()
        self.key, self.since_ns = key, model_ns
      if model_ns > self.model_ns:
        if model_ns - self.model_ns > CONFIRM_NS or model.timestampEof <= self.eof_ns:
          self.bend_since = self.bend_frames = 0
        self.model_ns, self.eof_ns = model_ns, int(model.timestampEof)
        # A driver can choose between plausible branches before the model
        # picks one. Only the stalk hint uses this, never lane-change cancellation.
        car, side = sm['carState'], key[1]
        if (state == log.LaneChangeState.off and 1. < car.vEgo < 3. and car.aEgo > 0. and
            not (car.brakePressed or car.steeringPressed or car.steeringDisengage) and
            model.frameAge <= 1 and
            len(model.roadEdges) == 2 and len(model.laneLineProbs) == 4 and
            all(0 <= model.laneLineProbs[i] < .2 for i in ((0, 1) if side < 0 else (2, 3)))):
          self.bend_speed = rolling_path_speed(model, side)
          preferred = self.bend_speed > 5. and all(prediction[i + direction] > max(.33, prediction[i + opposite]) for i in (0, 8, 16))
          # At a fork the driver can choose either plausible exit. Require both
          # openings and agreement from the near and far path on the chosen side.
          other = model.roadEdges[int(side < 0)].y
          split = (self.bend_speed > 3. and len(other) == 33 and 0. < -side * other[0] < -side * other[8] < -side * other[10] < math.inf and
                   all(0 <= prob < .2 for prob in model.laneLineProbs) and _plan_dual_probe(model, 1.5, 3.) * side > 0. and
                   all(.2 < prediction[i + direction] < .6 and .2 < prediction[i + opposite] < .6 and
                       prediction[i + direction] + prediction[i + opposite] >= 2. / 3. for i in (0, 8, 16)))
          edge = model.roadEdges[int(side > 0)].y
          bend = ((preferred or split) and len(edge) == 33 and 0. < side * edge[0] < side * edge[8] < side * edge[10] < math.inf and
                  side * (edge[8] - edge[0]) >= .5)
        else:
          bend = False
        self.bend_since = (self.bend_since or model_ns) if bend else 0
        self.bend_frames = self.bend_frames + 1 if bend else 0
        if any(prediction[offset + opposite] > .2 for offset in (0, 8, 16)):
          self.since_ns = self.approach_ns = self.approach_frames = 0
          self.ready = self.opening = False
          self.path_speed = 0.
          return False
        strong = min(prediction[direction], prediction[8 + direction], prediction[16 + direction]) >= .6
        # Only corroborate the driver's side-turn hint. Cancelling a lane
        # change still requires the sustained forecast below.
        self.opening = False
        if (strong and state == log.LaneChangeState.off and 3. <= car.vEgo < 20 * CV.MPH_TO_MS and car.aEgo <= SLOWING_ACCEL and
            len(model.meta.desireState) == 8 and 0. <= model.meta.desireState[direction] < FORECAST_TURN_PROB and
            len(model.roadEdges) == 2 and len(model.laneLineProbs) == 4 and len(model.velocity.x) == 33):
          side = key[1]
          edge = model.roadEdges[int(side > 0)].y
          lines = (0, 1) if side < 0 else (2, 3)
          self.opening = (len(edge) == 33 and 0. < side * edge[0] < side * edge[8] < side * edge[12] < math.inf and
                          side * (edge[8] - edge[0]) >= .5 and all(0 <= model.laneLineProbs[i] < .2 for i in lines) and
                          all(math.isfinite(v) and v > 0. for v in model.velocity.x) and model.velocity.x[-1] > 3.)
        if not strong:
          self.since_ns = 0
        elif not self.since_ns:
          self.since_ns = model_ns
        self.ready = strong and model_ns - self.since_ns >= CONFIRM_NS
        if (not self.ready and state == log.LaneChangeState.off and prediction[direction] >= .6 and
            min(prediction[8 + direction], prediction[16 + direction]) > FORECAST_TURN_PROB and
            rolling_approach(sm['carState'], model, key[1])):
          self.approach_ns = self.approach_ns or model_ns
          self.approach_frames += 1
          self.ready = strong and self.approach_frames >= 3 and model_ns - self.approach_ns >= CONFIRM_NS
        else:
          self.approach_ns = self.approach_frames = 0
        rolling = self.ready and state == log.LaneChangeState.off and 1. < sm['carState'].vEgo < 3.
        self.path_speed = rolling_path_speed(model, key[1]) if rolling else 0.
      # A low-speed forecast can support a turn hint without overriding a pending lane change.
      return sm['carState'].aEgo <= -.5 and self.current(sm, now_ns, now_boot_ns=now_boot_ns)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, OverflowError):
      self.reset()
      return False
