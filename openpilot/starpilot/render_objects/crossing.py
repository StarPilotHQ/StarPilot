"""Associate crossing vehicles in the camera before resolving their positions in the display."""
from __future__ import annotations

from dataclasses import dataclass, replace
import math

from openpilot.starpilot.render_objects.channel import WIDE_FRAME, Silhouette
from openpilot.starpilot.render_objects.classes import VEHICLE, TRAFFIC_LIGHT
from openpilot.starpilot.render_objects.memory import Shown


PROFILE_MAX_AGE_S = .55


def silhouettes(camera, boxes, speed):
  """Camera-relative observations at exposure time. Edge observations only seed a match with a full view."""
  if speed is None or not -.2 < speed < 7.:
    return ()
  points = []
  for box in boxes:
    if box.cls != VEHICLE or box.score < .46:
      continue
    w, h = box.x1 - box.x0, box.y1 - box.y0
    # Motion blur can stretch a large passing car for a single exposure.
    wide = box.score >= .80 and h > .10 * camera.f
    if not (h > .04 * camera.f and w < (3.8 if wide else 3.6) * h and box.y0 > 2. and camera.cy < box.y1 < camera.height - 3.):
      continue
    left, right = box.x0 <= 2., box.x1 >= camera.width - 2.
    edge = int(right) - int(left)
    u, v = .5 * (box.x0 + box.x1), .5 * (box.y0 + box.y1)
    if edge:
      if box.score < .65 or h < .10 * camera.f or w < 1.6 * h:
        continue
      full = max(w, 2.75 * h)
      u += edge * .5 * (full - w)
      w = full
    elif left or w <= 1.84 * h:
      continue
    point = camera.by_size(u, v, .85 * h / 1.65 + .15 * w / 4.6, 1.)
    if point is not None and 5. < point[0] < 42.:
      points.append(Silhouette(box.score, *point, u, v, w, h, edge))
  # Keep the original width bound in crowded, ambiguous overlapping boxes.
  return tuple(p for p in points if p.w < 3.6 * p.h or not any(
    q is not p and abs(q.u - p.u) < .4 * p.w and abs(q.v - p.v) < .3 * p.h
    and .7 * p.h < q.h < 1.4 * p.h for q in points))


@dataclass
class _Track:
  key: int
  box: Silhouette
  stamp: float
  x: float
  y: float
  count: int = 1
  image_rate: float = 0.
  vy: float = 0.
  progress: float = 0.
  direction: int = 0
  confidence: float = 0.
  previous: Silhouette | None = None
  last_stamp: float = -math.inf

  def match(self, box, stamp):
    dt, old = stamp - self.stamp, self.box
    if dt < .04:
      return None
    scale = abs(math.log(box.h / old.h))
    height = abs(box.v - old.v) / old.h
    if scale > .28 or height > .46:
      return None
    step = 2. * (box.u - old.u) / (box.h + old.h)
    if old.edge and (box.edge or old.edge * step > -.6):
      return None
    if box.edge and (self.count < 2 or box.edge * self.image_rate < 2.5 or box.edge * step < .45):
      return None
    error = abs(step - self.image_rate * dt)
    if abs(step) > 12. * dt or (self.count > 1 and error > .24 + 1.15 * dt):
      return None
    if self.count >= 5 and abs(self.image_rate) < 1.5:
      # A foreground vehicle can fill the same bearing while growing in
      # both dimensions. The previous height survives a partial occlusion.
      base_h = min(old.h, self.previous.h) if self.previous else old.h
      covering = box.w > 1.25 * old.w and box.h > 1.16 * base_h
      if covering or scale > .185 or (step * self.image_rate < 0. and abs(step) > .27):
        return None
    # A stable background vehicle retains its identity while a closer one crosses it.
    penalty = (.45 if abs(step) <= 1. else .9) if self.count == 1 else 0.
    return .78 * error + 3. * scale + 1.5 * height + .35 * abs(box.w / old.w - 1.) + .25 * (1. - box.score) + penalty

  def observe(self, box, stamp, speed, yaw):
    old, dt = self.box, stamp - self.stamp
    rate = 2. * (box.u - old.u) / ((box.h + old.h) * dt)
    k = 1. if self.count == 1 else .21 if self.count > 4 else .35
    if self.count > 4 and abs(self.image_rate) < 1.5:
      rate = self.image_rate + max(-.62, min(.62, rate - self.image_rate))
    self.image_rate += k * (rate - self.image_rate)
    c, s = math.cos(yaw * dt), math.sin(yaw * dt)
    x, y = c * (self.x - speed * dt) + s * self.y, c * self.y - s * (self.x - speed * dt)
    # Update at capture time. An inconsistent scale must not move the car sideways.
    dx = max(-.5, min(.5, .24 * (box.x - x)))
    shift = box.y / box.x * x - y
    self.progress = self.progress * math.exp(-dt / 1.4) + max(-1., min(1., shift))
    measured = max(-21., min(21., shift / dt))
    if self.count >= 4 and abs(self.vy) < 3.:
      measured = self.vy + max(-1.4, min(1.4, measured - self.vy))
    self.vy += k * (measured - self.vy)
    self.x = x + dx
    self.y = y + self.vy * dt + .55 * (shift - self.vy * dt) + box.y / box.x * dx
    self.confidence = .62 * (self.confidence or old.score) + .38 * box.score
    self.previous, self.last_stamp = old, self.stamp
    self.box, self.stamp = box, stamp
    self.count += 1
    # A nearly stationary bearing on the first pair can pick up ego yaw.
    # A slow pair is not drawable yet. Let the third observation decide.
    tentative = self.count == 2 and abs(self.vy) < 3. and abs(self.image_rate) < .35
    if tentative:
      self.progress = 0.
    if not self.direction and not tentative and (abs(self.progress) > .22 or abs(self.vy) > 3.):
      self.direction = 1 if self.progress > 0. else -1
    elif self.direction and self.vy * self.direction < -4. and self.progress * self.direction < -.9:
      self.direction = -self.direction


