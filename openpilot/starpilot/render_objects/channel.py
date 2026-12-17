"""The detector's latest objects, handed from render_objectsd to the drive render through one small file in RAM.

It is not a cereal service on purpose: nothing is logged, and no driving process can subscribe to it. A missing,
stale or unreadable file just means no objects.
"""
from __future__ import annotations

import json
import math
import os
import tempfile
import time
from typing import NamedTuple

from openpilot.starpilot.render_objects import telemetry
from openpilot.starpilot.render_objects.classes import CLASSES, TRAFFIC_LIGHT, VEHICLE

from openpilot.starpilot.system.starport.projection_stream_lease import StreamLeaseReader, StreamLeaseWriter

VERSION = 1
MAX_AGE_NS = 1_000_000_000
MAX_CAPTURE_AGE_S = 1.0
MAX_BYTES = 16384
MAX_OBJECTS = 40
WIDE_FRAME = 1 << 32  # VisionIPC frame IDs are uint32 and can coincide across cameras.


def default_path() -> str:
  env = os.environ.get("STARPILOT_RENDER_OBJECTS_PATH")
  if env:
    return env
  root = "/dev/shm" if os.path.isdir("/dev/shm") else tempfile.gettempdir()
  return os.path.join(root, f"starpilot_render_objects{os.environ.get('OPENPILOT_PREFIX', '')}.json")


class Seen(NamedTuple):
  cls: int
  score: float
  x: float
  y: float
  side: bool = False
  hint: bool = False
  lamp: int = 0


class Silhouette(NamedTuple):
  score: float
  x: float
  y: float
  u: float
  v: float
  w: float
  h: float
  edge: int = 0


class Frame(NamedTuple):
  stamp_ns: int
  frame_id: int
  shed: bool
  objects: tuple[Seen, ...]
  age_s: float = 0.0
  profiles: tuple[Silhouette, ...] = ()
  stats: dict | None = None


def publish(objects, *, stamp_ns: int, frame_id: int, shed: bool = False, path: str | None = None, age_s: float = 0.0, profiles=(), stats: dict | None = None) -> None:
  objects = sorted(objects, key=lambda o: o.hint)
  path = path or default_path()
  body = {"v": VERSION, "t": int(stamp_ns), "f": int(frame_id), "shed": bool(shed), "age": round(age_s, 4),
          "side": [i for i, o in enumerate(objects[:MAX_OBJECTS]) if o.side],
          "lamps": [o.lamp for o in objects[:MAX_OBJECTS] if not o.hint],
          "hints": [[round(float(o.score), 3), round(float(o.x), 2), round(float(o.y), 2)] for o in objects[:MAX_OBJECTS] if o.hint],
          "o": [[int(o.cls), round(float(o.score), 3), round(float(o.x), 2), round(float(o.y), 2)] for o in objects[:MAX_OBJECTS] if not o.hint]}
  if profiles:
    body["profiles"] = [[round(float(x), 4) for x in item] for item in profiles[:MAX_OBJECTS]]
  if stats:
    body["stats"] = stats
  tmp = f"{path}.{os.getpid()}.tmp"
  with open(tmp, "w") as f:
    json.dump(body, f, separators=(",", ":"))
  os.replace(tmp, path)


def clear(path: str | None = None) -> None:
  try:
    os.unlink(path or default_path())
  except OSError:
    pass


def _parse(raw: bytes) -> Frame | None:
  try:
    body = json.loads(raw)
    if type(body) is not dict or body.get("v") != VERSION:
      return None
    stamp, frame, shed, items = body["t"], body["f"], body["shed"], body["o"]
    if type(stamp) is not int or type(frame) is not int or type(shed) is not bool or type(items) is not list:
      return None
    objects = []
    lamps = body.get("lamps", [])
    if type(lamps) is not list:
      lamps = []
    indices = body.get("side", [])
    side = {i for i in indices[:MAX_OBJECTS] if type(i) is int} if isinstance(indices, list) else set()
    for i, item in enumerate(items[:MAX_OBJECTS]):
      cls, score, x, y = item
      if type(cls) is not int or not 0 <= cls < len(CLASSES):
        continue
      values = (float(score), float(x), float(y))
      if all(math.isfinite(v) for v in values):
        lamp = lamps[i] if cls in (TRAFFIC_LIGHT, VEHICLE) and i < len(lamps) else 0
        allowed = (1, 2) if cls == TRAFFIC_LIGHT else (3, 4)
        objects.append(Seen(cls, *values, side=i in side, lamp=lamp if type(lamp) is int and lamp in allowed else 0))
    for hint in body.get("hints", [])[:MAX_OBJECTS - len(objects)]:
      score, x, y = map(float, hint)
      if 0.4 <= score <= 1.0 and math.isfinite(x) and math.isfinite(y):
        objects.append(Seen(VEHICLE, score, x, y, hint=True))
    age = body.get("age", 0.0)
    if type(age) not in (float, int) or not 0 <= age <= 1.0:
      return None
    profiles = []
    extra = body.get("profiles")
    if not shed and isinstance(extra, list):
      for entry in extra[:MAX_OBJECTS]:
        if (isinstance(entry, list) and len(entry) in (7, 8) and
            all(type(n) in (int, float) and -65536 < n < 65536 for n in entry)):
          box = Silhouette(*entry)
          if box.edge in (-1, 0, 1) and .4 <= box.score <= 1. and 4. <= box.x <= 45. and abs(box.y) < 32. and 2. < box.h < box.w < 4. * box.h:
            profiles.append(box)
    return Frame(stamp, frame, shed, tuple(objects), age, tuple(profiles), telemetry.clean(body.get("stats")))
  except (ValueError, KeyError, TypeError):
    return None


def view_demand():
  """Both the native and projected views use Reader. Expire automatically if either process stops."""
  return StreamLeaseReader(default_path() + ".view")


class Reader:
  """Cheap to call every frame: the file is parsed only when it changes."""

  def __init__(self, path: str | None = None, clock=time.monotonic_ns):
    self.path = path or default_path()
    self.clock = clock
    self._view = StreamLeaseWriter(self.path + ".view")
    self._key = None
    self._frame: Frame | None = None

  def latest(self) -> Frame | None:
    self._view.touch()
    try:
      info = os.stat(self.path)
    except OSError:
      self._key, self._frame = None, None
      return None
    key = (info.st_mtime_ns, info.st_size, info.st_ino)
    if key != self._key and 0 < info.st_size <= MAX_BYTES:
      try:
        with open(self.path, "rb") as f:
          self._frame = _parse(f.read(MAX_BYTES + 1))
      except OSError:
        self._frame = None
      self._key = key
    frame = self._frame
    if frame is None or not 0 <= self.clock() - frame.stamp_ns <= MAX_AGE_NS:
      return None
    return frame
