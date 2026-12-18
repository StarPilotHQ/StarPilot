"""Map-ahead blind curve preview from active navigation geometry and offline map data."""

from __future__ import annotations

from collections.abc import Sequence
import math

from openpilot.starpilot.curve_speed.learning import MAX_CURVATURE, finite_number
from openpilot.starpilot.curve_speed.target import APPROACH_DECEL, CurveProfile, MAX_PROFILE_POINTS, MIN_SPEED
from openpilot.starpilot.navigation.intent import current_instruction


METERS_PER_DEG_LAT = 111_320.0
MIN_SPACING_M = 8.0
MIN_LOOKAHEAD_M = 25.0
MAX_LOOKAHEAD_M = 320.0
MIN_SIGNIFICANT_CURVATURE = 0.0015
MAX_ROUTE_POINTS = 160
MAX_ROUTE_SCAN_POINTS = 4096
MAX_OFF_ROUTE_M = 60.0
GPS_MAX_AGE_NS = 5_000_000_000
MAPD_MAX_AGE_NS = 5_000_000_000
MAX_ADVISORY_DIST_M = 350.0


def _local_xy(lat: float, lon: float, lat0: float, lon0: float, cos_lat: float) -> tuple[float, float]:
  return (lon - lon0) * METERS_PER_DEG_LAT * cos_lat, (lat - lat0) * METERS_PER_DEG_LAT


def _valid_lat_lon(lat: float, lon: float) -> bool:
  return (finite_number(lat) and finite_number(lon) and
          -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0 and
          (abs(lat) > 1e-6 or abs(lon) > 1e-6))


def _live_gps_fix(sm, now_ns: int) -> tuple[float, float, int | None] | None:
  """Return fresh (lat, lon, fix_mono_ns) from live GPS services or navigation phoneGps."""
  for service in ('gpsLocationExternal', 'gpsLocation'):
    try:
      if service not in sm.logMonoTime:
        continue
      stamp = sm.logMonoTime.get(service, 0)
      if (type(stamp) is not int or stamp <= 0 or
          not sm.valid.get(service, False) or not sm.alive.get(service, False)):
        continue
      if not (0 <= now_ns - stamp <= GPS_MAX_AGE_NS):
        continue
      gps = sm[service]
      if getattr(gps, 'hasFix', True) is False:
        continue
      lat, lon = float(gps.latitude), float(gps.longitude)
      if _valid_lat_lon(lat, lon):
        return lat, lon, stamp
    except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
      continue
  try:
    env = sm['starpilotNavigation']
    phone_gps = getattr(env, 'phoneGps', None)
    if phone_gps is not None and bool(getattr(phone_gps, 'valid', False)):
      lat, lon = float(phone_gps.latitude), float(phone_gps.longitude)
      if _valid_lat_lon(lat, lon):
        src_ns = getattr(phone_gps, 'sourceMonoTime', None)
        fix_ns = int(src_ns) if isinstance(src_ns, int) and 0 < src_ns <= now_ns else None
        return lat, lon, fix_ns
  except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
    pass
  return None


def _project_onto_route(points: Sequence[tuple[float, float]], ego_lat: float, ego_lon: float) -> tuple[float, float] | None:
  """Return (arc_distance_m, lateral_distance_m) of closest projection onto polyline, or None if invalid."""
  if len(points) < 2 or not _valid_lat_lon(ego_lat, ego_lon):
    return None
  cos_lat = math.cos(math.radians(ego_lat))
  if cos_lat < 1e-4:
    return None
  lat_prev, lon_prev = points[0]
  if not (finite_number(lat_prev) and finite_number(lon_prev)):
    return None
  px, py = _local_xy(lat_prev, lon_prev, ego_lat, ego_lon, cos_lat)
  best_dist_sq = px * px + py * py
  best_arc = 0.0
  total_arc = 0.0
  limit = min(len(points), MAX_ROUTE_SCAN_POINTS)
  for idx in range(1, limit):
    lat, lon = points[idx]
    if not (finite_number(lat) and finite_number(lon)):
      return None
    qx, qy = _local_xy(lat, lon, ego_lat, ego_lon, cos_lat)
    dx, dy = qx - px, qy - py
    seg_len_sq = dx * dx + dy * dy
    seg_len = math.sqrt(seg_len_sq)
    if seg_len_sq > 1e-9:
      t = max(0.0, min(1.0, -(px * dx + py * dy) / seg_len_sq))
      cx, cy = px + t * dx, py + t * dy
      dist_sq = cx * cx + cy * cy
      if dist_sq < best_dist_sq:
        best_dist_sq = dist_sq
        best_arc = total_arc + t * seg_len
    total_arc += seg_len
    px, py = qx, qy
  return best_arc, math.sqrt(best_dist_sq)


