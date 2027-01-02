"""Route advice admitted through existing lateral and longitudinal owners."""

import math

from openpilot.cereal import log
from openpilot.common.constants import CV

from openpilot.starpilot.navigation.wire import (PHONE_CONTROL_AGE_NS, PHONE_PASSED_SLACK_M, is_phone_navigation, maneuver_kind,
                                                navigation_state)
from openpilot.starpilot.navigation.slowdown import DEFAULT_SLOWDOWN_PERCENT, valid_slowdown_percent
from openpilot.starpilot.lateral.model_turn_assist import STOP_GUARD_DIST, STOP_HOLD_MAX_SPEED, STOP_HOLD_MIN_DECEL, stopping_distance
from openpilot.starpilot.lateral.signal_turn import SignalTurnEvidence

SERVICE = 'starpilotNavigation'
MAX_AGE_NS = 2_500_000_000
NAVIGATION_BRAKE_MAGNITUDE = 1.0
# A turn announced late, or reached too fast, may brake harder than a planned approach to still make the turn speed.
NAVIGATION_CATCH_UP_BRAKE_MAGNITUDE = 1.5
TARGET_MPH = {'uturn': 5., 'sharpLeft': 10., 'sharpRight': 10., 'left': 14., 'right': 14.}
# A model that is being fed the route slows for the turn itself; these only catch a turn it missed.
MODEL_GUIDED_MPH = TARGET_MPH | {'sharpLeft': 14., 'sharpRight': 14., 'left': 20., 'right': 20.}
TURN_LATERAL_ACCEL = {'HYUNDAI_IONIQ_5_PE': 2.}
LEFT, RIGHT = ('left', 'sharpLeft'), ('right', 'sharpRight')
BRANCHES = ('fork', 'off ramp', 'on ramp', 'ramp', 'exit')
KEEP_DISTANCE_M = 300.
HIGHWAY_SPEED = 20.
STOP_LEFT_MPS = 3.  # faster than this after a stop, a new stop request is a new approach
ARRIVE_MPH = 10.
ARRIVE_BRAKE = .8
TURN_KINDS = ('turn', 'end of road')
OVERRIDE_ARM_NS = 1_000_000_000
STEER_OVERRIDE_NS = 300_000_000
ARM_ANGLE_DEG = 30.
TURN_OVERRIDE_RANGE_M = 250.
ROUTE_SIGNAL_RANGE_M = 150.
ROUNDABOUT_AUTO_MPH = 18.
NO_SPEEDUP_RANGE_M = 100.
LANE_OVERRIDE_RANGE_M = 1500.
LANE_CUE_HOLD_NS = 2_000_000_000
_corolla_cache: tuple = (None, False)
_capable_cache: tuple = (None, False)


def oncoming_side(rhd: bool) -> int:
  """The side with oncoming traffic: left where traffic keeps right."""
  return 1 if rhd else -1


def route_capable(cp) -> bool:
  """Automatic route driving, route lane prompts and route chimes need a car openpilot steers."""
  global _capable_cache
  if _capable_cache[0] is not cp:
    from openpilot.starpilot.lateral.auto_lane_change import steering_capable
    _capable_cache = (cp, steering_capable(cp))
  return _capable_cache[1]


def corolla_routing(cp) -> bool:
  """Values measured on the Corolla TSS2 steering rack apply to that car only."""
  global _corolla_cache
  if _corolla_cache[0] is not cp:
    from openpilot.starpilot.longitudinal.toyota_output_policy import corolla_eligible
    _corolla_cache = (cp, cp is not None and corolla_eligible(cp))
  return _corolla_cache[1]


def navigation_idle(sm, now_ns: int) -> bool:
  # A route losing guidance must not be mistaken for an explicit idle state.
  try:
    nav = navigation_state(sm[SERVICE])
    stamp = sm.logMonoTime[SERVICE]
    return (sm.valid[SERVICE] and sm.alive[SERVICE] and nav is not None and
            not nav.controlValid and (nav.status in ('noDestination', 'disabled') or
              (nav.status == 'waitingForLocation' and nav.enabled and nav.source == 'savedPreview' and
               nav.sessionId and nav.revision and not nav.locationMonoTime and not nav.observationMonoTime and
               not nav.instruction.maneuverType and not nav.instruction.maneuverModifier and
               not sm['carState'].steeringPressed and not sm['carState'].steeringDisengage and
               abs(sm['carState'].steeringAngleDeg) < ARM_ANGLE_DEG)) and
            0 < sm['deviceState'].startedMonoTime == nav.startedMonoTime <= nav.frameMonoTime <= stamp <= now_ns <= nav.frameMonoTime + MAX_AGE_NS)
  except (KeyError, AttributeError, TypeError):
    return False


