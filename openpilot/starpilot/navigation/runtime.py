from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
import hashlib
import math
import time
import uuid

from openpilot.starpilot.navigation import nav_log
from openpilot.starpilot.navigation.arrival_spot import ArrivalSpots, ending_at_spot, left_road_at
from openpilot.starpilot.navigation.owner import ConflictError, NavigationOwner, ValidationError, ROUTE_AVOIDANCES
from openpilot.starpilot.navigation.route_engine import SLOW_MPS, MapboxRouteEngine, NavigationRoute, distance
from openpilot.starpilot.navigation.phone_check import PhoneRouteCheck
from openpilot.starpilot.navigation.google_routes import (
  GoogleRouteEngine, GoogleRoutesFailed, essentials_budget, route_budget, write_route_status,
)

from openpilot.starpilot.gps.phone import phone_gps_status, read_phone_gps
from openpilot.starpilot.gps.source import GPS_MAX_AGE_NS, GPS_SERVICES, bearing, select_location

ARRIVED_NS = 5_000_000_000      # stopped at the destination this long shows "You have arrived"
END_ROUTE_NS = 15_000_000_000   # ...and this long ends navigation, like tapping End navigation
STOPPED_RADIUS_M = 100.         # stopped this close to the destination arrives, wherever the route itself ends
PARKED_RADIUS_M = 300.          # a drive that ends or starts this close to the destination arrived (garages lose GPS)
DRIVE_END_NS = 5_000_000_000    # the car has been off this long, not a deviceState hiccup
MOVING_MPS = 5.                 # a Google route asked for faster than this starts the way the car faces
TRAFFIC_EVERY_NS = 450_000_000_000  # Google's traffic corrects the arrival time this often (one Pro request)
TRAFFIC_MIN_M = 2000.           # ...but not this close to the destination
TRAFFIC_MATCH_M = 500.          # Google's answer must be for about the same remaining distance
SLOW_ROUTE_NS = 4_000_000_000   # a route request open this long asks the iPhone for one (Wi-Fi without internet)
OFF_ROUTE_NS = 2_000_000_000    # off the route this long reroutes
SLOW_OFF_ROUTE_NS = 8_000_000_000  # ...or this long when slower than SLOW_MPS (garages, lots)
JOINED_M = 25.                  # this close to the line, the car has joined the route
UNJOINED_REROUTE_M = 300.       # before joining, only this far from where the route starts reroutes (leaving a garage or lot)
TRAIL_STEP_M = 4.               # the car's own trail, kept to find where it left the road at a destination
TRAIL_POINTS = 200
LEFT_PLACE_M = 400.             # this far from the destination again, the car did not park there
TRAIL_LOST_NS = 60_000_000_000  # the car went on this long without a fix before it was switched off: where it parked is unknown


def location(sm, now_ns: int, phone_fix=None):
  fix = select_location(sm, now_ns, phone_fix=phone_fix)
  if fix is not None and now_ns > fix[0] + GPS_MAX_AGE_NS:
    # A phone fix held past the route's control age; a fresh comma or car fix keeps progress moving.
    fix = select_location(sm, now_ns, mode="comma") or fix
  if fix is None:
    return None
  stamp, gps = fix
  speed = max(0., gps.speed) if math.isfinite(gps.speed) else None
  return stamp, (gps.longitude, gps.latitude), speed, bearing(gps)


