#!/usr/bin/env python3
import math
import numpy as np
from collections import deque
from typing import Any
import os
import secrets
import time

import capnp
from openpilot.cereal import messaging, log
from opendbc.car.ford.radar_interface import RAW_RADAR_TRACK_ID_BASE, raw_radar_enabled, raw_radar_lead_enabled
from opendbc.car.honda.canfd_objects import OBJECT_TRACK_ID_BASE
from opendbc.car.structs import car
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL, Priority, config_realtime_process, set_core_affinity
from openpilot.common.swaglog import cloudlog
from openpilot.common.simple_kalman import KF1D
from openpilot.starpilot.conditional_mode.adjacent import (
  CLOCK_PAIR_MAX_SKEW_NS, MODEL_EOF_MAX_AGE_NS, MODEL_MAX_AGE_NS, SOURCE_MAX_AGE_NS,
  AdjacentFrame, AdjacentObservation, AdjacentTrack, MonoSource, UNKNOWN, evaluate,
)
from openpilot.starpilot.feature_runtime import enabled as feature_enabled
from openpilot.starpilot.longitudinal.toyota_output_policy import corolla_eligible
from openpilot.starpilot.longitudinal.voacc import selected as voacc_selected


# Default lead acceleration decay set to 50% at 1s
_LEAD_ACCEL_TAU = 1.5

# radar tracks

# stationary qualification parameters
V_EGO_STATIONARY = 4.   # no stationary object flag below this speed

ROADSIDE_MAX_SPEED = 1.  # m/s
ROADSIDE_SPEED_GAP = 4.  # m/s
ROADSIDE_PATH_OFFSET, ROADSIDE_EDGE_PATH_OFFSET = 2.5, 1.8  # m
ROADSIDE_EDGE_OFFSET, ROADSIDE_EDGE_STD = 1., .5  # m

RADAR_TO_CAMERA = 1.52  # RADAR is ~ 1.5m ahead from center of mesh frame

RAW_TRACK_MIN_CNT = 5  # 20 Hz updates
RAW_LATERAL_TOL = 2.0  # m
RAW_MATCH_DIST_FRAC, RAW_MATCH_DIST_MIN = 0.25, 5.0  # mirrors match_vision_to_track
RAW_HOLD_DIST_FRAC, RAW_HOLD_DIST_MIN = 0.5, 8.0
RAW_HOLD_LOOSE_FRAMES = 10  # 0.5 s
RAW_CONFLICT_LATERAL, RAW_CONFLICT_DIST = 2.0, 5.0
RAW_FORD_MEMORY = 1.0  # s


def _clock_pair() -> tuple[int, int, int] | None:
  """Return a bounded MONOTONIC/BOOTTIME pair; missing BOOTTIME stays unknown."""
  boot_clock = getattr(time, 'CLOCK_BOOTTIME', None)
  if boot_clock is None:
    return None
  try:
    before = time.monotonic_ns()
    boot = time.clock_gettime_ns(boot_clock)
    after = time.monotonic_ns()
  except OSError:
    return None
  return (before + after) // 2, boot, after - before


class KalmanParams:
  def __init__(self, dt: float):
    # Lead Kalman Filter params, calculating K from A, C, Q, R requires the control library.
    # hardcoding a lookup table to compute K for values of radar_ts between 0.01s and 0.2s
    assert dt > .01 and dt < .2, "Radar time step must be between .01s and 0.2s"
    self.A = [[1.0, dt], [0.0, 1.0]]
    self.C = [1.0, 0.0]
    #Q = np.matrix([[10., 0.0], [0.0, 100.]])
    #R = 1e3
    #K = np.matrix([[ 0.05705578], [ 0.03073241]])
    dts = [i * 0.01 for i in range(1, 21)]
    K0 = [0.12287673, 0.14556536, 0.16522756, 0.18281627, 0.1988689,  0.21372394,
          0.22761098, 0.24069424, 0.253096,   0.26491023, 0.27621103, 0.28705801,
          0.29750003, 0.30757767, 0.31732515, 0.32677158, 0.33594201, 0.34485814,
          0.35353899, 0.36200124]
    K1 = [0.29666309, 0.29330885, 0.29042818, 0.28787125, 0.28555364, 0.28342219,
          0.28144091, 0.27958406, 0.27783249, 0.27617149, 0.27458948, 0.27307714,
          0.27162685, 0.27023228, 0.26888809, 0.26758976, 0.26633338, 0.26511557,
          0.26393339, 0.26278425]
    self.K = [[np.interp(dt, dts, K0)], [np.interp(dt, dts, K1)]]