def current_instruction(sm, now_ns: int):
  try:
    nav, device = navigation_state(sm[SERVICE]), sm['deviceState']
    stamp = sm.logMonoTime[SERVICE]
    device_stamp = sm.logMonoTime['deviceState']
    if (not sm.valid[SERVICE] or not sm.alive[SERVICE] or not nav.enabled or not nav.controlValid or
        nav.status != 'guiding' or not nav.sessionId or not nav.revision or
        not 0 < nav.frameMonoTime <= stamp <= now_ns <= nav.frameMonoTime + MAX_AGE_NS or
        not sm.valid['deviceState'] or not sm.alive['deviceState'] or not device.started or
        not 0 < device.startedMonoTime == nav.startedMonoTime <= device_stamp <= now_ns <= device_stamp + 2_000_000_000 or
        not nav.startedMonoTime <= nav.locationMonoTime <= now_ns <= nav.locationMonoTime +
            (PHONE_CONTROL_AGE_NS if is_phone_navigation(nav) else MAX_AGE_NS)):
      return None
    for service in ('carState', 'carControl'):
      source = sm.logMonoTime[service]
      if not sm.valid[service] or not sm.alive[service] or not nav.startedMonoTime <= source <= now_ns <= source + 100_000_000:
        return None
    cs = sm['carState']
    if not cs.canValid or cs.canTimeout or str(cs.gearShifter) != 'drive':
      return None
    return nav
  except (KeyError, AttributeError, TypeError):
    return None


def instruction_distance(nav, instruction, v_ego: float, now_ns: int, *, advance: bool = False) -> float:
  # Phone guidance advances from its fix; asked to, routed guidance advances from its publish (about 1 Hz).
  distance = instruction.distanceMeters
  phone = is_phone_navigation(nav)
  if (phone or advance) and math.isfinite(distance) and math.isfinite(v_ego):
    driven = max(0., v_ego) * max(0., now_ns - (nav.locationMonoTime if phone else nav.frameMonoTime)) * 1e-9
    # Well past the reported turn with no newer notification: the guidance no longer applies.
    return math.inf if phone and driven > distance + PHONE_PASSED_SLACK_M else max(0., distance - driven)
  return distance


def within_turn_window(speed, distance):
  return math.isfinite(speed) and speed >= 0 and math.isfinite(distance) and 0 <= distance <= min(90., max(35., speed * 6.))


def kind_of(maneuver) -> str:
  return maneuver_kind(maneuver.maneuverType, getattr(maneuver, 'text', ''))


def route_direction(instruction) -> int:
  kind, modifier = kind_of(instruction), instruction.maneuverModifier
  if kind in TURN_KINDS or kind in BRANCHES:
    if modifier in LEFT or (kind in BRANCHES and modifier == 'slightLeft'):
      return -1
    if modifier in RIGHT or (kind in BRANCHES and modifier == 'slightRight'):
      return 1
  return 0


def maneuver_key(nav):
  step = nav.instruction
  # The distance from the junction to the destination is constant throughout a routed step.
  remaining = getattr(step, 'remainingDistanceMeters', 0.)
  endpoint = None
  if not is_phone_navigation(nav) and math.isfinite(remaining) and remaining > 0 and remaining >= step.distanceMeters >= 0:
    endpoint = round(round(remaining - step.distanceMeters, 1) / 10.)
  return (nav.sessionId, nav.startedMonoTime, kind_of(step), route_direction(step), getattr(step, 'text', ''), endpoint)


def turn_side(nav, instruction, cs) -> str:
  """The side the driver is signalling, when it is the instructed one. An arrow-only phone turn is confirmed
  at its junction but carries no side, so there the signal alone chooses it."""
  if kind_of(instruction) != 'turn' or cs.leftBlinker == cs.rightBlinker:
    return ''
  side = 'left' if cs.leftBlinker else 'right'
  modifier = instruction.maneuverModifier
  return side if modifier in (LEFT if cs.leftBlinker else RIGHT) or (not modifier and is_phone_navigation(nav)) else ''


def turn_desire(sm, now_ns: int, current_desire, *, supported: bool):
  if not supported or current_desire != log.Desire.none:
    return current_desire
  nav = current_instruction(sm, now_ns)
  if nav is None:
    return current_desire
  cs, cc, instruction = sm['carState'], sm['carControl'], nav.instruction
  distance = instruction_distance(nav, instruction, cs.vEgo, now_ns, advance=True)
  if (not cc.latActive or cs.standstill or cs.vEgo >= 14 or not within_turn_window(cs.vEgo, distance) or
      kind_of(instruction) != 'turn'):
    return current_desire
  side = turn_side(nav, instruction, cs)
  if side == 'left' and not cs.leftBlindspot:
    return log.Desire.turnLeft
  if side == 'right' and not cs.rightBlindspot:
    return log.Desire.turnRight
  return current_desire