class RouteRuntime:
  def __init__(self, owner: NavigationOwner, engine=None, executor=None, google_engine=None):
    self.owner = owner
    if engine is None:
      from openpilot.starpilot.navigation.mapbox_budget import MonthlyBudget
      engine = MapboxRouteEngine(owner.session, MonthlyBudget('directions', owner.root / 'mapbox-usage'))
    self.engine = engine
    self.google_engine = google_engine or GoogleRouteEngine(owner.session, route_budget(owner.google_root),
                                                            essentials_budget(owner.google_root))
    self.joined_route = None
    self.joined = False
    self.eta_route = None
    self.eta_ratio = 1.
    self.traffic_future = None
    self.traffic_job = None
    self.traffic_due = 0
    self.executor = executor or ThreadPoolExecutor(max_workers=1, thread_name_prefix='route')
    self.traffic_executor = executor or ThreadPoolExecutor(max_workers=1, thread_name_prefix='traffic')
    self.key = None
    self.route = None
    self.routes = []
    self.future = None
    self.fetch_key = None
    self.preview_only = False
    self.retry_after = 0
    self.off_route_since = 0
    self.arrived_since = 0
    self.ended_revision = None
    self.session = uuid.uuid4().hex
    self.drive = 0
    self.drive_fix = None
    self.drive_off_since = 0
    self.drive_start_pending = False
    self.parked_revision = None
    self.phone_trip = None
    self.phone_route = None
    self.fetch_started = 0
    self.unroutable = False
    self.phone_check = PhoneRouteCheck(owner.root / 'phone-trips')
    self.spots = ArrivalSpots(owner.root)
    self.trail = deque(maxlen=TRAIL_POINTS)
    self.trail_drive = 0
    self.trail_off_since = 0
    self.trail_seen = 0
    self.arrival = None

  def update(self, now_ns: int, position, drive_id: int) -> dict:
    if position is not None:
      stamp, coordinates, _, bearing = position
      if 0 < stamp <= now_ns <= stamp + GPS_MAX_AGE_NS:
        self.owner.position_store.record({'longitude': coordinates[0], 'latitude': coordinates[1], 'bearing': bearing})
    if position is None:
      self.owner.position_store.flush()
    settings = self.owner.read_routing()
    if self._parked_at_destination(now_ns, position, drive_id, settings):
      self.parked_revision = settings['revision']
    if self.parked_revision is not None:
      if self.parked_revision == settings['revision'] and self.ended_revision != settings['revision']:
        self._end_route(settings['revision'])
        settings = self.owner.read_routing()
      if self.parked_revision != settings['revision'] or self.ended_revision == settings['revision']:
        self.parked_revision = None
    selected = settings['destination']
    destination_key = None if selected is None else (selected['id'], selected['longitude'], selected['latitude'])
    exclusions = tuple(value for key, value in ROUTE_AVOIDANCES.items() if settings[key])
    credentials = (settings['token'], settings['googleKey'] if settings['routeProvider'] == 'google' else '')
    key = (settings['enabled'], hashlib.sha256('\0'.join(credentials).encode()).digest(), destination_key,
           drive_id, exclusions, settings['routeProvider'], settings['routingRevision'], settings['arrivalSpots'])
    if key != self.key:
      self.key, self.route = key, None
      self.routes = []
      self.fetch_key = None
      self.preview_only = False
      self.retry_after = self.off_route_since = self.arrived_since = 0
      if self.phone_route is not None:
        self.phone_check.stop('cleared')
      self.phone_trip = self.phone_route = None
      self.unroutable = False
      self.fetch_started = now_ns
    self._follow_arrival(now_ns, position, drive_id, settings)
    # A saved origin can draw a preview, but a fresh fix must calculate its own route.
    if position is not None and self.preview_only:
      self.route, self.routes = None, []
      self.retry_after = 0
      self.fetch_key = None  # reject an in-flight request from the saved origin
      self.preview_only = False
    base_status = ('disabled' if not settings['enabled'] else 'needsKey' if not settings['token'] else
                   'noDestination' if settings['destination'] is None else 'waitingForLocation')
    result = {'sessionId': self.session, 'frameMonoTime': now_ns, 'startedMonoTime': drive_id,
                  'revision': settings['revision'], 'enabled': settings['enabled'], 'status': base_status,
                  'destinationName': (settings['destination'] or {}).get('name', ''), 'instruction': {}, 'nextManeuver': {},
                  'route': [], 'locationMonoTime': 0, 'controlValid': False}
    if self.future is not None and self.future.done():
      try:
        route = self.future.result()
      except (ValidationError, OSError, ValueError):
        route = None
      if self.fetch_key == self.key:
        self.routes = self._ending_at_spot(getattr(route, 'alternatives', [route]), settings) if route is not None else []
        self.route = self.routes[0] if self.routes else None
        if self.routes:
          self.owner.record_routes(settings['revision'], self.routes)
        self.retry_after = now_ns + 30_000_000_000 if route is None else 0
        self.unroutable = route is None
      self.future = None
    if base_status == 'waitingForLocation':
      self._adopt_phone_trip(settings)
    if self.routes:
      if getattr(self, 'routes_revision', None) != settings['revision']:
        self.owner.record_routes(settings['revision'], self.routes)
        self.routes_revision = settings['revision']
      index = settings.get('routeChoice', 0)
      selected_route = self.routes[index] if type(index) is int and 0 <= index < len(self.routes) else self.routes[0]
      if selected_route is not self.route:
        self.off_route_since = self.arrived_since = 0
      self.route = selected_route
    if base_status != 'waitingForLocation':
      return result
    if self.future is not None and now_ns - self.fetch_started >= SLOW_ROUTE_NS:
      self.unroutable = True
    if position is None:
      if self.route is not None:
        result['route'] = self.route.preview()
        # Distinguish an initial saved-position preview from a live route losing GPS.
        if drive_id and self.drive_start_pending and self.preview_only:
          result['source'] = 'savedPreview'
      else:
        saved = self.owner.position_store.read()
        if saved is not None:
          result['status'] = 'routeUnavailable' if self.unroutable else 'routing'
          if self.future is None and now_ns >= self.retry_after:
            self.preview_only = True
            self.fetch_key = self.key
            self.fetch_started = now_ns
            self.future = self.executor.submit(*self._fetcher(credentials), (saved['longitude'], saved['latitude']),
                                               settings['destination'], None if credentials[1] else saved.get('bearing'), exclusions)
      return result
    stamp, coordinates, speed, bearing = position
    result['locationMonoTime'] = stamp
    if self.route is None:
      result['status'] = 'routeUnavailable' if self.unroutable else 'routing'
      if self.future is None and now_ns >= self.retry_after:
        self.fetch_key = self.key
        self.fetch_started = now_ns
        moving = speed is not None and speed >= MOVING_MPS
        self.future = self.executor.submit(*self._fetcher(credentials), coordinates, settings['destination'],
                                           bearing if moving or not credentials[1] else None, exclusions)
      return result
    progress = self.route.progress(coordinates, speed, bearing)
    fresh = now_ns <= stamp + GPS_MAX_AGE_NS
    may_reroute = self._may_reroute(coordinates, progress, selected)
    off_route = fresh and progress.off_route and may_reroute
    self.off_route_since = (self.off_route_since or now_ns) if off_route else 0
    arriving = progress.arrived or (speed is not None and speed < 2 and
                                    distance(coordinates, (selected['longitude'], selected['latitude'])) < STOPPED_RADIUS_M)
    self.arrived_since = (self.arrived_since or now_ns) if fresh and arriving else 0
    hold = SLOW_OFF_ROUTE_NS if speed is None or speed < SLOW_MPS else OFF_ROUTE_NS
    if self.off_route_since and now_ns - self.off_route_since >= hold:
      if self.route is self.phone_route:
        self.owner.drop_phone_trip(self.phone_trip)
        self.phone_check.stop('off route')
        self.phone_route = None
        self.unroutable = True
      self.route = None
      self.routes = []
      result['status'] = 'routeUnavailable' if self.unroutable else 'routing'
      return result
    arrived = self.arrived_since and now_ns - self.arrived_since >= ARRIVED_NS
    self._traffic_eta(now_ns, credentials[1], coordinates, speed, bearing, settings['destination'], exclusions, progress.instruction)
    if self.arrived_since and now_ns - self.arrived_since >= END_ROUTE_NS:
      self._end_route(settings['revision'])
    result.update(status='arrived' if arrived else 'guiding', instruction=progress.instruction,
                  nextManeuver=progress.next_maneuver, route=self.route.preview(),
                  controlValid=bool(speed is not None and fresh and drive_id > 0 and not progress.off_route and not arriving and stamp >= drive_id and
                                    (self.route is not self.phone_route or
                                     self.phone_check.allows(progress.step, progress.instruction['distanceMeters'],
                                                             progress.next_maneuver['distanceMeters']))))
    return result

  def _adopt_phone_trip(self, settings) -> None:
    trip = self.owner.read_phone_trip(settings)
    if trip is None or trip[0] == self.phone_trip:
      return
    self.phone_trip = trip[0]
    try:
      route = NavigationRoute(trip[1])
    except ValidationError:
      return
    self.phone_route = self.route = route
    self.phone_check.start(trip[0], route, trip[1])
    self.routes = [route]
    self.fetch_key = None
    self.preview_only = False
    self.retry_after = self.off_route_since = self.arrived_since = 0
    self.unroutable = False
    self.routes_revision = None

  def _may_reroute(self, coordinates, progress, destination) -> bool:
    """No reroutes before the car first reaches the route near its start, or near the destination (garages, lots)."""
    if self.route is not self.joined_route:
      self.joined_route, self.joined = self.route, False
    if progress.separation <= JOINED_M and not progress.off_route:
      self.joined = True
    if distance(coordinates, (destination['longitude'], destination['latitude'])) < PARKED_RADIUS_M:
      return False
    return self.joined or (self.route is not None and distance(coordinates, self.route.points[0]) >= UNJOINED_REROUTE_M)

  def _traffic_eta(self, now_ns: int, key: str, coordinates, speed, bearing, destination, exclusions, instruction: dict) -> None:
    """The route's own remaining time, scaled by how far off Google's latest traffic said it was."""
    if self.route is not self.eta_route:
      self.eta_route, self.eta_ratio, self.traffic_future = self.route, 1., None
      self.traffic_due = now_ns + (TRAFFIC_EVERY_NS if getattr(self.route, 'traffic_aware', True) else 0)
    if self.traffic_future is not None and self.traffic_future.done() and self.traffic_job is not None:
      route, static, meters = self.traffic_job
      try:
        duration, google_meters = self.traffic_future.result()
      except (GoogleRoutesFailed, ValidationError, OSError, ValueError):
        duration = None
      if duration is not None and route is self.route and static > 0 and abs(google_meters - meters) <= max(TRAFFIC_MATCH_M, meters * .15):
        self.eta_ratio = min(4., max(.5, duration / static))
      self.traffic_future = None
    static, meters = instruction['remainingDurationSeconds'], instruction['remainingDistanceMeters']
    if key and self.traffic_future is None and now_ns >= self.traffic_due and meters > TRAFFIC_MIN_M:
      self.traffic_due = now_ns + TRAFFIC_EVERY_NS
      self.traffic_job = (self.route, static, meters)
      moving = speed is not None and speed >= MOVING_MPS
      self.traffic_future = self.traffic_executor.submit(self.google_engine.traffic, key, coordinates, destination,
                                                 bearing if moving else None, exclusions)
    instruction['remainingDurationSeconds'] = static * self.eta_ratio

  def _fetcher(self, credentials):
    return (self._fetch_google, credentials) if credentials[1] else (self.engine.fetch, credentials[0])

  def _fetch_google(self, credentials, position, destination, bearing, exclusions):
    """Google's traffic-aware route; Mapbox routes the trip whenever Google cannot."""
    token, key = credentials
    try:
      route = self.google_engine.fetch(key, position, destination, bearing, exclusions)
    except GoogleRoutesFailed as error:
      write_route_status(self.owner.google_root, error.failure)
      return self.engine.fetch(token, position, destination, bearing, exclusions)
    write_route_status(self.owner.google_root, None)
    return route

  @staticmethod
  def _near_destination(settings, coordinates) -> bool:
    selected = settings['destination']
    return (selected is not None and coordinates is not None and
            distance(coordinates, (selected['longitude'], selected['latitude'])) < PARKED_RADIUS_M)

  def _parked_at_destination(self, now_ns: int, position, drive_id: int, settings) -> bool:
    """A drive that ends or starts near the destination counts as arrived, even without a final GPS fix."""
    fresh = position is not None and 0 < position[0] <= now_ns <= position[0] + GPS_MAX_AGE_NS
    if not drive_id:
      if not self.drive:
        return False
      self.drive_off_since = self.drive_off_since or now_ns
      if now_ns - self.drive_off_since < DRIVE_END_NS:
        return False
      parked = self._near_destination(settings, self.drive_fix)
      self.drive, self.drive_fix, self.drive_off_since = 0, None, 0
      return parked
    self.drive_off_since = 0
    parked = False
    if drive_id != self.drive:
      # Where the car was last seen, then the first fix of this drive
      self.drive, self.drive_fix, self.drive_start_pending = drive_id, None, True
      saved = self.owner.position_store.read()
      parked = saved is not None and self._near_destination(settings, (saved['longitude'], saved['latitude']))
    if fresh:
      self.drive_fix = position[1]
      if self.drive_start_pending:
        self.drive_start_pending = False
        parked = parked or self._near_destination(settings, position[1])
    return parked

  def _ending_at_spot(self, routes: list, settings) -> list:
    """Routes to a place the car has parked at before end where it left the road then."""
    try:
      selected = settings['destination']
      spot = self.spots.spot((selected['longitude'], selected['latitude'])) if settings['arrivalSpots'] else None
      if spot is None:
        return routes
      moved = [ending_at_spot(route, spot) for route in routes]
      if moved[0] is not None:
        nav_log.post('navd', 'arrival_spot', used=True, moved_m=round(moved[0].cumulative[-1] - routes[0].cumulative[-1]))
      return [new or route for new, route in zip(moved, routes, strict=True)]
    except Exception:
      return routes

  def _follow_arrival(self, now_ns: int, position, drive_id: int, settings) -> None:
    """Keeps the car's trail and the route it was guided along near a destination; a drive that ends there saves
    where the car left the road."""
    if drive_id != self.trail_drive:
      if not drive_id:
        self.trail_off_since = self.trail_off_since or now_ns
        if now_ns - self.trail_off_since < DRIVE_END_NS:
          return
        self._save_spot(settings)
      self.trail.clear()
      self.trail_drive, self.trail_off_since, self.arrival = drive_id, 0, None
    self.trail_off_since = 0
    if not drive_id or position is None or not 0 < position[0] <= now_ns <= position[0] + GPS_MAX_AGE_NS:
      return
    here = position[1]
    self.trail_seen = now_ns
    if not self.trail or distance(self.trail[-1], here) >= TRAIL_STEP_M:
      self.trail.append(here)
    selected = settings['destination']
    if selected is not None:
      pin = (selected['longitude'], selected['latitude'])
      if self.arrival is not None and self.arrival[0] != pin:
        self.arrival = None
      if self.route is not None and self.route is not self.phone_route and distance(here, pin) < PARKED_RADIUS_M:
        self.arrival = (pin, self.route)
    if self.arrival is not None and distance(here, self.arrival[0]) > LEFT_PLACE_M:
      self.arrival = None

  def _save_spot(self, settings) -> None:
    try:
      if self.arrival is None or not settings['arrivalSpots'] or self.trail_off_since - self.trail_seen > TRAIL_LOST_NS:
        return
      (pin, route), trail = self.arrival, list(self.trail)
      left = left_road_at(route, trail)
      if left is not None:
        self.spots.save(pin, left.spot, lambda: self.owner.read()['arrivalSpots'])
        nav_log.post('navd', 'arrival_spot', saved=True, moved_m=round(left.along - route.cumulative[-1]),
                     parked_m=round(distance(trail[-1], left.spot)))
    except Exception:
      pass

  def _end_route(self, revision: str) -> None:
    # Once per destination; a concurrent change (new destination, Galaxy edit) wins over arrival.
    if self.ended_revision == revision:
      return
    try:
      self.owner.clear(revision, True)
    except ConflictError:
      self.ended_revision = revision
    except (ValidationError, OSError):
      return
    else:
      self.ended_revision = revision


