"""Detected objects kept on the road after the camera loses them.

Positions live in the car's frame (x forward from the camera, y right) and are moved every frame by the car's own
motion, so a parked car slides past and behind at exactly the car's speed and holds still while the car is stopped.
Moving cars ahead and alongside coast through brief gaps, then fade while still moving.
Everything fades out over FADE_S once it is far behind, long unseen, or no longer seen where the camera can see.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from openpilot.starpilot.render_objects.channel import WIDE_FRAME
from openpilot.starpilot.render_objects.classes import CYCLIST, HEADLIGHTS, HYDRANT, PERSON, STOP_SIGN, TAILLIGHTS, TRAFFIC_LIGHT, VEHICLE


FADE_S = 1.0
BEHIND_M = 30.0
UNSEEN_MOVING_S = 6.0      # while driving, anything not re-seen this long fades ...
STATIC_AHEAD_MAX_S = 20.0  # ... except fixed things still ahead, until they are passed (or this long)
STOPPED_V = 0.5
STOPPED_AFTER_S = 3.0
SHORT_COAST_S = 1.35
STOPPED_NEW_CAR_SCORE = 0.45  # weak boxes can refresh an existing car but cannot start one at rest
UNSEEN_STOPPED_S = 8.0     # at a red light only what is still detected stays
IN_VIEW_UNSEEN_S = 2.0     # gone from where the camera is looking: it was a false box or has left
EXTRAPOLATE_S = 1.5
MAX_OBJECTS = 40
SMOOTHING = 0.5
MOVING_SMOOTHING = 0.8     # a moving thing follows its sightings closely
VELOCITY_SMOOTHING = 0.3
FIRST_VELOCITY_WEIGHT = 0.6 # the first speed estimate counts for more, but range noise stops it counting fully
PASSING_SPEED_MPS = 8.0    # extra speed relative to ego allowed before the first velocity estimate
CONFIRM_WITHIN_S = 1.25
STATIC_SPEED = 3.0         # m/s: a car slower than this is parked or queued, pinned to the road (range noise alone reads as ~2)
WALKING_SPEED = 0.8        # m/s: people and cyclists count as moving from a slow walk
FIXED = (TRAFFIC_LIGHT, STOP_SIGN, HYDRANT)
MOVERS = (PERSON, CYCLIST, VEHICLE)
# How far a new sighting may be from a remembered one and still be it: grows with range, as the range estimate does.
MATCH_M = {VEHICLE: 2.5, PERSON: 1.5, CYCLIST: 2.0, TRAFFIC_LIGHT: 2.0, STOP_SIGN: 2.0, HYDRANT: 1.5}
MATCH_PER_M = 0.06
MERGE_LATERAL_M = 2.5
MERGE_SPEED_DIFF = 3.0
FIXED_MATCH_PER_M = 0.1    # fixed things get a wider gate: nothing else of their kind stands that close
# A mover whose speed is not known yet may have kept pace with the car or come towards it at the car's speed, so it is
# looked for along that stretch of road too; once its speed is known only a little of that slack stays.
UNKNOWN_SPEED_SLACK = 1.0
KNOWN_SPEED_SLACK = 0.5
SPEED_KNOWN_AFTER = 3       # sightings
VIEW_SLOPE = 0.5           # |y| < 0.5 x: inside the road camera's view
VIEW_RANGE = (6.0, 60.0)
CONFIRM_SIGHTINGS = 2
UNSURE_STILL_V = 8.0       # m/s: while we drive this fast ...
UNSURE_STILL_X = 10.0      # ... a car this far ahead with no motion of its own established ...
UNSURE_STILL_S = 0.3       # ... and unseen this long is not held in place: it would slide back at our speed
UNSURE_STILL_FADE_S = 0.3
CAR_COAST_S = 3.0
REAR_BUMPER_M = -4.0
MAX_PREDICTION_S = 0.75
FACE_VOTES = 4
GLIDE_TAU_S = 0.15         # a new sighting moves the drawn object there over a few render frames, not in one jump


@dataclass
class Remembered:
  cls: int
  x: float
  y: float
  score: float
  first_seen: float
  last_seen: float
  vx: float = 0.0  # m/s over the ground, in the car's frame
  vy: float = 0.0
  fade_from: float | None = None
  sightings: int = 1
  missed_frames: int = 0
  superseded: bool = False
  rx: float = math.nan  # the last sighting itself, unsmoothed, for the velocity
  ry: float = math.nan
  gx: float = 0.0  # drawn minus estimated position, shrinking to zero
  gy: float = 0.0
  age_s: float = 0.0
  short_coast: bool = False
  fade_on_miss: bool = False
  rolling_crossing: bool = False
  crossing: float = 0
  side_hits: int = 0
  held_side: bool | None = None
  turn_fraction: float = 1.0
  last_vx: float = 0.0
  last_vy: float = 0.0
  track_id: int = 0
  last_lamp: int = 0
  lamp: int = 0
  missed_lateral: bool = False
  face: int = 0  # lit headlights count up, lit taillights down
  wide: bool = False

  @property
  def moving(self) -> bool:
    if self.cls not in MOVERS:
      return False
    return math.hypot(self.vx, self.vy) >= (STATIC_SPEED if self.cls == VEHICLE else WALKING_SPEED)


@dataclass(frozen=True)
class Shown:
  cls: int
  x: float
  y: float
  alpha: float
  moving: bool
  side: bool = False
  crossing: float = 0
  track_id: int = 0
  score: float = 0.
  unseen: float = 0.
  vx: float = 0.
  vy: float = 0.
  ray: float | None = None
  lamp: int = 0
  face: int = 0


def _gate(cls: int, x: float) -> float:
  return MATCH_M[cls] + (FIXED_MATCH_PER_M if cls in FIXED else MATCH_PER_M) * max(x, 0.0)


def in_view(x: float, y: float) -> bool:
  return VIEW_RANGE[0] <= x <= VIEW_RANGE[1] and abs(y) <= VIEW_SLOPE * x


class ObjectMemory:
  def __init__(self):
    self.objects: list[Remembered] = []
    self._clock: float | None = None
    self._stopped_since: float | None = None
    self._frame_id: int | None = None
    self._next_id = 1
    self._feed_shed = False
    self._v = 0.0

  def clear(self) -> None:
    self.objects.clear()
    self._clock = None
    self._stopped_since = None
    self._frame_id = None

  def advance(self, now: float, v_ego: float | None, yaw_rate: float | None) -> None:
    """Move everything by the car's motion since the last call. yaw_rate is rad/s, positive turning right."""
    dt = 0.0 if self._clock is None else min(max(now - self._clock, 0.0), 0.5)
    self._clock = now
    v = v_ego if v_ego is not None and math.isfinite(v_ego) else 0.0
    self._v = v
    if v < STOPPED_V:
      self._stopped_since = now if self._stopped_since is None else self._stopped_since
    else:
      self._stopped_since = None
    if dt <= 0.0:
      return
    turn = (yaw_rate if yaw_rate is not None and math.isfinite(yaw_rate) else 0.0) * dt
    c, s = math.cos(turn), math.sin(turn)
    decay = math.exp(-dt / GLIDE_TAU_S)
    for o in self.objects:
      if o.crossing:
        o.turn_fraction += max(-dt, min(dt, abs(o.crossing) - o.turn_fraction))
      else:
        o.turn_fraction = 1.0
      if (o.moving or o.crossing) and (now - o.last_seen <= EXTRAPOLATE_S or (o.cls == VEHICLE and o.x >= REAR_BUMPER_M)):
        o.x += o.vx * dt
        # A clipped oncoming box drifts inward as it leaves the camera.
        # At rest follow measured lateral motion, but do not coast into our lane.
        if not (self._passing(o) and o.vy * o.y < 0):
          o.y += o.vy * dt
      x = o.x - v * dt
      o.x, o.y = c * x + s * o.y, -s * x + c * o.y
      rx = o.rx - v * dt
      o.rx, o.ry = c * rx + s * o.ry, -s * rx + c * o.ry
      o.vx, o.vy = c * o.vx + s * o.vy, -s * o.vx + c * o.vy
      if o.cls == VEHICLE and turn:
        o.last_vx, o.last_vy = c * o.last_vx + s * o.last_vy, -s * o.last_vx + c * o.last_vy
      o.gx, o.gy = (c * o.gx + s * o.gy) * decay, (-s * o.gx + c * o.gy) * decay

  def observe(self, now: float, frame_id: int, seen, shed: bool = False, *, age_s=0.0, delay=0.0, yaw_rate=None) -> None:
    """Take one detector frame (each item has cls, score, x, y); a repeated frame id is ignored."""
    self._feed_shed = shed
    if shed or frame_id == self._frame_id:
      return
    self._frame_id = frame_id
    wide = frame_id >= WIDE_FRAME
    # An observation consumes a track once, so its lag is constant for all candidate pairs.
    taken: set[int] = set()
    by_kind = {}
    for i, o in enumerate(self.objects):
      if o.cls == PERSON and now - o.last_seen > 1.0:
        continue
      # An expired one-off return cannot confirm this frame. Do not let it steal a live match.
      if o.cls == VEHICLE and o.sightings == 1 and now - o.last_seen + o.age_s - age_s > CONFIRM_WITHIN_S:
        continue
      # A moving car that has completely faded at a stop cannot claim
      # a fresh observation using seconds of extrapolated motion.
      if o.cls == VEHICLE and o.short_coast and o.moving and now - o.last_seen >= SHORT_COAST_S:
        continue
      if o.cls == VEHICLE and (o.missed_frames >= 3 or o.superseded):
        continue
      if o.fade_from is None:
        lag = min(age_s, MAX_PREDICTION_S) if o.cls == VEHICLE and o.moving else 0.0
        by_kind.setdefault(PERSON if o.cls == CYCLIST else o.cls, []).append((i, o, lag))
    turn = yaw_rate * delay if yaw_rate is not None and math.isfinite(yaw_rate) else 0.0
    c, s = math.cos(turn), math.sin(turn)
    seen = sorted(seen, key=lambda s: (s.hint, s.x, -s.score))
    if PERSON in by_kind and sum(obj.cls == PERSON for obj in seen) > 1:
      # Match the clearest continuation first. Otherwise a noisy closer
      # return can take a neighbouring walker's track after an occlusion.
      def priority(obj):
        if obj.cls != PERSON:
          return math.inf
        if delay:
          x = obj.x - self._v * delay
          obj = obj._replace(x=c * x + s * obj.y, y=-s * x + c * obj.y)
        return min(self._distance(o, obj, now, age_s, lag) for _, o, lag in by_kind[PERSON])
      seen.sort(key=priority)
    for item in seen:
      if item.cls == TRAFFIC_LIGHT and item.score < 0.50 and not any(
        other.cls == TRAFFIC_LIGHT and other.score >= 0.50 and abs(other.y - item.y) > 2.0
        and abs(other.x - item.x) < 24.0 for other in seen):
        continue
      if delay:
        x = item.x - self._v * delay
        item = item._replace(x=c * x + s * item.y, y=-s * x + c * item.y)
      best, best_d = None, math.inf
      gate = _gate(item.cls, item.x)
      for i, o, lag in by_kind.get(PERSON if item.cls == CYCLIST else item.cls, ()):
        if i in taken:
          continue
        if item.hint:
          # Only a confirmed, recent crossing may use a weak height range.
          elapsed = now - o.last_seen + o.age_s - age_s
          if (not o.crossing or self._stopped_since is None or o.sightings < 3 or not 0.1 <= elapsed <= 0.6
              or not -3 <= item.x - o.rx <= 3 + 16 * elapsed or item.score < (0.65 if abs(o.crossing) == 1 else 0.40 if abs(o.crossing) < 0.2 and o.vx > 2 else 0.50)):
            continue
          lateral = (item.y / item.x - o.ry / o.rx) * o.rx if min(item.x, o.rx) > 1 else math.inf
          err = abs(lateral - o.vy * elapsed)
          if abs(lateral) <= 1.2 + abs(o.vy) * elapsed and err < min(best_d, 2.5):
            best, best_d = i, err
          continue
        # A crossing vehicle must not inherit a long-abandoned roadside track.
        if item.side and self._stopped_since is not None and now - o.last_seen > SHORT_COAST_S:
          continue
        # A faint return after a full fade needs the same evidence as a new car.
        if (item.cls == VEHICLE and self._stopped_since is not None and o.short_coast
            and now - o.last_seen >= SHORT_COAST_S and item.score < STOPPED_NEW_CAR_SCORE):
          continue
        if o.rolling_crossing or (item.side and o.side_hits):
          elapsed = now - o.last_seen + o.age_s - age_s
          dy = self._side_motion(o, item, elapsed, yaw_rate)
          if dy is not None:
            error = abs(dy - o.vy * elapsed) if o.crossing else abs(dy)
            if error < best_d:
              best, best_d = i, error
            continue
          if o.rolling_crossing and self._stopped_since is None:
            # A stationary car behind the crossing can be at the same
            # bearing for one exposure. It must not inherit the motion.
            continue
        # The distance cannot beat this lateral bound except for the stopped broadside case.
        if item.cls == VEHICLE and not (item.side and o.side_hits and self._stopped_since is not None):
          limit = MERGE_LATERAL_M if now - o.last_seen <= 0.75 else gate
          # A wide box can span two fast oncoming cars during a partial occlusion.
          # Don't give it the neighbouring lane when a narrower box follows.
          if item.side and o.vx < -5. and o.sightings >= 3 and now - o.last_seen < 0.4 and not o.side_hits:
            limit = min(limit, 1.4)
          if abs(o.y - item.y - o.vy * lag) > limit:
            continue
        d = self._distance(o, item, now, age_s, lag)
        if (o.cls == VEHICLE and item.side and self._stopped_since is not None and o.sightings >= 3 and
            not o.side_hits and o.vy * item.y > 0. and o.vy * o.last_vy > 0. and abs(o.vy) > 4.):
          # In an overlap, prefer the continuous broadside observation to a
          # car leaving the junction that has already missed a capture.
          elapsed = now - o.last_seen + o.age_s - age_s
          if .30 < elapsed <= .65:
            d += min(2.5, .50 * elapsed * max(abs(o.vy), abs(o.last_vy)))
        if d < best_d and d <= gate:
          best, best_d = i, d
      if best is None and item.hint:
        continue
      if best is None:
        # A combined box and one of its children can survive NMS. If another
        # observation has already updated the same physical footprint, don't
        # start a second track in that footprint. Adjacent lanes stay distinct.
        if item.cls == VEHICLE and any(
          self.objects[i].cls == VEHICLE and self.objects[i].vx < -5. and self.objects[i].sightings >= 3
          and abs(self.objects[i].rx - item.x) < 2.0
          and abs(self.objects[i].ry - item.y) < 1.2 for i in taken):
          continue
        # A faint box can refresh an existing car. Require clearer evidence to create a roadside track.
        if (item.cls == VEHICLE and item.score < STOPPED_NEW_CAR_SCORE
            and (self._stopped_since is not None or item.x > 30.0 or abs(item.y) > 6.0)):
          continue
        self.objects.append(Remembered(item.cls, item.x, item.y, item.score, now, now, rx=item.x, ry=item.y, age_s=age_s,
                                       side_hits=int(item.side), track_id=self._next_id, last_lamp=item.lamp, wide=wide))
        self._next_id += 1
        continue
      o = self.objects[best]
      taken.add(best)
      dt = now - o.last_seen + o.age_s - age_s
      # In the overlap, prefer a recent narrow measurement over alternating range estimates.
      if dt <= 0 or (wide and not o.wide and dt < .15):
        continue
      stale_first = o.sightings == 1 and dt > CONFIRM_WITHIN_S
      can_measure = o.cls in MOVERS and not stale_first and 0.02 < dt < 2.0 and math.isfinite(o.rx)
      quiet = sustained = converging = False
      # A passing vehicle disappears past the image edge nose first. Do not pull it
      # back towards our lane as its visible width collapses.
      if (can_measure and o.cls == VEHICLE and o.sightings >= 3 and o.vx < -0.8 and
          self._v > 0.5 and abs(o.ry) >= 3. and o.ry * item.y > 0. and abs(item.y) < abs(o.ry)
          and abs(item.y) > 0.4 * item.x and not o.crossing and not item.side):
        item = item._replace(y=o.ry)
      # One broad return during a fast head-on pass may contain the car next to it.
      # Keep its measured range, but do not collapse two lanes into one.
      if (can_measure and item.cls == VEHICLE and item.side and not o.side_hits and o.sightings >= 3
          and o.vx < -5. and abs(o.vy) < 2. and self._v > 0.5 and dt < 0.4):
        item = item._replace(y=o.ry, side=False)
      if o.cls == VEHICLE and o.sightings >= 3 and not o.crossing and not o.moving and self._stopped_since is not None:
        if o.held_side is None:
          o.held_side = o.side_hits >= 2
      elif o.crossing or o.moving or (not item.side and o.side_hits < 3):
        o.held_side = None
      lateral = can_measure and self._side_motion(o, item, dt, yaw_rate) is not None
      o.rolling_crossing = lateral
      if lateral:
        # Broadside range varies as the visible bumper changes. Use
        # odometry for depth, preserving the measured bearing.
        depth = o.rx + max(-1.8 * dt, min(1.8 * dt, (item.x - o.rx) * .16))
        item = item._replace(x=depth, y=item.y * depth / item.x)
      walking = can_measure and o.cls == item.cls == PERSON and min(item.x, o.rx) > 2.
      if walking:
        # Preserve the angular trajectory through foot and head jitter.
        # Smooth depth at capture time, after compensating for ego motion.
        residual = (item.x - o.rx) * -math.expm1(-dt / .6)
        depth = o.rx + max(-2.5 * dt, min(2.5 * dt, residual))
        item = item._replace(x=depth, y=depth * item.y / item.x)
      if can_measure:
        vx, vy = (item.x - o.rx) / dt, (item.y - o.ry) / dt
        if walking:
          vy = max(-4., min(4., vy))
        # While turning, an oncoming vehicle can cross the image before it ever
        # enters our lane. Require closing and lateral motion after undoing ego yaw.
        if (o.cls == VEHICLE and not o.crossing and not item.side and item.score >= .75 and o.score >= .7
            and self._v > 2. and yaw_rate is not None and abs(yaw_rate) > .16 and .1 < dt < .45
            and 4. < item.x < 24. and -20. < vx < -4. and 2. < abs(vy) < 13. and vy * yaw_rate < 0.):
          angular = vy - vx * item.y / item.x
          converging = angular * yaw_rate < 0. and abs(angular) > .7
        if not converging and o.cls == VEHICLE and not o.moving and item.x >= VIEW_RANGE[0] and 0 <= self._v < 10.0:
          quiet, sustained = self._vehicle_motion(o, item, dt, vx, vy)
          if quiet:
            o.vx = o.vy = 0.0
      across = lateral or (can_measure and o.cls == VEHICLE and o.side_hits and item.side and self._stopped_since is not None
                and 0.1 <= dt <= 0.65 and (2.0 <= abs(vy) <= 22 or (o.crossing and abs(vy) < 2.0)) and abs(item.x - o.rx) <= 3.5)
      # After a turn the detector sees a narrowing silhouette. Preserve
      # the observed arc if the new depth follows the lateral motion, or
      # the same box also produced a compatible height-only turn hint.
      continuing = False
      if (can_measure and abs(o.crossing) > .1 and not item.side and self._stopped_since is not None and
          o.sightings >= 2 and .10 <= dt <= .60 and item.score >= .65 and min(o.rx, item.x) > 3.):
        progress = (item.y / item.x - o.ry / o.rx) * o.rx * math.copysign(1., o.crossing)
        narrow = -3. < item.x - o.rx < 3. + 14. * dt and -.25 < progress < 1.2 + abs(o.vy) * dt
        height = (abs(item.x - o.rx) < 3. and any(
          h.hint and h.cls == item.cls and h.score == item.score and abs(h.x - item.x) < 3. and
          abs(h.y - item.y) < 2. for h in seen))
        continuing = narrow or height
      # A left or right turn can also bring traffic toward the camera.
      # Require sustained closing as the broadside silhouette narrows.
      if (can_measure and o.crossing and not item.hint and not item.side and self._stopped_since is not None
          and .1 <= dt <= .45 and o.crossing * item.y < 0. and abs(item.y) >= 2. and item.score >= (.45 if abs(o.crossing) > 1. else .65)
          and (abs(o.crossing) > 1. or (-14. < vx < -2.5 and -14. < o.last_vx < -2.5))):
        across = True
        o.vx = .6 * o.vx + .4 * min(0., max(-15., vx)) if o.vx < -1. else .5 * (vx + o.last_vx)
        o.vy = .65 * o.vy + .35 * max(-6., min(6., vy))
        if item.x < 10. and o.vy * item.y < 0.:
          o.vy *= .55
        o.crossing = math.copysign(2. - math.atan2(abs(o.vy), -o.vx) * 2. / math.pi, o.crossing)
        quiet = False
      elif item.hint or continuing:
        across = True
        o.vx = 0.7 * o.vx + 0.3 * max(0., min(14., vx))
        o.vy = 0.6 * o.vy + 0.4 * max(-6., min(6., vy))
        target = min(1., abs(math.atan2(o.vy, o.vx)) * 2 / math.pi)
        o.crossing = math.copysign(max(0.01, abs(o.crossing) - dt, min(abs(o.crossing), target)), o.crossing)
      elif across:
        previous_turn = abs(o.crossing)
        if o.crossing and abs(vy) < 2.0:
          vy = o.vy * 0.75
        o.crossing = 1 if vy > 0 else -1
        if o.sightings == 1 or (not previous_turn and abs(o.vy) < 2. and 2. <= abs(vy) <= 9. and item.score > .7):
          o.vy = vy
        else:
          o.vy = 0.65 * o.vy + 0.35 * vy
        # Repeated range growth on a narrowing silhouette is a turn away.
        # Zeroing forward speed here makes the turn fall behind its next box.
        if (previous_turn and 2. < vx < 14. and 2. < o.last_vx < 14. and abs(vx - o.last_vx) < 6.
            and item.score > .7 and o.sightings >= 4):
          speed = min(13., .5 * (vx + o.last_vx))
          o.vx = .55 * max(0., o.vx) + .45 * speed
        else:
          o.vx = max(0., o.vx) * .7 if previous_turn else 0.
        if o.vx > 2.5:
          fraction = abs(math.atan2(o.vy, o.vx)) * 2. / math.pi
          o.crossing = math.copysign(max(.35, fraction), o.crossing)
        if previous_turn:
          o.crossing = math.copysign(min(abs(o.crossing), previous_turn + .45 * dt), o.crossing)
        quiet = False
      elif o.crossing:
        o.crossing = 0
      if o.cls == VEHICLE:
        o.last_vx, o.last_vy = (vx, vy) if can_measure else (0.0, 0.0)
      if can_measure and not quiet and not across:
        k = FIRST_VELOCITY_WEIGHT if o.sightings == 1 else VELOCITY_SMOOTHING
        if converging:
          k = 0.85 if o.sightings == 1 else .60
        if abs(vx) < 65.0 and abs(vy) < 15.0:
          # A large displacement over a long capture interval is unlikely to be range noise.
          # Starting it at 60% speed would also under-correct the whole detector delay.
          clear_motion = (o.cls == VEHICLE and o.sightings == 1 and dt >= 0.3 and
                          abs(item.x - o.rx) >= 2 * _gate(o.cls, item.x))
          o.vx += (vx - o.vx) * (1.0 if clear_motion else (0.85 if sustained else k))
          o.vy += (vy - o.vy) * k
      k = MOVING_SMOOTHING if o.moving else SMOOTHING
      if o.cls in FIXED and o.sightings >= CONFIRM_SIGHTINGS:
        k = 0.08
      # Positions already include ego motion. Move confirmed vehicles from capture time to display time.
      lag = min(age_s, MAX_PREDICTION_S) if o.cls == VEHICLE and o.moving else 0.0
      if o.sightings == 1 and o.cls == VEHICLE:
        k = 1.0
      if quiet:
        k = 0.5 if o.sightings == 1 else min(0.25, dt * 0.45)
        if o.sightings > 1:
          k = min(k, dt * 0.8 / max(0.01, math.hypot(item.x - o.x, item.y - o.y)))
      if walking:
        k = .85
      if across or converging or walking:
        lag = min(age_s, 0.25)
      dx = (item.x + o.vx * lag - o.x) * (0.25 if across and abs(o.crossing) <= 1. else k)
      lateral_lag = 0.0 if self._passing(o) and o.vy * item.y < 0 else lag
      dy = (item.y + max(-1.0, min(o.vy * lateral_lag, 1.0)) - o.y) * k
      if across:
        dy = item.y + o.vy * lateral_lag - o.y
        if o.sightings > 1:
          # Bound corrections after occlusion so the drawn car does not jump a lane.
          allowance = max(0.25, 0.25 * abs(o.vy) * GLIDE_TAU_S)
          if item.score > .7 and dt < .32 and not item.hint and abs(o.vy) <= 9.:
            allowance = max(allowance, min(.9, .85 * abs(o.vy) * dt))
          dy = max(-allowance, min(allowance, dy))
      if o.sightings >= CONFIRM_SIGHTINGS:
        if o.cls == VEHICLE and o.vx < -3. and abs(o.vy) < abs(o.vx):
          o.gx *= 0.45
          o.gx -= 0.4 * dx
        else:
          o.gx -= dx
        o.gy -= dy
        if converging:
          o.gy *= .25
          o.gx *= .40
      o.x += dx
      o.y += dy
      o.age_s = age_s
      o.rx, o.ry = item.x, item.y
      if o.cls == VEHICLE:
        o.side_hits = min(3, o.side_hits + 1) if item.side or item.hint else max(0, o.side_hits - 1)
      if o.cls == VEHICLE and item.lamp in (HEADLIGHTS, TAILLIGHTS):
        o.face = max(-FACE_VOTES, min(FACE_VOTES, o.face + (1 if item.lamp == HEADLIGHTS else -1)))
      if o.cls == TRAFFIC_LIGHT:
        # Never infer a change of phase from silence. Require successive captures.
        o.lamp = item.lamp if item.lamp == o.last_lamp and 0. < now - o.last_seen < .33 and age_s < .30 else 0
        o.last_lamp = item.lamp
      o.score = max(o.score * 0.9, item.score)
      o.superseded = False
      o.missed_frames = 0
      o.last_seen = now
      o.wide = wide
      o.short_coast = False
      o.fade_on_miss = False
      o.missed_lateral = False
      o.sightings = 1 if stale_first else o.sightings + 1
      if o.cls != item.cls and item.cls == CYCLIST:
        o.cls = CYCLIST
    self._merge()
    for o in self.objects:
      if o.wide != wide:
        continue
      if o.cls == TRAFFIC_LIGHT and o.last_seen < now:
        # A missed head must not drift past the car during a wait or a turn.
        o.short_coast = True
      if o.crossing and now - o.last_seen > 0.65 and o.fade_from is None:
        o.fade_from = now
      if o.cls == VEHICLE and o.last_seen < now:
        # A car crossing close to a stopped camera can split into several
        # partial boxes. Limit sideways coasting only after a new frame misses
        # it. Keep the association available if the next image recovers it.
        if self._stopped_since is not None and not o.crossing and 0. < o.rx < 18. and abs(o.vy) >= 3.:
          o.missed_lateral = True
        # Latch a roadside miss until a measurement arrives. A turn changes rx/ry every frame.
        turning = self._v > 2.0 and yaw_rate is not None and abs(yaw_rate) > 0.12
        if not o.crossing and (o.missed_frames or o.rx > 30.0 or abs(o.ry) > 6.0 or (turning and (not o.moving or abs(o.ry) > 3.0))):
          o.missed_frames += 1
        # Latch until reacquired so an extrapolated car cannot reappear as it gets closer.
        # While stopped, a distant departing car can leave an old copy at its last position.
        # Preserve a close queue through occlusion and shorten only after an actual missed observation.
        # A slower car still in the middle of the image should remain observable.
        # Limit its glide only on a fresh detector miss. Keep its track for reacquisition.
        if (self._v > 12. and not turning and not o.crossing and 3. < o.vx < self._v - 2.5 and
            10. < o.x < 32. and abs(o.y) < .32 * o.x and now - o.last_seen > .55):
          o.fade_on_miss = True
        if self._stopped_since is not None and o.x > 18.0 and in_view(o.x, o.y):
          o.short_coast = True
        o.short_coast |= o.sightings < SPEED_KNOWN_AFTER or o.rx > 30.0 or abs(o.ry) > 8.0 or o.x < REAR_BUMPER_M
    if len(self.objects) > MAX_OBJECTS:
      self.objects.sort(key=lambda o: o.last_seen)
      del self.objects[:len(self.objects) - MAX_OBJECTS]

  def _side_motion(self, o, item, dt, yaw_rate):
    """Test a broadside bearing sequence after undoing our own turn and travel."""
    near = (1. < self._v < 5.5 and item.side and min(o.score, item.score) > .77 and
            7. < o.rx <= 16. and abs(o.rx - item.x) < 3.)
    if (not (item.side or o.rolling_crossing) or not o.side_hits or item.cls != VEHICLE or not 1. < self._v < 14.
        or min(o.score, item.score) < (.52 if o.rolling_crossing else .60) or abs(yaw_rate or 0.) > .09 or not .09 < dt < .48
        or not (near or 16. < o.rx < 80.) or abs(o.rx - item.x) > max(6., .30 * o.rx)):
      return None
    dy = item.y * o.rx / item.x - o.ry
    # A change of box size without angular motion is not a crossing.
    if not (2. if o.rolling_crossing else 4.5) <= abs(dy / dt) <= 18. or (o.crossing and abs(dy - o.vy * dt) > 1.45):
      return None
    if not o.crossing and (dy * o.ry >= 0. or abs(o.ry) > 23. or o.sightings > 2):
      return None
    return dy

  def _vehicle_motion(self, o: Remembered, item, dt: float, vx: float, vy: float) -> tuple[bool, bool]:
    """Return whether to hold a ground position and whether successive measurements agree on motion."""
    dx, dy = item.x - o.x, item.y - o.y
    # Depth jitters more than lateral position, especially for small distant boxes.
    depth_noise = min(4.0, 0.20 + 0.060 * item.x)
    side_noise = min(1.2, 0.20 + 0.018 * item.x)
    # Accept clear closing and pacing traffic without waiting for a third sighting.
    near_path = abs(item.y) < 5.0
    travel = max(0.65, 0.65 * abs(self._v) * dt)
    clear = (abs(dx) >= 2 * _gate(o.cls, item.x) or abs(dy) >= 2.0 or
             (abs(dx) > travel and self._v >= 4.0 and near_path) or
             (near_path and abs(dx) > max(depth_noise, STATIC_SPEED * dt)))
    # Smaller changes must repeat on the same side of the predicted ground point.
    consistent = ((abs(dx) > depth_noise and dx * (o.rx - o.x) > 0.4 * depth_noise ** 2) or
                  (abs(dy) > side_noise and dy * (o.ry - o.y) > 0.4 * side_noise ** 2))
    sustained = (vx * o.last_vx + vy * o.last_vy > STATIC_SPEED ** 2 and
                 math.hypot(vx - o.last_vx, vy - o.last_vy) < min(1.5, 0.3 * math.hypot(vx, vy)))
    return not (sustained or clear or consistent), sustained

  def _distance(self, o: Remembered, item, now: float, age_s: float, lag: float) -> float:
    # A noisy range estimate can start a sideways drift that predicts a different
    # car in the next lane. Check the last ego-compensated sighting as well.
    if (o.cls == VEHICLE and self._v > 22. and o.sightings >= 3 and not o.crossing
        and abs(o.vx) < .5 * self._v and abs(o.vy) > 3. and abs(item.y) < min(6., abs(o.ry))):
      elapsed = now - o.last_seen + o.age_s - age_s
      shift = item.y - o.ry
      if shift * o.vy > 0 and abs(shift) > max(MERGE_LATERAL_M, 1. + 3.5 * elapsed):
        return math.inf
    dy = o.y - item.y - o.vy * lag
    delta = abs(o.x - item.x - o.vx * lag)
    d = math.hypot(delta, dy)
    if o.cls not in MOVERS:
      return d
    if item.cls == o.cls == PERSON and min(o.x, item.x) > 2.:
      # Depth is less reliable than angle. A person one body width away
      # in the same frame is a different candidate, even if both are walking.
      elapsed = max(0., now - o.last_seen + o.age_s - age_s)
      depth = max(o.rx + elapsed * o.vx, 2.)
      side = abs(item.y * depth / item.x - o.ry - o.vy * elapsed)
      if side > .65 + 3.2 * elapsed or delta > 1. + .35 * depth + 2. * elapsed:
        return math.inf
      return side + .12 * delta + .7 * elapsed
    if o.cls == VEHICLE and o.side_hits and item.side and self._stopped_since is not None:
      elapsed = now - o.last_seen + o.age_s - age_s
      if 0.1 <= elapsed <= 0.65 and abs(item.x - o.rx) <= 3.5 and abs(item.y - o.ry) <= 22 * elapsed:
        return math.hypot(delta * 0.65, dy * 0.55)
    if o.cls == VEHICLE and abs(dy) > MERGE_LATERAL_M and now - o.last_seen <= 0.75:
      # A different car in the next lane must not confirm this track.
      return math.inf
    if o.cls == VEHICLE and o.sightings == 1:
      # The first raw position has already moved with ego motion. Only the other car's
      # movement between captures remains, even when successive inferences take different times.
      elapsed = min(max(now - o.last_seen + o.age_s - age_s, 0.0), CONFIRM_WITHIN_S)
      # At long range, a noisy second box can look like a fast approaching car.
      # Require a fresh pair before projecting that jump through the detector delay.
      if item.x > VIEW_RANGE[1] and o.rx - item.x > (abs(self._v) + PASSING_SPEED_MPS) * elapsed:
        return math.inf
      slack = (abs(self._v) + min(abs(self._v), PASSING_SPEED_MPS)) * elapsed
      # First sightings were inserted near to far. Within the same narrow lateral
      # band, preserve that order instead of swapping cars over centimetres of noise.
      if abs(dy) < 0.35:
        dy = 0.0
    else:
      slack = (UNKNOWN_SPEED_SLACK if o.sightings < SPEED_KNOWN_AFTER else KNOWN_SPEED_SLACK) * abs(self._v) * min(now - o.last_seen, 2.0)
    dx = max(delta - slack, 0.0)
    # At city speeds, favour the closer range when two distant cars share a bearing.
    if o.cls == VEHICLE and item.x > 30.0 and abs(self._v) < 12.0:
      return math.hypot(dx, dy) + 0.12 * d
    return math.hypot(dx, dy) + (0.01 * d if o.sightings >= SPEED_KNOWN_AFTER else 0.0)

  def _merge(self) -> None:
    """Two remembered things of one kind on the same spot are one thing seen twice. Fixed things merge on distance;
    movers only when both move together within a lane's width, since parked cars stand closer than any gate."""
    live = [o for o in self.objects if o.fade_from is None and (o.cls in FIXED or o.moving)]
    gone: set[int] = set()
    for i, a in enumerate(live):
      if id(a) in gone:
        continue
      gate = _gate(a.cls, a.x)
      for b in live[i + 1:]:
        if id(b) in gone or a.cls != b.cls:
          continue
        if abs(a.x - b.x) > gate or abs(a.y - b.y) > gate:
          continue
        if math.hypot(a.x - b.x, a.y - b.y) > (gate if a.x <= b.x else _gate(a.cls, b.x)):
          continue
        # Two adjacent people walking in step do not become one track
        # just because one is occluded. Their boxes are filtered at the camera.
        if a.cls == PERSON:
          continue
        if a.cls in MOVERS and (abs(a.y - b.y) > MERGE_LATERAL_M or math.hypot(a.vx - b.vx, a.vy - b.vy) > MERGE_SPEED_DIFF):
          continue
        keep, drop = (a, b) if (a.sightings, a.last_seen) >= (b.sightings, b.last_seen) else (b, a)
        simultaneous = drop.last_seen == keep.last_seen
        if drop.last_seen > keep.last_seen:
          keep.wide = drop.wide
          keep.age_s = drop.age_s
          keep.short_coast = drop.short_coast
          keep.fade_on_miss = drop.fade_on_miss
          keep.missed_lateral = drop.missed_lateral
          keep.missed_frames, keep.superseded = drop.missed_frames, drop.superseded
          keep.gx, keep.gy = keep.x + keep.gx - drop.x, keep.y + keep.gy - drop.y
          keep.x, keep.y, keep.rx, keep.ry, keep.last_seen = drop.x, drop.y, drop.rx, drop.ry, drop.last_seen
        if not simultaneous:
          keep.sightings += drop.sightings
        keep.score = max(keep.score, drop.score)
        keep.first_seen = min(keep.first_seen, drop.first_seen)
        gone.add(id(drop))
        if drop is a:
          break
    if gone:
      self.objects = [o for o in self.objects if id(o) not in gone]

  def _passing(self, o: Remembered) -> bool:
    return (self._stopped_since is not None and o.cls == VEHICLE and (not o.crossing or abs(o.crossing) > 1.) and
            o.vx < -1.5 and o.rx < 10.0 and abs(o.ry) >= 2.0)

  def _should_fade(self, o: Remembered, now: float) -> bool:
    if self._feed_shed or o.x < -BEHIND_M:
      return True
    unseen = now - o.last_seen
    if o.cls == VEHICLE and o.moving and o.x >= REAR_BUMPER_M:
      return unseen >= CAR_COAST_S
    if self._stopped_since is not None and now - self._stopped_since >= STOPPED_AFTER_S:
      return unseen >= UNSEEN_STOPPED_S
    if self._stopped_since is not None:
      return False
    if unseen >= (4.0 if o.cls in FIXED else IN_VIEW_UNSEEN_S) and in_view(o.x, o.y):
      return True
    if unseen >= UNSEEN_MOVING_S:
      fixed_ahead = (o.cls in FIXED or not o.moving) and o.x > 0 and unseen < STATIC_AHEAD_MAX_S
      return not fixed_ahead
    return False

  def visible(self, now: float) -> list[Shown]:
    out, kept = [], []
    for o in self.objects:
      if o.fade_from is None and self._should_fade(o, now):
        o.fade_from = now
      alpha = 1.0 if o.fade_from is None else 1.0 - (now - o.fade_from) / FADE_S
      if alpha <= 0.0:
        continue
      kept.append(o)
      if o.sightings < CONFIRM_SIGHTINGS:
        continue
      if (o.cls == VEHICLE and o.vx < -4. and o.x < 1. and not o.crossing and o.sightings <= 3 and
          any(p.cls == VEHICLE and p.sightings >= o.sightings + 2 and p.vx < -4. and p.x < 3.
              and not p.crossing and abs(p.y - o.y) < 1.3 and abs(p.x - o.x) < 4.
              and now - p.last_seen < .35 for p in self.objects)):
        o.superseded = True
      if o.superseded and o.x < 1. and o.vx < -4.:
        continue
      # A pair of faint boxes can be two different background features during a turn.
      # Confirm once more before extrapolating their apparent velocity into view.
      if o.cls == VEHICLE and o.score < 0.55 and (o.sightings < 3 or (o.score < 0.45 and o.moving and o.sightings < 5)):
        continue
      if o.cls == PERSON:
        # Do not carry an old crossing over the current group.
        alpha = min(alpha, (1. - (now - o.last_seen)) / .45)
        if alpha <= 0.:
          continue
      if o.cls == TRAFFIC_LIGHT and o.score < 0.50:
        # Only show a faint head in a group supported by a separate, clear camera track.
        if o.sightings < 4 or now - o.last_seen > 0.4 or not any(
          p.cls == TRAFFIC_LIGHT and p.score >= 0.50 and p.sightings >= CONFIRM_SIGHTINGS
          and now - p.last_seen <= 0.4 and p.fade_from is None and abs(p.x - o.x) < 24.0
          and abs(p.y - o.y) > 2.0 for p in self.objects):
          continue
      if o.crossing or o.missed_lateral:
        alpha = min(alpha, (0.65 - (now - o.last_seen)) / 0.3)
        if alpha <= 0.0:
          continue
      if self._passing(o):
        alpha = min(alpha, (0.7 - (now - o.last_seen)) / 0.35)
        if alpha <= 0.0:
          continue
      if o.missed_frames:
        if o.superseded or o.missed_frames >= 3:
          continue
        if o.missed_frames == 2:
          alpha *= 0.45
        if o.x > 10.0 and any(
          p.cls == VEHICLE and p.last_seen > o.last_seen and p.sightings >= CONFIRM_SIGHTINGS and p.x > 10.0
          and p.fade_from is None and abs(p.x - o.x) < max(5.0, 0.18 * o.x)
          and abs(o.y - p.y * o.x / p.x) < 1.6 for p in self.objects):
          o.superseded = True
          continue
      unseen = now - o.last_seen
      if (o.cls == VEHICLE and not o.moving and not o.crossing and self._v > UNSURE_STILL_V and o.x > UNSURE_STILL_X
          and unseen > UNSURE_STILL_S and in_view(o.x, o.y)):
        alpha = min(alpha, 1. - (unseen - UNSURE_STILL_S) / UNSURE_STILL_FADE_S)
        if alpha <= 0.0:
          continue
      if o.short_coast or o.fade_on_miss:
        # Keep association through gaps, but fade weak guesses after a missed update.
        alpha = min(alpha, (SHORT_COAST_S - (now - o.last_seen)) / 0.65)
        if alpha <= 0.0:
          continue
      side = (o.side_hits >= 2 if o.held_side is None else o.held_side) and not o.moving and abs(o.y) >= 5.0
      crossing = math.copysign(o.turn_fraction, o.crossing) if o.crossing else 0.
      # Keep image bearing separate from smoothed depth. Combining depth from two times
      # can move a car sideways across the picture on a turn.
      ray = None
      if o.cls == VEHICLE and o.rx > 3. and not side and not crossing:
        age = min(now - o.last_seen + o.age_s, MAX_PREDICTION_S)
        depth = o.rx + age * o.vx
        if depth > 3.:
          ray = (o.ry + age * o.vy) / depth
      out.append(Shown(o.cls, o.x + o.gx, o.y + o.gy, max(0.0, min(1.0, alpha)), o.moving, side, crossing,
                       o.track_id, o.score, now - o.last_seen, o.vx, o.vy, ray,
                       o.lamp if now - o.last_seen + o.age_s < .46 else 0, o.face))
    self.objects = kept
    return out