def turn_target(maneuver, min_steer_speed: float, *, auto_drive: bool = False, model_guided: bool = False) -> float | None:
  kind, modifier = kind_of(maneuver), maneuver.maneuverModifier
  turn = kind in TURN_KINDS if auto_drive else kind == 'turn'
  speeds = MODEL_GUIDED_MPH if model_guided and modifier else TARGET_MPH
  target = speeds.get(modifier or 'left') if turn else None
  if modifier == 'uturn' or 'uturn' in kind or 'u-turn' in kind:
    target = 5.
  elif 'roundabout' in kind or 'rotary' in kind:
    target = ROUNDABOUT_AUTO_MPH if auto_drive else 12.
  elif auto_drive and kind == 'arrive':
    target = ARRIVE_MPH
  if target is None:
    return None
  return max(target * CV.MPH_TO_MS, min_steer_speed)


def approach_profile(maneuver) -> tuple[float, float]:
  ordinary = kind_of(maneuver) in TURN_KINDS and maneuver.maneuverModifier in ('left', 'right')
  if kind_of(maneuver) == 'arrive' and maneuver.maneuverModifier != 'uturn':
    return .6, 25.
  return (.75, 20.) if ordinary else (.45, 8.)


def arrive_brake(speed: float, distance: float) -> float:
  """Gentle braking for the destination, and more only when a late notice needs it."""
  return max(ARRIVE_BRAKE, (speed ** 2 - (ARRIVE_MPH * CV.MPH_TO_MS) ** 2) / (2. * max(distance, 1.)))


def route_side_curvature(model, direction: int) -> float | None:
  """Largest planned curvature toward the route side over the next 4 s, held over two model steps."""
  from openpilot.selfdrive.modeld.constants import ModelConstants
  try:
    speeds, rates = list(model.velocity.x), list(model.orientationRate.z)
    if len(speeds) != ModelConstants.IDX_N or len(rates) != ModelConstants.IDX_N:
      return None
    values = []
    for stamp, speed, rate in zip(ModelConstants.T_IDXS, speeds, rates, strict=True):
      if stamp > 4.:
        break
      if not math.isfinite(speed) or not math.isfinite(rate):
        return None
      values.append(max(0., -direction * rate) / max(speed, 2.))
    held = [min(a, b) for a, b in zip(values, values[1:], strict=False)]
    return max(held) if held else None
  except (AttributeError, TypeError, ValueError):
    return None


def turn_speed(maneuver, min_steer_speed: float, slowdown_percent: int = DEFAULT_SLOWDOWN_PERCENT, *,
               traveled: float = 0., distance: float | None = None,
               auto_drive: bool = False, model=None, model_guided: bool = False, torque_hold: bool = False,
               lateral_accel: float | None = None) -> float | None:
  target = turn_target(maneuver, min_steer_speed, auto_drive=auto_drive, model_guided=model_guided)
  distance = maneuver.distanceMeters if distance is None else distance
  if target is None or not math.isfinite(distance) or distance < 0:
    return None
  direction = route_direction(maneuver) if auto_drive and model is not None and kind_of(maneuver) in TURN_KINDS else 0
  if direction:
    from openpilot.starpilot.longitudinal.corolla_turn_speed import MAX_LATERAL_ACCEL, MIN_CURVATURE, holdable_speed
    curvature = route_side_curvature(model, direction)
    if curvature is not None and curvature >= MIN_CURVATURE:
      holdable = holdable_speed(curvature, MAX_LATERAL_ACCEL) if torque_hold else math.sqrt((lateral_accel or MAX_LATERAL_ACCEL) / curvature)
      target = max(min_steer_speed, min(target, holdable))
  approach_decel, settling_distance = approach_profile(maneuver)
  if valid_slowdown_percent(slowdown_percent) and slowdown_percent != DEFAULT_SLOWDOWN_PERCENT:
    # Distance scale is .25 at 0%, 1 at 50%, and 2 at 100%. Keep the
    # existing braking envelope and preserve the turn-speed settling buffer.
    scale = 1.0 + (slowdown_percent - DEFAULT_SLOWDOWN_PERCENT) * (.015 if slowdown_percent < DEFAULT_SLOWDOWN_PERCENT else .02)
    approach_decel = min(approach_decel / scale, NAVIGATION_BRAKE_MAGNITUDE)
  return math.sqrt(target * target + 2 * approach_decel * max(0., distance - traveled - settling_distance))


_declined: list = [None]


def declined(nav, cs, distance: float) -> bool:
  """The driver signalled away from the routed turn near it, so the route stops slowing the car for that turn."""
  step, key = nav.instruction, maneuver_key(nav)
  direction = route_direction(step) if kind_of(step) in TURN_KINDS else 0
  if (direction and cs.leftBlinker != cs.rightBlinker and (cs.rightBlinker if direction < 0 else cs.leftBlinker) and
      math.isfinite(distance) and 0 <= distance <= TURN_OVERRIDE_RANGE_M):
    _declined[0] = key
  return _declined[0] == key


