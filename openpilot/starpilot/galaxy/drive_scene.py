"""Bird's-eye driving scene for the Android Auto companion map: geometry only, display only.

The phone draws what openpilot sees as a top-down map layer (lane lines, road edges, the planned path,
the lead car and radar cars in the next lanes) instead of showing camera video. Nothing here is read by
anything that drives the car, and no camera pixels are ever included.

Frame: x is metres ahead of the device, y is metres to the RIGHT (openpilot's model frame). Radar's
left-positive yRel is converted on the way out so every list uses the same frame.
"""

import math
import threading
import time

VERSION = 1
SERVICES = ('carState', 'carControl', 'selfdriveState', 'modelV2', 'radarState', 'radarTracks', 'slcState', 'mapdOut')
FRESH_NS = {'carState': 1_000_000_000, 'carControl': 1_000_000_000, 'selfdriveState': 1_000_000_000,
            'modelV2': 1_000_000_000, 'radarState': 1_000_000_000, 'radarTracks': 1_000_000_000,
            'slcState': 3_000_000_000, 'mapdOut': 3_000_000_000}
LINE_RANGE_M = 120.0
LINE_POINTS = 17
RADAR_TO_CAMERA_M = 1.52
SIDE_MIN_Y, SIDE_MAX_Y, SIDE_MAX_D, SIDE_MAX = 1.8, 7.5, 120.0, 8
MOVING_MS, MOVING_KEEP_S = 2.0, 30.0


def _finite(value, digits=2):
  try:
    number = float(value)
  except (TypeError, ValueError):
    return None
  return round(number, digits) if math.isfinite(number) else None


def curve(line, limit=LINE_RANGE_M, points=LINE_POINTS):
  """One XYZT curve as {"x": [...], "y": [...]} out to limit metres, at most points samples."""
  xs, ys = list(line.x), list(line.y)
  count = min(len(xs), len(ys))
  keep = [i for i in range(count) if math.isfinite(xs[i]) and math.isfinite(ys[i]) and 0 <= xs[i] <= limit]
  if len(keep) > points:
    step = (len(keep) - 1) / (points - 1)
    keep = [keep[round(i * step)] for i in range(points)]
  return {'x': [round(float(xs[i]), 1) for i in keep], 'y': [round(float(ys[i]), 2) for i in keep]}


def path_y_at(path, distance):
  xs, ys = path.get('x') or [], path.get('y') or []
  for i in range(1, min(len(xs), len(ys))):
    if xs[i] >= distance:
      span = (xs[i] - xs[i - 1]) or 1.0
      k = min(1.0, max(0.0, (distance - xs[i - 1]) / span))
      return ys[i - 1] + (ys[i] - ys[i - 1]) * k
  return ys[-1] if ys else 0.0


def lead(data, source='radar'):
  present = bool(getattr(data, 'status', False))
  if not present:
    return None
  values = (_finite(data.dRel, 1), _finite(-data.yRel, 2), _finite(data.vLead, 2), _finite(data.vRel, 2))
  if any(v is None for v in values) or values[0] <= 0:
    return None
  return {'d': values[0], 'y': values[1], 'v': values[2], 'vRel': values[3], 'source': source}


def model_lead(model):
  leads = list(getattr(model, 'leadsV3', []) or [])
  if not leads or float(leads[0].prob) < 0.5 or not len(leads[0].x):
    return None
  ld = leads[0]
  d, y, v = _finite(float(ld.x[0]) - RADAR_TO_CAMERA_M, 1), _finite(ld.y[0], 2), _finite(ld.v[0], 2)
  if d is None or y is None or v is None or d <= 0:
    return None
  return {'d': d, 'y': y, 'v': v, 'vRel': None, 'source': 'model'}


