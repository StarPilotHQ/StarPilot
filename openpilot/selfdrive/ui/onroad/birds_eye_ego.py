from functools import lru_cache
import math
from typing import NamedTuple

import numpy as np

PAINT, GLASS, LIGHT, TRIM, TYRE, PLATE, SEAM = range(7)
TYRES, SHELL, DETAIL, CABIN, TOP = range(5)

COLOURS = {TRIM: (30, 33, 41), TYRE: (17, 18, 22), PLATE: (236, 238, 232), SEAM: (112, 119, 136)}
LIGHT_DIRECTION = np.array([-0.45, -0.5, 0.74]) / np.linalg.norm([-0.45, -0.5, 0.74])
FINISH = {PAINT: (0.5, 0.54, 58.0, 20), GLASS: (0.75, 0.35, 70.0, 24), TRIM: (0.8, 0.35, 25.0, 12),
          TYRE: (0.85, 0.3, 0.0, 1), PLATE: (0.85, 0.15, 0.0, 1), SEAM: (0.7, 0.35, 0.0, 1)}


class EgoMesh(NamedTuple):
  vertices: np.ndarray
  parts: tuple
  normals: np.ndarray
  centres: np.ndarray
  face_offsets: np.ndarray
  index: np.ndarray
  starts: tuple
  layers: np.ndarray


BODY_STATIONS = (
  (-1.000, 0.74, 0.86), (-0.975, 0.86, 0.95), (-0.92, 0.93, 0.99), (-0.80, 0.985, 1.00), (-0.64, 1.000, 0.99),
  (-0.46, 0.975, 0.98), (-0.22, 0.935, 0.97), (0.04, 0.930, 0.96), (0.28, 0.945, 0.95), (0.44, 0.975, 0.92),
  (0.60, 0.985, 0.87), (0.76, 0.955, 0.81), (0.89, 0.885, 0.74), (0.965, 0.77, 0.66), (1.000, 0.60, 0.58),
)
CABIN_STATIONS = (
  (-0.945, 0.86, 0.80, 1.03, "hatch"), (-0.880, 0.86, 0.74, 1.17, "hatch"), (-0.790, 0.86, 0.69, 1.31, "hatch"),
  (-0.690, 0.86, 0.66, 1.405, "roof"), (-0.520, 0.86, 0.66, 1.455, "roof"), (-0.330, 0.86, 0.66, 1.470, "pillar"),
  (-0.285, 0.86, 0.66, 1.468, "roof"), (-0.060, 0.86, 0.66, 1.440, "roof"), (0.050, 0.86, 0.66, 1.405, "screen"),
  (0.200, 0.87, 0.71, 1.255, "screen"), (0.340, 0.88, 0.78, 1.080, "screen"), (0.440, 0.88, 0.84, 0.945, "screen"),
)


class _Builder:
  def __init__(self):
    self.faces: list = []

  def add(self, layer, part, points, inside=None, normal=None):
    points = np.asarray(points, dtype=np.float64)
    centre = points.mean(axis=0)
    ahead = np.roll(points, -1, axis=0)
    newell = np.array([np.sum((points[:, a] - ahead[:, a]) * (points[:, b] + ahead[:, b])) for a, b in ((1, 2), (2, 0), (0, 1))])
    length = np.linalg.norm(newell)
    if length < 1e-9:
      return
    unit = newell / length
    outward = np.asarray(normal, dtype=np.float64) if normal is not None else centre - np.asarray(inside, dtype=np.float64)
    if unit @ outward < 0:
      unit = -unit
    self.faces.append((layer, part, points, unit, centre))

  def mesh(self) -> EgoMesh:
    faces = sorted(self.faces, key=lambda face: face[0])
    vertices = np.concatenate([face[2] for face in faces])
    starts = np.concatenate(([0], np.cumsum([len(face[2]) for face in faces])))
    normals = np.array([face[3] for face in faces])
    centres = np.array([face[4] for face in faces])
    return EgoMesh(vertices, tuple(face[1] for face in faces), normals, centres, np.einsum('ij,ij->i', normals, centres),
                   np.arange(len(vertices)), tuple(int(s) for s in starts), np.array([face[0] for face in faces]))


def _mirror(half):
  return [(-y, z) for y, z in half] + [(y, z) for y, z in half[-2::-1]]


def _tyres(b: _Builder, hl: float, hw: float):
  radius, width, sides = 0.34, 0.25, 12
  for sign in (-1, 1):
    centre = np.array((-0.62 * hl, sign * (hw - width / 2 + 0.025), radius))
    ring = [(centre[0] + radius * math.cos(a), centre[2] + radius * math.sin(a)) for a in np.linspace(0, math.tau, sides + 1)]
    inner, outer = centre[1] - sign * width / 2, centre[1] + sign * width / 2
    for (x0, z0), (x1, z1) in zip(ring, ring[1:], strict=False):
      b.add(TYRES, TYRE, [(x0, inner, z0), (x1, inner, z1), (x1, outer, z1), (x0, outer, z0)], inside=centre)
    b.add(TYRES, TYRE, [(x, outer, z) for x, z in ring[:-1]], normal=(0, sign, 0))