def cruise_ceiling(sm, CP, now_ns: int, cruise_mps: float, *, slowdown_percent: int = DEFAULT_SLOWDOWN_PERCENT,
                   auto_drive: bool = False, model_guided: bool = False) -> float | None:
  auto_drive = auto_drive and route_capable(CP)
  nav = current_instruction(sm, now_ns)
  if nav is None:
    return None
  cs, cc = sm['carState'], sm['carControl']
  if (not CP.openpilotLongitudinalControl or CP.passive or CP.dashcamOnly or not cc.longActive or
      cs.gasPressed or cs.brakePressed or not math.isfinite(cruise_mps) or cruise_mps <= 0):
    return None
  minimum = float(CP.minSteerSpeed)
  if not math.isfinite(minimum) or not math.isfinite(cs.vEgo) or cs.vEgo < 0:
    return None
  phone = is_phone_navigation(nav)
  # Route distance is measured at the last location fix; phone distances advance (and expire) in instruction_distance.
  traveled = 0. if phone else cs.vEgo * ((now_ns - nav.locationMonoTime) / 1e9)
  ceiling = None
  # Only the current instruction can be associated with the near model path.
  model = None
  if auto_drive and within_turn_window(cs.vEgo, instruction_distance(nav, nav.instruction, cs.vEgo, now_ns, advance=True)):
    stamp = sm.logMonoTime.get('modelV2', 0)
    if nav.startedMonoTime <= stamp <= now_ns <= stamp + 150_000_000 and sm.valid.get('modelV2') and sm.alive.get('modelV2'):
      model = sm['modelV2']
  skip = auto_drive and declined(nav, cs, instruction_distance(nav, nav.instruction, cs.vEgo, now_ns, advance=True))
  for instruction, turn_model in ((nav.instruction, model), (nav.nextManeuver, None)):
    if skip and instruction is nav.instruction:
      continue
    distance = instruction_distance(nav, instruction, cs.vEgo, now_ns) if phone else None
    target = turn_speed(instruction, max(minimum, 0.), slowdown_percent, traveled=traveled, distance=distance,
                        auto_drive=auto_drive, model=turn_model, model_guided=model_guided, torque_hold=corolla_routing(CP),
                        lateral_accel=TURN_LATERAL_ACCEL.get(getattr(CP, 'carFingerprint', None)))
    if target is not None and kind_of(instruction) == 'arrive' and instruction.maneuverModifier != 'uturn':
      target = max(target, cs.vEgo - arrive_brake(cs.vEgo, (instruction.distanceMeters if distance is None else distance) - traveled))
    if target is not None and target + .25 < cruise_mps and (ceiling is None or target < ceiling):
      ceiling = target
  hold = approach_hold(nav, cs, now_ns, minimum) if auto_drive and not model_guided and not skip else None
  if hold is not None and hold + .25 < cruise_mps and (ceiling is None or hold < ceiling):
    ceiling = hold
  return ceiling


def approach_hold(nav, cs, now_ns: int, minimum: float) -> float | None:
  """Close to a routed turn the car may slow down but not speed up, except up to the turn speed itself."""
  step = nav.instruction
  if kind_of(step) not in TURN_KINDS or not route_direction(step):
    return None
  distance = instruction_distance(nav, step, cs.vEgo, now_ns, advance=True)
  floor = turn_target(step, max(minimum, 0.), auto_drive=True)
  if floor is None or not math.isfinite(distance) or not 0 <= distance <= NO_SPEEDUP_RANGE_M or not cs.vEgo > floor:
    return None
  return float(cs.vEgo)


def matching_turn_signal(sm, now_ns: int, *, supported: bool) -> bool:
  nav = current_instruction(sm, now_ns) if supported else None
  if nav is None:
    return False
  cs, instruction = sm['carState'], nav.instruction
  distance = instruction_distance(nav, instruction, cs.vEgo, now_ns, advance=True)
  return bool(turn_side(nav, instruction, cs) and within_turn_window(cs.vEgo, distance))


def route_turn_signal(sm, now_ns: int, *, oncoming: int = -1, model_guided: bool = False) -> bool:
  """The driver's signal for the routed turn just ahead is only a turn signal where a lane move on it is unsafe.

  Oncoming side: the lane there may be oncoming. Other side: only inside the turn window, where a lane change would take the
  place of the route turn, and not while a model that has the route map is steering. Elsewhere it asks for the lane.
  """
  nav = current_instruction(sm, now_ns)
  if nav is None:
    return False
  cs, instruction = sm['carState'], nav.instruction
  modifier = str(instruction.maneuverModifier).lower() if kind_of(instruction) in TURN_KINDS else ''
  direction = -1 if 'left' in modifier else (1 if 'right' in modifier else 0)
  signal = -1 if cs.leftBlinker and not cs.rightBlinker else (1 if cs.rightBlinker and not cs.leftBlinker else 0)
  distance = instruction_distance(nav, instruction, cs.vEgo, now_ns, advance=True)
  if not direction or signal != direction or not math.isfinite(distance):
    return False
  if direction == oncoming:
    return 0 <= distance <= ROUTE_SIGNAL_RANGE_M
  return not model_guided and within_turn_window(cs.vEgo, distance)