class CrossTraffic:
  def __init__(self):
    self.serial = 0
    self.clear()

  def clear(self):
    self.live = []
    self.seen = None
    self.stamp = self.lit = self.active = -math.inf
    self.claimed = {}
    self.fragments = set()
    self.fixed = {}
    self.side_ids = set()

  def _observe(self, stamp, boxes, speed, yaw):
    self.live = [t for t in self.live if stamp - t.stamp < (.82 if t.count >= 4 and abs(t.image_rate) < 1.5 else .43)]
    # Consecutive clips of the same nose are one tentative entrance. The
    # latest one gives the best time baseline for its first full exposure.
    if any(b.edge for b in boxes):
      self.live = [t for t in self.live if not (t.count == 1 and t.box.edge and
                   any(b.edge == t.box.edge and abs(b.v - t.box.v) < .3 * t.box.h and
                       abs(b.h - t.box.h) < .22 * t.box.h for b in boxes))]
    costs = []
    for i, track in enumerate(self.live):
      for j, box in enumerate(boxes):
        cost = track.match(box, stamp)
        if cost is not None:
          costs.append((cost, i, j))
    used, assigned = set(), set()
    for _, i, j in sorted(costs):
      if i in used or j in assigned:
        continue
      self.live[i].observe(boxes[j], stamp, speed, yaw)
      used.add(i)
      assigned.add(j)
    for j, b in enumerate(boxes):
      if j in assigned or b.score < .65 or len(self.live) >= 24:
        continue
      if any(t.stamp == stamp and abs(t.box.u - b.u) < .55 * b.h and abs(t.box.h - b.h) < .25 * b.h for t in self.live):
        continue
      self.serial += 1
      self.live.append(_Track(-self.serial, b, stamp, b.x, b.y))
    mature = [t for t in self.live if t.count >= 3 and stamp - t.stamp < .3 and t.box.score >= .64 and t.box.w > 2.1 * t.box.h]
    if any((a.direction or b.direction) and abs(a.y - b.y) > 3. and abs(a.x - b.x) < 5. and
           min(a.vy, b.vy) * max(a.vy, b.vy) >= -.3 for i, a in enumerate(mature) for b in mature[:i]):
      self.active = stamp

  def _stopped(self, shown, now, speed, yaw, tracks):
    # At rest, two independent views can establish an unchanging side profile.
    # An occluder changes the visible width but does not move this vehicle.
    if abs(speed) > .15 or abs(yaw) > .012 or now - self.lit > .85:
      self.fixed.clear()
      self.side_ids.clear()
      return shown
    # Keep the axis only for a continuously visible ID that was actually
    # observed broadside. A generic vehicle shape cannot set it on its own.
    self.side_ids = {o.track_id for o in shown if o.cls == VEHICLE and o.track_id > 0 and
                     (o.track_id in self.side_ids or (o.side and not o.moving and not o.crossing))}
    visible = []
    keep = {}
    raw = {t.track_id: (t.rx, t.ry) for t in tracks if t.cls == VEHICLE and now - t.last_seen < .34}
    for o in shown:
      if o.track_id not in self.side_ids or o.x < 5. or o.unseen > .65 or abs(o.vx) > 2. or abs(o.vy) > 2.4:
        visible.append(o)
        continue
      anchor = self.fixed.get(o.track_id)
      if anchor is not None and (now - anchor[0] > 1.1 or abs(o.x - anchor[1]) > 2.2 or abs(o.y - anchor[2]) > 3.2):
        anchor = None
      if anchor is not None or (not o.moving and abs(o.y) > 4.5):
        rx, ry = raw.get(o.track_id, (o.x, o.y))
        _, x, y = anchor or (0., rx, ry)
        if abs(x - o.x) > 2.2 or abs(y - o.y) > 3.2:
          visible.append(o)
          continue
        for t in self.live:
          if (t.count < (2 if anchor or (o.side and not o.crossing) else 3) or t.box.edge or t.box.score < .72 or t.box.w < 2.25 * t.box.h or
              abs(t.progress) > .5 or abs(t.vy) > .56 or abs(t.image_rate) > .35 or now - t.stamp > .5 or
              abs(t.x - x) > .10 * x or abs(t.y - y) > .62):
            continue
          anchor = (t.stamp, x, y)
          break
      if anchor is not None and now - anchor[0] <= 1.05:
        keep[o.track_id] = anchor
        o = replace(o, x=anchor[1], y=anchor[2], side=True, moving=False, crossing=0., vx=0., vy=0., ray=None)
      visible.append(o)
    self.fixed = keep
    return visible

  def _separate(self, o):
    # A passing car can briefly cover a stopped car on a different lane.
    # Preserve the latter when its own profile predates the overlap.
    return (o.cls == VEHICLE and not o.moving and o.x > 3. and o.unseen < .65 and
            any(t.count >= 3 and not t.direction and self.stamp - t.stamp < .61 and
                abs(t.image_rate) < .45 and abs(t.x - o.x) < .13 * o.x and
                abs(t.y - o.y * t.x / o.x) < .84 for t in self.live))

  def _resolve(self, tracks, now):
    # An edge and then a full profile can create two object IDs. Compare each
    # track's last raw observation at exposure, before any velocity prediction.
    for t in self.live:
      if t.count < 2 or (t.count < 3 and abs(t.vy) < 3.) or not t.direction or now - t.stamp > .85:
        continue
      if t.box.edge and t.vy * t.box.edge > 5. and 0. < self.stamp - t.stamp <= .34:
        # A narrow tail can refresh the same ID once after the car has left.
        # Release immediately if a new observation is farther in the image.
        for o in tracks:
          if (o.cls == VEHICLE and o.track_id in self.claimed and o.rx > 3. and
              abs(o.last_seen - o.age_s - self.stamp) < .045 and abs(o.rx - t.x) < .22 * t.x and
              o.ry * t.box.edge > .5 * o.rx and o.vy * t.box.edge > 3.):
            self.claimed[o.track_id] = o.last_seen
      for stamp, box in ((t.stamp, t.box), (t.last_stamp, t.previous)):
        if box is None:
          continue
        for o in tracks:
          if o.cls != VEHICLE or o.rx <= 3. or abs(o.last_seen - o.age_s - stamp) > .045:
            continue
          if abs(o.rx - box.x) < .26 * box.x and abs(o.ry * box.x / o.rx - box.y) < (1.55 if box.edge else .94):
            self.claimed[o.track_id] = o.last_seen

  def _fragments(self, tracks):
    # One profile can split into a full car and a nearer fragment.
    # A two-sample speed across that split is not a closing measurement.
    prior, self.fragments = self.fragments, set()
    for o in tracks:
      if (o.cls != VEHICLE or o.track_id not in self.claimed or o.rx <= 3. or
          abs(o.last_seen - o.age_s - self.stamp) > .045 or o.vx >= -5. or abs(o.ry) < 3.):
        continue
      for t in self.live:
        if t.stamp != self.stamp or abs(o.rx - t.box.x) > .25 * t.box.x:
          continue
        offset = abs(o.ry * t.box.x / o.rx - t.box.y)
        if (o.sightings == 2 and self.claimed[o.track_id] == o.first_seen and
            t.direction and t.count >= 3 and offset < 1.55 and abs(o.ry - t.box.y) < .75):
          self.fragments.add(o.track_id)
          self.claimed[o.track_id] = o.last_seen
        # A clipped entrance can refresh the fragment once before a full
        # view confirms the crossing. Release any independent new return.
        elif (o.track_id in prior and o.sightings == 3 and t.box.edge * o.ry > 0. and
              offset < 1. and o.last_seen - o.first_seen < .6):
          self.claimed[o.track_id] = o.last_seen

  def update(self, shown, frame, now, speed, yaw, tracks=()):
    if speed is None or not -.2 < speed < 7. or yaw is None or not abs(yaw) < .10 or (frame is not None and frame.shed):
      if self.live or self.seen is not None:
        self.clear()
      return shown
    if frame is not None and frame.frame_id < WIDE_FRAME and self.seen != (frame.stamp_ns, frame.frame_id):
      stamp = frame.stamp_ns * 1e-9 - frame.age_s if frame.stamp_ns else now - frame.age_s
      if not 0. < stamp - self.stamp < .8:
        self.clear()
      self.seen = frame.stamp_ns, frame.frame_id
      self.stamp = stamp
      if sum(o.cls == TRAFFIC_LIGHT and o.score >= .5 for o in frame.objects) >= 2:
        self.lit = stamp
      if -.01 <= now - stamp <= PROFILE_MAX_AGE_S and stamp - self.lit <= .6:
        self._observe(stamp, frame.profiles, speed, yaw)
        if stamp - self.active < 1.:
          self._resolve(tracks, now)
          if abs(speed) <= .15 and abs(yaw) <= .012:
            self._fragments(tracks)
          else:
            self.fragments.clear()
    if self.live or self.fixed or self.side_ids:
      shown = self._stopped(shown, now, speed, yaw, tracks)
    if now - self.active > 1.45 or now - self.lit > 1. or now - self.stamp > .75:
      return shown
    profiles = []
    for t in self.live:
      age = now - t.stamp
      unseen = self.stamp - t.stamp
      if t.count < 2 or age > .9 or unseen > .7 or (t.count < 3 and abs(t.vy) < 3.):
        continue
      c, s = math.cos(yaw * age), math.sin(yaw * age)
      dx, dy = t.x - speed * age, t.y + t.vy * age
      x, y = c * dx + s * dy, -s * dx + c * dy
      if x < 3. or abs(y) > .74 * x + (1.9 if abs(t.vy) > 5. else 0.):
        continue
      if any(abs(x - px) < .13 * x and abs(y - py) < .9 for _, px, py in self.fixed.values()):
        continue
      direction = t.direction
      if direction:
        alpha = min(1., (.9 - age) / .30)
        profiles.append(Shown(VEHICLE, x, y, alpha, True, crossing=direction, track_id=t.key, score=t.confidence,
                              unseen=unseen, vy=t.vy, ray=y / x))
    if not profiles and not self.claimed:
      return shown
    self.claimed = {k: at for k, at in self.claimed.items() if now - at < 2.4}
    out = []
    for o in shown:
      if o.track_id in self.fixed or self._separate(o):
        self.claimed.pop(o.track_id, None)
        out.append(o)
        continue
      if o.cls == VEHICLE and abs(now - o.unseen - self.claimed.get(o.track_id, -math.inf)) < .025:
        continue
      if o.cls != VEHICLE or not o.track_id or o.x < 3.:
        out.append(o)
        continue
      # Resolve fragments only within the measured bearing and depth of a confirmed profile.
      if any(abs(o.x - p.x) < max(2.6, .25 * p.x) and abs(o.y * p.x / o.x - p.y) < 2.35 for p in profiles):
        self.claimed[o.track_id] = now - o.unseen
        continue
      out.append(o)
    return out + profiles
