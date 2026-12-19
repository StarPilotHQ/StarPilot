import math

import numpy as np

from openpilot.cereal import log


def reconcile_prius_path(model, curvature: float, speed: float) -> float:
  if not math.isfinite(speed) or speed <= 6. or model.meta.laneChangeState != log.LaneChangeState.off:
    return curvature

  lines = model.laneLines
  probs = model.laneLineProbs
  if len(lines) != 4 or len(probs) != 4 or not len(lines[1].y) or not len(lines[2].y):
    return curvature
  left, right = lines[1].y[0], lines[2].y[0]
  if not math.isfinite(probs[1]) or not math.isfinite(probs[2]):
    return curvature
  confidence = min(probs[1], probs[2])
  offset = abs((left + right) * .5)
  if not 2.7 < right - left < 4.6 or offset >= .28 or confidence <= .5:
    return curvature

  times, heading, yaw_rate = model.orientation.t, model.orientation.z, model.orientationRate.z
  if len(times) < 2 or len(times) != len(heading) or not len(yaw_rate) or times[0] > 0. or times[len(times) - 1] < 1.:
    return curvature

  # Compare the direct action to the same model's one-second trajectory.
  action = curvature * speed ** 2
  planned = (2. * np.interp(1., times, heading) - yaw_rate[0]) * speed
  if not all(math.isfinite(value) for value in (offset, confidence, action, planned)) or action * planned <= 0.:
    return curvature
  demand = max(abs(action), abs(planned))
  weight = np.interp(speed, (6., 10.), (0., 1.)) * np.interp(offset, (.16, .28), (1., 0.))
  weight *= np.interp(confidence, (.5, .8), (0., 1.)) * np.interp(demand, (.20, .50), (1., 0.))
  return float(curvature + weight * np.clip(.55 * (planned - action), -.12, .12) / speed ** 2)
