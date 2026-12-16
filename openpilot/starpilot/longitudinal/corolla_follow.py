"""Closer Aggressive following on the highway for the Corolla."""
import math

import numpy as np

from openpilot.cereal import log
from openpilot.starpilot.longitudinal.toyota_output_policy import corolla_eligible

AGGRESSIVE = log.LongitudinalPersonality.aggressive

# Follow time on top of the 6 m standstill gap. ISO 15622 allows 0.8 s; 0.9 s keeps hard-braking margin.
FOLLOW_SPEEDS = (60. / 3.6, 100. / 3.6)
FOLLOW_SECONDS = (1.25, 0.9)
TIGHTEN_RATE = 0.25
RELEASE_LEAD_ACCEL = -1.0
RELEASE_VREL = -2.0

# Experimental: the model holds ~1.4 s behind a steady lead. Let the lead MPC close in
# unless the model is really braking.
LIFT_MIN_SPEED = 50. / 3.6
LIFT_MAX_ACCEL = 0.3
MODEL_MILD_BRAKE = -0.3
LEAD_MIN_ACCEL = -0.5
LEAD_MIN_VREL = -1.0


def supported(cp) -> bool:
  return corolla_eligible(cp)


def highway_follow(v_ego: float) -> float:
  return float(np.interp(v_ego, FOLLOW_SPEEDS, FOLLOW_SECONDS))


def _finite(lead) -> bool:
  values = (lead.dRel, lead.vLead, lead.aLeadK, lead.aLeadTau, lead.vRel)
  return all(isinstance(x, (int, float)) and math.isfinite(x) for x in values)


def _releases(lead) -> bool:
  return lead.present and not (_finite(lead) and lead.aLeadK >= RELEASE_LEAD_ACCEL and lead.vRel >= RELEASE_VREL)


def _steady(lead) -> bool:
  return _finite(lead) and lead.aLeadK >= LEAD_MIN_ACCEL and lead.vRel >= LEAD_MIN_VREL


class CorollaFollow:
  def __init__(self):
    self.follow: float | None = None

  def reset(self):
    self.follow = None

  def step(self, personality, traffic_mode, v_ego: float, base_follow: float, dt: float, leads) -> float | None:
    if (personality != AGGRESSIVE or traffic_mode is not False or not any(lead.present for lead in leads) or
        any(_releases(lead) for lead in leads) or
        not all(math.isfinite(x) for x in (v_ego, base_follow, dt)) or not 0.5 <= base_follow <= 3.0):
      self.reset()
      return None
    target = min(base_follow, highway_follow(v_ego))
    current = base_follow if self.follow is None else self.follow
    self.follow = target if target >= current else max(target, current - TIGHTEN_RATE * dt)
    return self.follow if self.follow < base_follow else None

  @staticmethod
  def model_target(model_target: float, model_accel: float, mpc_accel: float, *, v_ego: float, leads,
                   steady_road: bool, blocked: bool) -> float:
    lead = leads[0]
    if (blocked or not steady_road or not lead.present or not lead.radar or v_ego < LIFT_MIN_SPEED or
        not all(math.isfinite(x) for x in (model_target, model_accel, mpc_accel)) or model_accel <= MODEL_MILD_BRAKE or
        not all(_steady(other) for other in leads if other.present)):
      return model_target
    return max(model_target, min(mpc_accel, LIFT_MAX_ACCEL))