def _body(b: _Builder, hl: float, hw: float):
  rings = []
  for u, wide, top in BODY_STATIONS:
    w = wide * hw
    sill = 0.30 + 0.12 * max(0.0, abs(u) - 0.8) / 0.2
    belt = top - 0.12
    half = [(0.90 * w, sill), (0.985 * w, sill + 0.16), (w, 0.5 * (sill + belt) + 0.08), (0.975 * w, belt), (0.915 * w, top - 0.035),
            (0.80 * w, top), (0.55 * w, top + 0.022), (0.27 * w, top + 0.034), (0.0, top + 0.038)]
    rings.append([(u * hl, y, z) for y, z in _mirror(half)])
  bands = len(rings[0]) - 1
  for i in range(len(rings) - 1):
    inside = ((rings[i][0][0] + rings[i + 1][0][0]) / 2, 0.0, 0.6)
    for k in range(bands):
      side = min(k, bands - 1 - k)
      part = LIGHT if i == 0 and side in (3, 4) or i == 1 and side == 4 else TRIM if side == 0 else PAINT
      b.add(SHELL, part, [rings[i][k], rings[i + 1][k], rings[i + 1][k + 1], rings[i][k + 1]], inside=inside)
  b.add(SHELL, PAINT, rings[0], normal=(-1, 0, 0))
  b.add(SHELL, PAINT, rings[-1], normal=(1, 0, 0))


def _rear(b: _Builder, hl: float, hw: float):
  back, w = -hl - 0.012, 0.74 * hw

  def face(layer, part, pts, x=back):
    b.add(layer, part, [(x, y, z) for y, z in pts], normal=(-1, 0, 0))

  face(DETAIL, TRIM, [(-0.99 * w, 0.43), (0.99 * w, 0.43), (0.96 * w, 0.57), (-0.96 * w, 0.57)])
  face(DETAIL, SEAM, [(-0.94 * w, 0.835), (0.94 * w, 0.835), (0.94 * w, 0.848), (-0.94 * w, 0.848)], back - 0.002)
  face(DETAIL, PLATE, [(-0.26, 0.600), (0.26, 0.600), (0.26, 0.775), (-0.26, 0.775)], back - 0.004)
  face(DETAIL, TRIM, [(-0.17, 0.665), (0.17, 0.665), (0.17, 0.715), (-0.17, 0.715)], back - 0.006)
  for sign in (-1, 1):
    face(DETAIL, TRIM, [(sign * 0.50 * w, 0.475), (sign * 0.72 * w, 0.475), (sign * 0.72 * w, 0.520), (sign * 0.50 * w, 0.520)], back - 0.004)
    housing = [(0.43, 0.735), (1.02, 0.690), (1.04, 0.905), (0.52, 0.880)]
    face(DETAIL, TRIM, [(sign * y * w, z) for y, z in housing], back - 0.004)
    lamp = [(0.48, 0.753), (1.00, 0.715), (1.015, 0.882), (0.55, 0.860)]
    face(DETAIL, LIGHT, [(sign * y * w, z) for y, z in lamp], back - 0.008)


def _cabin(b: _Builder, hl: float, hw: float):
  stations = []
  for u, base, top_w, top, kind in CABIN_STATIONS:
    w = float(np.interp(u, [s[0] for s in BODY_STATIONS], [s[1] for s in BODY_STATIONS])) * hw
    deck = float(np.interp(u, [s[0] for s in BODY_STATIONS], [s[2] for s in BODY_STATIONS]))
    lo, hi = base * w, top_w * w
    rise = max(0.0, top - deck)
    half = [(lo, deck - 0.01), (lo - 0.12 * (lo - hi), deck + 0.12 * rise), (hi + 0.10 * (lo - hi), top - 0.12 * rise),
            (hi, top - 0.045), (0.80 * hi, top - 0.008), (0.42 * hi, top + 0.020), (0.0, top + 0.028)]
    crown = 0.10 if kind in ("hatch", "screen") else 0.04
    stations.append(([(u * hl - math.copysign(crown, u + 0.28) * (y / hw) ** 2, y, z) for y, z in _mirror(half)], kind))
  bands = len(stations[0][0]) - 1
  for (ring, kind), (ahead, _) in zip(stations, stations[1:], strict=False):
    inside = ((ring[0][0] + ahead[0][0]) / 2, 0.0, 0.9)
    for k in range(bands):
      side = min(k, bands - 1 - k)
      if kind == "roof":
        part = GLASS if side == 1 else PAINT
      elif kind == "pillar":
        part = TRIM if side == 1 else PAINT
      else:
        part = GLASS if side >= 3 else TRIM if side == 2 else PAINT
      b.add(CABIN, part, [ring[k], ahead[k], ahead[k + 1], ring[k + 1]], inside=inside)


