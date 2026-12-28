import numpy as np
from typing import cast
from collections import defaultdict, deque
from math import cos, sin
from dataclasses import dataclass
from opendbc.can import CANParser
from opendbc.car import Bus, structs
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.ford.fordcan import CanBus
from opendbc.car.ford.values import CAR, DBC, FORD_CANFD_CARS, FordFlags, RADAR
from opendbc.car.interfaces import RadarInterfaceBase

DELPHI_ESR_RADAR_MSGS = list(range(0x500, 0x540))

DELPHI_MRR_RADAR_START_ADDR = 0x120
DELPHI_MRR_RADAR_HEADER_ADDR = 0x174  # MRR_Header_SensorCoverage
DELPHI_MRR_RADAR_MSG_COUNT = 64

DELPHI_MRR_RADAR_RANGE_COVERAGE = {0: 42, 1: 164, 2: 45, 3: 175}  # scan index to detection range (m)
DELPHI_MRR_MIN_LONG_RANGE_DIST = 30  # meters
DELPHI_MRR_CLUSTER_THRESHOLD = 5  # meters, lateral distance and relative velocity are weighted
DELPHI_MRR_RADAR_UNAVAILABLE_HOLD_FRAMES = 33  # BluePilot: ~1 s hold after Reverse -> Drive un-freeze
STEER_ASSIST_DATA_ADDR = 0x3D7
STEER_ASSIST_RATE_HZ = 20
STEER_ASSIST_MIN_SAMPLES = 4  # distance is in 0.1 m steps, 2 m/s per frame
STEER_ASSIST_BRIDGE_FRAMES = 20
STEER_ASSIST_BRIDGE_DIST = 3.
RAW_VREL_MATCH_DIST, RAW_VREL_MATCH_LATERAL = 1.5, 1.5
RAW_VREL_MAX_JUMP = 5.  # roadside clutter beside a moving lead reads about -v_ego

RAW_RADAR_MSG_COUNT = 22
RAW_RADAR_LAST_ADDR = DELPHI_MRR_RADAR_START_ADDR + RAW_RADAR_MSG_COUNT - 1
RAW_RADAR_MAX_LATERAL = 12.  # m
RAW_RADAR_HOLD_NS = 500_000_000
# radarState.lead*.radarTrackId is Int32
RAW_RADAR_TRACK_ID_BASE = 1 << 30
RAW_RADAR_TRACK_ID_SPAN = 1 << 30
# (lateral m, lateral per m of range) of raw detections vs the aligned Ford target, fit on 6 Lightning drives
RAW_LATERAL_PRIOR = {CAR.FORD_F_150_LIGHTNING_MK1: (-.26, -.0059)}
RAW_LATERAL_PRIOR_WEIGHT = 50.
RAW_LATERAL_FORGET = .9995
RAW_LATERAL_GATE_NEAR, RAW_LATERAL_GATE_FAR, RAW_LATERAL_SETTLE = .8, 2., 300
RAW_LATERAL_MIN_DIST, RAW_LATERAL_MAX_DIST = 8., 100.
RAW_LATERAL_MATCH = 2.5


def raw_radar_enabled(CP) -> bool:
  return (CP.carFingerprint in (CAR.FORD_F_150_LIGHTNING_MK1, CAR.FORD_MUSTANG_MACH_E_MK1) and bool(CP.flags & FordFlags.CANFD) and
          not CP.radarUnavailable and DBC[CP.carFingerprint].get(Bus.radar) == RADAR.STEER_ASSIST_DATA)


# Mach-E keeps raw Doppler for its Ford target only: raw ranging there quadrupled lead source switches for no smoothing gain
def raw_radar_lead_enabled(CP) -> bool:
  return raw_radar_enabled(CP) and CP.carFingerprint == CAR.FORD_F_150_LIGHTNING_MK1


@dataclass
class Cluster:
  dRel: float = 0.0
  yRel: float = 0.0
  vRel: float = 0.0
  trackId: int = 0