def phone_gps_dict(phone_fix) -> dict | None:
  if phone_fix is None:
    return None
  gps = dict(vars(phone_fix[1]))
  gps["vNED"] = list(gps.get("vNED", ()))
  return gps


def publish_status(pm, value: dict, phone_fix=None) -> None:
  from openpilot.cereal import messaging
  message = messaging.new_message('starpilotNavigation', valid=True)
  from openpilot.starpilot.navigation.wire import navigation_envelope
  message.starpilotNavigation = {**navigation_envelope(value), **({'phoneGps': gps} if (gps := phone_gps_dict(phone_fix)) else {})}
  pm.send('starpilotNavigation', message)


def phone_gps_line(status) -> tuple | None:
  """Why phone fixes are or are not arriving, as a change-only log key; counts and timing ride along unkeyed."""
  if status is None:
    return None
  stale = status['receivedAgeMs'] > 10_000
  return ('silent' if stale else status['reason'], bool(status['usable']))


def corroborate(local_map, sm, phone, drive_id: int, now_ns: int, boot_offset_ns: int) -> None:
  """Junction evidence is only read while a phone is guiding, once per published frame, and never across drives."""
  changed = bool(drive_id and local_map.drive and drive_id != local_map.drive)
  local_map.drive = drive_id or local_map.drive
  if (phone is None or changed) and (local_map.last_event_ns or local_map.held is not None or local_map.odometer):
    local_map.reset()
  if phone is not None:
    local_map.update(sm['mapdOut'], valid=sm.valid['mapdOut'], event_boot_ns=sm.logMonoTime['mapdOut'],
                     received=sm.updated['mapdOut'], alive=sm.alive['mapdOut'], now_boot_ns=now_ns + boot_offset_ns)