class DriveSceneSource:
  def __init__(self, messages=None, *, mono=time.monotonic_ns, wall=time.monotonic):
    self.messages, self.mono, self.wall = messages, mono, wall
    self.lock = threading.Lock()
    self.moved_at = {}
    self.closed = False

  def _fresh(self, sm, name, now):
    stamp = int(sm.logMonoTime.get(name, 0) or 0)
    return bool(sm.seen.get(name)) and 0 < stamp <= now + 50_000_000 and now - stamp <= FRESH_NS[name]

  def _side_cars(self, points, speed, leads, path):
    now = self.wall()
    keep = []
    for point in points:
      try:
        if not getattr(point, 'measured', True):
          continue
        tid, d, y, vrel = int(point.trackId), float(point.dRel), -float(point.yRel), float(point.vRel)
      except (AttributeError, TypeError, ValueError):
        continue
      if not all(math.isfinite(v) for v in (d, y, vrel)):
        continue
      if abs(speed + vrel) > MOVING_MS:
        self.moved_at[tid] = now
      if not 0 < d < SIDE_MAX_D or now - self.moved_at.get(tid, -1e9) > MOVING_KEEP_S:
        continue
      if not SIDE_MIN_Y <= abs(y - path_y_at(path, d)) <= SIDE_MAX_Y:
        continue
      if any(abs(d - ld['d']) < 5 and abs(y - ld['y']) < 1.5 for ld in leads):
        continue
      keep.append([tid, d, y, vrel, 1])
    keep.sort(key=lambda p: p[1])
    cars = []
    for p in keep:  # a car returns one to three radar points; merge neighbours into one car
      for car in cars:
        if abs(p[1] - car[1]) < 4 and abs(p[2] - car[2] / car[4]) < 1.6:
          car[2] += p[2]
          car[3] += p[3]
          car[4] += 1
          break
      else:
        cars.append(list(p))
    for tid in [t for t, at in self.moved_at.items() if now - at > 2 * MOVING_KEEP_S]:
      del self.moved_at[tid]
    return [{'id': c[0], 'd': round(c[1], 1), 'y': round(c[2] / c[4], 2), 'vRel': round(c[3] / c[4], 2)} for c in cars[:SIDE_MAX]]

  def sample(self):
    with self.lock:
      if self.closed:
        return {'version': VERSION, 'live': False}
      if self.messages is None:
        from openpilot.cereal import messaging
        self.messages = messaging.SubMaster(list(SERVICES))
      sm = self.messages
      sm.update(0)
      now = self.mono()
      fresh = {name: self._fresh(sm, name, now) for name in SERVICES}
      if not fresh['carState']:
        return {'version': VERSION, 'live': False}
      cs = sm['carState']
      speed = float(cs.vEgo)
      result = {
        'version': VERSION, 'live': True,
        'ageMs': max(0, (now - int(sm.logMonoTime['carState'])) // 1_000_000),
        'speed': _finite(speed), 'accel': _finite(cs.aEgo), 'yawRate': _finite(cs.yawRate, 4),
        'steeringDeg': _finite(cs.steeringAngleDeg, 1), 'standstill': bool(cs.standstill),
        'gear': str(cs.gearShifter),
        'cruise': {'enabled': bool(cs.cruiseState.enabled), 'set': _finite(cs.vCruiseCluster or cs.vCruise)},
        'blinker': {'left': bool(cs.leftBlinker), 'right': bool(cs.rightBlinker)},
        'blindspot': {'left': bool(cs.leftBlindspot), 'right': bool(cs.rightBlindspot)},
        'engaged': {'enabled': False, 'active': False, 'lat': False, 'long': False, 'experimental': False},
        'alert': None, 'speedLimit': None, 'advisory': None, 'road': None,
        'lanes': [], 'edges': [], 'path': None, 'leads': [], 'cars': [],
      }
      if fresh['selfdriveState']:
        ss = sm['selfdriveState']
        result['engaged'].update(enabled=bool(ss.enabled), active=bool(ss.active), experimental=bool(ss.experimentalMode))
        text1, text2 = str(ss.alertText1)[:80], str(ss.alertText2)[:120]
        if text1 or text2:
          result['alert'] = {'text1': text1, 'text2': text2, 'status': str(ss.alertStatus)}
      if fresh['carControl']:
        cc = sm['carControl']
        result['engaged'].update(lat=bool(cc.latActive), long=bool(cc.longActive))
      if fresh['slcState']:
        slc = sm['slcState']
        if str(slc.observationKind) == 'valid' and _finite(slc.speedLimit) and slc.speedLimit > 0:
          result['speedLimit'] = _finite(slc.speedLimit)
      if fresh['mapdOut']:
        mapd = sm['mapdOut']
        result['road'] = str(mapd.roadName)[:80] or None
        if result['speedLimit'] is None and _finite(mapd.speedLimit) and mapd.speedLimit > 0:
          result['speedLimit'] = _finite(mapd.speedLimit)
        if _finite(mapd.advisorySpeed) and mapd.advisorySpeed > 0:
          result['advisory'] = _finite(mapd.advisorySpeed)
      model = sm['modelV2'] if fresh['modelV2'] and sm.valid.get('modelV2', False) else None
      if model is not None:
        probs, stds = list(model.laneLineProbs), list(model.roadEdgeStds)
        result['lanes'] = [dict(curve(line), p=_finite(probs[i] if i < len(probs) else 0.0)) for i, line in enumerate(model.laneLines)]
        result['edges'] = [dict(curve(edge), std=_finite(stds[i] if i < len(stds) else 0.0)) for i, edge in enumerate(model.roadEdges)]
        result['path'] = curve(model.position)
      if fresh['radarState'] and sm.valid.get('radarState', False):
        rs = sm['radarState']
        result['leads'] = [ld for ld in (lead(rs.leadOne), lead(rs.leadTwo)) if ld is not None]
      if not result['leads'] and model is not None:
        ml = model_lead(model)
        if ml is not None:
          result['leads'] = [ml]
      if fresh['radarTracks']:
        tracks = sm['radarTracks']
        points = getattr(tracks, 'points', tracks)
        result['cars'] = self._side_cars(points, speed, result['leads'], result['path'] or {})
      return result

  def close(self):
    with self.lock:
      self.closed = True
      if self.messages is not None:
        for sock in getattr(self.messages, 'sock', {}).values():
          close = getattr(sock, 'close', None)
          if close is not None:
            close()
        self.messages = None
