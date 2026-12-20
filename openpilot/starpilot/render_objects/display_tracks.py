"""Steady detected cars on screen: one body per physical car, facing the way it moves, without blinking.

The tracker and pose rules propose (alpha, (x, y, heading)) for each track every frame. Proposals are noisy: range noise
reads as motion, a broadside guess toggles between frames, and a car that drops out for one detector frame comes back
as a new track. This keeps a display body per car in a ground frame carried by our own motion and only lets it change
when the camera keeps saying so.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

from openpilot.starpilot.render_objects.classes import VEHICLE
from openpilot.starpilot.render_objects.memory import UNSURE_STILL_V, in_view

HISTORY_S = 1.0          # camera sightings kept for the motion fit
FIT_MIN_SPAN_S = 0.45
FIT_MIN_POINTS = 3
MOVING_MPS = 3.0         # fitted ground speed that counts as driving
RANGE_NOISE = 0.05       # share of the distance a single range can be off
BEARING_NOISE_M = 0.3
BEARING_NOISE = 0.025     # boxes of cars in a queue wander sideways as they overlap
MOTION_SIGMA = 3.0       # the motion must stand this far clear of that noise
WEAK_SIGMA = 1.0
WEAK_MPS = 1.5
WEAK_PERSIST_S = 0.3
FACE_MIN_VOTES = 2        # lamp sightings needed before they turn a car
FACE_MIN_COS = 0.4        # and only when the camera sees its front or back, not its side
TRACKED_MPS = 4.5
SUPPORT_MPS = 2.8        # a facing the tracker's speed backs on two updates running turns at once        # the tracker's speed alone must be this clear
LEANING_MPS = 2.0        # weaker evidence only picks which way a new car faces
LEANING_SIGMA = 1.5
TURN_PERSIST_S = 0.8     # a new facing must hold this long before the body turns ...
REVERSE_PERSIST_S = 1.6  # ... and longer to turn a still car around
TURN_RATE = 2.5          # rad/s the body may turn
HANDOVER_S = 1.0         # a new track this soon after another vanished nearby is the same car
HANDOVER_M = 2.2
HANDOVER_PER_M = 0.07
HOLD_S = 0.9             # a shown car missing from the proposals coasts this long ...
HOLD_SOLID_S = 0.35      # ... at full strength for the first part, then fading
MIN_SHOWN_S = 0.25       # ... once it has been shown this long
SHOW_AFTER_S = 0.4       # a new car waits this long before it is drawn ...
KNOWN_AFTER_S = 0.6      # ... and, beyond NEAR_M, until its motion is known or this long
NEAR_M = 20.0
CLEAR_SCORE = 0.7        # ... unless the camera is sure of it
FADE_IN_S = 0.25
DIM_S = 0.8              # a shown car dims from solid to gone no faster than this
POSITION_K = 0.55
MAX_STEP_M = 2.5
STALE_IN_VIEW_S = 1.0    # unseen this long right in front of the camera, and nothing in the way, it fades
STALE_FADE_S = 0.3
OCCLUDER_HALF_M = 1.3
LEAD_CLEAR = (5.5, 1.8)  # a coasting body never covers a drawn lead


def _wrap(a: float) -> float:
  return math.remainder(a, math.tau)


@dataclass
class _Body:
  key: int
  track_id: int
  wx: float
  wy: float
  heading: float           # world frame
  first: float
  seen: float
  shown_since: float | None = None
  alpha: float = 0.0
  score: float = 0.0
  history: deque = field(default_factory=lambda: deque(maxlen=48))
  pending: float | None = None
  pending_since: float = 0.0
  vx: float = 0.0          # fitted world velocity
  vy: float = 0.0
  moving: bool = False
  moved: bool = False
  leaning: bool = False
  sighted: float = -1.0
  tracked: float | None = None
  agreed: bool = False
  fast: bool = False
  sigma: float = 0.0
  cruise: tuple[float, float, float] | None = None
  clear_since: float | None = None


class DisplayTracks:
  def __init__(self):
    self.bodies: dict[int, _Body] = {}
    self._by_track: dict[int, int] = {}
    self._next = 1
    self._splits = {}
    self._conflicts = set()
    self._pose = [0.0, 0.0, 0.0]  # our own x, y, heading in the ground frame
    self._clock: float | None = None

  def clear(self) -> None:
    self.bodies.clear()
    self._by_track.clear()
    self._splits.clear()
    self._conflicts.clear()
    self._clock = None
    self._pose = [0.0, 0.0, 0.0]

  def _to_world(self, x: float, y: float) -> tuple[float, float]:
    px, py, ph = self._pose
    c, s = math.cos(ph), math.sin(ph)
    return px + c * x - s * y, py + s * x + c * y

  def _to_car(self, wx: float, wy: float) -> tuple[float, float]:
    px, py, ph = self._pose
    c, s = math.cos(ph), math.sin(ph)
    dx, dy = wx - px, wy - py
    return c * dx + s * dy, -s * dx + c * dy

  def _advance(self, now: float, v_ego: float | None, yaw_rate: float | None) -> None:
    dt = 0.0 if self._clock is None else min(max(now - self._clock, 0.0), 0.5)
    self._clock = now
    v = v_ego if v_ego is not None and math.isfinite(v_ego) else 0.0
    r = yaw_rate if yaw_rate is not None and math.isfinite(yaw_rate) else 0.0
    h = self._pose[2] + 0.5 * r * dt
    self._pose[0] += v * dt * math.cos(h)
    self._pose[1] += v * dt * math.sin(h)
    self._pose[2] += r * dt

  def _coasted(self, b: _Body, gone: float, v_ego: float | None, fitted: bool = False) -> tuple[float, float]:
    """Where a body missing for `gone` s is drawn. Without motion of its own known, holding it in place on a fast road
    would slide it back through the car it was, so it keeps pace with us instead."""
    if b.cruise:
      vx, vy = b.cruise[1:]
    elif b.moving:
      vx, vy = b.vx, b.vy
    elif v_ego is not None and v_ego > UNSURE_STILL_V:
      vx, vy = v_ego * math.cos(self._pose[2]), v_ego * math.sin(self._pose[2])
    else:
      vx, vy = (b.vx, b.vy) if fitted else (0.0, 0.0)
    return b.wx + vx * gone, b.wy + vy * gone

  def _fit(self, b: _Body, now: float) -> None:
    pts = [p for p in b.history if now - p[0] <= HISTORY_S]
    b.moving = b.leaning = False
    b.sigma = 0.0
    if len(pts) < FIT_MIN_POINTS or pts[-1][0] - pts[0][0] < FIT_MIN_SPAN_S:
      b.vx = b.vy = 0.0
      return
    n = len(pts)
    mt = sum(p[0] for p in pts) / n
    mx = sum(p[1] for p in pts) / n
    my = sum(p[2] for p in pts) / n
    stt = sum((p[0] - mt) ** 2 for p in pts)
    vx = sum((p[0] - mt) * (p[1] - mx) for p in pts) / stt
    vy = sum((p[0] - mt) * (p[2] - my) for p in pts) / stt
    b.vx, b.vy = vx, vy
    # Range from one camera is far noisier along the line of sight than across it.
    ux, uy = mx - self._pose[0], my - self._pose[1]
    dist = max(math.hypot(ux, uy), 1.0)
    ux, uy = ux / dist, uy / dist
    rr = sum(((p[1] - mx - vx * (p[0] - mt)) * ux + (p[2] - my - vy * (p[0] - mt)) * uy) ** 2 for p in pts) / n
    rt = sum(((p[2] - my - vy * (p[0] - mt)) * ux - (p[1] - mx - vx * (p[0] - mt)) * uy) ** 2 for p in pts) / n
    sr = max(math.sqrt(rr), RANGE_NOISE * dist) / math.sqrt(stt)
    st = max(math.sqrt(rt), BEARING_NOISE_M, BEARING_NOISE * dist) / math.sqrt(stt)
    vr, vt = vx * ux + vy * uy, vy * ux - vx * uy
    sigma = math.sqrt((vr / sr) ** 2 + (vt / st) ** 2)
    b.sigma = sigma
    b.moving = math.hypot(vx, vy) >= MOVING_MPS and sigma >= MOTION_SIGMA
    b.leaning = math.hypot(vx, vy) >= LEANING_MPS and sigma >= LEANING_SIGMA

  def _steer(self, b: _Body, proposal: float, now: float, dt: float, tracked=None, support=None, facing=None) -> None:
    target = proposal
    motion = None
    if b.moving or (b.leaning and b.shown_since is None):
      motion = math.atan2(b.vy, b.vx)
    elif facing is not None and abs(math.cos(proposal - facing)) >= FACE_MIN_COS:
      # Lit headlights face the camera, lit taillights face away.
      motion = facing
    elif tracked is not None:
      motion = tracked
    if motion is not None:
      # Keep the road-aligned proposal, pointed the way the car is going. Only a clear fit may leave that line.
      if abs(math.sin(proposal - motion)) < math.sin(math.radians(40)):
        target = proposal if math.cos(proposal - motion) > 0 else proposal + math.pi
      elif b.moving:
        target = motion
      else:
        motion = None
    change = abs(_wrap(target - b.heading))
    if motion is not None:
      b.moved = True
    if change > math.radians(25) and motion is None:
      # A car seen driving keeps the way it was going when it stops.
      backed = support is not None and math.cos(target - support) > 0.5
      if b.moved and change > math.radians(120) and not backed:
        b.pending = None
        return
      need = REVERSE_PERSIST_S if change > math.radians(120) else TURN_PERSIST_S
      # Weak motion the same way as the new facing is enough to turn sooner.
      if b.sigma >= WEAK_SIGMA and b.vx * math.cos(target) + b.vy * math.sin(target) >= WEAK_MPS:
        need = WEAK_PERSIST_S
      if backed:
        need = 0.0
      if b.pending is None or abs(_wrap(target - b.pending)) > math.radians(25):
        b.pending, b.pending_since = target, now
        if need:
          return
      b.pending = target
      if need and now - b.pending_since < need:
        return
    b.pending = None
    # Turning a body around through sideways looks worse than one clean reversal.
    step = TURN_RATE * dt if b.shown_since is not None and change <= math.radians(120) else math.pi
    b.heading += max(-step, min(step, _wrap(target - b.heading)))

  @staticmethod
  def _occluded(x: float, y: float, blockers) -> bool:
    bearing = math.atan2(y, x)
    for bx, by in blockers:
      near = math.hypot(bx, by)
      if 1.0 < near < math.hypot(x, y) - 3.0 and abs(_wrap(math.atan2(by, bx) - bearing)) < math.atan2(OCCLUDER_HALF_M, near):
        return True
    return False

  def _handover_splits(self, info, now):
    """One silhouette can fork into a coasting track and a fresh range at speed."""
    self._splits = {k: v for k, v in self._splits.items() if k in info and v[0] in info and 0. <= now - v[1] < .7}
    for tid, o in info.items():
      if (not tid or tid in self._by_track or getattr(o, "cls", None) != VEHICLE or o.unseen > .02 or o.score < .8 or o.ray is None
          or o.side or o.crossing or not 15. < o.x < 65. or abs(o.y) < 2.):
        continue
      for old, p in info.items():
        if (old not in self._by_track or getattr(p, "cls", None) != VEHICLE or p.unseen > .1 or p.score < .7 or p.ray is None
            or p.side or p.crossing or p.vx < 12. or abs(o.ray - p.ray) > .05
            or abs(p.x - o.x) > 2. or abs(p.y - o.y) > .8):
          continue
        self._splits[old] = tid, now
        break
    # A new opposing track can be born on top of an established pacing
    # car. Extrapolation alone is not a second independent sighting.
    self._conflicts.intersection_update(info)
    for tid, o in info.items():
      if (not tid or tid in self._by_track or getattr(o, 'cls', None) != VEHICLE or
          o.ray is None or o.unseen > .04):
        continue
      if o.crossing or o.side or o.vx >= -5. or not 4. < o.x < 55.:
        self._conflicts.discard(tid)
        continue
      if any(p.track_id in self._by_track and getattr(p, 'cls', None) == VEHICLE and p.vx > 10. and p.unseen < .25 and
             p.score >= .8 and p.ray is not None and abs(o.ray - p.ray) < .05 and
             abs(o.x - p.x) < 2.5 and abs(o.y - p.y) < 1. for p in info.values()):
        self._conflicts.add(tid)
      else:
        self._conflicts.discard(tid)
    retired = self._conflicts.copy()
    for old, (new, _) in self._splits.items():
      p, o = info[old], info[new]
      if p.unseen > .14 and o.unseen < p.unseen - .1 and abs(p.y - o.y) < 2.:
        key = self._by_track.get(old)
        candidate = self.bodies.get(self._by_track.get(new))
        if key in self.bodies and (candidate is None or candidate.shown_since is None):
          if candidate is not None and candidate.key != key and candidate.track_id == new:
            del self.bodies[candidate.key]
            self._by_track = {t: k for t, k in self._by_track.items() if k != candidate.key}
          self._by_track[new] = key
        if key is not None and self._by_track.get(new) == key:
          retired.add(old)
    return retired

  def update(self, proposals, shown, now: float, v_ego: float | None, yaw_rate: float | None, leads=(), tracks=()):
    """proposals: [(alpha, (x, y, heading), track_id)] this frame. shown: the tracker's Shown list. tracks: its
    remembered objects, whose last raw sightings feed the motion fit. Returns [(alpha, (x, y, heading), key)]."""
    last = self._clock
    self._advance(now, v_ego, yaw_rate)
    dt = 0.0 if last is None else min(max(now - last, 0.0), 0.5)
    ph = self._pose[2]
    info = {o.track_id: o for o in shown}
    raw = {o.track_id: o for o in tracks}
    retired = self._handover_splits(info, now) if v_ego is not None and v_ego > 22. else ()
    live = {}
    unclaimed = []
    for alpha, (x, y, h), tid in proposals:
      if tid in retired:
        continue
      key = self._by_track.get(tid) if tid else None
      if key is not None and key in self.bodies and key not in live:
        live[key] = (alpha, x, y, h, tid)
      else:
        unclaimed.append((alpha, x, y, h, tid))
    # A car that dropped out and came back as a new track keeps its body.
    for alpha, x, y, h, tid in unclaimed:
      wx, wy = self._to_world(x, y)
      best, best_d = None, HANDOVER_M + HANDOVER_PER_M * max(x, 0.0)
      for key, b in self.bodies.items():
        if key in live or now - b.seen > HANDOVER_S:
          continue
        px, py = self._coasted(b, now - b.seen, v_ego, fitted=True)
        d = math.hypot(wx - px, wy - py)
        # A large range uncertainty is not evidence of a lane change.
        across = abs((wy - py) * math.cos(ph + h) - (wx - px) * math.sin(ph + h))
        if d < best_d and across < 1.8 + .015 * max(0., x):
          best, best_d = key, d
      if best is None:
        best = self._next
        self._next += 1
        self.bodies[best] = _Body(best, tid, wx, wy, h + ph, now, now)
      if tid:
        self._by_track[tid] = best
      live[best] = (alpha, x, y, h, tid)

    blockers = [(x, y) for _, (x, y, _), _ in proposals] + [(x, y) for x, y, _ in leads]
    highway = v_ego is not None and v_ego > 22.
    foreground = [(o.x, o.y) for o in shown if getattr(o, 'cls', None) == VEHICLE and
                  5. < o.x < 45. and o.unseen < .23 and o.score >= .84] if highway else []
    foreground.extend((x, y) for x, y, _ in leads)
    out = []
    for key in list(self.bodies):
      b = self.bodies[key]
      if key in live:
        alpha, x, y, h, tid = live[key]
        o = info.get(tid)
        replaced = b.track_id != tid
        b.track_id = tid
        wx, wy = self._to_world(x, y)
        r = raw.get(tid)
        fresh = r is not None and r.last_seen != b.sighted
        if fresh:
          b.sighted = r.last_seen
          b.history.append((r.last_seen - r.age_s, *self._to_world(r.rx, r.ry)))
        elif r is None and o is not None and o.unseen < 0.01 and (not b.history or now - b.history[-1][0] > 0.1):
          b.history.append((now, *self._to_world(o.x, o.y)))
        if o is not None:
          b.score = max(b.score * 0.9, o.score)
        self._fit(b, now)
        # Track the last supported ground velocity independently of the short range fit.
        # Dropping below the fit threshold must not turn a pacing car into a parked one.
        highway_car = (highway and o is not None and x > 12. and abs(math.cos(h)) > .9
                       and not getattr(o, 'crossing', False) and not getattr(o, 'side', False))
        # A clipped box in the outer camera can report a short forward
        # distance even when its range across the road is very uncertain.
        oblique = (highway and o is not None and x > 0. and abs(o.y) > 12. and
                   not getattr(o, 'crossing', False) and not getattr(o, 'side', False))
        supported = False
        if oblique and b.shown_since is None:
          # Count actual camera observations, never extrapolated frames.
          samples = [p[0] for p in b.history if now - p[0] <= .9]
          supported = abs(o.y) < 16. and o.vx > 12. and abs(o.vy) < 5. and b.score >= .65
          strong = b.score >= .84
          if not supported and (len(samples) < (2 if strong else 4) or samples[-1] - samples[0] < (.12 if strong else .48)):
            b.seen = now
            continue
        if highway_car and o.unseen < .2 and o.score >= .68 and o.vx > 8. and abs(o.vy) < 5.:
          c, s = math.cos(ph), math.sin(ph)
          vx, vy = c * o.vx - s * o.vy, s * o.vx + c * o.vy
          if b.cruise is not None and now - b.cruise[0] < .7:
            _, old_x, old_y = b.cruise
            k = -math.expm1(-dt / .35)
            vx = old_x + max(-7. * dt, min(5. * dt, k * (vx - old_x)))
            vy = old_y + max(-5. * dt, min(5. * dt, k * (vy - old_y)))
          b.cruise = now, vx, vy
        if not highway_car or (b.cruise is not None and now - b.cruise[0] > .7):
          b.cruise = None
        # World position is always anchored at seen, including through a handover.
        elapsed = now - b.seen
        vx, vy = b.cruise[1:] if b.cruise else (b.vx, b.vy)
        px, py = b.wx + vx * elapsed, b.wy + vy * elapsed
        motorway = (v_ego is not None and v_ego > 22. and x > 12. and (math.cos(h) > .9 or b.cruise is not None)
                    and (b.moving or b.cruise is not None) and 0. < dt < .2 and elapsed < .25)
        limit = max(14., .4 * x) if motorway else MAX_STEP_M * 3
        old_wx, old_wy = b.wx, b.wy
        if b.shown_since is None or (math.hypot(wx - px, wy - py) > limit and not replaced):
          b.wx, b.wy = wx, wy
        else:
          ex, ey = wx - px, wy - py
          k = POSITION_K if not b.moving else 0.8
          if motorway:
            # Propagate measured motion normally, but limit range corrections.
            # A new monocular range can disagree by metres in a single tick.
            correction = math.hypot(ex, ey)
            if correction > 0.:
              k = min(k, (4. if b.cruise and x > 25. else 7.) * dt / correction)
          b.wx, b.wy = px + k * ex, py + k * ey
        if oblique and b.shown_since is not None and 0. < elapsed <= .2 and math.cos(h) > .9:
          # Size-based range drifts outward as a passing car is clipped.
          # Bound outward motion across the road, preserving the bearing
          # and allowing an immediate move back toward the camera.
          _, old_y = self._to_car(old_wx, old_wy)
          cx, cy = self._to_car(b.wx, b.wy)
          reach = abs(old_y) + (2.5 if o.unseen < .2 else .5) * elapsed
          if 0. < cx < 35. and old_y * cy > 0. and abs(cy) > reach and abs(old_y) > 8.:
            scale = reach / abs(cy)
            b.wx, b.wy = self._to_world(cx * scale, cy * scale)
        if fresh or (r is None and o is not None and o.unseen < 0.01):
          # The tracker's own speed counts when it is clearly fast on two updates running and they agree.
          speed = math.hypot(o.vx, o.vy) if o is not None else 0.0
          direction = math.atan2(o.vy, o.vx) + ph if speed >= SUPPORT_MPS else None
          b.agreed = direction is not None and b.tracked is not None and math.cos(direction - b.tracked) > 0.7
          b.fast = b.agreed and speed >= TRACKED_MPS and o.moving
          b.tracked = direction
        tracked = b.tracked if b.fast else None
        support = b.tracked if b.agreed else None
        facing = None
        if o is not None and abs(getattr(o, 'face', 0)) >= FACE_MIN_VOTES:
          toward = math.atan2(-y, -x) + ph
          facing = toward if o.face > 0 else toward + math.pi
        self._steer(b, h + ph, now, dt, tracked, support, facing)
        b.seen = now
        clear = b.score >= CLEAR_SCORE
        age = now - b.first
        known = b.moving or b.leaning or facing is not None or (v_ego is not None and v_ego < 1.0 and len(b.history) >= FIT_MIN_POINTS)
        # A brief split from the lead can coast into the near field after
        # the camera has already lost it. Only a recent sighting may reveal a new body.
        if b.shown_since is None and o is not None and o.unseen > .20:
          continue
        # Behind a much clearer car, require independent sightings instead of
        # counting frames that just carry the same box forward.
        if highway_car and not supported and b.shown_since is None and (not clear or (x > 35. and b.score < .82)):
          samples = [p[0] for p in b.history if now - p[0] <= .85]
          if len(samples) < 3 or samples[-1] - samples[0] < .24:
            continue
          if x > 30. and b.score < .75 and not (b.agreed or b.moving) and samples[-1] - samples[0] < .55:
            continue
          if self._occluded(o.x, o.y, foreground):
            b.clear_since = None
            continue
          if b.clear_since is None:
            b.clear_since = now
          if now - b.clear_since < .12:
            continue
        if b.shown_since is None and ((age >= SHOW_AFTER_S and (known or x < NEAR_M)) or age >= KNOWN_AFTER_S or (clear and x < NEAR_M)):
          b.shown_since = now
        if b.shown_since is None:
          continue
        fade = min(1.0, (now - b.shown_since) / FADE_IN_S) if not clear else 1.0
        # The camera is looking straight at where it was and no longer sees it: it was a false box or has gone.
        if o is not None and o.unseen > STALE_IN_VIEW_S:
          cx, cy = self._to_car(b.wx, b.wy)
          if in_view(cx, cy) and not self._occluded(cx, cy, blockers):
            fade *= max(0.0, 1.0 - (o.unseen - STALE_IN_VIEW_S) / STALE_FADE_S)
        # A weak final glimpse beside the windshield pillar should not
        # leave a solid vehicle pacing us for seconds outside camera coverage.
        if (highway and o is not None and o.moving and o.vx > 8. and o.score < .80 and
            o.x < 8. and abs(o.y) > 2. and o.unseen > .5):
          fade *= max(0., (1. - o.unseen) / .5)
        level = alpha * fade
        if (highway_car and x > 18.) or oblique:
          if o.score < .7 and (self._occluded(o.x, o.y, foreground) or
                              (o.unseen > .19 and abs(o.vy) > 2.5 and o.vx < .5 * v_ego)):
            level = 0.
          # Short gaps should not alternate a solid car with a translucent copy.
          level = max(b.alpha - 4. * dt, min(level, b.alpha + 5. * dt))
        elif not highway and level < b.alpha and not (o is not None and o.unseen > STALE_IN_VIEW_S):
          # A car the tracker briefly doubts dims slowly instead of blinking.
          level = max(level, b.alpha - dt / DIM_S)
        b.alpha = level
        if b.alpha <= 0.01:
          continue
      else:
        gone = now - b.seen
        if b.shown_since is None or b.seen - b.shown_since < MIN_SHOWN_S or gone >= HOLD_S:
          if gone > HANDOVER_S:
            del self.bodies[key]
            self._by_track = {t: k for t, k in self._by_track.items() if k != key}
          continue
        x, y = self._to_car(*self._coasted(b, gone, v_ego))
        if x < -5.0 or any(abs(x - lx) < LEAD_CLEAR[0] and abs(y - ly) < LEAD_CLEAR[1] for lx, ly, _ in leads):
          continue
        out.append((b.alpha * min(1.0, (HOLD_S - gone) / (HOLD_S - HOLD_SOLID_S)), (x, y, _wrap(b.heading - ph)), key))
        continue
      x, y = self._to_car(b.wx, b.wy)
      out.append((b.alpha, (x, y, _wrap(b.heading - ph)), key))
    out.sort(key=lambda item: -item[1][0])
    return out
