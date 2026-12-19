"""Which lane each drawn car is in, from the driving model's lane lines and road edges. Display only.

The road is the model's ego lane repeated sideways at its own width, bounded by the model's road edges when it is sure
of them. On streets without clear lane lines the model's path is the ego lane's centre and the road edges, split into
lanes of a plausible width, give the rest, at a lower confidence. Each car keeps its lane until its offset
clearly leaves it for a while, so range and bearing noise do not move it between lanes, and lanes where oncoming
traffic has just driven stay oncoming for the parked or queued cars in them.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

import numpy as np

REF_X = 12.0              # m ahead where the road is measured for the log
LINE_PROB = 0.4           # the ego lane lines must be at least this likely
EDGE_STD = 1.0            # road edges are used only below this std
LANE_MIN, LANE_MAX = 2.6, 4.6
DEFAULT_LANE = 3.5
MAX_LANES = 4             # lanes either side considered
FIT_MAX_X = 70.0          # cars beyond this are left as the camera placed them
FIT_MIN_X = -8.0          # cars the wide camera sees alongside and just behind keep their lanes
SWITCH_MARGIN = 0.18      # share of a lane past the line before a change counts ...
SWITCH_S = 0.4            # ... held this long
OFFSET_TAU_S = 0.5        # a car's place across its lane is smoothed over this long; its lane still follows at once
PLACE_CONFIDENCE = 0.5     # a road only the plan path describes labels lanes but does not move cars
HEADING_GATE = 0.6        # rad: only a heading this close to the lane's is lined up with it
HEADING_PULL = 0.6
ONCOMING_MPS = 2.5
SAME_MPS = 2.5
LANE_FLOW_S = 6.0         # a lane where traffic drove towards us stays oncoming this long
FORGET_S = 2.0
ROAD_HOLD_S = 0.5         # a frame or two without a fit keeps the last road


@dataclass
class Road:
  grid: np.ndarray
  centre: np.ndarray       # ego lane centre at each grid x
  width: float             # lane width
  left: int | None         # lanes left of ours inside the road edges, None when the edges are unknown
  right: int | None
  edges: tuple[float, float] | None  # road edges at REF_X
  source: str              # 'edges', 'lines' or 'map' from painted lines; 'edges_path' or 'path' without them
  confidence: float = 1.0

  @property
  def lanes(self) -> int | None:
    return None if self.left is None or self.right is None else self.left + 1 + self.right

  def centre_at(self, x: float) -> float:
    return float(np.interp(x, self.grid, self.centre))

  def heading_at(self, x: float) -> float:
    a, b = self.centre_at(x - 2.0), self.centre_at(x + 2.0)
    return math.atan2(b - a, 4.0)


def _at(grid, ys, x):
  ok = np.isfinite(ys)
  if np.count_nonzero(ok) < 2 or not grid[ok][0] <= x <= grid[ok][-1]:
    return math.nan
  return float(np.interp(x, grid[ok], ys[ok]))


def _sure_edges(scene, grid):
  stds = getattr(scene, 'edge_stds', ())
  if len(getattr(scene, 'edges', ())) == 2 and len(stds) >= 2 and all(0. <= s <= EDGE_STD for s in stds[:2]):
    el, er = (_at(grid, np.asarray(e, float), REF_X) for e in scene.edges)
    if math.isfinite(el) and math.isfinite(er) and el < er:
      return el, er
  return None


def _mask_edges(mask, centre: float):
  if mask is None:
    return None
  from openpilot.starpilot.render_objects.road_mask import edges_at
  return edges_at(mask, REF_X, centre)


def _mask_lines(mask, edges):
  if mask is None:
    return None
  from openpilot.starpilot.render_objects.road_mask import lines_at
  return lines_at(mask, REF_X, edges)


def _unpainted_road(scene, grid, map_lanes: int, mask=None) -> Road | None:
  """Without clear lane lines the car drives its own lane: the plan path is its centre, and the road edges, split into
  lanes of a plausible width (the map's count when it fits), give the width and the lanes either side."""
  path = getattr(scene, 'path', None)
  if path is None:
    return None
  path = np.asarray(path, float)
  ok = np.isfinite(path)
  if np.count_nonzero(ok) < 2:
    return None
  centre = np.interp(grid, grid[ok], path[ok])
  middle = float(np.interp(REF_X, grid, centre))
  edges, source = _sure_edges(scene, grid), 'edges_path'
  if edges is None or not edges[0] < middle < edges[1]:
    edges, source = _mask_edges(mask, middle), 'mask_path'
  if edges is None or not edges[0] < middle < edges[1]:
    return Road(grid, centre, DEFAULT_LANE, None, None, None, 'path', 0.4)
  span = edges[1] - edges[0]
  painted = _mask_lines(mask, edges)
  if painted is not None and LANE_MIN <= span / (painted + 1) <= LANE_MAX:
    width, source = span / (painted + 1), source + '_lines'
  else:
    counts = {max(1, round(span / DEFAULT_LANE))} | {n for n in (map_lanes, 2 * map_lanes) if n >= 1}
    fits = [n for n in counts if LANE_MIN <= span / n <= LANE_MAX]
    if not fits:
      return Road(grid, centre, DEFAULT_LANE, None, None, edges, 'path', 0.4)
    width = span / min(fits, key=lambda n: abs(span / n - DEFAULT_LANE))
  left = min(MAX_LANES, max(0, int((middle - width / 2 - edges[0]) / width + 0.35)))
  right = min(MAX_LANES, max(0, int((edges[1] - middle - width / 2) / width + 0.35)))
  return Road(grid, centre, width, left, right, edges, source, 0.6)


def fit_road(scene, map_lanes: int = 0, *, unpainted: bool = False, mask=None) -> Road | None:
  """The road from the model's lines and edges, from its path and edges when the lines are not clear, or None."""
  grid = getattr(scene, 'grid', None)
  lanes, probs = getattr(scene, 'lanes', ()), getattr(scene, 'lane_probs', ())
  if not getattr(scene, 'valid', False) or grid is None:
    return None
  if unpainted or len(lanes) != 4 or len(probs) < 4 or min(probs[1], probs[2]) < LINE_PROB:
    return _unpainted_road(scene, grid, map_lanes, mask)
  left_line, right_line = np.asarray(lanes[1], float), np.asarray(lanes[2], float)
  centre = (left_line + right_line) / 2
  ok = np.isfinite(centre)
  if np.count_nonzero(ok) < 2:
    return None
  centre = np.interp(grid, grid[ok], centre[ok])
  l1, r1 = _at(grid, left_line, REF_X), _at(grid, right_line, REF_X)
  if not math.isfinite(l1) or not math.isfinite(r1):
    return None
  width = min(LANE_MAX, max(LANE_MIN, r1 - l1))
  edges = _sure_edges(scene, grid)
  source = 'edges'
  if edges is None:
    edges, source = _mask_edges(mask, (l1 + r1) / 2), 'mask'
  if edges is not None and not (edges[0] < l1 and edges[1] > r1):
    edges = None
  if edges is not None:
    left = min(MAX_LANES, max(0, int((l1 - edges[0]) / width + 0.35)))
    right = min(MAX_LANES, max(0, int((edges[1] - r1) / width + 0.35)))
    return Road(grid, centre, width, left, right, edges, source)
  return Road(grid, centre, width, None, None, None, 'map' if map_lanes > 1 else 'lines')


@dataclass
class Lane:
  index: int
  since: float
  seen: float
  pending: int | None = None
  pending_since: float = 0.0
  oncoming: bool = False
  same: bool = False
  switches: int = 0
  offset: float = math.nan
  smooth: float = math.nan
  moving: bool = False
  stamp: float = 0.0
  offroad: bool = False


@dataclass
class LaneFusion:
  cars: dict = field(default_factory=dict)        # display key -> Lane
  flow: dict = field(default_factory=dict)        # lane index -> (time, oncoming)
  road: Road | None = None
  road_at: float = -math.inf
  stats: dict = field(default_factory=lambda: {"switches": 0, "assigned": 0, "frames": 0})
  masks: dict = field(default_factory=lambda: {"new": 0, "fresh": 0, "used": 0, "ages": [], "stamp": None, "since": None})

  def saw_mask(self, mask, now: float) -> None:
    """Counts the road masks offered to the fit; mask is None when there is none or it is stale."""
    m = self.masks
    m["since"] = now if m["since"] is None else m["since"]
    if mask is None:
      return
    m["fresh"] += 1
    if mask.stamp_ns != m["stamp"]:
      m["stamp"] = mask.stamp_ns
      m["new"] += 1
      if len(m["ages"]) < 1000:
        m["ages"].append((now * 1e9 - mask.stamp_ns) / 1e6)

  def clear(self) -> None:
    self.cars.clear()
    self.flow.clear()
    self.road = None

  def _index(self, x: float, y: float, road: Road) -> float:
    return (y - road.centre_at(x)) / road.width

  def update(self, bodies, road: Road | None, now: float):
    """bodies: [(key, x, y, heading, (vx, vy))] in the car frame, velocity m/s over the ground.
    Returns {key: Lane} for the cars placed in a lane this frame."""
    if road is None and self.road is not None and 0. <= now - self.road_at < ROAD_HOLD_S:
      road = self.road
    elif road is not None:
      self.road_at = now
    self.road = road
    self.stats["frames"] += 1
    if road is not None and 'mask' in road.source:
      self.masks["used"] += 1
    out = {}
    if road is None:
      self.cars = {k: c for k, c in self.cars.items() if now - c.seen < FORGET_S}
      return out
    for key, x, y, _, (vx, vy) in bodies:
      if not FIT_MIN_X < x < FIT_MAX_X:
        continue
      raw = self._index(x, y, road)
      nearest = int(round(raw))
      if abs(nearest) > MAX_LANES:
        continue
      lane = self.cars.get(key)
      if lane is None or now - lane.seen > FORGET_S:
        lane = Lane(nearest, now, now)
        self.cars[key] = lane
      elif nearest != lane.index and abs(raw - lane.index) > 0.5 + SWITCH_MARGIN:
        if lane.pending != nearest:
          lane.pending, lane.pending_since = nearest, now
        elif now - lane.pending_since >= SWITCH_S:
          lane.smooth -= nearest - lane.index
          lane.index, lane.since, lane.pending = nearest, now, None
          lane.switches += 1
          self.stats["switches"] += 1
      else:
        lane.pending = None
      dt = now - lane.stamp
      lane.stamp = now
      lane.offset = raw - lane.index
      along = road.heading_at(x)
      v_along = vx * math.cos(along) + vy * math.sin(along)
      if not math.isfinite(lane.smooth) or lane.since == now or not 0. < dt < 0.5:
        lane.smooth = lane.offset
      else:
        lane.smooth += (lane.offset - lane.smooth) * -math.expm1(-dt / OFFSET_TAU_S)
      lane.seen = now
      lane.offroad = ((road.left is not None and lane.index < -road.left) or
                      (road.right is not None and lane.index > road.right))
      lane.moving = math.isfinite(v_along) and abs(v_along) > SAME_MPS
      if math.isfinite(v_along) and not lane.offroad:
        if v_along < -ONCOMING_MPS:
          lane.oncoming, lane.same = True, False
          self.flow[lane.index] = (now, True)
        elif v_along > SAME_MPS:
          lane.oncoming, lane.same = False, True
          self.flow[lane.index] = (now, False)
      if not lane.oncoming and not lane.same:
        flow = self.flow.get(lane.index)
        if flow is not None and now - flow[0] < LANE_FLOW_S:
          lane.oncoming = flow[1]
      out[key] = lane
      self.stats["assigned"] += 1
    self.cars = {k: c for k, c in self.cars.items() if now - c.seen < FORGET_S}
    self.flow = {k: f for k, f in self.flow.items() if now - f[0] < LANE_FLOW_S}
    return out

  def place(self, x: float, y: float, heading: float, lane: Lane) -> tuple[float, float]:
    """Hold a car's place across its lane steady and line a car driving along the lane up with it."""
    road = self.road
    if road is None or lane.offroad:
      return y, heading
    if road.confidence >= PLACE_CONFIDENCE:
      y = road.centre_at(x) + (lane.index + lane.smooth) * road.width
    if lane.moving:
      direction = road.heading_at(x) + (math.pi if lane.oncoming else 0.)
      turn = math.remainder(direction - heading, math.tau)
      if abs(turn) < HEADING_GATE:
        heading = heading + HEADING_PULL * turn
    return y, heading

  def summary(self, map_lanes: int = 0) -> dict:
    road = self.road
    fused = road.lanes if road is not None else None
    out = {"fusion_source": road.source if road is not None else "none",
           "fusion_confidence": road.confidence if road is not None else 0.,
           "fused_lanes": road.lanes if road is not None else None,
           "fused_lane_width_m": round(road.width, 2) if road is not None else None,
           "fused_road_width_m": round(road.edges[1] - road.edges[0], 1) if road is not None and road.edges else None,
           "lane_switches": self.stats["switches"],
           "lane_assigned_frames": self.stats["assigned"],
           "map_lanes_disagree": bool(map_lanes and fused is not None and fused not in (map_lanes, 2 * map_lanes)),
           "lane_cars": sorted([[c.index, int(c.oncoming), road.confidence if road is not None else 0., int(c.offroad)]
                                for c in self.cars.values()])[:12]}
    m = self.masks
    now = time.monotonic()
    seconds = max(1e-3, now - m["since"]) if m["since"] is not None else None
    out.update(road_mask_per_s=round(m["new"] / seconds, 2) if seconds else 0., road_mask_fresh_frames=m["fresh"],
               road_mask_used_frames=m["used"], road_mask_age_ms_p50=round(float(np.median(m["ages"])), 1) if m["ages"] else None)
    self.stats = {"switches": 0, "assigned": 0, "frames": 0}
    self.masks = {"new": 0, "fresh": 0, "used": 0, "ages": [], "stamp": m["stamp"], "since": now}
    return out