class Track:
  def __init__(self, identifier: int, v_lead: float, kalman_params: KalmanParams):
    self.identifier = identifier
    self.cnt = 0
    self.aLeadTau = FirstOrderFilter(_LEAD_ACCEL_TAU, 0.45, DT_MDL)
    self.K_A = kalman_params.A
    self.K_C = kalman_params.C
    self.K_K = kalman_params.K
    self.kf = KF1D([[v_lead], [0.0]], self.K_A, self.K_C, self.K_K)

  def update(self, d_rel: float, y_rel: float, v_rel: float, v_lead: float):
    # relative values, copy
    self.dRel = d_rel   # LONG_DIST
    self.yRel = y_rel   # -LAT_DIST
    self.vRel = v_rel   # REL_SPEED
    self.vLead = v_lead

    # computed velocity and accelerations
    if self.cnt > 0:
      speed, accel = self.kf.update(self.vLead)
    else:
      (speed,), (accel,) = self.kf.x
    self.vLeadK = float(speed)
    self.aLeadK = float(accel)

    # Learn if constant acceleration
    if abs(self.aLeadK) < 0.5:
      self.aLeadTau.x = _LEAD_ACCEL_TAU
    else:
      self.aLeadTau.update(0.0)

    self.cnt += 1

  def get_RadarState(self, model_prob: float = 0.0):
    return {
      "dRel": float(self.dRel),
      "yRel": float(self.yRel),
      "vRel": float(self.vRel),
      "vLead": float(self.vLead),
      "vLeadK": float(self.vLeadK),
      "aLeadK": float(self.aLeadK),
      "aLeadTau": float(self.aLeadTau.x),
      "present": True,
      "modelProb": model_prob,
      "radar": True,
      "radarTrackId": self.identifier,
    }

  def potential_low_speed_lead(self, v_ego: float, path: tuple[np.ndarray, np.ndarray] | None = None):
    # stop for stuff in front of you and low speed, even without model confirmation
    # Radar points closer than 0.75, are almost always glitches on toyota radars
    if not (v_ego < V_EGO_STATIONARY and 0.75 < self.dRel < 25):
      return False
    y_rel = self.yRel
    if path is not None and len(path[0]) and path[0][-1] >= self.dRel + RADAR_TO_CAMERA:
      y_rel += float(np.interp(self.dRel + RADAR_TO_CAMERA, path[0], path[1]))
    return abs(y_rel) < 1.0

  def roadside(self, v_ego: float, lead_speed: float, path: tuple[np.ndarray, np.ndarray] | None,
               edges: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None) -> bool:
    # a sign or parked car beside the planned path is not the moving car the model sees
    speed, distance = v_ego + self.vRel, self.dRel + RADAR_TO_CAMERA
    if path is None or abs(speed) > ROADSIDE_MAX_SPEED or lead_speed - speed < ROADSIDE_SPEED_GAP or path[0][-1] < distance:
      return False
    offset = abs(self.yRel + float(np.interp(distance, path[0], path[1])))
    if offset > ROADSIDE_PATH_OFFSET:
      return True
    if edges is None or offset < ROADSIDE_EDGE_PATH_OFFSET:
      return False
    x, left, right = edges
    return bool(-self.yRel > np.interp(distance, x, right) + ROADSIDE_EDGE_OFFSET or
                -self.yRel < np.interp(distance, x, left) - ROADSIDE_EDGE_OFFSET)

  def __str__(self):
    ret = f"x: {self.dRel:4.1f}  y: {self.yRel:4.1f}  v: {self.vRel:4.1f}  a: {self.aLeadK:4.1f}"
    return ret


