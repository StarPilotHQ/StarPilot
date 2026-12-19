"""openpilot's lane and lead on the Accord 11G (Bosch CAN FD) dash, through the radar look-alikes.

With openpilot longitudinal the stock radar is silenced and opendbc's CanfdRadarEmulator authors its LANE_PATH,
HUD_OBJECTS and RADAR_LEAD at the radar's own timing. This supplies what they draw (CanfdDashContent), from modelV2,
with the same freshness and validity checks as the Civic cluster (cluster.py). Anything missing, stale or invalid
falls back to the stock idle path and no lead.
"""
import math

import numpy as np

from opendbc.car.honda import hud_objects, lane_path
from opendbc.car.honda.canfd_longitudinal import CanfdDashContent
from openpilot.cereal import messaging

MODEL_MAX_AGE_NS = 200_000_000


def _lead_usable(model) -> bool:
  if not len(model.leadsV3):
    return True  # lead_from_model reports no lead
  lead = model.leadsV3[0]
  return bool(len(lead.x) and len(lead.y) and len(lead.v) and
              all(math.isfinite(v) for v in (lead.x[0], lead.y[0], lead.v[0], lead.prob)))


def _lanes_usable(model) -> bool:
  if len(model.laneLines) < 3:
    return False
  left, right = model.laneLines[1], model.laneLines[2]
  return bool(len(left.x) == len(left.y) == len(right.y) == 33 and
              all(np.isfinite(values).all() for values in (left.x, left.y, right.y)) and
              np.all(np.diff(left.x) > 0.))


class CanfdDash:
  def __init__(self, socket=None):
    self.socket = socket if socket is not None else messaging.sub_sock('modelV2', conflate=True)
    self.fitter = lane_path.LanePathFitter()
    self.sample = None
    self.lane_sample = None
    self.lane = None

  def update(self, cs, cc, now_ns: int):
    """Called by CanfdRadarEmulator on each 50 Hz radar tick. `cs` = CarState, `cc` = CarControl."""
    sample = messaging.recv_one_or_none(self.socket)
    if sample is not None:
      self.sample = sample
    if not cs.canValid or cs.canTimeout or not math.isfinite(cs.vEgo):
      self.sample = self.lane_sample = self.lane = None
      return None

    model = None
    if (self.sample is not None and self.sample.valid and 0 <= now_ns - self.sample.logMonoTime <= MODEL_MAX_AGE_NS and
        (cc.latActive or cc.longActive) and not (cs.steerFaultPermanent or cs.accFaulted)):
      model = self.sample.modelV2

    # the lead only while openpilot is acting on it
    lead_model = model if model is not None and cc.longActive and cc.hudControl.leadVisible and _lead_usable(model) else None
    lead = hud_objects.lead_from_model(lead_model, cs.vEgo)

    # the lane only while openpilot steers; refit once per model sample
    lane_sample = self.sample if model is not None and cc.latActive and not cs.steerFaultTemporary else None
    if lane_sample is None:
      self.lane = None
    elif lane_sample is not self.lane_sample:
      lane_model = model if _lanes_usable(model) else None
      lane = self.fitter.update(lane_model, cs.vEgo, lead.dRel if lead.status else 0., canfd=True)
      self.lane = None if lane.reach <= 0.0 or lane.offsets[0] == lane_path.OFFSET_UNAVAILABLE else lane
    self.lane_sample = lane_sample

    if self.lane is None and not lead.status:
      return None
    return CanfdDashContent(lane=self.lane, lead=lead)