def _extras(b: _Builder, hl: float, hw: float):
  front, rear = -0.665 * hl, -0.755 * hl
  lip = 0.50 * hw
  b.add(TOP, PAINT, [(rear, -lip, 1.425), (front, -lip * 1.02, 1.452), (front, lip * 1.02, 1.452), (rear, lip, 1.425)], normal=(-0.2, 0, 1))
  b.add(TOP, TRIM, [(rear, -lip, 1.425), (rear, lip, 1.425), (rear + 0.02, lip * 0.97, 1.375), (rear + 0.02, -lip * 0.97, 1.375)],
        normal=(-1, 0, 0.2))
  b.add(TOP, LIGHT, [(rear - 0.006, -0.17, 1.418), (rear - 0.006, 0.17, 1.418), (rear + 0.006, 0.17, 1.386), (rear + 0.006, -0.17, 1.386)],
        normal=(-1, 0, 0.2))
  fin = -0.56 * hl
  tail, left, tip, right = (fin - 0.17, 0.0, 1.545), (fin - 0.03, -0.045, 1.490), (fin + 0.17, 0.0, 1.485), (fin - 0.03, 0.045, 1.490)
  for side, edge in ((-1, left), (1, right)):
    b.add(TOP, TRIM, [tail, tip, edge], normal=(0, side * 0.5, 1))
  b.add(TOP, TRIM, [(-2.150, -0.05, 1.108), (-2.095, 0.40, 1.168), (-2.120, 0.41, 1.145), (-2.170, -0.04, 1.088)], normal=(-0.7, 0, 0.7))
  mx = 0.33 * hl
  for sign in (-1, 1):
    root, elbow, far = sign * 0.78 * hw, sign * (hw - 0.02), sign * (hw + 0.17)
    b.add(TOP, TRIM, [(mx + 0.04, root, 0.99), (mx + 0.02, elbow, 1.03), (mx - 0.07, elbow, 1.03), (mx - 0.08, root, 0.99)], normal=(0, 0, 1))
    cap = [(mx + 0.07, elbow, 1.08), (mx + 0.05, far - sign * 0.05, 1.10), (mx + 0.01, far, 1.10),
           (mx - 0.10, far, 1.10), (mx - 0.13, far - sign * 0.06, 1.10), (mx - 0.11, elbow, 1.08)]
    b.add(TOP, PAINT, cap, normal=(0, 0, 1))
    b.add(TOP, TRIM, [(mx - 0.11, elbow, 1.08), (mx - 0.13, far - sign * 0.06, 1.10), (mx - 0.13, far - sign * 0.07, 0.99),
                      (mx - 0.11, elbow, 0.99)], normal=(-1, 0, 0))


@lru_cache(maxsize=4)
def ego_mesh(length: float, width: float) -> EgoMesh:
  b = _Builder()
  hl, hw = length / 2, width / 2
  _tyres(b, hl, hw)
  _body(b, hl, hw)
  _rear(b, hl, hw)
  _cabin(b, hl, hw)
  _extras(b, hl, hw)
  return b.mesh()


def face_colours(mesh: EgoMesh, camera, paint, glass, light) -> np.ndarray:
  parts = np.asarray(mesh.parts)
  view = np.asarray(camera, dtype=np.float64) - mesh.centres
  view /= np.linalg.norm(view, axis=1, keepdims=True)
  half = view + LIGHT_DIRECTION
  half /= np.linalg.norm(half, axis=1, keepdims=True)
  facing = np.clip(mesh.normals @ LIGHT_DIRECTION, 0.0, None)
  glint = np.clip(np.einsum('ij,ij->i', mesh.normals, half), 0.0, None)
  base = {PAINT: paint, GLASS: glass, **COLOURS}
  out = np.zeros((len(parts), 3))
  for part, (ambient, diffuse, strength, sharpness) in FINISH.items():
    mask = parts == part
    k = np.round((ambient + diffuse * facing[mask]) * 64) / 64
    shine = np.round(strength * glint[mask] ** sharpness / 4) * 4
    out[mask] = np.asarray(base[part], dtype=np.float64) * k[:, None] + shine[:, None]
  out[parts == LIGHT] = light
  return np.clip(np.round(out), 0, 255)


def draw_order(mesh: EgoMesh, camera, visible: np.ndarray) -> list:
  distance = np.linalg.norm(mesh.centres - np.asarray(camera, dtype=np.float64), axis=1)
  order = np.lexsort((-distance, mesh.layers))
  return order[visible[order]].tolist()