def cluster_points(pts_l: list[list[float]], pts2_l: list[list[float]], max_dist: float) -> list[int]:
  """
  Clusters a collection of points based on another collection of points. This is useful for correlating clusters through time.
  Points in pts2 not close enough to any point in pts are assigned -1.
  Args:
    pts_l: List of points to base the new clusters on
    pts2_l: List of points to cluster using pts
    max_dist: Max distance from cluster center to candidate point

  Returns:
    List of cluster indices for pts2 that correspond to pts
  """

  if not len(pts2_l):
    return []

  if not len(pts_l):
    return [-1] * len(pts2_l)

  max_dist_sq = max_dist ** 2
  pts = np.array(pts_l)
  pts2 = np.array(pts2_l)

  # Compute squared norms
  pts_norm_sq = np.sum(pts ** 2, axis=1)
  pts2_norm_sq = np.sum(pts2 ** 2, axis=1)

  # Compute squared Euclidean distances using the identity
  # dist_sq[i, j] = ||pts2[i]||^2 + ||pts[j]||^2 - 2 * pts2[i] . pts[j]
  dist_sq = pts2_norm_sq[:, np.newaxis] + pts_norm_sq[np.newaxis, :] - 2 * np.dot(pts2, pts.T)
  dist_sq = np.maximum(dist_sq, 0.0)

  # Find the closest cluster for each point and assign its index
  closest_clusters = np.argmin(dist_sq, axis=1)
  closest_dist_sq = dist_sq[np.arange(len(pts2)), closest_clusters]
  cluster_idxs = np.where(closest_dist_sq < max_dist_sq, closest_clusters, -1)

  return cast(list[int], cluster_idxs.tolist())


def _create_delphi_esr_radar_can_parser(CP) -> CANParser:
  msg_n = len(DELPHI_ESR_RADAR_MSGS)
  messages = list(zip(DELPHI_ESR_RADAR_MSGS, [20] * msg_n, strict=True))

  return CANParser(RADAR.DELPHI_ESR, messages, CanBus(CP).radar)


def _create_delphi_mrr_radar_can_parser(CP) -> CANParser:
  messages = [
    ("MRR_Header_InformationDetections", 33),
    ("MRR_Header_SensorCoverage", 33),
  ]

  for i in range(1, DELPHI_MRR_RADAR_MSG_COUNT + 1):
    msg = f"MRR_Detection_{i:03d}"
    messages += [(msg, 33)]

  return CANParser(RADAR.DELPHI_MRR, messages, CanBus(CP).radar)


def _create_steer_assist_radar_can_parser(CP) -> CANParser:
  return CANParser(RADAR.STEER_ASSIST_DATA, [("Steer_Assist_Data", 20)], CanBus(CP).camera)


class LateralOffset:
  def __init__(self, offset: float, slope: float):
    self.p = np.diag([RAW_LATERAL_PRIOR_WEIGHT, RAW_LATERAL_PRIOR_WEIGHT * 40. ** 2])
    self.q = self.p @ np.array([offset, slope])
    self.samples = 0

  def estimate(self) -> tuple[float, float]:
    offset, slope = np.linalg.solve(self.p, self.q)
    return float(offset), float(slope)

  def update(self, distance: float, residual: float) -> None:
    offset, slope = self.estimate()
    gate = RAW_LATERAL_GATE_NEAR + (RAW_LATERAL_GATE_FAR - RAW_LATERAL_GATE_NEAR) * np.exp(-self.samples / RAW_LATERAL_SETTLE)
    if abs(residual - offset - slope * distance) > gate:
      return
    x = np.array([1., distance])
    self.p = RAW_LATERAL_FORGET * self.p + np.outer(x, x)
    self.q = RAW_LATERAL_FORGET * self.q + x * residual
    self.samples += 1


