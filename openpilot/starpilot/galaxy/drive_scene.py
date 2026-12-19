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
SIDE_MAX_D, SIDE_MAX = 120.0, 8
LANE_WIDTH_M, CAR_GAP_M, MIN_GROUND_MS, MOVED_RECENTLY_S = 3.6, 5.0, 1.5, 20.0
IDLE_RELEASE_S = 30.0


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
    self.owned = messages is None
    self.lock = threading.Lock()
    self.last_sample = wall()
    self.moved_at = {}  # radar track id -> when it was last seen moving over the ground
    self.closed = False

  def _fresh(self, sm, name, now):
    stamp = int(sm.logMonoTime.get(name, 0) or 0)
    return bool(sm.seen.get(name)) and 0 < stamp <= now + 50_000_000 and now - stamp <= FRESH_NS[name]

  @staticmethod
  def _lane_of(d, y, lanes, path):
    """-1 for the lane to our left, +1 for the one to our right, else None.

    Uses the model's own lane lines when it is confident about the two around us, and a standard lane width
    from the planned path otherwise.
    """
    near = [ln for ln in lanes if ln.get('p', 0) >= 0.3 and ln.get('x')]
    walls = sorted(path_y_at(ln, d) for ln in near)
    centre = path_y_at(path, d) if path else 0.0
    left = [w for w in walls if w < centre]
    right = [w for w in walls if w > centre]
    if left and right:
      inner_l, inner_r = left[-1], right[0]
      width = min(5.0, max(2.5, inner_r - inner_l))
      outer_l = left[-2] if len(left) > 1 else inner_l - width
      outer_r = right[1] if len(right) > 1 else inner_r + width
      if outer_l <= y < inner_l:
        return -1
      if inner_r < y <= outer_r:
        return 1
      return None
    offset = (y - centre) / LANE_WIDTH_M
    return -1 if -1.5 <= offset <= -0.5 else 1 if 0.5 <= offset <= 1.5 else None

  def _side_cars(self, points, speed, leads, lanes, path):
    groups = {-1: [], 1: []}
    for point in points:
      try:
        if not getattr(point, 'measured', True):
          continue
        ident, ahead, right, closing = int(point.trackId), float(point.dRel), -float(point.yRel), float(point.vRel)
      except (AttributeError, TypeError, ValueError):
        continue
      if not (math.isfinite(ahead) and math.isfinite(right) and math.isfinite(closing)) or not 0 < ahead < SIDE_MAX_D:
        continue
      # Traffic is whatever moves over the ground. Stopped at a light, a car beside us still counts if it was
      # moving recently; poles, guardrails and parked cars never were.
      now = self.wall()
      if abs(speed + closing) >= MIN_GROUND_MS:
        self.moved_at[ident] = now
      elif now - self.moved_at.get(ident, -1e9) > MOVED_RECENTLY_S:
        continue
      if any(abs(ahead - ld['d']) < 5 and abs(right - ld['y']) < 1.5 for ld in leads):
        continue
      side = self._lane_of(ahead, right, lanes, path)
      if side is not None:
        groups[side].append((ahead, ident, right, closing))
    cars = []
    for side in (-1, 1):
      run = []
      for item in sorted(groups[side]) + [None]:
        # One vehicle reflects a few radar points a car length apart; a gap starts the next vehicle.
        if run and (item is None or item[0] - run[-1][0] > CAR_GAP_M):
          n = len(run)
          cars.append({'id': run[0][1], 'd': round(sum(r[0] for r in run) / n, 1),
                       'y': round(sum(r[2] for r in run) / n, 2), 'vRel': round(sum(r[3] for r in run) / n, 2)})
          run = []
        if item is not None:
          run.append(item)
    stale = self.wall() - 3 * MOVED_RECENTLY_S
    self.moved_at = {ident: at for ident, at in self.moved_at.items() if at > stale}
    cars.sort(key=lambda car: car['d'])
    return cars[:SIDE_MAX]

  def sample(self):
    with self.lock:
      if self.closed:
        return {'version': VERSION, 'live': False}
      self.last_sample = self.wall()
      if self.messages is None:
        from openpilot.cereal import messaging
        self.messages = messaging.SubMaster(list(SERVICES))
        # Give the subscriber back to msgq once the phone stops asking, so it only exists while a car screen is open.
        threading.Thread(target=self._release_when_idle, name='drive-scene-idle', daemon=True).start()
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
        result['cars'] = self._side_cars(points, speed, result['leads'], result['lanes'], result['path'] or {})
      return result

  def _release_when_idle(self, poll_s=5.0):
    while True:
      time.sleep(poll_s)
      with self.lock:
        if self.closed or self.messages is None:
          return
        if self.wall() - self.last_sample > IDLE_RELEASE_S:
          self._release()
          return

  def _release(self):
    if self.messages is not None and self.owned:
      for sock in getattr(self.messages, 'sock', {}).values():
        close = getattr(sock, 'close', None)
        if close is not None:
          close()
      self.messages = None
      self.moved_at = {}

  def close(self):
    with self.lock:
      self.closed = True
      self._release()