def in_signal_range(distance: float, v_ego: float) -> bool:
  return bool(math.isfinite(v_ego) and math.isfinite(distance) and
              0 <= distance <= min(250., max(30., 15. + max(0., v_ego) * 12.)))


_lane_seen: list = [None, 0]


def lane_suggestion(nav, instruction, cs, cc, distance, model, now_ns: int = 0) -> int:
  """Display only: the route wants a lane on this side and the driver has not signalled yet."""
  from openpilot.starpilot.lateral.lane_change_preferences import DEFAULT_LANE_WIDTH_M
  from openpilot.starpilot.navigation.lane_change import marked_lane
  direction = route_direction(instruction)
  turn = kind_of(instruction) in TURN_KINDS
  horizon = 1500. if cs.vEgo >= HIGHWAY_SPEED else (250. if turn else KEEP_DISTANCE_M)
  if (not direction or model is None or not cc.latActive or cs.leftBlinker or cs.rightBlinker or
      not cs.vEgo > 20 * CV.MPH_TO_MS or not max(6. * cs.vEgo, 35. if turn else KEEP_DISTANCE_M) < distance <= horizon or
      (cs.leftBlindspot if direction < 0 else cs.rightBlindspot)):
    _lane_seen[0] = None
    return 0
  try:
    marked = marked_lane(model, direction, DEFAULT_LANE_WIDTH_M)
  except (AttributeError, IndexError, TypeError):
    marked = False
  key = (maneuver_key(nav), direction)
  if marked:
    _lane_seen[:] = [key, now_ns]
  return direction if marked or (_lane_seen[0] == key and 0 <= now_ns - _lane_seen[1] <= LANE_CUE_HOLD_NS) else 0


def turn_cue(sm, CP, now_ns: int, *, turn_initiation: bool = True, auto_drive: bool = False, model=None) -> str:
  """Display only: what route advice is doing or waiting for. Model turn support and stop holds are not visible here."""
  auto_drive = auto_drive and route_capable(CP)
  nav = current_instruction(sm, now_ns)
  if nav is None:
    return ''
  try:
    cs, cc, instruction = sm['carState'], sm['carControl'], nav.instruction
    distance = instruction_distance(nav, instruction, cs.vEgo, now_ns, advance=True)
    kind = kind_of(instruction)
    lane = lane_suggestion(nav, instruction, cs, cc, distance, model, now_ns) if auto_drive else 0
    if lane:
      return 'laneLeft' if lane < 0 else 'laneRight'
    # With Automatic Turn Initiation off, a signal starts nothing, so only the slowdown is reported.
    if (((turn_initiation and kind == 'turn') or (auto_drive and kind in TURN_KINDS)) and cc.latActive and not cs.standstill and
        in_signal_range(distance, cs.vEgo)):
      direction = route_direction(instruction) if auto_drive and kind in TURN_KINDS else 0
      if direction and _cue_override.update(maneuver_key(nav), cs, now_ns, direction, True, distance):
        direction = 0
      # The signal cancels itself partway through the turn; nothing is asked of the driver once the wheel is over.
      turning = auto_drive and cs.steeringAngleDeg * -route_direction(instruction) >= ARM_ANGLE_DEG
      if (direction and not turning and not (cs.leftBlinker or cs.rightBlinker) and cs.vEgo < 14 and within_turn_window(cs.vEgo, distance) and
          not (cs.leftBlindspot if direction < 0 else cs.rightBlindspot)):
        return 'autoLeft' if direction < 0 else 'autoRight'
      side = turn_side(nav, instruction, cs)
      if side:
        if cs.leftBlindspot if side == 'left' else cs.rightBlindspot:
          return 'blindspot'
        return 'assist' if turn_desire(sm, now_ns, log.Desire.none, supported=True) != log.Desire.none else 'ready'
      modifier = instruction.maneuverModifier
      if not turning and cs.leftBlinker == cs.rightBlinker and (modifier in LEFT + RIGHT or (not modifier and is_phone_navigation(nav))):
        return 'signalLeft' if modifier in LEFT else 'signalRight' if modifier in RIGHT else 'signal'
    # The planner applies the ceiling only while its own longitudinal control is engaged.
    if (sm['selfdriveState'].enabled and str(sm['controlsState'].longControlState) != 'off' and math.isfinite(cs.vEgo) and
        cruise_ceiling(sm, CP, now_ns, max(0., cs.vEgo) + .25) is not None):
      return 'slowing'
  except (KeyError, AttributeError, TypeError, ValueError):
    pass
  return ''


def opposing_steer(cs, direction: int) -> bool:
  return bool(cs.steeringPressed and not cs.steeringTorque * -direction > 0)


def instant_override(cs, direction: int, turn: bool) -> bool:
  opposite = cs.rightBlinker if direction < 0 else cs.leftBlinker
  return bool(opposite or cs.steeringDisengage or (not turn and cs.brakePressed and cs.vEgo > 0.5))


