"""Opt-in early detection of closing vehicles on physical radar feeds."""
import math

from opendbc.car import Bus, structs, values
from opendbc.car.toyota.ars510_preferences import supported as ars510_supported
from opendbc.car.toyota.values import ToyotaFlags, ToyotaSafetyFlags
from openpilot.starpilot.conditional_mode.adjacent import CLOCK_PAIR_MAX_SKEW_NS, MODEL_EOF_MAX_AGE_NS, MODEL_MAX_AGE_NS, _at, _geometry
from openpilot.starpilot.saved_source import read_saved

KEY = "EarlyRadarLead"
TOYOTA_KEY = "ToyotaFarRadarLead"

# Only receivers with range, relative velocity and physical lateral position.
# Excludes fixed-zero lateral estimates and raw Doppler. The ARS510 only reports the
# target its own ACC follows; its lateral offset wraps past 20.95 m, far outside the lane.
RADARS = {
  "ford": {"FORD_CADS"},
  "gm": {"gm_global_a_object"},
  "honda": {"acura_ilx_2016_nidec", "honda_bosch_a_radar"},
  "rivian": {"rivian_mando_front_radar_generated"},
  "tesla": {"tesla_radar_continental_generated", "tesla_radar_bosch_generated"},
  "toyota": {"toyota_tss2_adas", "toyota_adas", "toyota_radar_dsu_tssp"},
  "volkswagen": {"vw_meb_generated", "vw_meb_2024_generated"},
  "volvo": {"ESR"},
}


def _hyundai_scale(cp):
  from opendbc.car.hyundai import radar_interface as radar
  from opendbc.car.hyundai.values import HyundaiFlags
  if radar.stinger_2022_radar(cp):
    return 1.
  if (cp.carFingerprint in radar.CAMERA_RADAR_PLATFORMS and cp.flags & HyundaiFlags.CANFD_CAMERA_SCC and
      not cp.flags & (HyundaiFlags.CANFD_LKA_STEER_MSG | HyundaiFlags.CANFD_ANGLE_STEERING) and radar.camera_radar_lateral_sign(cp.carFw)):
    return 1.
  dbc = radar.radar_dbc(cp)
  if dbc in ("hyundai_kia_mando_front_radar_generated", radar.HYUNDAI_G90_RADAR_DBC):
    return 2.  # The receiver halves lateral offsets for normal vision matching.
  if dbc in (radar.HYUNDAI_MRR30_RADAR_DBC, radar.HYUNDAI_MRR35_RADAR_DBC, radar.HYUNDAI_GV70_RADAR_DBC, "hyundai_mrrevo14f_radar_generated"):
    return 1.
  return 0.


def profile(cp) -> tuple[str, float] | None:
  if (not getattr(cp, "openpilotLongitudinalControl", False) or getattr(cp, "radarUnavailable", True) or
      cp.passive or cp.dashcamOnly or cp.notCar or not getattr(cp, "safetyConfigs", None)):
    return None
  platform = values.PLATFORMS.get(getattr(cp, "carFingerprint", None))
  if platform is None or (cp.brand not in RADARS and cp.brand != "hyundai") or not isinstance(platform, getattr(values, cp.brand.upper())):
    return None
  active = [cfg for cfg in cp.safetyConfigs if cfg.safetyModel != structs.CarParams.SafetyModel.noOutput]
  if len(active) != 1 or not str(active[0].safetyModel).startswith(cp.brand):
    return None
  if cp.brand == "hyundai":
    scale = _hyundai_scale(cp)
    return (KEY, scale) if scale else None
  if cp.brand == "toyota" and cp.flags & ToyotaFlags.ARS510_RADAR:
    # These platforms list no radar DBC: the ARS510 receiver brings its own.
    if (not ars510_supported(cp) or cp.flags & ToyotaFlags.DISABLE_RADAR or
        active[0].safetyParam & ToyotaSafetyFlags.STOCK_LONGITUDINAL):
      return None
    return TOYOTA_KEY, 1.
  dbc = platform.config.dbc_dict.get(Bus.radar)
  if dbc not in RADARS.get(cp.brand, ()):
    return None
  if cp.brand == "toyota":
    if (cp.flags & (ToyotaFlags.ARS510_RADAR | ToyotaFlags.DISABLE_RADAR | ToyotaFlags.RADAR_ACC) or
        active[0].safetyParam & ToyotaSafetyFlags.STOCK_LONGITUDINAL):
      return None
    if dbc == "toyota_tss2_adas" and cp.flags & ToyotaFlags.TSS2:
      return TOYOTA_KEY, 1.
  return KEY, 1.


def selected(params, cp) -> float:
  try:
    config = profile(cp)
    if (config and read_saved(params, config[0], 8) == (b"1", True) and
        all(read_saved(params, key, 8) in ((None, True), (b"0", True)) for key in ("SafeMode", "UseVOACC"))):
      return config[1]
  except (AttributeError, OSError, TypeError, ValueError):
    pass
  return 0.


