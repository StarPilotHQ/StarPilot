"""Road context packing from James Vecellio-Grant and sunnypilot contributors (MIT)."""
import numpy as np

HIGHEST_PLAUSIBLE_LIMIT = 45.
LIMIT_SCALE = 30.
MAX_TRACKS, TRACK_FIELDS = 32, 5
TRACK_FARTHEST_METERS, TRACK_LATERAL_METERS = 150., 15.
DISTANCE_SCALE, LATERAL_SCALE, SPEED_SCALE = 100., 10., 30.
ROAD_CONTEXT_WIDTH = 2 + MAX_TRACKS * TRACK_FIELDS


def pack_road_context(limit_F, distance_FN, lateral_FN, speed_FN, accel_FN) -> np.ndarray:
  limit_F = np.asarray(limit_F, np.float32).reshape(-1)
  frames = len(limit_F)
  distance_FN, lateral_FN, speed_FN, accel_FN = (np.asarray(values, np.float32).reshape(frames, -1) for values in (distance_FN, lateral_FN, speed_FN, accel_FN))
  packed_FW = np.zeros((frames, ROAD_CONTEXT_WIDTH), np.float32)
  limit_known_F = np.isfinite(limit_F) & (limit_F > 0.) & (limit_F < HIGHEST_PLAUSIBLE_LIMIT)
  packed_FW[:, 0] = np.where(limit_known_F, limit_F, 0.) / LIMIT_SCALE
  packed_FW[:, 1] = limit_known_F
  with np.errstate(invalid='ignore'):
    finite_FN = np.isfinite(distance_FN) & np.isfinite(lateral_FN) & np.isfinite(speed_FN)
    usable_FN = finite_FN & (distance_FN > 0.) & (distance_FN < TRACK_FARTHEST_METERS) & (np.abs(lateral_FN) < TRACK_LATERAL_METERS)
  order_FK = np.argsort(np.where(usable_FN, distance_FN, np.inf), axis=1, kind='stable')[:, :MAX_TRACKS]
  kept_FK = np.take_along_axis(usable_FN, order_FK, 1)

  def sorted_field(values_FN, scale):
    return np.where(kept_FK, np.nan_to_num(np.take_along_axis(values_FN, order_FK, 1), nan=0., posinf=0., neginf=0.) / scale, 0.)

  tracks_FKC = np.stack([sorted_field(distance_FN, DISTANCE_SCALE), sorted_field(lateral_FN, LATERAL_SCALE), sorted_field(speed_FN, SPEED_SCALE),
                         sorted_field(accel_FN, 1.), kept_FK.astype(np.float32)], axis=-1)
  packed_FW[:, 2:2 + tracks_FKC.shape[1] * TRACK_FIELDS] = tracks_FKC.reshape(frames, -1)
  return packed_FW



def _fresh(sm, service, now_ns, services):
  stamp = int(sm.logMonoTime[service])
  return (sm.alive[service] and sm.valid[service] and 0 < stamp <= now_ns and
          now_ns - stamp <= int(2e9 / services[service].frequency))


def model_road_context(sm, now_ns, services):
  limit = 0.
  if _fresh(sm, "slcState", now_ns, services):
    state = sm["slcState"]
    stamp = int(sm.logMonoTime["slcState"])
    # Use the selected current observation, with an explicit expiry when provided.
    expiry = int(state.sourceValidUntilMonoTime)
    if (str(state.observationKind) == "valid" and state.source != "none" and
        0 < int(state.frameMonoTime) <= stamp and
        now_ns - int(state.frameMonoTime) <= int(2e9 / services["slcState"].frequency) and
        (expiry == 0 or now_ns <= expiry)):
      limit = float(state.speedLimit)
  points = sm["radarTracks"].points if _fresh(sm, "radarTracks", now_ns, services) else ()
  return pack_road_context([limit], [[p.dRel for p in points]], [[p.yRel for p in points]],
                           [[p.vRel for p in points]], [[p.deprecated.aRel for p in points]])