class RouteOverride:
  """Cancels a route maneuver on a fresh driver override near it. Inputs and wheel angle still held
  from the last maneuver, inputs far before this one, brief steering touches and braking for a turn do
  not count."""

  def __init__(self):
    self.key = None
    self.neutral_since = None
    self.steer_since = None
    self.armed = False
    self.cancelled = False

  def update(self, key, cs, now_ns: int, direction: int, turn: bool, distance: float | None) -> bool:
    if key != self.key:
      self.key, self.neutral_since, self.steer_since, self.armed, self.cancelled = key, None, None, False, False
    instant = instant_override(cs, direction, turn)
    steering = opposing_steer(cs, direction)
    if not self.armed:
      if instant or cs.steeringPressed or not abs(cs.steeringAngleDeg) < ARM_ANGLE_DEG:
        self.neutral_since = None
      elif self.neutral_since is None:
        self.neutral_since = now_ns
      self.armed = self.neutral_since is not None and now_ns - self.neutral_since >= OVERRIDE_ARM_NS
      return self.cancelled
    if not steering:
      self.steer_since = None
    elif self.steer_since is None:
      self.steer_since = now_ns
    held = self.steer_since is not None and now_ns - self.steer_since >= STEER_OVERRIDE_NS
    in_range = distance is None or 0 <= distance <= (TURN_OVERRIDE_RANGE_M if turn else LANE_OVERRIDE_RANGE_M)
    if in_range and (instant or held):
      self.cancelled = True
    return self.cancelled


_cue_override = RouteOverride()


