"""Ford-specific corrections to stopped-lead approaches and releases."""
import math

from opendbc.car.ford.aol import qualified
from opendbc.car.ford.values import CAR

SOURCES = ('carState', 'radarState', 'modelV2', 'carControl', 'controlsState', 'selfdriveState')
MAX_AGE_NS = 250_000_000
MAX_EGO_SPEED = .5
MAX_LEAD_SPEED = .45
MAX_LEAD_DELTA = .5
MIN_MODEL_PROB = .95
MAX_LATERAL_OFFSET = 1.75
MIN_DISTANCE = 3.
DISTANCE_MARGIN = 3.
MIN_BRAKE = .16
MAX_BRAKE = .26
HOLD_MARGIN = 6.5  # m
HOLD_RELEASE_LEAD_SPEED = .8  # creeping leads hover at .3-.7 m/s
NUDGE_WINDOW_NS = 3_000_000_000
NUDGE_MAX_SPEED = 3.
NUDGE_GAP = 2.5
NUDGE_MARGIN = 1.25
NUDGE_MIN_BRAKE = .3
# Lightning regen hands a stop to the friction brakes below ~4 mph; the planner easing off there made them bite, let go and re-bite
HANDOVER_SPEED = 1.8
# radar dRel where planner lead stops ended on drive 167
HANDOVER_GAP = 4.5
HANDOVER_MIN_GAP = 3.
HANDOVER_ENGAGE_DECEL = .4
HANDOVER_ENGAGE_TARGET = -.8
HANDOVER_MIN_DECEL = .45
HANDOVER_MAX_DECEL = 1.3
HANDOVER_APPLY_JERK = 1.
HANDOVER_RELEASE_JERK = 1.5
HANDOVER_EMERGENCY = -2.
ESCAPE_RELEASE_CONFIRM_NS = 1_100_000_000
ESCAPE_RADAR_DEPARTURE_MPS = .8


def owner_for(cp, stop_distance):
  try:
    if cp.brand == 'ford' and cp.openpilotLongitudinalControl and qualified(cp):
      if cp.carFingerprint == CAR.FORD_MUSTANG_MACH_E_MK1:
        return RollingStoppedLead(stop_distance, nudge=True)
      if cp.carFingerprint == CAR.FORD_F_150_LIGHTNING_MK1:
        return StandstillStoppedLead(stop_distance, nudge=True)
      if cp.carFingerprint == CAR.FORD_ESCAPE_MK4_5:
        return EscapeStoppedLeadRelease(stop_distance)
  except (AttributeError, TypeError, ValueError):
    pass
  return None


class RollingStoppedLead:
  def __init__(self, stop_distance, nudge=False):
    self.stop_distance = stop_distance
    self.nudge = nudge
    self.gas_ns = 0
    self.reset()

  def reset(self):
    self.drive_id = 0
    self.rolling = False
    self.holding = False

  def cap(self, lead, speed, accel_min):
    if not lead.present or not lead.radar and lead.modelProb < MIN_MODEL_PROB or abs(lead.yRel) > MAX_LATERAL_OFFSET:
      return None
    lead_speed = max(float(lead.vLead), 0.)
    delta = lead_speed - speed
    distance = max(MIN_DISTANCE, self.stop_distance + DISTANCE_MARGIN)
    if speed > MAX_EGO_SPEED or lead.dRel > distance or lead_speed > MAX_LEAD_SPEED or delta > MAX_LEAD_DELTA:
      return None
    distance_factor = min(max((distance - lead.dRel) / max(distance - MIN_DISTANCE, .1), 0.), 1.)
    speed_factor = min(max(lead_speed / max(MAX_LEAD_SPEED, .1), 0.), 1.)
    delta_factor = min(max((MAX_LEAD_DELTA - delta) / max(MAX_LEAD_DELTA, .1), 0.), 1.)
    brake = min(max(MIN_BRAKE + .06 * distance_factor + .02 * speed_factor + .02 * delta_factor, MIN_BRAKE), MAX_BRAKE)
    return -brake if accel_min >= 0. else max(accel_min, -brake)

  def hold(self, lead):
    return False

  def handover_stop(self, leads, speed, target, now_ns):
    return None

  def nudge_brake(self, lead, speed):
    if (not lead.present or not lead.radar and lead.modelProb < MIN_MODEL_PROB or abs(lead.yRel) > MAX_LATERAL_OFFSET or
        max(float(lead.vLead), 0.) > MAX_LEAD_SPEED or lead.dRel > self.stop_distance + HOLD_MARGIN):
      return None
    room = lead.dRel - NUDGE_GAP
    return math.inf if room <= 0. else max(NUDGE_MIN_BRAKE, NUDGE_MARGIN * speed * speed / (2 * room))

  def sample(self, sm, *, now_ns, drive_id, target, stopping, accel_min, active):
    try:
      car = sm['carState']
      if car.gasPressed and type(now_ns) is int:
        self.gas_ns = now_ns
      if (type(now_ns) is not int or type(drive_id) is not int or not 0 < drive_id < now_ns or not active or
          not all(sm.valid[name] and sm.alive[name] and drive_id < sm.logMonoTime[name] <= now_ns and
                  now_ns - sm.logMonoTime[name] <= MAX_AGE_NS for name in SOURCES) or
          not car.canValid or car.canTimeout or car.accFaulted or car.gasPressed or car.brakePressed or
          str(car.gearShifter) not in ('drive', 'low', 'sport') or
          not sm['carControl'].longActive or not sm['selfdriveState'].enabled or sm['controlsState'].forceDecel):
        self.reset()
        return target, stopping
      if self.drive_id != drive_id:
        self.reset()
        self.drive_id = drive_id
      speed = self.ego_speed(car)
      leads = (sm['radarState'].leadOne, sm['radarState'].leadTwo)
      if (not all(math.isfinite(float(v)) for v in (speed, target, accel_min, self.stop_distance)) or
          speed < -MAX_EGO_SPEED or self.stop_distance < 0. or accel_min > 0. or any(
            not all(math.isfinite(float(getattr(lead, field))) for field in ('dRel', 'vLead', 'yRel', 'modelProb')) or
            lead.dRel < 0. or not 0. <= lead.modelProb <= 1. for lead in leads if lead.present)):
        self.reset()
        return target, stopping
      return self.limit(car, leads, now_ns, speed, target, stopping, accel_min)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
      self.reset()
      return target, stopping

  def ego_speed(self, car):
    return float(car.vEgo)

  def limit(self, car, leads, now_ns, speed, target, stopping, accel_min):
    if car.standstill:
      self.rolling = False
    elif speed > MAX_EGO_SPEED:
      self.rolling = True
    floor = None
    if self.nudge and 0. < speed <= NUDGE_MAX_SPEED and 0 < now_ns - self.gas_ns <= NUDGE_WINDOW_NS:
      brakes = [value for lead in leads if (value := self.nudge_brake(lead, speed)) is not None]
      if brakes:
        floor = -max(brakes)
    self.holding = not self.rolling and speed <= MAX_EGO_SPEED and any(self.hold(lead) for lead in leads)
    if self.holding:
      return (min(target, 0.) if floor is None else max(min(target, 0.), floor)), True
    if floor is not None:
      return max(target, floor), stopping
    if self.rolling and not stopping and (shaped := self.handover_stop(leads, speed, target, now_ns)) is not None:
      return shaped, stopping
    # The original stopped-car departure owner remains responsible after an
    # actual standstill. Missing history cannot invent a new rolling approach.
    if not self.rolling or speed > MAX_EGO_SPEED:
      return target, stopping
    caps = [value for lead in leads if (value := self.cap(lead, speed, accel_min)) is not None]
    return (min(target, min(caps)), True) if caps else (target, stopping)


