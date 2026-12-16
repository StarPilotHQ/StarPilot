import numpy as np
from openpilot.cereal import log
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.realtime import DT_MDL

PLAN_GATE = [-0.5, 1.0]  # m/s the plan runs ahead of holding the current speed: no boost at 0.5 behind, full boost at 1 ahead
LEAD_HEADWAY_GATE = [2.0, 3.0]  # s
LEAD_DISTANCE_GATE = [18.0, 30.0]  # m
LEAD_CLOSING_GATE = [-1.0, 0.0]  # m/s
LEAD_BRAKING_GATE = [-0.6, -0.2]  # m/s^2


def lead_gate(radar_state, v_ego):
  gate = 1.0
  for lead in (radar_state.leadOne, radar_state.leadTwo):
    if not lead.present:
      continue
    near = max(LEAD_DISTANCE_GATE[0], LEAD_HEADWAY_GATE[0] * v_ego)
    far = max(LEAD_DISTANCE_GATE[1], LEAD_HEADWAY_GATE[1] * v_ego)
    proximity = np.interp(lead.dRel, [near, far], [0.0, 1.0])
    behaviour = min(np.interp(lead.vLead - v_ego, LEAD_CLOSING_GATE, [0.0, 1.0]),
                    np.interp(lead.aLeadK, LEAD_BRAKING_GATE, [0.0, 1.0]))
    gate = min(gate, proximity, max(behaviour, np.interp(lead.dRel, [far, 2.0 * far], [0.0, 1.0])))
  return float(gate)


def get_accel_boost(personality=log.LongitudinalPersonality.standard):
  # extra accel on top of the model's in m/s^2, and the extra fraction of the model's accel when speeding up
  if personality == log.LongitudinalPersonality.relaxed:
    return 0.0, 0.0
  elif personality == log.LongitudinalPersonality.standard:
    return 0.15, 0.1
  elif personality == log.LongitudinalPersonality.aggressive:
    return 0.3, 0.2
  else:
    raise NotImplementedError("Longitudinal personality not supported")


class PersonalityAccelBoost:
  def __init__(self, dt=DT_MDL):
    self.plan_ahead_filter = FirstOrderFilter(0.0, 0.3, dt, initialized=False)  # smooths 1-3 frame blips in the plan
    self.bias_filter = FirstOrderFilter(0.0, 1.0, dt)  # the bias drops at once when the plan slows and comes back over ~1 s

  def reset(self):
    self.plan_ahead_filter.initialized = False
    self.bias_filter.x = 0.0

  def update(self, sm, output_a_target_e2e, curve_offset, strength=None):
    if strength is None:
      bias, gain = get_accel_boost(sm['selfdriveState'].personality)
    else:
      bias, gain = get_accel_boost(log.LongitudinalPersonality.aggressive)
      bias *= strength
      gain *= strength
    pos = sm['modelV2'].position
    # m/s the plan's average speed over the next 10 s (distance / time) runs ahead of the current speed
    if (not len(pos.x) or len(pos.x) != len(pos.t) or not np.isfinite(pos.x[-1]) or
        not np.isfinite(pos.t[-1]) or pos.t[-1] <= 0.0 or not np.isfinite(sm['carState'].vEgo)):
      self.reset()
      return output_a_target_e2e
    plan_ahead = pos.x[-1] / pos.t[-1] - max(sm['carState'].vEgo, 1.0)
    self.plan_ahead_filter.update(plan_ahead)
    gate = np.interp(self.plan_ahead_filter.x, PLAN_GATE, [0.0, 1.0]) if curve_offset == 0.0 else 0.0  # clear road ahead, none while slowing for a curve
    gate *= lead_gate(sm['radarState'], sm['carState'].vEgo)
    self.bias_filter.x = min(self.bias_filter.x, bias * gate)  # drop at once when a slowdown shows up in the plan
    self.bias_filter.update(bias * gate)  # come back slowly once it clears

    gas_boost = gate * gain * max(output_a_target_e2e, 0.0)  # boost gas only while the road ahead is clear, braking is left to the model
    return output_a_target_e2e + gas_boost + self.bias_filter.x
