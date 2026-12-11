import math

import numpy as np

from openpilot.selfdrive.ui.onroad import birds_eye_math as bem

STEP = 8.0
CATCH = 4.5
MAX_SLOPE = math.tan(math.radians(40.0))
HANDOFF = (30.0, 80.0)
BLEND = 25.0
MAX_SLOPE_GAP = 0.12
SHOULDER = 1.0


def map_centre(segments: np.ndarray, reach: float):
  if not len(segments):
    return None
  p0, p1 = segments[:, 0], segments[:, 1]
  dx, dy = p1[:, 0] - p0[:, 0], p1[:, 1] - p0[:, 1]
  safe = np.where(np.abs(dx) > 1e-6, dx, 1.0)
  slope = dy / safe
  forward = (np.abs(dx) > 1e-6) & (np.abs(slope) < MAX_SLOPE)
  p0, dx, dy, slope = p0[forward], safe[forward], dy[forward], slope[forward]
  xs, ys = [], []
  y, heading = 0.0, 0.0
  for x in np.arange(0.0, reach + STEP, STEP):
    t = (x - p0[:, 0]) / dx
    on = np.flatnonzero((t >= -1e-6) & (t <= 1 + 1e-6))
    if not on.size:
      break
    at = p0[on, 1] + t[on] * dy[on]
    expected = y + heading * STEP if xs else y
    cost = np.abs(at - expected) + 8.0 * np.abs(slope[on] - heading)
    i = int(np.argmin(cost))
    if abs(at[i] - expected) > (CATCH if xs else 12.0):
      break
    y, heading = float(at[i]), float(slope[on][i])
    xs.append(float(x))
    ys.append(y)
  return (np.array(xs), np.array(ys)) if len(xs) >= 3 else None


def handoff(grid: np.ndarray, left: np.ndarray, right: np.ndarray, stds) -> float | None:
  ok = np.isfinite(left) & np.isfinite(right)
  if np.count_nonzero(ok) < 2:
    return None
  end = min(float(grid[ok][-1]), *(bem.std_end(grid, std) for std in stds))
  return min(HANDOFF[1], end - 2.0) if end - 2.0 >= HANDOFF[0] else None


def extension(grid: np.ndarray, centre: np.ndarray, road, at: float):
  xs, ys = road
  if xs[-1] < at + STEP:
    return None
  ok = np.isfinite(centre)
  model = np.interp([at - 20.0, at], grid[ok], centre[ok])
  mapped = np.interp([at - 20.0, at], xs, ys)
  gap = float((model[1] - model[0]) - (mapped[1] - mapped[0])) / 20.0
  if abs(gap) > MAX_SLOPE_GAP:
    return None
  shift = model[1] - mapped[1] + gap * np.clip(grid - at, -20.0, 25.0)
  return np.where(grid <= xs[-1], np.interp(grid, xs, ys) + shift, np.nan)


def blend(grid: np.ndarray, line: np.ndarray, centre: np.ndarray, along: np.ndarray, at: float, amount: float) -> np.ndarray:
  near = (grid >= 8.0) & (grid <= at) & np.isfinite(line) & np.isfinite(centre)
  if not near.any():
    return line
  offset = line - centre
  held = float(np.median(offset[near]))
  followed = along + held
  w = np.clip((grid - (at - BLEND)) / BLEND, 0.0, 1.0) * amount
  w = np.where(np.isfinite(line), w, np.where(grid > at, 1.0 if amount > 0.95 else 0.0, 0.0))
  mixed = np.where((w > 0) & np.isfinite(followed), np.nan_to_num(line) * (1 - w) + np.nan_to_num(followed) * w, line)
  return np.where((grid > at) & ~np.isfinite(followed), np.nan if amount > 0.95 else mixed, mixed)