def _path_extension(position, geometry):
  # Require the path to agree with the last predicted lane corridor. Its
  # direction is a veto on a diverging plan, never a substitute for the plan.
  lx, ly, rx, ry = geometry
  px, py, std = tuple(position.x), tuple(position.y), tuple(position.yStd)
  if (not len(px) == len(py) == len(std) == len(lx) or px[0] > 192. or
      not all(math.isfinite(v) for v in px + py + std) or any(v < 0. for v in std) or
      any(b <= a for a, b in zip(px, px[1:], strict=False))):
    return None
  left, right = _at(lx, ly, 192.), _at(rx, ry, 192.)
  center = (left + right) / 2.
  if not (2.6 <= right - left <= 4.5 and abs(_at(px, py, 192.) - center) <= .5):
    return None
  previous = (_at(lx, ly, 172.) + _at(rx, ry, 172.)) / 2.
  return px, py, std, center, (center - previous) / 20.


class FarLead:
  def __init__(self, lateral_scale=1.):
    self.lateral_scale = lateral_scale
    self.history = {}
    self.last_stamp = 0
    self.last_normal_stamp = 0
    self.confirmed = None

  def update(self, sm, tracks, state, valid, clocks, radar_to_camera):
    previous, self.history = self.history, {}
    confirmed, self.confirmed = self.confirmed, None
    if not valid or clocks is None or any(state.radarErrors.to_dict().values()):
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
    # Prequalify distant traffic behind a normal lead without filling brief dropouts.
    normal = state.leadOne.present or state.leadTwo.present
    if normal:
      self.last_normal_stamp = stamp
      if not any(t.dRel > 150. for t in tracks.values()):
        return
    if stamp - self.last_stamp > 125_000_000:
      previous = {}
    self.last_stamp = stamp
    geometry = _geometry(model)
    if geometry is None:
      return
    lx, ly, rx, ry = geometry
    line_end = min(lx[-1], rx[-1], 192.)
    end = min(model.position.x[-1], 230.)
    path = None
    if line_end == 192. and end > line_end and any(line_end < t.dRel + radar_to_camera <= end for t in tracks.values()):
      path = _path_extension(model.position, geometry)
    closest = None
    anchor = None
    for track in tracks.values():
      if normal and track.dRel <= 150.:
        continue
      old = previous.get(track.identifier)
      if not getattr(track, "measured", True) and (old is None or old[1] != stamp):
        continue
      y = track.yRel * self.lateral_scale
      x = track.dRel + radar_to_camera
      if not (50. < track.dRel and x <= end and track.vRel < 0. and min(track.vLead, track.vLeadK) > 10. / 3.6 and
              all(math.isfinite(v) for v in (track.vRel, track.vLead, track.vLeadK, track.aLeadK, track.aLeadTau.x))):
        continue
      beyond = x > line_end
      if beyond:
        if path is None:
          continue
        px, py, std, center, slope = path
        target = _at(px, py, x)
        if not (0. < _at(px, std, x) <= .6 and abs(target - (center + slope * (x - 192.))) <= 1.2 and abs(-y - target) <= 1.2):
          continue
        inside = True
      else:
        left, right = _at(lx, ly, x), _at(rx, ry, x)
        if not (2.6 <= right - left <= 4.5 and left < -y < right):
          continue
        # Lane predictions can move around a steady return. Only retain a live, in-lane
        # track near its last well-inside position while the lane boundary fluctuates.
        inside = left + .5 < -y < right - .5
        if not inside and not (confirmed and confirmed[0] == track.identifier and track.identifier in previous and
                               abs(y - confirmed[1]) < .5):
          continue
      # Count distinct radar observations. Model updates can reuse the same radar packet.
      since, last, count, distance, speed, lateral, moved = old or (stamp, stamp, 1, track.dRel, track.vRel, y, stamp)
      if stamp > last:
        expected = distance + speed * (stamp - last) * 1e-9
        if abs(track.dRel - expected) > 1.5 or abs(speed - track.vRel) > 2. or abs(y - lateral) > 1.:
          since, count, moved = stamp, 0, stamp
        if track.dRel != distance:
          moved = stamp
        elif stamp - moved >= 250_000_000:
          continue
        count += 1
      self.history[track.identifier] = since, stamp, count, track.dRel, track.vRel, y, moved
      if (count >= (20 if beyond else 10) and stamp - since >= (1_000_000_000 if beyond else 500_000_000) and
          (closest is None or track.dRel < closest.dRel)):
        closest = track
        anchor = y if inside else confirmed[1]
    if closest is not None and not normal and stamp - self.last_normal_stamp >= 150_000_000:
      self.confirmed = closest.identifier, anchor
      lead = closest.get_RadarState()
      lead["yRel"] = closest.yRel * self.lateral_scale
      state.leadOne = lead