class TurnIntent:
  def __init__(self, params=None, cp=None):
    from openpilot.starpilot.lateral.auto_lane_change import steering_capable
    from openpilot.starpilot.navigation.blind_spot import blind_spot_sensors
    from openpilot.starpilot.lateral.turn_initiation_preferences import TurnInitiationPreference
    self.model_y = bool(cp is not None and cp.brand == 'tesla' and cp.carFingerprint == 'TESLA_MODEL_Y')
    self.departure_sample = None
    self.guidance = TurnInitiationPreference(params) if params is not None else None
    self.steering_capable = steering_capable(cp)
    self.auto_drive = TurnInitiationPreference(params, 'NavAutoDrive') if self.steering_capable and params is not None else None
    self.has_bsm = blind_spot_sensors(cp)
    self.lane_request = 0
    self.approach_direction = 0
    self.approach_turn = False
    self.override = RouteOverride()
    self.route_desire = log.Desire.none
    self.signal_model = SignalTurnEvidence()
    self.signal_hint = None
    self.hint_active = False
    self.automatic_turn_enabled = False
    self.signal_stop_hold = False
    self.signal_stop_completed = False
    self.key = None
    self.stop_hold = False
    self.stop_completed = False

  def select(self, sm, now_ns: int, current_desire, *, supported: bool, model_stop: bool, waiting_for_lane: bool = False,
             stop_ahead: bool = False, side_turn: bool = False):
    try:
      cs = sm['carState']
      signaling = bool(cs.leftBlinker or cs.rightBlinker)
      preferred = self.guidance.sample(now_ns, signaling=signaling,
                                       maneuver_active=current_desire != log.Desire.none) if self.guidance is not None else False
    except (AttributeError, KeyError, TypeError):
      preferred = False
    self.automatic_turn_enabled = bool(preferred and supported and self.steering_capable)
    self.route_desire = log.Desire.none
    self.lane_request = 0
    auto = self.auto_drive is not None and self.auto_drive.sample(now_ns) and supported and self.steering_capable
    departure, self.departure_sample = self.departure_sample, None
    continuing, self.hint_active = self.hint_active, False
    if not (self.automatic_turn_enabled or auto):
      self.key = None
      self.stop_hold = self.signal_stop_hold = self.signal_stop_completed = False
      return current_desire
    nav = current_instruction(sm, now_ns)
    if auto and nav is None:
      cs = sm['carState']
      self.observe_override(cs, now_ns)
      if not self.automatic_turn_enabled or not navigation_idle(sm, now_ns):
        return current_desire
      # Keep the confirmed side-turn hint when Auto Drive has no destination.
      # Require an opening and a matching forecast in the same fresh frame.
      idle = not waiting_for_lane and navigation_state(sm[SERVICE]).status in ('noDestination', 'disabled')
      hint = (side_turn and idle and
              self.signal_model.current(sm, now_ns, opening=True) and
              not (cs.brakePressed or cs.steeringPressed or cs.steeringDisengage) and
              bool(sm['longitudinalPlan'].speeds) and sm['longitudinalPlan'].speeds[-1] >= cs.vEgo)
      stopping = cs.aEgo < -STOP_HOLD_MIN_DECEL and stopping_distance(cs.vEgo, cs.aEgo) < STOP_GUARD_DIST
      return self.signal_desire(sm, now_ns, current_desire, supported=supported, model_stop=model_stop,
                                stop_ahead=stop_ahead or stopping, side_turn=hint, departure=departure, continuing=continuing,
                                allow_bend=idle)
    direction = route_direction(nav.instruction) if auto else 0
    key = (nav.sessionId, nav.startedMonoTime) if nav is not None else None
    if direction:
      key = maneuver_key(nav)
    if key != self.key:
      self.key, self.stop_hold, self.stop_completed = key, False, False
    self.approach_direction = 0
    if direction:
      return self.select_route(sm, nav, direction, now_ns, current_desire, model_stop, stop_ahead)
    if not self.automatic_turn_enabled:
      return current_desire
    if nav is None:
      return self.signal_desire(sm, now_ns, current_desire, supported=supported, model_stop=model_stop, stop_ahead=stop_ahead,
                                side_turn=side_turn, departure=departure, continuing=continuing, allow_bend=not waiting_for_lane)
    if self.held_for_stop(sm, nav, now_ns, model_stop, on_route=False) or stop_ahead:
      return current_desire
    if waiting_for_lane and matching_turn_signal(sm, now_ns, supported=supported):
      return current_desire
    selected = turn_desire(sm, now_ns, current_desire, supported=supported)
    if selected != log.Desire.none:
      return selected
    return self.signal_desire(sm, now_ns, current_desire, supported=supported, model_stop=model_stop, stop_ahead=stop_ahead,
                              side_turn=side_turn, departure=departure, continuing=continuing)

  def held_for_stop(self, sm, nav, now_ns, model_stop, *, on_route):
    cs = sm['carState']
    try:
      stamp, plan = sm.logMonoTime['longitudinalPlan'], sm['longitudinalPlan']
      plan_valid = (sm.valid['longitudinalPlan'] and sm.alive['longitudinalPlan'] and
                    nav.startedMonoTime <= stamp <= now_ns <= stamp + 150_000_000 and
                    nav.startedMonoTime <= plan.modelMonoTime <= stamp)
    except (KeyError, AttributeError, TypeError):
      plan_valid = False
    if on_route and not plan_valid:
      return True
    if cs.standstill:
      self.stop_hold, self.stop_completed = False, True
    elif not on_route and cs.leftBlinker == cs.rightBlinker:
      self.stop_hold = False
    elif model_stop or (plan_valid and plan.shouldStop):
      self.stop_hold = True
    elif self.stop_completed:
      # Pulling away, the stop request lags standstill and flickers; it holds only until it clears.
      self.stop_hold = False
    if self.stop_completed and not self.stop_hold and not cs.standstill and cs.vEgo > STOP_LEFT_MPS:
      self.stop_completed = False
    return self.stop_hold or not plan_valid

  def select_route(self, sm, nav, direction, now_ns, current_desire, model_stop, stop_ahead):
    cs, step = sm['carState'], nav.instruction
    distance = instruction_distance(nav, step, cs.vEgo, now_ns, advance=True)
    turn = kind_of(step) in TURN_KINDS
    horizon = 1500. if cs.vEgo >= HIGHWAY_SPEED else (250. if turn else KEEP_DISTANCE_M)
    self.approach_direction, self.approach_turn = direction, turn
    self.observe_override(cs, now_ns, distance)
    if not (math.isfinite(cs.vEgo) and cs.vEgo >= 0 and step.distanceMeters >= 0 and 0 <= distance <= horizon):
      return current_desire
    if (self.held_for_stop(sm, nav, now_ns, model_stop, on_route=True) or stop_ahead or self.override.cancelled or
        not sm['carControl'].latActive or cs.standstill or cs.vEgo <= 0 or (cs.leftBlindspot if direction < 0 else cs.rightBlindspot)):
      return current_desire
    if distance > max(6. * cs.vEgo, 35. if turn else KEEP_DISTANCE_M):
      self.lane_request = direction
    if current_desire != log.Desire.none:
      return current_desire
    if turn and cs.vEgo < 14 and within_turn_window(cs.vEgo, distance):
      self.route_desire = log.Desire.turnLeft if direction < 0 else log.Desire.turnRight
    elif not turn and 0 < distance <= KEEP_DISTANCE_M and not (cs.rightBlinker if direction < 0 else cs.leftBlinker):
      self.route_desire = log.Desire.keepLeft if direction < 0 else log.Desire.keepRight
    return self.route_desire

  def observe_override(self, cs, now_ns, distance=None):
    if self.approach_direction:
      self.override.update(self.key, cs, now_ns, self.approach_direction, self.approach_turn, distance)

  def signal_desire(self, sm, now_ns, current_desire, *, supported, model_stop, stop_ahead=False, side_turn=False,
                    departure=None, continuing=False, allow_bend=False):
    if self.guidance is None:
      return current_desire
    try:
      cs, cc, device, plan = (sm[name] for name in ('carState', 'carControl', 'deviceState', 'longitudinalPlan'))
      signaling = bool(cs.leftBlinker or cs.rightBlinker)
      if (not supported or not self.steering_capable or not self.automatic_turn_enabled or
          current_desire != log.Desire.none or not cc.latActive or
          not cs.canValid or cs.canTimeout or str(cs.gearShifter) != 'drive' or
          not math.isfinite(cs.vEgo) or (cs.vEgo >= 20 * CV.MPH_TO_MS and cs.steeringPressed) or
          not device.started):
        return current_desire
      for service, age in (('carState', 100_000_000), ('carControl', 100_000_000),
                           ('longitudinalPlan', 150_000_000), ('deviceState', 2_000_000_000)):
        stamp = sm.logMonoTime[service]
        if (not sm.valid[service] or not sm.alive[service] or
            not 0 < device.startedMonoTime <= stamp <= now_ns <= stamp + age):
          return current_desire
      if not device.startedMonoTime <= plan.modelMonoTime <= sm.logMonoTime['longitudinalPlan']:
        return current_desire
      if self.model_y and self.signal_stop_hold and not self.signal_stop_completed and not cs.standstill:
        # A short pedal restart can cross zero without ESP asserting standstill.
        # Requalify only the model hint, never vehicle standstill or motion authority.
        if (cs.leftBlinker != cs.rightBlinker and cs.gasPressed and not cs.brakePressed and
            not (cs.steeringPressed or cs.steeringDisengage or cs.steerFaultTemporary or cs.steerFaultPermanent) and
            not (cs.leftBlindspot if cs.leftBlinker else cs.rightBlindspot)):
          stamp = sm.logMonoTime['carState']
          key = (device.startedMonoTime, cs.leftBlinker)
          if abs(cs.vEgoRaw) <= .1 and abs(cs.vEgo) <= .1:
            self.departure_sample = (key, stamp)
          elif (departure is not None and departure[0] == key and 0 < stamp - departure[1] <= 500_000_000 and
                0. < cs.vEgoRaw < 1.5 and 0. < cs.vEgo < 1.5 and cs.aEgo > 0.):
            if min(cs.vEgoRaw, cs.vEgo) >= .3 and not model_stop and not plan.shouldStop:
              self.signal_stop_hold = False
            else:
              self.departure_sample = departure
      if not signaling or cs.standstill:
        self.signal_hint = None
      if not signaling:
        self.signal_stop_hold = self.signal_stop_completed = False
      elif cs.standstill:
        self.signal_stop_hold = False
        self.signal_stop_completed = True
      elif model_stop or plan.shouldStop:
        self.signal_stop_hold = True
      elif self.signal_stop_completed:
        # A completed stop may release after its final planner sample clears.
        self.signal_stop_hold = self.signal_stop_completed = False
      if self.signal_stop_hold or cs.standstill or cs.vEgo <= 0.1 or cs.leftBlinker == cs.rightBlinker:
        return current_desire
      # A signal alone can make the model steer across a straight road. Check the
      # independent forecast after processing stops, even below lane-change speed.
      forecast = self.signal_model.current(sm, now_ns)
      # The plan can already be slowing to a crawl before shouldStop asserts.
      if not plan.speeds:
        return current_desire
      end_speed = plan.speeds[len(plan.speeds) - 1]
      if not math.isfinite(end_speed):
        return current_desire
      if not (side_turn or forecast):
        if (not allow_bend or stop_ahead or not self.signal_model.current_bend(sm, now_ns) or cs.brakePressed or cs.steeringPressed or
            cs.steeringDisengage or not 1. < cs.vEgo < 3. or cs.aEgo <= 0. or end_speed <= 5. or
            not all(math.isfinite(v) and v >= .9 * cs.vEgo for v in plan.speeds)):
          return current_desire
      if stop_ahead or end_speed < min(cs.vEgo, STOP_HOLD_MAX_SPEED):
        # A slow rolling corner can outlast the stop estimate. Require a fresh
        # matching bend and forward progress throughout both plans.
        if (not forecast or cs.brakePressed or cs.steeringPressed or cs.steeringDisengage or
            not 1. < cs.vEgo < 3. or cs.aEgo < -STOP_HOLD_MIN_DECEL or self.signal_model.path_speed <= 3. or
            not all(math.isfinite(v) and v >= .9 * cs.vEgo for v in plan.speeds)):
          return current_desire
        if stop_ahead and not (cs.aEgo > 0. and end_speed > 5. and self.signal_model.path_speed > 5.):
          return current_desire
      blindspot = cs.leftBlindspot if cs.leftBlinker else cs.rightBlindspot
      if blindspot:
        return current_desire
      # The model consumes rising edges. Don't pulse again if the same signal's forecast flickers.
      key = (device.startedMonoTime, cs.leftBlinker)
      if self.signal_hint == key and not continuing:
        return current_desire
      self.signal_hint = key
      self.hint_active = True
      return log.Desire.turnLeft if cs.leftBlinker else log.Desire.turnRight
    except (KeyError, AttributeError, TypeError, ValueError):
      pass
    return current_desire