def match_vision_to_track(v_ego: float, lead: capnp._DynamicStructReader, tracks: dict[int, Track]):
  offset_vision_dist = lead.x[0] - RADAR_TO_CAMERA

  # Each Laplacian scale is shared by every track for this vision lead.
  x_std = max(lead.xStd[0], 1e-4)
  vision_y, y_std = -lead.y[0], max(lead.yStd[0], 1e-4)
  vision_v, v_std = lead.v[0], max(lead.vStd[0], 1e-4)

  def prob(c):
    prob_d = math.exp(-abs(c.dRel - offset_vision_dist) / x_std)
    prob_y = math.exp(-abs(c.yRel - vision_y) / y_std)
    prob_v = math.exp(-abs(c.vRel + v_ego - vision_v) / v_std)

    # This isn't exactly right, but it's a good heuristic
    return prob_d * prob_y * prob_v

  track = max(tracks.values(), key=prob)

  # if no 'sane' match is found return -1
  # stationary radar points can be false positives
  dist_sane = abs(track.dRel - offset_vision_dist) < max(offset_vision_dist * .25, 5.0)
  vel_sane = (abs(track.vRel + v_ego - vision_v) < 10) or (v_ego + track.vRel > 3)
  if dist_sane and vel_sane:
    return track
  else:
    return None


def get_RadarState_from_vision(lead_msg: capnp._DynamicStructReader, v_ego: float, model_v_ego: float, lead_prob: float):
  lead_v_rel_pred = lead_msg.v[0] - model_v_ego
  return {
    "dRel": float(lead_msg.x[0] - RADAR_TO_CAMERA),
    "yRel": float(-lead_msg.y[0]),
    "vRel": float(lead_v_rel_pred),
    "vLead": float(v_ego + lead_v_rel_pred),
    "vLeadK": float(v_ego + lead_v_rel_pred),
    "aLeadK": float(lead_msg.a[0]),
    "aLeadTau": 0.3,
    "modelProb": float(lead_prob),
    "present": True,
    "radar": False,
    "radarTrackId": -1,
  }


def get_lead(v_ego: float, ready: bool, tracks: dict[int, Track], lead_msg: capnp._DynamicStructReader,
             model_v_ego: float, lead_prob: float, low_speed_override: bool = True,
             path: tuple[np.ndarray, np.ndarray] | None = None,
             match_path: tuple[np.ndarray, np.ndarray] | None = None,
             edges: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None) -> dict[str, Any]:
  # Determine leads, this is where the essential logic happens
  track = None
  if len(tracks) > 0 and ready and lead_prob > .5:
    candidates = {i: t for i, t in tracks.items() if not t.roadside(v_ego, lead_msg.v[0], match_path, edges)}
    if candidates:
      track = match_vision_to_track(v_ego, lead_msg, candidates)

  lead_dict = {'present': False}
  if track is not None:
    lead_dict = track.get_RadarState(lead_prob)
  elif (track is None) and ready and (lead_prob > .5):
    lead_dict = get_RadarState_from_vision(lead_msg, v_ego, model_v_ego, lead_prob)

  if low_speed_override:
    low_speed_tracks = [c for c in tracks.values() if c.potential_low_speed_lead(v_ego, path)]
    if len(low_speed_tracks) > 0:
      closest_track = min(low_speed_tracks, key=lambda c: c.dRel)

      # Only choose new track if it is actually closer than the previous one
      if (not lead_dict['present']) or (closest_track.dRel < lead_dict['dRel']):
        lead_dict = closest_track.get_RadarState()

  return lead_dict


class FordLeadMemory:
  def __init__(self):
    self.lead: tuple[float, float, float] | None = None
    self.age = 0.

  def update(self, lead_dict: dict[str, Any]) -> None:
    if lead_dict['present'] and lead_dict['radar'] and lead_dict['radarTrackId'] < RAW_RADAR_TRACK_ID_BASE:
      self.lead = (lead_dict['dRel'], lead_dict['yRel'], lead_dict['vRel'])
      self.age = 0.
    else:
      self.age += DT_MDL

  def conflicts(self, track: Track) -> bool:
    if self.lead is None or self.age > RAW_FORD_MEMORY:
      return False
    d_rel, y_rel, v_rel = self.lead
    return abs(y_rel - track.yRel) < RAW_CONFLICT_LATERAL and abs(d_rel + v_rel * self.age - track.dRel) > RAW_CONFLICT_DIST


