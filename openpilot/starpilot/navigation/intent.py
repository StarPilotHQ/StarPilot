"""Route advice admitted through existing lateral and longitudinal owners."""

import math

from openpilot.cereal import log
from openpilot.common.constants import CV

from openpilot.starpilot.navigation.wire import navigation_state
from openpilot.starpilot.navigation.slowdown import DEFAULT_SLOWDOWN_PERCENT, valid_slowdown_percent
from openpilot.starpilot.lateral.model_turn_assist import STOP_HOLD_MAX_SPEED
from openpilot.starpilot.lateral.signal_turn import SignalTurnEvidence

SERVICE = 'starpilotNavigation'
MAX_AGE_NS = 2_500_000_000
NAVIGATION_BRAKE_MAGNITUDE = 1.0
TARGET_MPH = {'uturn': 5., 'sharpLeft': 10., 'sharpRight': 10., 'left': 14., 'right': 14.}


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
        not nav.startedMonoTime <= nav.locationMonoTime <= now_ns <= nav.locationMonoTime + MAX_AGE_NS):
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


def within_turn_window(speed, distance):
  return math.isfinite(speed) and speed >= 0 and math.isfinite(distance) and 0 <= distance <= min(90., max(35., speed * 6.))


def turn_desire(sm, now_ns: int, current_desire, *, supported: bool):
  if not supported or current_desire != log.Desire.none:
    return current_desire
  nav = current_instruction(sm, now_ns)
  if nav is None:
    return current_desire
  cs, cc, instruction = sm['carState'], sm['carControl'], nav.instruction
  if (not cc.latActive or cs.standstill or cs.vEgo >= 14 or not within_turn_window(cs.vEgo, instruction.distanceMeters) or
      instruction.maneuverType != 'turn'):
    return current_desire
  if instruction.maneuverModifier in ('left', 'sharpLeft') and cs.leftBlinker and not cs.rightBlinker and not cs.leftBlindspot:
    return log.Desire.turnLeft
  if instruction.maneuverModifier in ('right', 'sharpRight') and cs.rightBlinker and not cs.leftBlinker and not cs.rightBlindspot:
    return log.Desire.turnRight
  return current_desire


def turn_speed(maneuver, min_steer_speed: float, slowdown_percent: int = DEFAULT_SLOWDOWN_PERCENT, *, traveled: float = 0.) -> float | None:
  kind, modifier = maneuver.maneuverType, maneuver.maneuverModifier
  target = TARGET_MPH.get(modifier) if kind == 'turn' else None
  if modifier == 'uturn' or 'uturn' in kind or 'u-turn' in kind:
    target = 5.
  elif 'roundabout' in kind or 'rotary' in kind:
    target = 12.
  if target is None or not math.isfinite(maneuver.distanceMeters) or maneuver.distanceMeters < 0:
    return None
  target = max(target * CV.MPH_TO_MS, min_steer_speed)
  ordinary = kind == 'turn' and modifier in ('left', 'right')
  approach_decel, settling_distance = (.75, 20.) if ordinary else (.45, 8.)
  if valid_slowdown_percent(slowdown_percent) and slowdown_percent != DEFAULT_SLOWDOWN_PERCENT:
    # Distance scale is .25 at 0%, 1 at 50%, and 2 at 100%. Keep the
    # existing braking envelope and preserve the turn-speed settling buffer.
    scale = 1.0 + (slowdown_percent - DEFAULT_SLOWDOWN_PERCENT) * (.015 if slowdown_percent < DEFAULT_SLOWDOWN_PERCENT else .02)
    approach_decel = min(approach_decel / scale, NAVIGATION_BRAKE_MAGNITUDE)
  return math.sqrt(target * target + 2 * approach_decel * max(0., maneuver.distanceMeters - traveled - settling_distance))


def cruise_ceiling(sm, CP, now_ns: int, cruise_mps: float, *, slowdown_percent: int = DEFAULT_SLOWDOWN_PERCENT) -> float | None:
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
  # Route distance is measured at the last location fix.
  traveled = cs.vEgo * ((now_ns - nav.locationMonoTime) / 1e9)
  for instruction in (nav.instruction, nav.nextManeuver):
    target = turn_speed(instruction, max(minimum, 0.), slowdown_percent, traveled=traveled)
    if target is not None and target + .25 < cruise_mps:
      return target
  return None


