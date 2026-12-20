"""Low-priority navigation path overlay. Only the UI consumes its output."""
import gzip
import math
import os
import sqlite3
import time
from contextlib import closing, suppress
from pathlib import Path

# Manager inherits these limits from launch_env.sh.
if __name__ == '__main__':
  for key in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
    os.environ[key] = '1'

import numpy as np

from openpilot.selfdrive.navigation.renderer import MapRenderer
from openpilot.selfdrive.navigation.route import RouteTracker, local_meters
from openpilot.starpilot.gps.source import GPS_SERVICES
from openpilot.starpilot.navigation import nav_head_channel as channel
from openpilot.starpilot.navigation.navhead_model import NavHead, aux_vec
from openpilot.starpilot.navigation.runtime import location
from openpilot.starpilot.navigation.wire import navigation_state

ROOT = Path('/data/media/0/starpilot/navhead')
TILES = ROOT / 'gta_z15.sqlite'
WEIGHTS = ROOT / 'navhead_w16.npz'
LOGS = ROOT / 'log'
FEATURE_AGE_NS = 300_000_000
GPS_AGE_NS = 1_000_000_000


class SQLiteArchive:
  min_zoom = max_zoom = 15

  def __init__(self, path: Path):
    self.db = sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro', uri=True)

  def get(self, z, x, y):
    if z != self.min_zoom:
      return None
    row = self.db.execute('SELECT d FROM t WHERE z=? AND x=? AND y=?', (int(z), int(x), int(y))).fetchone()
    return gzip.decompress(row[0]) if row else None

  def prefetch(self, tiles):
    pass

  def close(self):
    self.db.close()


def model_inputs(renderer, tracker, gps, bearing, speed):
  if speed > 4 and bearing is None:
    return None
  progress = tracker.project(*gps)
  lon, lat, brg = tracker.pose(progress)
  img, valid = renderer.render(lon, lat, brg, tracker.route)
  if not valid:
    return None
  blocks = img.reshape(128, 2, 128, 2).sum(axis=(1, 3), dtype=np.uint16)
  raster = ((blocks + 2) // 4).astype(np.uint8)
  east, north = local_meters(gps, [lon, lat])
  angle = math.radians(brg)
  lat_off = east * math.cos(angle) - north * math.sin(angle)
  dh = math.radians((brg - bearing + 180) % 360 - 180) if speed > 4 else 0.
  return raster, aux_vec(speed, lat_off, dh, float(speed > 4))


class Predictor:
  def __init__(self, renderer, head):
    self.renderer = renderer
    self.head = head
    self.tracker = None
    self.route = None

  def update_route(self, nav):
    route = [(p.longitude, p.latitude) for p in nav.route] if nav is not None and nav.enabled and nav.status == 'guiding' else []
    if route != self.route:
      self.route = route
      self.tracker = RouteTracker(np.asarray(route)) if len(route) >= 2 else None

  def predict(self, packet, fix):
    if self.tracker is None or fix is None or len(packet) != channel.FEATURE_HEADER.size + 4 * channel.HIDDEN_SIZE:
      return None
    frame_id, _, stamp, speed = channel.FEATURE_HEADER.unpack_from(packet)
    gps_stamp, gps, _, bearing = fix
    now = time.monotonic_ns()
    deadline = min(stamp + FEATURE_AGE_NS, gps_stamp + GPS_AGE_NS)
    if not max(stamp, gps_stamp) <= now <= deadline or not math.isfinite(speed):
      return None
    inputs = model_inputs(self.renderer, self.tracker, gps, bearing, speed)
    if inputs is None or time.monotonic_ns() > deadline:
      return None
    hidden = np.frombuffer(packet, '<f4', offset=channel.FEATURE_HEADER.size)
    path, logits, ds = self.head(hidden, *inputs)
    probs = np.exp(logits - logits.max())
    return channel.Frame(frame_id, stamp, path, probs / probs.sum(), ds)


def overloaded(device, model):
  cpu = list(device.cpuUsagePercent)[:3]
  return (str(device.thermalStatus) != 'ok' or device.memoryUsagePercent > 85 or
          (len(cpu) > 0 and sum(cpu) > 95 * len(cpu)) or model.frameDropPerc > 1.)


def main():
  from openpilot.cereal import messaging
  from openpilot.common.realtime import drop_realtime, set_core_affinity

  with suppress(OSError):
    drop_realtime()
  os.nice(19)
  with suppress(OSError):
    set_core_affinity([0, 1, 2])
  while not (TILES.is_file() and WEIGHTS.is_file()):
    time.sleep(30)

  with closing(SQLiteArchive(TILES)) as archive:
    predictor = Predictor(MapRenderer(archive), NavHead(WEIGHTS))
    frame_log = channel.FrameLog(LOGS)
    features = messaging.sub_sock(channel.ENDPOINT, conflate=True, timeout=1000)
    sm = messaging.SubMaster([*GPS_SERVICES, 'deviceState', 'drivingModelData'], frequency=4)
    while True:
      packet = features.receive()
      if packet is None:
        continue
      sm.update(0)
      if sm.updated['starpilotNavigation']:
        predictor.update_route(navigation_state(sm['starpilotNavigation']))
      if predictor.tracker is None or not all(sm.valid[s] and sm.alive[s] for s in ('starpilotNavigation', 'deviceState', 'drivingModelData')):
        continue
      if overloaded(sm['deviceState'], sm['drivingModelData']):
        time.sleep(30)
        continue
      try:
        frame = predictor.predict(packet, location(sm, time.monotonic_ns()))
        if frame is not None:
          channel.publish(frame)
          frame_log.write(frame)
      except (OSError, EOFError, ValueError, sqlite3.Error):
        time.sleep(1)


if __name__ == '__main__':
  main()