class RawLeadHold:
  def __init__(self):
    self.track_id: int | None = None
    self.loose_frames = 0


def raw_radar_lead(lead_dict: dict[str, Any], v_ego: float, lead_msg: capnp._DynamicStructReader, lead_prob: float,
                   raw_tracks: dict[int, Track], tracks: dict[int, Track], hold: RawLeadHold,
                   ford_memory: FordLeadMemory) -> dict[str, Any]:
  held_id, hold.track_id = hold.track_id, None
  if not lead_dict['present'] or lead_dict['radar']:
    hold.loose_frames = 0
    return lead_dict
  vision_d = lead_msg.x[0] - RADAR_TO_CAMERA
  vision_y = -lead_msg.y[0]

  def consistent(track: Track, dist_frac: float, dist_min: float) -> bool:
    return (abs(track.yRel - vision_y) < RAW_LATERAL_TOL and abs(track.dRel - vision_d) < max(vision_d * dist_frac, dist_min) and
            (abs(track.vRel + v_ego - lead_msg.v[0]) < 10 or v_ego + track.vRel > 3))

  track = raw_tracks.get(held_id) if held_id is not None else None
  if track is not None and not consistent(track, RAW_MATCH_DIST_FRAC, RAW_MATCH_DIST_MIN):
    hold.loose_frames += 1
    if hold.loose_frames > RAW_HOLD_LOOSE_FRAMES or not consistent(track, RAW_HOLD_DIST_FRAC, RAW_HOLD_DIST_MIN):
      track = None
  else:
    hold.loose_frames = 0
  if track is None:
    hold.loose_frames = 0
    mature = {identifier: t for identifier, t in raw_tracks.items() if t.cnt >= RAW_TRACK_MIN_CNT}
    track = match_vision_to_track(v_ego, lead_msg, mature) if mature else None
    if track is not None and abs(track.yRel - vision_y) >= RAW_LATERAL_TOL:
      track = None
  if track is None or ford_memory.conflicts(track) or any(
      abs(f.yRel - track.yRel) < RAW_CONFLICT_LATERAL and abs(f.dRel - track.dRel) > RAW_CONFLICT_DIST for f in tracks.values()):
    hold.loose_frames = 0
    return lead_dict
  hold.track_id = track.identifier
  return track.get_RadarState(lead_prob)


def _has(message, field: str) -> bool:
  has = getattr(message, '_has', None)
  return has is None or bool(has(field))


def model_path(model, *, until_turned: bool = False) -> tuple[np.ndarray, np.ndarray] | None:
  if not _has(model, 'position'):
    return None
  position = model.position
  if not _has(position, 'x') or not _has(position, 'y'):
    return None
  x, y = np.asarray(position.x, dtype=float), np.asarray(position.y, dtype=float)
  if len(x) < 2 or len(x) != len(y) or not np.isfinite(x).all() or not np.isfinite(y).all():
    return None
  back = np.flatnonzero(x[1:] < x[:-1])
  if len(back):
    if not until_turned or back[0] < 1:
      return None
    x, y = x[:back[0] + 1], y[:back[0] + 1]
  return x, y


def road_edges(model) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
  if len(model.roadEdges) != 2 or len(model.roadEdgeStds) != 2:
    return None
  x, left, right = (np.asarray(values, dtype=float) for values in (model.roadEdges[1].x, model.roadEdges[0].y, model.roadEdges[1].y))
  if len(x) < 2 or not len(x) == len(left) == len(right) or not np.isfinite((x, left, right)).all() or (x[1:] < x[:-1]).any():
    return None
  stds = model.roadEdgeStds
  return x, left if stds[0] < ROADSIDE_EDGE_STD else np.full_like(x, -np.inf), right if stds[1] < ROADSIDE_EDGE_STD else np.full_like(x, np.inf)


