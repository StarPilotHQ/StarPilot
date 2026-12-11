"""Triangle lists for the scenery of a building tile (navigation.scenery), in the tile's north/east/up metres.

Three lists, drawn at three moments: the ground (areas, paths, rail, streams) under the roads, the marks
(crosswalk stripes) over the road surface, and the solids (fences, walls, hedges) with the buildings. Places and
bus stops stay points for the renderer's screen-space signs. Built once per tile on the reader's thread.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from openpilot.starpilot.navigation import scenery as sc
from openpilot.starpilot.navigation.road_tiles import EXTENT

AREA_RGB = {
  sc.PARK: (34, 60, 46), sc.GRASS: (38, 64, 47), sc.PITCH: (44, 76, 54), sc.WOOD: (27, 50, 37), sc.SAND: (88, 82, 62),
  sc.PARKING: (46, 50, 58), sc.WETLAND: (30, 52, 58), sc.WATER: (26, 47, 78), sc.SITE: (40, 44, 56),
}
AREA_ORDER = (sc.WATER, sc.WETLAND, sc.WOOD, sc.GRASS, sc.PARK, sc.SITE, sc.SAND, sc.PITCH, sc.PARKING)
# (width m, rgb): paths stay darker than the roads so the road network reads first
LINE_STYLE = {
  sc.SIDEWALK: (1.8, (86, 90, 100)), sc.FOOTPATH: (1.4, (74, 80, 78)), sc.CYCLEWAY: (1.6, (66, 86, 106)),
  sc.STEPS: (1.4, (90, 90, 96)), sc.STREAM: (1.6, (38, 66, 106)), sc.RAIL: (2.8, (56, 54, 52)),
}
RAIL_RGB, RAIL_GAUGE, RAIL_WIDTH = (138, 138, 146), 1.435, 0.14
SOLID_STYLE = {sc.FENCE: (1.2, (92, 95, 102)), sc.WALL: (1.8, (100, 97, 94)), sc.HEDGE: (1.5, (42, 78, 50))}
STRIPE_RGB, STRIPE_ALPHA = (226, 228, 232), 210
STRIPE_WIDTH, STRIPE_STEP, STRIPE_LENGTH = 0.5, 1.0, 3.0
CROSSWALK_SPAN = 8.0       # m: a crosswalk point stripes this much road (the map does not say how wide it is)
CROSSING_NEAR = 6.0        # m: a crosswalk point this close to a mapped crossing line is that crossing
GROUND_ALPHA = 255


@dataclass(eq=False)
class SceneryMesh:
  ground: tuple = (np.empty((0, 3), np.float32), np.empty((0, 4), np.uint8))
  marks: tuple = (np.empty((0, 3), np.float32), np.empty((0, 4), np.uint8))
  solids: tuple = (np.empty((0, 3), np.float32), np.empty((0, 4), np.uint8))
  places: np.ndarray = field(default_factory=lambda: np.empty((0, 4), np.float32))  # (N, 4): kind, class, north, east
  labels: tuple = ()


class _Tris:
  def __init__(self):
    self.positions: list[np.ndarray] = []
    self.colors: list[np.ndarray] = []

  def add(self, positions: np.ndarray, rgb, alpha: int = 255) -> None:
    if len(positions):
      self.positions.append(np.asarray(positions, dtype=np.float32).reshape(-1, 3))
      self.colors.append(np.tile(np.asarray((*rgb, alpha), dtype=np.uint8), (len(self.positions[-1]), 1)))

  def done(self) -> tuple:
    if not self.positions:
      return np.empty((0, 3), np.float32), np.empty((0, 4), np.uint8)
    return np.concatenate(self.positions), np.concatenate(self.colors)


def _ne(points: np.ndarray, size: float) -> np.ndarray:
  """Tile units (x right, y down) -> (north, east) metres from the tile's top-left corner."""
  return np.column_stack((-points[..., 1].reshape(-1) / EXTENT * size, points[..., 0].reshape(-1) / EXTENT * size))


def ribbon(line: np.ndarray, width: float, z: float = 0.0, offset: float = 0.0) -> np.ndarray:
  """(6 S, 3) triangles of a band `width` wide along a north/east polyline, each segment stretched by half the width
  so the corners close, shifted `offset` to the line's right."""
  a, b = line[:-1], line[1:]
  d = b - a
  length = np.hypot(d[:, 0], d[:, 1])
  ok = length > 0.05
  a, b, d, length = a[ok], b[ok], d[ok], length[ok]
  if not len(a):
    return np.empty((0, 3), np.float32)
  u = d / length[:, None]
  right = np.column_stack((-u[:, 1], u[:, 0]))  # facing along the line in (north, east): east of north is right
  a = a - u * width / 2 + right * offset
  b = b + u * width / 2 + right * offset
  h = right * width / 2
  p0, p1, p2, p3 = a - h, b - h, b + h, a + h
  quads = np.stack((p0, p1, p2, p0, p2, p3), axis=1)
  out = np.empty((len(a), 6, 3), np.float32)
  out[..., :2] = quads
  out[..., 2] = z
  return out.reshape(-1, 3)


