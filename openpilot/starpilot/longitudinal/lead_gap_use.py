"""Spend spare following distance on softer lead braking, then rebuild it slowly."""

from opendbc.car.ford.values import CAR as FORD


STANDSTILL_GAP = 4.0
REACTION_TIME = 0.5
MIN_LEAD_BRAKE = 0.5
# Decel needed if the lead keeps its current braking all the way to a stop
NEED_FULL_DISCOUNT = 1.3
NEED_NO_DISCOUNT = 2.0
MIN_BRAKE_SCALE = 0.4
SCALE_DROP_RATE = 2.0
# In town, or once the lead nears a stop, waiting only moves the braking later and harder (72 lead events, drives 178-197)
SPEED_OFF = 12.0
SPEED_FULL = 18.0
MAX_BORROW = 0.35
MIN_FOLLOW = 0.75
BORROW_RATE = 0.5
REPAY_RATE = 0.05
SHORT_GAP = 0.15
# Camera-only speed of a far lead read ~30 mph for a car still doing 7 (drive 19b)
CAMERA_LEAD_HEADWAY = 3.0
CAMERA_LEAD_CLOSING = 1.5
CAMERA_LEAD_MIN_SPEED = 8.0
CAMERA_LEAD_EASE_RATE = 1.0


def _interp(x: float, x0: float, x1: float, y0: float, y1: float) -> float:
  ratio = min(max((x - x0) / (x1 - x0), 0.0), 1.0)
  return y0 + (y1 - y0) * ratio


def needed_decel(v_ego: float, d_rel: float, v_lead: float, a_lead: float) -> float:
  room = d_rel - STANDSTILL_GAP - v_ego * REACTION_TIME + max(v_lead, 0.0) ** 2 / (2 * max(-a_lead, MIN_LEAD_BRAKE))
  return v_ego ** 2 / (2 * room) if room > 0.1 else float('inf')


def camera_lead_ceiling(v_ego: float, lead, target: float, previous_target: float, dt: float) -> float:
  if (target <= 0.0 or not lead.present or lead.radar or v_ego < CAMERA_LEAD_MIN_SPEED or
      v_ego - lead.vLead < CAMERA_LEAD_CLOSING or lead.dRel < CAMERA_LEAD_HEADWAY * v_ego):
    return target
  return min(target, max(0.0, previous_target - CAMERA_LEAD_EASE_RATE * dt))


class LeadGapUse:
  def __init__(self, dt: float):
    self.dt = dt
    self.reset()

  def reset(self):
    self.borrow = 0.0
    self.scales = [1.0, 1.0]

  def update(self, v_ego: float, leads, base_follow: float, *, active: bool) -> tuple[float, tuple[float, float]]:
    if not active:
      self.reset()
      return base_follow, (1.0, 1.0)
    speed_fade = _interp(v_ego, SPEED_OFF, SPEED_FULL, 0.0, 1.0)
    room = speed_fade
    wants_room = False
    for i, lead in enumerate(leads):
      target = 1.0
      if lead.present:
        need = needed_decel(v_ego, lead.dRel, lead.vLead, lead.aLeadK)
        spare = (speed_fade * _interp(lead.vLead, SPEED_OFF, SPEED_FULL, 0.0, 1.0) *
                 _interp(need, NEED_FULL_DISCOUNT, NEED_NO_DISCOUNT, 1.0, 0.0))
        target = 1.0 - (1.0 - MIN_BRAKE_SCALE) * spare
        room = min(room, spare)
        headway = (lead.dRel - STANDSTILL_GAP) / max(v_ego, 1.0)
        wants_room |= -lead.aLeadK > MIN_LEAD_BRAKE or headway < base_follow - SHORT_GAP
      self.scales[i] = max(target, self.scales[i] - SCALE_DROP_RATE * self.dt)
    limit = min(MAX_BORROW, max(base_follow - MIN_FOLLOW, 0.0)) * room
    step = BORROW_RATE if wants_room else -REPAY_RATE
    self.borrow = min(max(self.borrow + step * self.dt, 0.0), limit)
    return base_follow - self.borrow, (self.scales[0], self.scales[1])


def lead_gap_use_owner(cp, dt: float) -> LeadGapUse | None:
  return LeadGapUse(dt) if cp.carFingerprint == FORD.FORD_F_150_LIGHTNING_MK1 and cp.openpilotLongitudinalControl else None
