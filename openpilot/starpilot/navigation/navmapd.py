"""Renders the route map and next maneuver that navigation-aware driving models take as inputs."""
import math
import os
import time
from contextlib import closing, suppress

if __name__ == '__main__':
  for key in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
    os.environ[key] = '1'

import numpy as np

from openpilot.selfdrive.navigation.renderer import MapRenderer
from openpilot.selfdrive.navigation.route import RouteTracker, local_meters, nearest_segment
from openpilot.starpilot.gps.source import GPS_SERVICES
from openpilot.starpilot.models.receipt import read_receipt
from openpilot.starpilot.models.catalog import SMALL_NAV
from openpilot.starpilot.navigation import nav_log, nav_model_feed as feed
from openpilot.starpilot.navigation.around_car_feed import AroundCar, Motion
from openpilot.starpilot.navigation.drawn_route import DrawnRoute, move
from openpilot.starpilot.navigation.nav_maps import open_maps
from openpilot.starpilot.navigation.runtime import location
from openpilot.starpilot.navigation.wire import is_phone_navigation, navigation_state

AROUND_CAR_EVERY = 2  # updates; the small model's map is drawn at 5 Hz, as comma does
RATE_HZ = 10.  # a map takes about 60 ms to draw on a comma four
MODEL_CHECK_NS = 2_000_000_000
MAP_AGE_NS = 1_500_000_000  # the road map publishes several times a second
OFF_ROUTE_M = 30.  # a fix this far from the line is not on the route the map would show
LOG_SERVICES = ('carState', 'carControl', 'modelV2', 'longitudinalPlan', 'selfdriveState', 'deviceState')


class MapFeed:
  def __init__(self, renderer, command: bool = True):
    self.renderer = renderer
    self.command = command
    self.tracker = None
    self.route = None
    self.nav = None
    self.drawn = DrawnRoute()

  def update_route(self, nav):
    if nav is not None and nav is self.nav:
      return
    self.nav = nav
    guiding = nav is not None and nav.enabled and nav.status == 'guiding'
    route = [(p.longitude, p.latitude) for p in nav.route] if guiding else []
    if route != self.route:
      self.route = route
      self.tracker = RouteTracker(np.asarray(route)) if len(route) >= 2 else None

  def picture(self, fix, now_ns: int) -> np.ndarray | None:
    if self.tracker is None or fix is None:
      return None
    stamp, gps, speed, _ = fix
    if speed is None or not 0 <= now_ns - stamp <= feed.NAV_AGE_NS:
      return None
    tracker = self.tracker
    point = local_meters(gps, tracker.route[0])
    if nearest_segment(tracker.path[:-1], tracker.path[1:], point)[2] > OFF_ROUTE_M:
      return None
    # As in training, the map sits on the route and heads along it, moved ahead by the distance driven since the fix.
    progress = tracker.project(*gps) + speed * (now_ns - stamp) * 1e-9
    image, valid = self.renderer.render(*tracker.pose(progress), tracker.route)
    return image if valid else None

  def drawn_picture(self, nav, fix, branches, now_ns: int) -> np.ndarray | None:
    """The map for a turn instruction from a phone app: a line drawn through the junction the road map has for it."""
    stamp, gps, speed, heading = fix
    if speed is None or branches is None or not 0 <= now_ns - stamp <= feed.NAV_AGE_NS:
      return None
    try:
      here = move(gps, heading, speed * (now_ns - stamp) * 1e-9) if heading is not None else (float(gps[0]), float(gps[1]))
      drawn = self.drawn.update(nav, here, speed, heading, branches, now_ns)
      if drawn is None:
        return None
      image, valid = self.renderer.render(*drawn)
    except Exception:
      self.drawn.reset()
      return None
    return image if valid else None

  def packet(self, nav, fix, now_ns: int, branches=None) -> bytes:
    self.update_route(nav)
    # Only turn-by-turn guidance from a phone app, which has no route of its own, gets a drawn one.
    turn_only = (self.tracker is None and nav.controlValid and fix is not None and fix[2] is not None and is_phone_navigation(nav) and
                 nav.enabled and nav.status == 'guiding' and len(nav.route) < 2)
    if not turn_only:
      self.drawn.reset()
    if self.tracker is None or not nav.controlValid or fix is None or fix[2] is None:
      if turn_only:
        vector = feed.maneuver_vector(nav, fix[2], now_ns)
        image = None if vector is None else self.drawn_picture(nav, fix, branches, now_ns)
        if image is not None:
          return feed.encode(now_ns, image, vector if self.command else None)
      return feed.encode(now_ns, None, None)
    vector = feed.maneuver_vector(nav, fix[2], now_ns)
    return feed.encode(now_ns, None if vector is None else self.picture(fix, now_ns), vector if self.command else None)


def junctions_ahead(sm, now_ns: int):
  """The road map's junctions ahead, or None when it is not current."""
  if not (sm.alive['mapdOut'] and sm.valid['mapdOut'] and 0 <= now_ns - sm.logMonoTime['mapdOut'] <= MAP_AGE_NS):
    return None
  return sm['mapdOut'].navigationBranches