def main():
  from openpilot.cereal import messaging
  from openpilot.common.realtime import Ratekeeper
  from openpilot.common.swaglog import cloudlog
  owner = NavigationOwner()
  runtime = RouteRuntime(owner)
  from openpilot.common.params import Params
  from openpilot.starpilot.navigation.phone import (GuidanceHold, GuidanceLog, IphoneReminder, RouteAgreement, boot_offset_ns,
                                                    read_phone_navigation, select_navigation, write_verdict)
  from openpilot.starpilot.navigation.notification import LocalMapCorroborator
  params = Params()
  local_map = LocalMapCorroborator()
  agreement = RouteAgreement()
  hold = GuidanceHold()
  guidance_log = GuidanceLog()
  reminder = IphoneReminder()
  last_reason = None
  verdict_due = 0
  last_phone_gps = None
  sm = messaging.SubMaster(['deviceState', 'mapdOut', *(service for service in GPS_SERVICES if service != 'starpilotNavigation')])
  pm = messaging.PubMaster(['starpilotNavigation'])
  # Forward new phone measurements promptly; held fixes still need only a 1 Hz heartbeat.
  rate = Ratekeeper(5.)
  next_update_ns = 0
  last_phone_stamp = 0
  try:
    while True:
      sm.update(0)
      now = time.monotonic_ns()
      device = sm['deviceState']
      device_stamp = sm.logMonoTime['deviceState']
      drive_id = (device.startedMonoTime if sm.valid['deviceState'] and device.started and
                  0 < device.startedMonoTime <= device_stamp <= now <= device_stamp + 2_000_000_000 else 0)
      try:
        phone_fix = read_phone_gps(now)
        phone_stamp = phone_fix[0] if phone_fix is not None else 0
        if now >= next_update_ns or phone_stamp != last_phone_stamp:
          next_update_ns = now + 1_000_000_000
          last_phone_stamp = phone_stamp
          gps_status = phone_gps_status(now)
          gps_line = phone_gps_line(gps_status)
          if gps_line != last_phone_gps:
            last_phone_gps = gps_line
            if gps_status is not None and gps_line is not None:
              cloudlog.info('phone gps: %s usable=%s accepted=%s rejected=%s bounded=%s uncertaintyMs=%s', *gps_line,
                            *(gps_status.get(key) for key in ('acceptedCount', 'rejectedCount', 'timingBounded', 'timingUncertaintyMs')))
          fix = location(sm, now, phone_fix)
          value = runtime.update(now, fix, drive_id)
          try:
            official_active = params.get_bool('NavigationEnabled') and bool(params.get('NavDestination'))
            phone_enabled = owner.read().get('phoneNavigation', False)
            if not phone_enabled:
              hold = GuidanceHold()
            phone = hold.update(read_phone_navigation(now), now) if phone_enabled else None
            if (sent := guidance_log.update(phone)) is not None:
              cloudlog.event('phoneGuidance', **sent)
            corroborate(local_map, sm, phone, drive_id, now, boot_offset_ns() if phone is not None else 0)
            diagnostics = {}
            value = select_navigation(value, phone, now_ns=now, drive_id=drive_id, official_active=official_active,
                                      phone_enabled=phone_enabled, diagnostics=diagnostics, local_map=local_map,
                                      speed=fix[2] if fix is not None and len(fix) > 2 else None, agreement=agreement, fix=fix)
            reason = diagnostics['reason'], diagnostics.get('mapStatus', ''), diagnostics.get('mapReason', '')
            if reason != last_reason:
              last_reason = reason
              # The published frame carries the junction's distance once confirmed, so keep the phone's own here.
              cloudlog.info('notification navigation: %s %s detail=%s phone=%s', *reason, diagnostics.get('detail', ''))
              verdict_due = 0
            if phone is not None and now >= verdict_due:
              verdict_due = now + 5_000_000_000
              write_verdict(*reason, now)
            value = reminder.update(value, phone, now_ns=now, drive_id=drive_id, phone_enabled=phone_enabled, official_active=official_active)
          except Exception:
            cloudlog.exception('phone guidance failed; keeping the comma route')
            hold = GuidanceHold()
          publish_status(pm, value, phone_fix)
      except (ValidationError, OSError, ValueError):
        cloudlog.warning('navigation settings or route unavailable')
      rate.keep_time()
  finally:
    owner.position_store.flush(force=True)


if __name__ == '__main__':
  main()
