"""Early closing-vehicle detection for Toyota's 0x180 series radar."""
import math

from opendbc.car import Bus, structs
from opendbc.car.toyota.values import DBC, ToyotaFlags, ToyotaSafetyFlags
from openpilot.starpilot.conditional_mode.adjacent import CLOCK_PAIR_MAX_SKEW_NS, MODEL_EOF_MAX_AGE_NS, MODEL_MAX_AGE_NS, _at, _geometry
from openpilot.starpilot.saved_source import read_saved

KEY = "ToyotaFarRadarLead"


def supported(cp):
  return bool(cp is not None and getattr(cp, "brand", None) == "toyota" and getattr(cp, "flags", 0) & ToyotaFlags.TSS2 and
              DBC.get(cp.carFingerprint, {}).get(Bus.radar) == "toyota_tss2_adas" and
              not cp.flags & (ToyotaFlags.ARS510_RADAR | ToyotaFlags.DISABLE_RADAR | ToyotaFlags.RADAR_ACC) and
              len(cp.safetyConfigs) == 1 and cp.safetyConfigs[0].safetyModel == structs.CarParams.SafetyModel.toyota and
              not cp.safetyConfigs[0].safetyParam & ToyotaSafetyFlags.STOCK_LONGITUDINAL and
              cp.openpilotLongitudinalControl and not (cp.radarUnavailable or cp.passive or cp.dashcamOnly or cp.notCar))


def selected(params, cp):
  try:
    return (supported(cp) and read_saved(params, KEY, 8) == (b"1", True) and
            all(read_saved(params, key, 8) in ((None, True), (b"0", True)) for key in ("SafeMode", "UseVOACC")))
  except (AttributeError, OSError, TypeError, ValueError):
    return False


class FarLead:
  def __init__(self):
    self.history = {}
    self.last_stamp = 0
    self.confirmed = None

  def update(self, sm, tracks, state, valid, clocks, radar_to_camera):
    previous, self.history = self.history, {}
    confirmed, self.confirmed = self.confirmed, None
    if not valid or clocks is None or state.leadOne.present or state.leadTwo.present or any(state.radarErrors.to_dict().values()):
      return
    now, boot, skew = clocks
    model, cs = sm["modelV2"], sm["carState"]
    stamp = sm.logMonoTime["radarTracks"]
    if (not 0 <= skew <= CLOCK_PAIR_MAX_SKEW_NS or not 0 <= boot - model.timestampEof <= MODEL_EOF_MAX_AGE_NS or
        not all(0 <= now - sm.logMonoTime[key] <= MODEL_MAX_AGE_NS for key in ("modelV2", "carState", "radarTracks")) or
        not sm.updated["modelV2"] or len(model.leadsV3) < 2 or cs.leftBlinker or cs.rightBlinker or
        not (cs.canValid and 15. <= cs.vEgo < 60.) or cs.canTimeout or cs.standstill or
        len(model.laneLineProbs) < 3 or not all(.6 <= model.laneLineProbs[i] <= 1. for i in (1, 2)) or
        not len(model.position.x) or not math.isfinite(model.position.x[-1])):
      return
    if stamp < self.last_stamp:
      return
    if stamp - self.last_stamp > 125_000_000:
      previous = {}
    self.last_stamp = stamp
    geometry = _geometry(model)
    if geometry is None:
      return
    lx, ly, rx, ry = geometry
    end = min(lx[-1], rx[-1], model.position.x[-1], 192.)
    closest = None
    anchor = None
    for track in tracks.values():
      x = track.dRel + radar_to_camera
      if not (50. < track.dRel and x <= end and track.vRel < 0. and min(track.vLead, track.vLeadK) > 10. / 3.6 and
              all(math.isfinite(v) for v in (track.vRel, track.vLead, track.vLeadK, track.aLeadK, track.aLeadTau.x))):
        continue
      left, right = _at(lx, ly, x), _at(rx, ry, x)
      if not (2.6 <= right - left <= 4.5 and left < -track.yRel < right):
        continue
      # Lane predictions can move around a steady return. Only retain a live, in-lane
      # track near its last well-inside position while the lane boundary fluctuates.
      inside = left + .5 < -track.yRel < right - .5
      if not inside and not (confirmed and confirmed[0] == track.identifier and track.identifier in previous and
                             abs(track.yRel - confirmed[1]) < .5):
        continue
      # Count distinct radar observations. Model updates can reuse the same radar packet.
      since, last, count, distance, speed, lateral = previous.get(track.identifier, (stamp, stamp, 1, track.dRel, track.vRel, track.yRel))
      if stamp > last:
        expected = distance + speed * (stamp - last) * 1e-9
        if abs(track.dRel - expected) > 1.5 or abs(speed - track.vRel) > 2. or abs(track.yRel - lateral) > 1.:
          since, count = stamp, 0
        count += 1
      self.history[track.identifier] = since, stamp, count, track.dRel, track.vRel, track.yRel
      if count >= 10 and stamp - since >= 500_000_000 and (closest is None or track.dRel < closest.dRel):
        closest = track
        anchor = track.yRel if inside else confirmed[1]
    if closest is not None:
      self.confirmed = closest.identifier, anchor
      state.leadOne = closest.get_RadarState()