def wall(line: np.ndarray, height: float) -> np.ndarray:
  """(12 S, 3) triangles of an upright strip along a polyline, both faces (it is seen from either side)."""
  a, b = line[:-1], line[1:]
  keep = np.hypot(*(b - a).T) > 0.05
  a, b = a[keep], b[keep]
  if not len(a):
    return np.empty((0, 3), np.float32)
  zero, top = np.zeros((len(a), 1)), np.full((len(a), 1), height)
  a0, b0, b1, a1 = np.hstack((a, zero)), np.hstack((b, zero)), np.hstack((b, top)), np.hstack((a, top))
  faces = np.stack((a0, b0, b1, a0, b1, a1, a0, b1, b0, a0, a1, b1), axis=1)
  return faces.reshape(-1, 3).astype(np.float32)


def stripes(centre: np.ndarray, along: np.ndarray, span: float) -> np.ndarray:
  """Zebra bars for a crossing of length `span` through `centre` in direction `along` (unit north/east): bars
  STRIPE_WIDTH wide every STRIPE_STEP, each STRIPE_LENGTH long across the crossing's direction."""
  n = max(1, int(span / STRIPE_STEP))
  across = np.array((-along[1], along[0]))
  out = []
  for k in range(n):
    c = centre + along * ((k - (n - 1) / 2) * STRIPE_STEP)
    hw, hl = along * STRIPE_WIDTH / 2, across * STRIPE_LENGTH / 2
    p0, p1, p2, p3 = c - hw - hl, c + hw - hl, c + hw + hl, c - hw + hl
    out += [p0, p1, p2, p0, p2, p3]
  pts = np.asarray(out)
  return np.column_stack((pts, np.zeros(len(pts)))).astype(np.float32)


def scenery_mesh(scene: sc.Scene, size: float) -> SceneryMesh:
  """The three triangle lists and the points of one tile's Scene; `size` is the tile's edge in metres."""
  ground, marks, solids = _Tris(), _Tris(), _Tris()
  if len(scene.triangles):
    corners = _ne(scene.triangles, size).reshape(-1, 3, 2)
    kinds = scene.area_kinds[scene.triangle_area]
    for kind in AREA_ORDER:
      tri = corners[kinds == kind]
      if len(tri):
        flat = np.concatenate((tri, np.zeros((len(tri), 3, 1))), axis=2)
        ground.add(flat, AREA_RGB[kind], GROUND_ALPHA)
  crossings = []
  for i, kind in enumerate(scene.line_kinds.tolist()):
    line = _ne(scene.line(i), size)
    if kind in LINE_STYLE:
      width, rgb = LINE_STYLE[kind]
      ground.add(ribbon(line, width), rgb)
      if kind == sc.RAIL:
        for side in (-RAIL_GAUGE / 2, RAIL_GAUGE / 2):
          ground.add(ribbon(line, RAIL_WIDTH, offset=side), RAIL_RGB)
    elif kind in SOLID_STYLE:
      height, rgb = SOLID_STYLE[kind]
      solids.add(wall(line, height), rgb)
    elif kind == sc.CROSSING:
      crossings.append(line)
      for a, b in zip(line[:-1], line[1:], strict=True):
        d = b - a
        length = math.hypot(*d)
        if length > 1.0:
          marks.add(stripes((a + b) / 2, d / length, length), STRIPE_RGB, STRIPE_ALPHA)
  places, labels = [], []
  if len(scene.points):
    where = _ne(scene.points, size)
    for k, (kind, cls, angle) in enumerate(zip(scene.point_kinds.tolist(), scene.point_classes.tolist(),
                                                scene.point_angles.tolist(), strict=True)):
      if kind == sc.CROSSWALK:
        if angle == sc.NO_ANGLE or any(_near_line(where[k], line, CROSSING_NEAR) for line in crossings):
          continue
        road = math.radians(angle)  # tile frame, y down: (cos, sin) is (east, south)
        along_road = np.array((-math.sin(road), math.cos(road)))  # (north, east)
        crossing = np.array((-along_road[1], along_road[0]))
        marks.add(stripes(where[k], crossing, CROSSWALK_SPAN), STRIPE_RGB, STRIPE_ALPHA)
      elif kind in (sc.PLACE, sc.BUS_STOP, sc.RAIL_CROSSING):
        places.append((kind, cls, where[k][0], where[k][1]))
        labels.append(scene.labels[k])
  return SceneryMesh(ground.done(), marks.done(), solids.done(),
                     np.asarray(places, dtype=np.float32).reshape(-1, 4), tuple(labels))


def _near_line(p: np.ndarray, line: np.ndarray, reach: float) -> bool:
  a, b = line[:-1], line[1:]
  ab = b - a
  length2 = np.maximum((ab ** 2).sum(axis=1), 1e-9)
  t = np.clip(((p - a) * ab).sum(axis=1) / length2, 0.0, 1.0)
  return bool((np.hypot(*(a + t[:, None] * ab - p).T) < reach).any())