def matching_turn_signal(sm, now_ns: int, *, supported: bool) -> bool:
  nav = current_instruction(sm, now_ns) if supported else None
  if nav is None:
    return False
  cs, instruction = sm['carState'], nav.instruction
  matching = ((instruction.maneuverModifier in ('left', 'sharpLeft') and cs.leftBlinker and not cs.rightBlinker) or
              (instruction.maneuverModifier in ('right', 'sharpRight') and cs.rightBlinker and not cs.leftBlinker))
  return bool(instruction.maneuverType == 'turn' and matching and within_turn_window(cs.vEgo, instruction.distanceMeters))


class TurnIntent:
  def __init__(self, params=None, cp=None):
    from openpilot.starpilot.lateral.auto_lane_change import steering_capable
    from openpilot.starpilot.lateral.turn_initiation_preferences import TurnInitiationPreference
    self.model_y = bool(cp is not None and cp.brand == 'tesla' and cp.carFingerprint == 'TESLA_MODEL_Y')
    self.departure_sample = None
    self.guidance = TurnInitiationPreference(params) if params is not None else None
    self.steering_capable = steering_capable(cp)
    self.signal_model = SignalTurnEvidence()
    self.signal_hint = None
    self.hint_active = False
    self.automatic_turn_enabled = False
    self.signal_stop_hold = False
    self.signal_stop_completed = False
    self.key = None
    self.stop_hold = False

  def select(self, sm, now_ns: int, current_desire, *, supported: bool, model_stop: bool, waiting_for_lane: bool = False):
    try:
      cs = sm['carState']
      signaling = bool(cs.leftBlinker or cs.rightBlinker)
      preferred = self.guidance.sample(now_ns, signaling=signaling,
                                       maneuver_active=current_desire != log.Desire.none) if self.guidance is not None else False
    except (AttributeError, KeyError, TypeError):
      preferred = False
    self.automatic_turn_enabled = bool(preferred and supported and self.steering_capable)
    departure, self.departure_sample = self.departure_sample, None
    continuing, self.hint_active = self.hint_active, False
    if not self.automatic_turn_enabled:
      self.key = None
      self.stop_hold = self.signal_stop_hold = self.signal_stop_completed = False
      return current_desire
    nav = current_instruction(sm, now_ns)
    key = (nav.sessionId, nav.startedMonoTime) if nav is not None else None
    if key != self.key:
      self.key, self.stop_hold = key, False
    if nav is None:
      return self.signal_desire(sm, now_ns, current_desire, supported=supported, model_stop=model_stop, departure=departure,
                                continuing=continuing)
    cs = sm['carState']
    try:
      stamp, plan = sm.logMonoTime['longitudinalPlan'], sm['longitudinalPlan']
      plan_valid = (sm.valid['longitudinalPlan'] and sm.alive['longitudinalPlan'] and
                    nav.startedMonoTime <= stamp <= now_ns <= stamp + 150_000_000 and
                    nav.startedMonoTime <= plan.modelMonoTime <= stamp)
    except (KeyError, AttributeError, TypeError):
      plan_valid = False
    if cs.standstill or cs.leftBlinker == cs.rightBlinker:
      self.stop_hold = False
    elif model_stop or (plan_valid and plan.shouldStop):
      self.stop_hold = True
    if self.stop_hold or not plan_valid:
      return current_desire
    if waiting_for_lane and matching_turn_signal(sm, now_ns, supported=supported):
      return current_desire
    selected = turn_desire(sm, now_ns, current_desire, supported=supported)
    if selected != log.Desire.none:
      return selected
    return self.signal_desire(sm, now_ns, current_desire, supported=supported, model_stop=model_stop, departure=departure,
                              continuing=continuing)

  def signal_desire(self, sm, now_ns, current_desire, *, supported, model_stop, departure=None, continuing=False):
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
      if not self.signal_model.current(sm, now_ns):
        return current_desire
      # The plan can already be slowing to a crawl before shouldStop asserts.
      if not plan.speeds:
        return current_desire
      end_speed = plan.speeds[len(plan.speeds) - 1]
      if not math.isfinite(end_speed) or end_speed < min(cs.vEgo, STOP_HOLD_MAX_SPEED):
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