def _polyline_length_m(points: Sequence[tuple[float, float]]) -> float | None:
  if len(points) < 2:
    return None
  lat0, lon0 = points[0]
  if not (finite_number(lat0) and finite_number(lon0)):
    return None
  cos_lat = math.cos(math.radians(lat0))
  if cos_lat < 1e-4:
    return None
  px, py = 0.0, 0.0
  total = 0.0
  for lat, lon in points[1:MAX_ROUTE_SCAN_POINTS]:
    if not (finite_number(lat) and finite_number(lon)):
      return None
    qx, qy = _local_xy(lat, lon, lat0, lon0, cos_lat)
    total += math.hypot(qx - px, qy - py)
    px, py = qx, qy
  return total


def route_profile(points: Sequence[tuple[float, float]], *, observed_ns: int,
                  traveled_m: float = 0.0) -> CurveProfile | None:
  """Compute a smoothed curvature profile 25-320 m ahead from a lat/lon route polyline."""
  if (type(observed_ns) is not int or observed_ns < 0 or
      not finite_number(traveled_m) or traveled_m < 0 or len(points) < 5):
    return None
  limit = min(len(points), MAX_ROUTE_SCAN_POINTS)
  lat0, lon0 = points[0]
  if not (finite_number(lat0) and finite_number(lon0) and -90.0 <= lat0 <= 90.0 and -180.0 <= lon0 <= 180.0):
    return None
  cos_lat = math.cos(math.radians(lat0))
  if cos_lat < 1e-4:
    return None

  # Project to local East-North meters and resample around the active [traveled_m - 40, traveled_m + 360] window.
  min_arc = max(0.0, traveled_m - 40.0)
  max_arc = traveled_m + MAX_LOOKAHEAD_M + 40.0
  vertices: list[tuple[float, float, float]] = []
  last_x, last_y, total_d = 0.0, 0.0, 0.0
  prev_kept: tuple[float, float, float] = (0.0, 0.0, 0.0)
  if min_arc <= 0.0:
    vertices.append(prev_kept)
  for index in range(1, limit):
    lat, lon = points[index]
    if not (finite_number(lat) and finite_number(lon) and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
      return None
    x = (lon - lon0) * METERS_PER_DEG_LAT * cos_lat
    y = (lat - lat0) * METERS_PER_DEG_LAT
    step = math.hypot(x - last_x, y - last_y)
    if step < MIN_SPACING_M:
      continue
    total_d += step
    last_x, last_y = x, y
    node = (x, y, total_d)
    if total_d >= min_arc:
      if not vertices:
        vertices.append(prev_kept)
      vertices.append(node)
      if len(vertices) >= MAX_ROUTE_POINTS or total_d > max_arc:
        break
    prev_kept = node

  if len(vertices) < 5:
    return None

  raw_kappas: list[float] = []
  raw_dists: list[float] = []
  for i in range(1, len(vertices) - 1):
    x0, y0, _ = vertices[i - 1]
    x1, y1, d1 = vertices[i]
    x2, y2, _ = vertices[i + 1]
    ux, uy = x1 - x0, y1 - y0
    vx, vy = x2 - x1, y2 - y1
    wx, wy = x2 - x0, y2 - y0
    a = math.hypot(ux, uy)
    b = math.hypot(vx, vy)
    c = math.hypot(wx, wy)
    if a < 4.0 or b < 4.0 or c < 6.0:
      raw_kappas.append(0.0)
      raw_dists.append(d1 - traveled_m)
      continue
    cos_turn = (ux * vx + uy * vy) / (a * b)
    if cos_turn < -0.5:
      # Reject acute backtracking/seam glitches rather than braking for phantom hairpins.
      raw_kappas.append(0.0)
      raw_dists.append(d1 - traveled_m)
      continue
    cross = ux * vy - uy * vx
    kappa = max(-MAX_CURVATURE, min((2.0 * cross) / (a * b * c), MAX_CURVATURE))
    raw_kappas.append(kappa)
    raw_dists.append(d1 - traveled_m)

  if len(raw_kappas) < 3:
    return None

  # 3-point same-sign median eliminates single-vertex GPS/map kinks (+, -, +) while preserving real curves.
  curvatures: list[float] = []
  distances: list[float] = []
  n = len(raw_kappas)
  for i in range(n):
    dist = raw_dists[i]
    if dist < MIN_LOOKAHEAD_M or dist > MAX_LOOKAHEAD_M:
      continue
    if 0 < i < n - 1:
      window = (raw_kappas[i - 1], raw_kappas[i], raw_kappas[i + 1])
      if all(k > 0.0 for k in window) or all(k < 0.0 for k in window):
        smoothed = abs(sorted(window)[1])
      else:
        smoothed = 0.0
    elif i == 0:
      smoothed = min(abs(raw_kappas[0]), abs(raw_kappas[1])) if raw_kappas[0] * raw_kappas[1] > 0.0 else 0.0
    else:
      smoothed = min(abs(raw_kappas[-2]), abs(raw_kappas[-1])) if raw_kappas[-2] * raw_kappas[-1] > 0.0 else 0.0
    if smoothed >= MIN_SIGNIFICANT_CURVATURE:
      curvatures.append(min(smoothed, MAX_CURVATURE))
      distances.append(dist)
      if len(curvatures) >= MAX_PROFILE_POINTS:
        break

  if not curvatures:
    return None
  return CurveProfile(tuple(curvatures), tuple(distances), observed_ns)


def mapd_speed_cap(sm, *, boot_now_ns: int | None = None,
                   comfort_scale: float = 1.0, weather_reduction: float = 0.0) -> float | None:
  """Read conservative curve/advisory speed cap from fresh offline mapdOut when available."""
  try:
    if 'mapdOut' not in sm.logMonoTime:
      return None
    stamp = sm.logMonoTime.get('mapdOut', 0)
    if (type(stamp) is not int or stamp <= 0 or
        not sm.valid.get('mapdOut', False) or not sm.alive.get('mapdOut', False)):
      return None
    if boot_now_ns is not None and not (0 <= boot_now_ns - stamp <= MAPD_MAX_AGE_NS):
      return None
    out = sm['mapdOut']
    if getattr(out, 'tileLoaded', True) is False:
      return None
    if str(getattr(out, 'roadStatus', '')) in ('noGps', 'noCoverage', 'noMatch'):
      return None
    c_scale = float(comfort_scale) if (finite_number(comfort_scale) and 0.5 <= comfort_scale <= 1.5) else 1.0
    w_red = float(weather_reduction) if (finite_number(weather_reduction) and 0.0 <= weather_reduction <= 0.5) else 0.0
    apex_scale = math.sqrt(c_scale * (1.0 - w_red))
    cap: float | None = None
    for attr in ('mapCurveSpeed', 'advisorySpeed'):
      val = getattr(out, attr, 0.0)
      if finite_number(val) and 0.1 < val < 60.0:
        scaled = max(MIN_SPEED, float(val) * apex_scale)
        cap = scaled if cap is None else min(cap, scaled)
    adv_speed = getattr(out, 'nextAdvisorySpeed', 0.0)
    adv_dist = getattr(out, 'nextAdvisorySpeedDistance', -1.0)
    if (finite_number(adv_speed) and 0.1 < adv_speed < 60.0 and
        finite_number(adv_dist) and 0.0 <= adv_dist <= MAX_ADVISORY_DIST_M):
      # Scale ONLY the apex speed by comfort/weather BEFORE adding approach deceleration distance.
      scaled_apex = max(MIN_SPEED, float(adv_speed) * apex_scale)
      approach_cap = math.sqrt(scaled_apex ** 2 + 2.0 * APPROACH_DECEL * float(adv_dist))
      cap = approach_cap if cap is None else min(cap, approach_cap)
    return cap
  except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
    return None


def map_ahead_preview(sm, now_ns: int, *, boot_now_ns: int | None = None,
                      model_ns: int, comfort_scale: float = 1.0,
                      weather_reduction: float = 0.0) -> tuple[CurveProfile | None, float | None]:
  """Combine vehicle-anchored active navigation route geometry and offline mapdOut curve/advisory caps."""
  profile: CurveProfile | None = None
  try:
    nav = current_instruction(sm, now_ns)
    if nav is not None and len(nav.route) >= 5:
      v_ego = float(sm['carState'].vEgo)
      pts = [(float(coord.latitude), float(coord.longitude)) for coord in nav.route[:MAX_ROUTE_SCAN_POINTS]]
      anchor_arc_m: float | None = None
      gps = _live_gps_fix(sm, now_ns)
      if gps is not None:
        proj = _project_onto_route(pts, gps[0], gps[1])
        if proj is not None and proj[1] <= MAX_OFF_ROUTE_M:
          fix_ns = gps[2] if gps[2] is not None else int(nav.locationMonoTime)
          dt_s = max(0.0, min(5.0, (now_ns - fix_ns) / 1e9))
          traveled = max(0.0, v_ego * dt_s) if finite_number(v_ego) and v_ego >= 0 else 0.0
          anchor_arc_m = proj[0] + traveled
      else:
        inst = getattr(nav, 'instruction', None)
        rem = getattr(inst, 'remainingDistanceMeters', None) if inst is not None else None
        if finite_number(rem) and float(rem) >= 0.0:
          total_m = _polyline_length_m(pts)
          if total_m is not None and float(rem) <= total_m + MAX_OFF_ROUTE_M:
            dt_s = max(0.0, min(5.0, (now_ns - int(nav.locationMonoTime)) / 1e9))
            traveled = max(0.0, v_ego * dt_s) if finite_number(v_ego) and v_ego >= 0 else 0.0
            anchor_arc_m = max(0.0, total_m - float(rem)) + traveled
      # Fail closed if ego position along the full trip route cannot be anchored (never treat route[0] as ego!).
      if anchor_arc_m is not None:
        profile = route_profile(pts, observed_ns=model_ns, traveled_m=anchor_arc_m)
  except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
    profile = None
  speed_cap = mapd_speed_cap(sm, boot_now_ns=boot_now_ns,
                             comfort_scale=comfort_scale, weather_reduction=weather_reduction)
  return profile, speed_cap
