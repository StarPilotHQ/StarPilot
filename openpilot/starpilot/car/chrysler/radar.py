"""Jeep WK2 2019 alpha long: vision-gated use of the factory fusion radar in radard.

Radar only refines a lead the model already reports (lead probability > 0.5),
and only when range, lateral position and speed all agree with that lead. It
never creates a lead on its own: stock radard's low-speed override, which
promotes any close radar point to leadOne below 4 m/s, is what turned noisy
Chrysler radar points into phantom close leads in
https://github.com/commaai/openpilot/issues/26842. On the 2026-11-28 WK2 logs
that path picks up oncoming traffic crossing in front of a stopped car.
"""
from opendbc.car.chrysler.values import WK2_2019

RADAR_TO_CAMERA = 1.52
MIN_LEAD_PROB = 0.5
MAX_ONCOMING_SPEED = -2.        # m/s over ground; anything faster toward us is never a lead
RANGE_GATE_FRAC = 0.15          # of vision range; vision reads ~5-10% short of radar beyond 8 m
RANGE_GATE_MIN = 3.
LATERAL_GATE_MIN = 1.5
LATERAL_GATE_FRAC = 0.05
SPEED_GATE_FRAC = 0.2
SPEED_GATE_MIN = 2.


def enabled_for(cp):
  try:
    return (cp.brand == 'chrysler' and cp.carFingerprint in WK2_2019 and
            cp.openpilotLongitudinalControl and not cp.radarUnavailable)
  except (AttributeError, TypeError, ValueError):
    return False


def match_track(v_ego, lead_msg, tracks):
  """Return the radar track that agrees with the vision lead on range, lateral and speed, or None."""
  vision_d = lead_msg.x[0] - RADAR_TO_CAMERA
  vision_y = -lead_msg.y[0]
  vision_v = lead_msg.v[0]
  range_gate = max(RANGE_GATE_FRAC * vision_d, RANGE_GATE_MIN)
  lateral_gate = max(LATERAL_GATE_FRAC * vision_d, LATERAL_GATE_MIN)
  speed_gate = max(SPEED_GATE_FRAC * abs(vision_v), SPEED_GATE_MIN)

  best, best_cost = None, float('inf')
  for track in tracks.values():
    if track.vLead < MAX_ONCOMING_SPEED:
      continue
    dd, dy, dv = abs(track.dRel - vision_d), abs(track.yRel - vision_y), abs(track.vLead - vision_v)
    if dd > range_gate or dy > lateral_gate or dv > speed_gate:
      continue
    cost = dd / range_gate + dy / lateral_gate + dv / speed_gate
    if cost < best_cost:
      best, best_cost = track, cost
  return best


class Wk2LeadPolicy:
  def __init__(self, vision_lead):
    # radard's get_RadarState_from_vision, passed in to keep this module free of radard imports.
    self.vision_lead = vision_lead

  def lead(self, v_ego, ready, tracks, lead_msg, model_v_ego, lead_prob):
    if not ready or lead_prob <= MIN_LEAD_PROB:
      return {'present': False}
    track = match_track(v_ego, lead_msg, tracks) if tracks else None
    if track is not None:
      return track.get_RadarState(lead_prob)
    return self.vision_lead(lead_msg, v_ego, model_v_ego, lead_prob)

  def leads(self, radar, leads_v3, model_v_ego):
    return tuple(self.lead(radar.v_ego, radar.ready, radar.tracks, leads_v3[i], model_v_ego, radar.lead_prob_filters[i].x)
                 for i in range(2))