class RawRadar:
  """Ported from BluePilot 4's DELPHI_MRR_64 parser. Scans 2 and 3 are the +-60 m/s Doppler modes."""

  def __init__(self, CP):
    messages = [(f"MRR_Detection_{i:03d}", 20) for i in range(1, RAW_RADAR_MSG_COUNT + 1)]
    # Decode only fields consumed by the raw-track scan. CANParser still validates counters and checksums.
    fields = ("CAN_SCAN_INDEX_2LSB", "CAN_DET_VALID_LEVEL", "CAN_DET_RANGE", "CAN_DET_AZIMUTH", "CAN_DET_RANGE_RATE")
    signals = {name: [f"{field}_{i:02d}_{j:02d}" for j in range(1, (6 if i < RAW_RADAR_MSG_COUNT else 3) + 1)
                      for field in fields] for i, (name, _) in enumerate(messages, 1)}
    self.rcp = CANParser(RADAR.DELPHI_MRR_64, messages, CanBus(CP).radar, signals=signals)
    self.updated_messages: set[int] = set()
    self.points: list[list[float]] = []
    self.clusters: list[Cluster] = []
    self.track_id = 0
    self.last_good_nanos = 0
    self.pts: list[structs.RadarData.RadarPoint] = []
    self.lateral = LateralOffset(*RAW_LATERAL_PRIOR.get(CP.carFingerprint, (0., 0.)))
    self.scan_offset = self.lateral.estimate()
    self.detections: list[tuple[float, float]] = []
    self.detections_fresh = False

  def update(self, can_strings) -> None:
    self.updated_messages.update(self.rcp.update(can_strings))
    now = can_strings[-1][0] if len(can_strings) else self.last_good_nanos
    if RAW_RADAR_LAST_ADDR in self.updated_messages:
      self.updated_messages.clear()
      if self.rcp.can_valid:
        self.last_good_nanos = now
        self._scan()
        return
      self.points = []
    if now - self.last_good_nanos > RAW_RADAR_HOLD_NS:
      self.points = []
      self.clusters = []
      self.pts = []

  def _scan(self) -> None:
    header = int(self.rcp.vl["MRR_Detection_001"]["CAN_SCAN_INDEX_2LSB_01_01"])
    if header not in (2, 3):
      return
    offset, slope = self.scan_offset

    for ii in range(1, RAW_RADAR_MSG_COUNT + 1):
      msg = self.rcp.vl[f"MRR_Detection_{ii:03d}"]
      for iii in range(1, (6 if ii < RAW_RADAR_MSG_COUNT else 3) + 1):
        if msg[f"CAN_SCAN_INDEX_2LSB_{ii:02d}_{iii:02d}"] != header or not msg[f"CAN_DET_VALID_LEVEL_{ii:02d}_{iii:02d}"]:
          continue
        dist = msg[f"CAN_DET_RANGE_{ii:02d}_{iii:02d}"]
        # Long range measurement mode is more sensitive and can detect the road surface
        if header == 3 and dist < DELPHI_MRR_MIN_LONG_RANGE_DIST:
          continue
        azimuth = msg[f"CAN_DET_AZIMUTH_{ii:02d}_{iii:02d}"]
        d_rel = cos(azimuth) * dist
        y_rel = sin(azimuth) * dist - offset - slope * d_rel  # left is positive in this format
        if abs(y_rel) > RAW_RADAR_MAX_LATERAL:
          continue
        self.points.append([d_rel, y_rel * 2, msg[f"CAN_DET_RANGE_RATE_{ii:02d}_{iii:02d}"] * 2])

    if header == 3:
      self.detections = [(p[0], p[1] / 2 + offset + slope * p[0]) for p in self.points]
      self.detections_fresh = True
      self._cluster()
      self.scan_offset = self.lateral.estimate()

  def learn_lateral(self, distance: float, y_rel: float) -> None:
    if not self.detections_fresh or not RAW_LATERAL_MIN_DIST <= distance <= RAW_LATERAL_MAX_DIST:
      return
    self.detections_fresh = False
    offset, slope = self.lateral.estimate()
    expected = y_rel + offset + slope * distance
    matched = [y for d, y in self.detections if abs(d - distance) < max(2., .05 * distance) and abs(y - expected) < RAW_LATERAL_MATCH]
    if matched:
      self.lateral.update(distance, sum(matched) / len(matched) - y_rel)

  def _cluster(self) -> None:
    prev_keys = [[c.dRel, c.yRel * 2, c.vRel * 2] for c in self.clusters]
    labels = cluster_points(prev_keys, self.points, DELPHI_MRR_CLUSTER_THRESHOLD)

    points_by_track_id = defaultdict(list)
    for idx, label in enumerate(labels):
      if label != -1:
        points_by_track_id[self.clusters[label].trackId].append(self.points[idx])
      else:
        points_by_track_id[self.track_id].append(self.points[idx])
        self.track_id += 1

    self.clusters = []
    self.pts = []
    for track_id, pts in points_by_track_id.items():
      d_rel = [p[0] for p in pts]
      y_rel = sum(p[1] for p in pts) / len(pts) / 2
      v_rel = sum(p[2] for p in pts) / len(pts) / 2
      self.clusters.append(Cluster(dRel=sum(d_rel) / len(d_rel), yRel=y_rel, vRel=v_rel, trackId=track_id))

      pt = structs.RadarData.RadarPoint()
      pt.trackId = RAW_RADAR_TRACK_ID_BASE + track_id % RAW_RADAR_TRACK_ID_SPAN
      pt.dRel = min(d_rel)
      pt.yRel = y_rel
      pt.vRel = v_rel
      self.pts.append(pt)
    self.points = []