# Lightning: creeping toward the planner's gap flips should_stop, restarting the stopping brake ramp from zero
class StandstillStoppedLead(RollingStoppedLead):
  def reset(self):
    super().reset()
    self.handover = None
    self.handover_ns = 0

  def handover_stop(self, leads, speed, target, now_ns):
    dt = (now_ns - self.handover_ns) * 1e-9
    self.handover_ns = now_ns
    if not 0. < dt <= .15:
      self.handover = None
    gaps = [float(lead.dRel) for lead in leads if self.hold(lead)]
    if speed <= MAX_EGO_SPEED or target >= 0. or target < HANDOVER_EMERGENCY or not gaps:
      self.handover = None
      return None
    if self.handover is None:
      room = min(gaps) - HANDOVER_GAP
      need = speed ** 2 / (2 * room) if room > 0. else math.inf
      if speed > HANDOVER_SPEED or need > HANDOVER_MAX_DECEL or need < HANDOVER_ENGAGE_DECEL and target > HANDOVER_ENGAGE_TARGET:
        return None
      self.handover = [room, -max(need, HANDOVER_MIN_DECEL), target]
      return target
    remaining, desired, out = self.handover
    if speed ** 2 / (2 * max(min(gaps) - HANDOVER_MIN_GAP, .1)) > HANDOVER_MAX_DECEL:
      self.handover = None
      return None
    remaining -= speed * dt
    desired = min(desired, -min(speed ** 2 / (2 * max(remaining, .3)), HANDOVER_MAX_DECEL))
    out = min(max(desired, out - HANDOVER_APPLY_JERK * dt), out + HANDOVER_RELEASE_JERK * dt)
    self.handover = [remaining, desired, out]
    return out

  def hold(self, lead):
    return bool(lead.present and (lead.radar or lead.modelProb >= MIN_MODEL_PROB) and abs(lead.yRel) <= MAX_LATERAL_OFFSET and
                max(float(lead.vLead), 0.) <= (HOLD_RELEASE_LEAD_SPEED if self.holding else MAX_LEAD_SPEED) and lead.dRel <= self.stop_distance + HOLD_MARGIN)


class EscapeStoppedLeadRelease(RollingStoppedLead):
  def reset(self):
    super().reset()
    self.vision_hold = False
    self.release_started_ns = 0

  def ego_speed(self, car):
    return abs(float(car.vEgoRaw))

  def limit(self, car, leads, now_ns, speed, target, stopping, accel_min):
    lead = leads[0]
    if (speed > .05 or not lead.present or
        abs(lead.yRel) > MAX_LATERAL_OFFSET or lead.dRel > self.stop_distance + HOLD_MARGIN or
        not (lead.radar or lead.modelProb >= MIN_MODEL_PROB)):
      self.vision_hold = False
      self.release_started_ns = 0
    elif stopping:
      self.vision_hold |= car.standstill and not lead.radar and lead.vLead <= MAX_LEAD_SPEED
      self.release_started_ns = 0
    elif self.vision_hold:
      if not self.release_started_ns:
        self.release_started_ns = now_ns
      # A brief vision-only release can be followed by a newly matched radar
      # lead that is still reported as stopped. Keep the established brake
      # hold through that transition without overriding a planner stop.
      if (now_ns - self.release_started_ns < ESCAPE_RELEASE_CONFIRM_NS and
          (not lead.radar or lead.vLead < ESCAPE_RADAR_DEPARTURE_MPS)):
        return min(target, 0.), True
      self.vision_hold = False
      self.release_started_ns = 0
    return target, stopping