def loaded_nav_model() -> str | None:
  load = read_receipt()
  return load.model_id if load is not None and load.model_id in feed.NAV_MODELS else None


def nav_model_loaded() -> bool:
  return loaded_nav_model() is not None


def turn_ceilings(params):
  """For the log: the nav turn ceiling the planner would use, as it is and as it would be with the map reaching the model."""
  try:
    from opendbc.car.structs import car
    from openpilot.cereal import messaging
    from openpilot.common.constants import CV
    from openpilot.starpilot.navigation.intent import cruise_ceiling
    from openpilot.starpilot.navigation.slowdown import DEFAULT_SLOWDOWN_PERCENT
    CP = messaging.log_from_bytes(params.get('CarParams'), car.CarParams)
    auto = params.get_bool('NavAutoDrive')
  except Exception:
    return None
  percent = DEFAULT_SLOWDOWN_PERCENT
  with suppress(Exception):
    from openpilot.starpilot.navigation.owner import NavigationOwner
    percent = NavigationOwner().read()['turnSlowdownPercent']

  def ceilings(sm, now_ns):
    cruise = sm['carState'].vCruise * CV.KPH_TO_MS
    rule, guided = (cruise_ceiling(sm, CP, now_ns, cruise, slowdown_percent=percent, auto_drive=auto, model_guided=flag) for flag in (False, True))
    return {'rule_mps': None if rule is None else round(rule, 2), 'rule_guided_mps': None if guided is None else round(guided, 2)}
  return ceilings


def main():
  from openpilot.cereal import messaging
  from openpilot.common.params import Params
  from openpilot.common.realtime import Ratekeeper, drop_realtime, set_core_affinity
  from openpilot.common.swaglog import cloudlog

  with suppress(OSError):
    drop_realtime()
  os.nice(10)
  with suppress(OSError):
    set_core_affinity([0, 1, 2])
  while (downloaded := open_maps()) is None:
    time.sleep(30)

  with closing(downloaded) as archive:
    renderer = MapRenderer(archive)
    maps = MapFeed(renderer)
    around, motion, updates = AroundCar(renderer), Motion(), 0
    sock = messaging.pub_sock(feed.ENDPOINT)
    sm = messaging.SubMaster([*GPS_SERVICES, 'mapdOut', 'carState', 'deviceMotion'])
    seen = notes = recorder = None
    with suppress(Exception):
      seen = messaging.SubMaster(['starpilotNavigation', *LOG_SERVICES])
      notes = messaging.sub_sock(feed.APPLIED)
      recorder = nav_log.Recorder(ceiling=turn_ceilings(Params()))
    rate = Ratekeeper(RATE_HZ, print_delay_threshold=None)
    nav, wanted, checked, state = None, None, 0, None
    while True:
      sm.update(0)
      if sm.updated['starpilotNavigation']:
        nav = navigation_state(sm['starpilotNavigation'])
      now_ns = time.monotonic_ns()
      sent = (False, False)
      try:
        if now_ns - checked >= MODEL_CHECK_NS:
          wanted, checked = loaded_nav_model(), now_ns
        if wanted == SMALL_NAV:
          turning = sm['deviceMotion'].angularVelocityDevice
          reverse = sm['carState'].gearShifter == 'reverse'
          motion.update(0. if reverse else sm['carState'].vEgo, math.degrees(turning.z) if turning.valid else 0.)
          updates += 1
        if wanted == SMALL_NAV and updates % AROUND_CAR_EVERY:
          sent = state[1:] if state is not None else sent
        elif wanted and nav is not None and sm.valid['starpilotNavigation'] and sm.alive['starpilotNavigation']:
          began = time.monotonic()
          fix = location(sm, now_ns)
          if wanted == SMALL_NAV:
            packet = feed.encode_around_car(now_ns, None if reverse else around.draw(nav, fix, motion, now_ns))
          else:
            packet = maps.packet(nav, fix, now_ns, junctions_ahead(sm, now_ns))
          sock.send(packet)
          sent = feed.HEADER.unpack_from(packet)[1:]
          if recorder is not None:
            recorder.packet(*sent, (time.monotonic() - began) * 1e3, (around if wanted == SMALL_NAV else maps).tracker is None)
        else:
          maps.update_route(None)
          around.reset([])
      except Exception:
        time.sleep(1)
      if (wanted, *sent) != state:
        state = (wanted, *sent)
        cloudlog.event('nav model inputs', model=wanted is not None, map=sent[0], maneuver=sent[1], command=maps.command)
      if wanted and recorder is not None:
        with suppress(Exception):
          seen.update(0)
          for _ in range(64):
            note = notes.receive(non_blocking=True)
            if note is None:
              break
            if len(note) == feed.APPLIED_HEADER.size:
              _, given, _, age_ms = feed.APPLIED_HEADER.unpack(note)
              recorder.model_frame(given, age_ms)
          load = None if recorder.started else read_receipt()
          recorder.tick(seen, nav, now_ns, load.model_id if load is not None else '')
      rate.keep_time()


if __name__ == '__main__':
  main()