class RadarD:
  def __init__(self, delay: float = 0.0, *, adjacent_enabled: bool = False, radar_available: bool = False,
               clock_pair_fn=None, honda_bosch_a_radar: bool = False, use_voacc: bool = False,
               path_aware_low_speed: bool = False, ford_raw_radar: bool = False, ford_raw_lead: bool = True,
               tesla_preap_radar: bool = False, far_lead_scale: float = 0., honda_canfd_lead: bool = False):
    self.far_lead = None
    if far_lead_scale and not use_voacc and radar_available:
      from openpilot.starpilot.longitudinal.far_lead import FarLead
      self.far_lead = FarLead(far_lead_scale)
    self.honda_canfd = None
    if honda_canfd_lead and not use_voacc:
      from openpilot.starpilot.car.honda.canfd_lead import CanfdLeadPolicy
      self.honda_canfd = CanfdLeadPolicy()
    self.use_voacc = use_voacc
    self.path_aware_low_speed = path_aware_low_speed
    self.tracks: dict[int, Track] = {}
    self.ford_raw_radar = ford_raw_radar
    self.ford_raw_lead = ford_raw_radar and ford_raw_lead
    self.raw_tracks: dict[int, Track] = {}
    self.raw_lead_holds = [RawLeadHold(), RawLeadHold()]
    self.ford_lead_memory = [FordLeadMemory(), FordLeadMemory()]
    self.honda_bosch_a = None
    self.tesla_preap = None
    if tesla_preap_radar:
      from openpilot.starpilot.car.tesla.preap_radard import PreAPRadarPolicy
      self.tesla_preap = PreAPRadarPolicy()
    if honda_bosch_a_radar:
      from openpilot.starpilot.car.honda.radar import BoschALeadPolicy
      self.honda_bosch_a = BoschALeadPolicy()
    from opendbc.car.honda.bosch_a_radar import BOSCH_A_FREQ_HZ
    self.kalman_params = KalmanParams(1.0 / BOSCH_A_FREQ_HZ if self.honda_bosch_a is not None else DT_MDL)
    self.lead_prob_filters = [FirstOrderFilter(0.0, 0.2, DT_MDL) for _ in range(2)]

    self.v_ego = 0.0
    self.v_ego_hist = deque([0.0], maxlen=int(round(delay / DT_MDL))+1)
    self.last_v_ego_frame = -1

    self.radar_state: capnp._DynamicStructBuilder | None = None
    self.radar_state_valid = False

    self.ready = False
    self.adjacent_enabled = adjacent_enabled
    self.adjacent_radar_available = radar_available
    self.adjacent_clock_pair_fn = clock_pair_fn or _clock_pair
    self.adjacent_session = secrets.token_hex(16)
    self.adjacent_sequence = 0
    self.adjacent_offset_ns: int | None = None
    self.adjacent_barrier_mono_ns = 0
    self.adjacent_barrier_boot_ns = 0
    self.adjacent_last_mono_ns = 0
    self.adjacent_last_boot_ns = 0
    self.adjacent_observation: AdjacentObservation = UNKNOWN
    self.adjacent_sources: tuple[int, int, int, int] = (0, 0, 0, 0)
    self.adjacent_valid_until_ns = 0

  def _qualified_adjacent(self, sm: messaging.SubMaster, rr: car.RadarData) -> None:
    pair = self.adjacent_clock_pair_fn()
    self.adjacent_observation = UNKNOWN
    self.adjacent_sources = (0, 0, 0, 0)
    self.adjacent_valid_until_ns = 0
    if pair is None or len(pair) != 3:
      return
    now_mono, now_boot, skew = pair
    if not all(type(value) is int for value in pair) or not 0 <= skew <= CLOCK_PAIR_MAX_SKEW_NS:
      return
    offset = now_boot - now_mono
    regressed = now_mono <= self.adjacent_last_mono_ns or now_boot <= self.adjacent_last_boot_ns
    previous_mono, previous_boot = self.adjacent_last_mono_ns, self.adjacent_last_boot_ns
    self.adjacent_last_mono_ns = max(now_mono, previous_mono)
    self.adjacent_last_boot_ns = max(now_boot, previous_boot)
    if (self.adjacent_offset_ns is None or regressed or
        abs(offset - self.adjacent_offset_ns) > max(CLOCK_PAIR_MAX_SKEW_NS, skew * 2)):
      self.adjacent_offset_ns = offset
      self.adjacent_barrier_mono_ns = max(now_mono, previous_mono)
      self.adjacent_barrier_boot_ns = max(now_boot, previous_boot)
      return
    radar_stamp = int(sm.logMonoTime['radarTracks'])
    model_stamp = int(sm.logMonoTime['modelV2'])
    car_stamp = int(sm.logMonoTime['carState'])
    camera_eof = int(sm['modelV2'].timestampEof)
    self.adjacent_sources = (radar_stamp, model_stamp, car_stamp, camera_eof)
    state = self.radar_state
    if state is None:
      return
    primary_ids = frozenset(
      int(getattr(lead, 'radarTrackId', -1)) for lead in (state.leadOne, state.leadTwo)
      if bool(getattr(lead, 'present', False)) and bool(getattr(lead, 'radar', False)) and int(getattr(lead, 'radarTrackId', -1)) >= 0
    )
    frame = AdjacentFrame(
      model=sm['modelV2'],
      tracks=tuple(AdjacentTrack(track.identifier, track.dRel, track.yRel, track.vLead) for track in self.tracks.values()),
      primary_track_ids=primary_ids,
      radar_available=self.adjacent_radar_available,
      radar_valid=bool(sm.valid['radarTracks'] and sm.updated['radarTracks']),
      radar_error_free=not any(rr.errors.to_dict().values()),
      model_valid=bool(sm.valid['modelV2']),
      car_valid=bool(sm.valid['carState']),
      standstill=bool(sm['carState'].standstill),
      ego_speed_mps=self.v_ego,
      radar=MonoSource(radar_stamp, int(sm.recv_time['radarTracks'] * 1e9)),
      model_source=MonoSource(model_stamp, int(sm.recv_time['modelV2'] * 1e9)),
      car=MonoSource(car_stamp, int(sm.recv_time['carState'] * 1e9)),
      model_eof_boot_ns=camera_eof,
      now_mono_ns=now_mono,
      now_boot_ns=now_boot,
      expected_boot_minus_mono_ns=self.adjacent_offset_ns,
      barrier_mono_ns=self.adjacent_barrier_mono_ns,
      barrier_boot_ns=self.adjacent_barrier_boot_ns,
      sample_skew_ns=skew,
    )
    self.adjacent_observation = evaluate(frame)
    if self.adjacent_observation.ambiguous is not None:
      self.adjacent_valid_until_ns = min(
        frame.radar.producer_ns + SOURCE_MAX_AGE_NS,
        frame.radar.receipt_ns + SOURCE_MAX_AGE_NS,
        frame.model_source.producer_ns + MODEL_MAX_AGE_NS,
        frame.model_source.receipt_ns + MODEL_MAX_AGE_NS,
        frame.car.producer_ns + SOURCE_MAX_AGE_NS,
        frame.car.receipt_ns + SOURCE_MAX_AGE_NS,
        frame.model_eof_boot_ns - frame.expected_boot_minus_mono_ns - frame.sample_skew_ns + MODEL_EOF_MAX_AGE_NS,
      )

  def _update_tracks(self, tracks: dict[int, Track], ar_pts: dict[int, list[float]]) -> None:
    # *** remove missing points from meta data ***
    for ids in list(tracks):
      if ids not in ar_pts:
        tracks.pop(ids, None)

    # *** compute the tracks ***
    for ids, rpt in ar_pts.items():
      # align v_ego by a fixed time to align it with the radar measurement
      v_lead = rpt[2] + self.v_ego_hist[0]

      # create the track if it doesn't exist or it's a new track
      if ids not in tracks:
        tracks[ids] = Track(ids, v_lead, self.kalman_params)
      tracks[ids].update(rpt[0], rpt[1], rpt[2], v_lead)

  def update(self, sm: messaging.SubMaster, rr: car.RadarData):
    self.ready = sm.seen['modelV2']

    if sm.recv_frame['carState'] != self.last_v_ego_frame:
      self.v_ego = sm['carState'].vEgo
      self.v_ego_hist.append(self.v_ego)
      self.last_v_ego_frame = sm.recv_frame['carState']

    if self.honda_bosch_a is not None:
      self.honda_bosch_a.update_tracks(sm, rr, self)
    elif self.tesla_preap is not None:
      self.tesla_preap.update_tracks(sm, rr, self)
    else:
      ar_pts = {pt.trackId: [pt.dRel, pt.yRel, pt.vRel] for pt in rr.points if pt.trackId < OBJECT_TRACK_ID_BASE}
      if self.ford_raw_radar:
        if self.ford_raw_lead:
          self._update_tracks(self.raw_tracks, {ids: rpt for ids, rpt in ar_pts.items() if ids >= RAW_RADAR_TRACK_ID_BASE})
        ar_pts = {ids: rpt for ids, rpt in ar_pts.items() if ids < RAW_RADAR_TRACK_ID_BASE}
      self._update_tracks(self.tracks, ar_pts)

    # *** publish radarState ***
    self.radar_state_valid = self.tesla_preap.valid(sm) if self.tesla_preap is not None else sm.all_checks()
    self.radar_state = log.RadarState.new_message()
    self.radar_state.mdMonoTime = sm.logMonoTime['modelV2']
    self.radar_state.radarErrors = rr.errors

    model = sm['modelV2']
    velocity_x = model.velocity.x
    model_v_ego = velocity_x[0] if len(velocity_x) else self.v_ego
    leads_v3 = model.leadsV3
    if len(leads_v3) > 1:
      leads = (leads_v3[0], leads_v3[1])
      for i, lead in enumerate(leads):
        # Asymmetric filter on lead prob to keep lead when uncertain
        lead_prob = lead.prob
        if lead_prob > self.lead_prob_filters[i].x:
          self.lead_prob_filters[i].x = lead_prob
        else:
          self.lead_prob_filters[i].update(lead_prob)

      if self.use_voacc:
        self.radar_state.leadOne = get_lead(self.v_ego, self.ready, {}, leads[0], model_v_ego,
                                          self.lead_prob_filters[0].x, low_speed_override=False)
        self.radar_state.leadTwo = get_lead(self.v_ego, self.ready, {}, leads[1], model_v_ego,
                                          self.lead_prob_filters[1].x, low_speed_override=False)
      elif self.honda_bosch_a is not None:
        self.radar_state.leadOne, self.radar_state.leadTwo = self.honda_bosch_a.leads(sm, self, model_v_ego)
      elif self.tesla_preap is not None:
        self.radar_state.leadOne, self.radar_state.leadTwo = self.tesla_preap.leads(sm, self, model_v_ego, get_RadarState_from_vision)
      else:
        low_speed = self.v_ego < V_EGO_STATIONARY and bool(self.tracks)
        roadside = any(abs(self.v_ego + track.vRel) <= ROADSIDE_MAX_SPEED for track in self.tracks.values()) and any(
          len(lead.v) and lead.v[0] >= ROADSIDE_SPEED_GAP - ROADSIDE_MAX_SPEED for lead in leads)
        edges = road_edges(model) if roadside else None
        path = model_path(model) if low_speed and self.path_aware_low_speed else None
        match_path = model_path(model, until_turned=True) if roadside else None
        lead_one = get_lead(self.v_ego, self.ready, self.tracks, leads[0], model_v_ego, self.lead_prob_filters[0].x,
                            low_speed_override=low_speed,
                            path=path, match_path=match_path, edges=edges)
        lead_two = get_lead(self.v_ego, self.ready, self.tracks, leads[1], model_v_ego,
                            self.lead_prob_filters[1].x, low_speed_override=False, match_path=match_path, edges=edges)
        if self.ford_raw_lead:
          self.ford_lead_memory[0].update(lead_one)
          self.ford_lead_memory[1].update(lead_two)
          lead_one = raw_radar_lead(lead_one, self.v_ego, leads[0], self.lead_prob_filters[0].x,
                                    self.raw_tracks, self.tracks, self.raw_lead_holds[0], self.ford_lead_memory[0])
          lead_two = raw_radar_lead(lead_two, self.v_ego, leads[1], self.lead_prob_filters[1].x,
                                    self.raw_tracks, self.tracks, self.raw_lead_holds[1], self.ford_lead_memory[1])
        self.radar_state.leadOne = lead_one
        self.radar_state.leadTwo = lead_two
    if self.far_lead is not None:
      self.far_lead.update(sm, self.tracks, self.radar_state, self.radar_state_valid, _clock_pair(), RADAR_TO_CAMERA)
    if self.honda_canfd is not None:
      self.honda_canfd.update(sm, self.radar_state, self.v_ego)
    if self.adjacent_enabled:
      self._qualified_adjacent(sm, rr)

  def publish(self, pm: messaging.PubMaster):
    assert self.radar_state is not None

    radar_msg = messaging.new_message("radarState")
    radar_msg.valid = self.radar_state_valid
    radar_msg.radarState = self.radar_state
    pm.send("radarState", radar_msg)

    if not self.adjacent_enabled:
      return

    adjacent_msg = messaging.new_message('starpilotRadarState')
    adjacent_msg.valid = self.adjacent_observation.ambiguous is not None
    self.adjacent_sequence += 1
    status = adjacent_msg.starpilotRadarState.qualifiedAdjacent
    status.version = 1
    status.status = ('unknown' if self.adjacent_observation.ambiguous is None else
                     'ambiguous' if self.adjacent_observation.ambiguous else 'clear')
    status.producerSessionId = self.adjacent_session
    status.sequence = self.adjacent_sequence
    status.radarTracksMonoTime, status.modelMonoTime, status.carStateMonoTime, status.cameraEofBootTime = self.adjacent_sources
    observed = self.adjacent_observation.observed_mono_ns
    if observed is not None:
      status.observedMonoTime = observed
      status.validUntilMonoTime = self.adjacent_valid_until_ns
    for name, candidate in (('left', self.adjacent_observation.left), ('right', self.adjacent_observation.right)):
      if candidate is not None:
        wire = getattr(status, name)
        wire.present = True
        wire.trackId = candidate.track_id
        wire.distanceM = candidate.distance_m
        wire.lateralM = candidate.lateral_m
        wire.speedMps = candidate.speed_mps
    pm.send('starpilotRadarState', adjacent_msg)