class RadarInterface(RadarInterfaceBase):
  def __init__(self, CP):
    super().__init__(CP)

    self.points: list[list[float]] = []
    self.clusters: list[Cluster] = []
    self.generic_canfd_lead = (CP.carFingerprint in FORD_CANFD_CARS and bool(CP.flags & FordFlags.CANFD) and
                               not CP.flags & ~int(FordFlags.CANFD | FordFlags.HAS_BSM))
    self.v_rel_history: deque[float] = deque(maxlen=STEER_ASSIST_RATE_HZ)
    self.lost_point: structs.RadarData.RadarPoint | None = None
    self.lost_frames = 0

    self.updated_messages = set()
    self.radar = DBC[CP.carFingerprint].get(Bus.radar)
    self.scan_index_invalid_cnt = 0
    self.radar_unavailable_cnt = 0
    self.radar_absent_cnt = 0
    self.radar_working = False
    self._radar_absent_logged = False
    self.prev_headerScanIndex = 0
    self.short_scan_seen = False
    self.radar_unavailable_hold_frames = 0  # BluePilot: CD6 Reverse -> Drive radar hold
    if CP.radarUnavailable:
      self.rcp = None
    elif self.radar == RADAR.DELPHI_ESR:
      self.rcp = _create_delphi_esr_radar_can_parser(CP)
      self.trigger_msg = DELPHI_ESR_RADAR_MSGS[-1]
      self.valid_cnt = {key: 0 for key in DELPHI_ESR_RADAR_MSGS}
    elif self.radar == RADAR.DELPHI_MRR:
      self.rcp = _create_delphi_mrr_radar_can_parser(CP)
      self.trigger_msg = DELPHI_MRR_RADAR_HEADER_ADDR
    elif self.radar == RADAR.STEER_ASSIST_DATA:
      self.rcp = _create_steer_assist_radar_can_parser(CP)
      self.trigger_msg = STEER_ASSIST_DATA_ADDR
    else:
      raise ValueError(f"Unsupported radar: {self.radar}")
    self.raw = RawRadar(CP) if raw_radar_enabled(CP) else None

  def update(self, can_strings):
    if self.rcp is None:
      return super().update(None)

    vls = self.rcp.update(can_strings)
    self.updated_messages.update(vls)
    if self.raw is not None:
      self.raw.update(can_strings)

    if self.trigger_msg not in self.updated_messages:
      # BluePilot #170: detect a permanently silent radar bus (~5 s at 100 Hz) on a Ford that
      # fingerprinted as radar-equipped but physically lacks ACC/radar hardware. A radar_working
      # latch guarantees a radar that worked and later dropped out never trips this detector.
      if not self.radar_working:
        self.radar_absent_cnt += 1
        if self.radar_absent_cnt >= 500:
          if not self._radar_absent_logged:
            self._radar_absent_logged = True
            from opendbc.car.carlog import carlog
            carlog.warning("Ford radar bus silent for 5 s — vehicle may not have ACC/radar hardware")
          ret = structs.RadarData()
          ret.errors.wrongConfig = True
          return ret
      return None
    self.updated_messages.clear()
    self.radar_working = True
    self.radar_absent_cnt = 0

    ret = structs.RadarData()
    if not self.rcp.can_valid:
      ret.errors.canError = True

    if self.radar == RADAR.DELPHI_ESR:
      self._update_delphi_esr()
    elif self.radar == RADAR.DELPHI_MRR:
      _update = self._update_delphi_mrr(ret)
      if not _update:
        return None
    elif self.radar == RADAR.STEER_ASSIST_DATA:
      self._update_steer_assist()

    ret.points = list(self.pts.values()) + (self.raw.pts if self.raw is not None else [])
    return ret

  def _update_steer_assist(self):
    if self.generic_canfd_lead:
      self._update_generic_steer_assist()
      return
    msg = self.rcp.vl["Steer_Assist_Data"]
    dist = msg["CmbbObjDistLong_L_Actl"]
    vel = msg["CmbbObjRelLong_V_Actl"]
    if not self.rcp.can_valid or msg["CmbbObjConfdnc_D_Stat"] <= 0 or dist <= 0 or dist >= 102.15 or vel >= 0.05:
      self.pts.pop(0, None)
      return
    if 0 not in self.pts:
      self.pts[0] = structs.RadarData.RadarPoint()
      self.pts[0].trackId = self.track_id
      self.track_id += 1
    self.pts[0].dRel = dist
    self.pts[0].yRel = 0.
    self.pts[0].vRel = vel

  def _update_generic_steer_assist(self):
    # Preserve source-owned camera leads with current health, sentinel, and distance gates.
    msg = self.rcp.vl["Steer_Assist_Data"]
    distance = msg["CmbbObjDistLong_L_Actl"]
    y_rel = msg["CmbbObjDistLat_L_Actl"]
    if (not self.rcp.can_valid or msg["CmbbObjConfdnc_D_Stat"] <= 0 or
        distance <= 0 or distance >= 102.15 or y_rel >= 25.45):
      lost = self.pts.pop(0, None)
      if lost is not None:
        self.lost_point, self.lost_frames = lost, 0
      self.lost_frames += 1
      if self.lost_frames > STEER_ASSIST_BRIDGE_FRAMES:
        self.lost_point = None
        self.v_rel_history.clear()
      return
    velocity = msg["CmbbObjRelLong_V_Actl"]
    previous = self.pts.get(0)
    frames = 1
    expected = previous.dRel if previous is not None else 0.
    if previous is None and self.lost_point is not None:
      frames = self.lost_frames + 1
      expected = self.lost_point.dRel + self.lost_point.vRel * frames / STEER_ASSIST_RATE_HZ
      if abs(expected - distance) < STEER_ASSIST_BRIDGE_DIST:
        previous = self.pts[0] = self.lost_point
    self.lost_point = None
    if previous is None:
      self.v_rel_history.clear()
      self.pts[0] = structs.RadarData.RadarPoint()
      self.pts[0].trackId = self.track_id
      self.track_id += 1
    elif abs(velocity) < 1e-2:
      self.v_rel_history.extend([(distance - previous.dRel) / frames] * frames)
      velocity = sum(self.v_rel_history) * STEER_ASSIST_RATE_HZ / max(len(self.v_rel_history), STEER_ASSIST_MIN_SAMPLES)
    else:
      self.v_rel_history.clear()
    if abs(msg["CmbbObjRelLong_V_Actl"]) < 1e-2 and len(self.v_rel_history) < STEER_ASSIST_RATE_HZ:
      velocity = self._raw_doppler(distance, y_rel, velocity, previous.vRel if previous is not None else None)
    if previous is not None and (abs(previous.vRel - velocity) > 2.0 or abs(expected - distance) > 5.0):
      self.pts[0].trackId = self.track_id
      self.track_id += 1
      self.v_rel_history.clear()
    self.pts[0].dRel = distance
    self.pts[0].yRel = y_rel
    self.pts[0].vRel = velocity
    if self.raw is not None:
      self.raw.learn_lateral(distance, y_rel)

  def _raw_doppler(self, distance: float, y_rel: float, fallback: float, last_v_rel: float | None) -> float:
    if self.raw is None:
      return fallback
    matches = [p for p in self.raw.pts if abs(p.dRel - distance) < max(RAW_VREL_MATCH_DIST, .1 * distance) and
               abs(p.yRel - y_rel) < RAW_VREL_MATCH_LATERAL and
               (last_v_rel is None or abs(p.vRel - last_v_rel) < RAW_VREL_MAX_JUMP)]
    if not matches:
      return fallback
    return min(matches, key=lambda p: abs(p.dRel - distance)).vRel

  def _update_delphi_esr(self):
    for ii in sorted(self.updated_messages):
      cpt = self.rcp.vl[ii]

      if cpt['X_Rel'] > 0.00001:
        self.valid_cnt[ii] = 0    # reset counter

      if cpt['X_Rel'] > 0.00001:
        self.valid_cnt[ii] += 1
      else:
        self.valid_cnt[ii] = max(self.valid_cnt[ii] - 1, 0)
      #print ii, self.valid_cnt[ii], cpt['VALID'], cpt['X_Rel'], cpt['Angle']

      # radar point only valid if there have been enough valid measurements
      if self.valid_cnt[ii] > 0:
        if ii not in self.pts:
          self.pts[ii] = structs.RadarData.RadarPoint()
          self.pts[ii].trackId = self.track_id
          self.track_id += 1
        self.pts[ii].dRel = cpt['X_Rel']  # from front of car
        self.pts[ii].yRel = cpt['X_Rel'] * cpt['Angle'] * CV.DEG_TO_RAD  # in car frame's y axis, left is positive
        self.pts[ii].vRel = cpt['V_Rel']
      else:
        if ii in self.pts:
          del self.pts[ii]

  def _update_delphi_mrr(self, ret: structs.RadarData):
    headerScanIndex = int(self.rcp.vl["MRR_Header_InformationDetections"]['CAN_SCAN_INDEX']) & 0b11

    # In reverse, the radar continually sends the last messages. Mark this as invalid
    if (self.prev_headerScanIndex + 1) % 4 != headerScanIndex:
      self.radar_unavailable_cnt += 1
    else:
      self.radar_unavailable_cnt = 0
    self.prev_headerScanIndex = headerScanIndex

    if self.radar_unavailable_cnt >= 5:
      self.pts.clear()
      self.points.clear()
      self.clusters.clear()
      self.short_scan_seen = False
      ret.errors.radarUnavailableTemporary = True
      self.radar_unavailable_hold_frames = DELPHI_MRR_RADAR_UNAVAILABLE_HOLD_FRAMES
      return True

    # BluePilot: on CD6 Explorer/Aviator Delphi MRR, scan index un-freezes 0.6-0.9 s before valid
    # detections return after Reverse -> Drive. Hold radarUnavailableTemporary to prevent glitches.
    if self.radar_unavailable_hold_frames > 0:
      self.radar_unavailable_hold_frames -= 1
      self.pts.clear()
      self.points.clear()
      self.clusters.clear()
      self.short_scan_seen = False
      ret.errors.radarUnavailableTemporary = True
      return True

    # Use both scan pairs: (0, 1) [+-71 m/s Doppler] and (2, 3) [+-60 m/s Doppler] so radar
    # publishes at 16.67 Hz (60 ms, matching ret.radarDelay) instead of 8.33 Hz (120 ms).
    # Clear any partial-pair points at the start of each short-range scan (0 or 2).
    if headerScanIndex in (0, 2):
      self.points.clear()
      self.short_scan_seen = True

    if DELPHI_MRR_RADAR_RANGE_COVERAGE[headerScanIndex] != int(self.rcp.vl["MRR_Header_SensorCoverage"]["CAN_RANGE_COVERAGE"]):
      self.scan_index_invalid_cnt += 1
    else:
      self.scan_index_invalid_cnt = 0

    # Rarely MRR_Header_InformationDetections can fail to send a message. The scan index is skipped in this case
    if self.scan_index_invalid_cnt >= 5:
      ret.errors.wrongConfig = True

    for ii in range(1, DELPHI_MRR_RADAR_MSG_COUNT + 1):
      msg = self.rcp.vl[f"MRR_Detection_{ii:03d}"]

      # SCAN_INDEX rotates through 0..3 on each message for different measurement modes
      # Indexes 0 and 2 have a max range of ~40m, 1 and 3 are ~170m (MRR_Header_SensorCoverage->CAN_RANGE_COVERAGE)
      # Indexes 0 and 1 have a Doppler coverage of +-71 m/s, 2 and 3 have +-60 m/s
      scanIndex = msg[f"CAN_SCAN_INDEX_2LSB_{ii:02d}"]

      # Throw out old measurements. Very unlikely to happen, but is proper behavior
      if scanIndex != headerScanIndex:
        continue

      valid = bool(msg[f"CAN_DET_VALID_LEVEL_{ii:02d}"])

      # Long range measurement mode is more sensitive and can detect the road surface
      dist = msg[f"CAN_DET_RANGE_{ii:02d}"]  # m [0|255.984]
      if scanIndex in (1, 3) and dist < DELPHI_MRR_MIN_LONG_RANGE_DIST:
        valid = False

      if valid:
        azimuth = msg[f"CAN_DET_AZIMUTH_{ii:02d}"]              # rad [-3.1416|3.13964]
        distRate = msg[f"CAN_DET_RANGE_RATE_{ii:02d}"]          # m/s [-128|127.984]
        dRel = cos(azimuth) * dist                              # m from front of car
        yRel = -sin(azimuth) * dist                             # in car frame's y axis, left is positive

        self.points.append([dRel, yRel * 2, distRate * 2])

    # Cluster and publish after each complete short+long scan pair (0->1 and 2->3) for 16.67 Hz cadence.
    # Never publish an unpaired long-range scan (1 or 3 without a preceding 0 or 2) that would wipe <30 m tracks.
    if headerScanIndex not in (1, 3):
      return False
    if not self.short_scan_seen:
      self.points.clear()
      return False
    self.short_scan_seen = False

    # Cluster points from this cycle against the centroids from the previous cycle
    prev_keys = [[p.dRel, p.yRel * 2, p.vRel * 2] for p in self.clusters]
    labels = cluster_points(prev_keys, self.points, DELPHI_MRR_CLUSTER_THRESHOLD)

    points_by_track_id = defaultdict(list)
    for idx, label in enumerate(labels):
      if label != -1:
        points_by_track_id[self.clusters[label].trackId].append(self.points[idx])
      else:
        points_by_track_id[self.track_id].append(self.points[idx])
        self.track_id += 1

    self.clusters = []
    for idx, (track_id, pts) in enumerate(points_by_track_id.items()):
      dRel = [p[0] for p in pts]
      min_dRel = min(dRel)
      dRel = sum(dRel) / len(dRel)

      yRel = [p[1] for p in pts]
      yRel = sum(yRel) / len(yRel) / 2

      vRel = [p[2] for p in pts]
      vRel = sum(vRel) / len(vRel) / 2

      # FIXME: creating capnp RadarPoint and accessing attributes are both expensive, so we store a dataclass and reuse the RadarPoint
      self.clusters.append(Cluster(dRel=dRel, yRel=yRel, vRel=vRel, trackId=track_id))

      if idx not in self.pts:
        self.pts[idx] = structs.RadarData.RadarPoint()

      self.pts[idx].dRel = min_dRel
      self.pts[idx].yRel = yRel
      self.pts[idx].vRel = vRel
      self.pts[idx].trackId = track_id

    for idx in range(len(points_by_track_id), len(self.pts)):
      del self.pts[idx]

    self.points = []

    return True