# fuses camera and radar data for best lead detection
def main() -> None:
  config_realtime_process(5, Priority.CTRL_LOW)

  # wait for stats about the car to come in from controls
  cloudlog.info("radard is waiting for CarParams")
  params = Params()
  CP = messaging.log_from_bytes(params.get("CarParams", block=True), car.CarParams)
  cloudlog.info("radard got CarParams")

  # *** setup messaging
  sm = messaging.SubMaster(['modelV2', 'carState', 'radarTracks'], poll='modelV2')
  adjacent_enabled = feature_enabled(params, CP, 'conditional', os.environ) and 'REPLAY' not in os.environ
  pm = messaging.PubMaster(['radarState', 'starpilotRadarState'] if adjacent_enabled else ['radarState'])

  from opendbc.car.honda.bosch_a_radar import VERIFIED_BOSCH_A_CARS
  from openpilot.starpilot.car.tesla.preap_radard import is_preap_radar
  honda_bosch_a = CP.brand == "honda" and CP.carFingerprint in VERIFIED_BOSCH_A_CARS and not CP.radarUnavailable
  from openpilot.starpilot.car.honda.canfd_lead import supported as honda_canfd_lead
  from openpilot.starpilot.longitudinal.far_lead import selected as far_lead_selected
  RD = RadarD(CP.radarDelay, far_lead_scale=far_lead_selected(params, CP), adjacent_enabled=adjacent_enabled, radar_available=not CP.radarUnavailable,
              honda_bosch_a_radar=honda_bosch_a, use_voacc=voacc_selected(params, CP),
              path_aware_low_speed=corolla_eligible(CP), ford_raw_radar=CP.brand == "ford" and raw_radar_enabled(CP),
              ford_raw_lead=CP.brand == "ford" and raw_radar_lead_enabled(CP), tesla_preap_radar=is_preap_radar(CP),
              honda_canfd_lead=honda_canfd_lead(CP))
  set_core_affinity([3, 5])

  while 1:
    sm.update()

    RD.update(sm, sm['radarTracks'])
    RD.publish(pm)


if __name__ == "__main__":
  main()
