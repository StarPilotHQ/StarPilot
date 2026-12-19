"""The 3D view's detected-object layer: render_objectsd's latest frame, kept on the road by ObjectMemory.

Costs one stat() a frame while the detector is off. Any failure turns the layer off for the rest of the view's life
and the render carries on without it.
"""
from __future__ import annotations

import math
import time

from openpilot.starpilot.render_objects.channel import MAX_CAPTURE_AGE_S, Reader
from openpilot.starpilot.render_objects.crossing import CrossTraffic
from openpilot.starpilot.render_objects.display_tracks import DisplayTracks
from openpilot.starpilot.render_objects.lanes import LaneFusion, fit_road
from openpilot.starpilot.render_objects import road_mask
from openpilot.starpilot.render_objects.memory import ObjectMemory, Shown


def _gyro():
  from openpilot.starpilot.ui.birds_eye_map import pose_yaw_rate
  return pose_yaw_rate()


class ObjectLayer:
  def __init__(self, reader=None, gyro=_gyro, clock=time.monotonic):
    self.reader = reader if reader is not None else Reader()
    self.memory = ObjectMemory()
    self.cross_traffic = CrossTraffic()
    self.display = DisplayTracks()
    self.lanes = LaneFusion()
    self.road_mask = road_mask.source()
    self._fuse = True
    self._steady = True
    self._motion = (None, None)
    self.clock = clock
    self._gyro_factory = gyro
    self._gyro = None
    self.shown: list[Shown] = []
    self.failed = False
    self._resuming = False
    self._capture_floor = None
    self.sample = None, 0.
    self.stats = None

  def _yaw_rate(self) -> float | None:
    if self._gyro is None and self._gyro_factory is not None:
      self._gyro, self._gyro_factory = self._gyro_factory(), None
    return self._gyro() if self._gyro is not None else None

  def update(self, v_ego: float | None, active: bool) -> list[Shown]:
    self.sample = None, 0.
    self.stats = None
    if self.failed:
      return []
    try:
      if not active:
        self.cross_traffic.clear()
        self.memory.clear()
        self.display.clear()
        self.lanes.clear()
        self._resuming = True
        self.shown = []
        return self.shown
      # A file left by the previous session may still be inside Reader's age limit.
      if self._resuming:
        self._capture_floor = round(self.clock() * 1e9)
        self._resuming = False
      frame = self.reader.latest()
      self.stats = None if frame is None else frame.stats
      if frame is not None and not frame.shed and self._capture_floor is not None:
        if frame.stamp_ns - round(frame.age_s * 1e9) < self._capture_floor:
          frame = None
      if frame is None and not self.memory.objects and not self.cross_traffic.live:
        self.shown = []
        return self.shown
      now = self.clock()
      yaw = self._yaw_rate()
      self._motion = (v_ego, yaw)
      self.memory.advance(now, v_ego, yaw)
      if frame is not None:
        self.sample = frame, now
        delay = max(0.0, now - frame.stamp_ns * 1e-9) if frame.stamp_ns else 0.0
        if frame.shed or frame.age_s + delay <= MAX_CAPTURE_AGE_S:
          self.memory.observe(now, frame.frame_id, frame.objects, frame.shed, age_s=frame.age_s + delay, delay=delay, yaw_rate=yaw)
      self.shown = self.cross_traffic.update(self.memory.visible(now), frame, now, v_ego, yaw, self.memory.objects)
    except Exception:
      self.failed = True
      self.shown = []
      try:
        from openpilot.common.swaglog import cloudlog
        cloudlog.exception("3D view object layer failed; drawing without it")
        from openpilot.starpilot.ui import view3d_log
        view3d_log.exception("view_error", what="object layer failed; drawing without it")
      except Exception:
        pass
    return self.shown

  def steady(self, poses, track_ids, leads, scene=None, map_lanes=0):
    """The renderer's car poses, held to one steady body per car (see DisplayTracks) and lined up with their lanes
    (see LaneFusion). Falls back to the poses as given."""
    if not self._steady or self.failed:
      return poses
    try:
      proposals = [(alpha, pose, tid) for (alpha, pose), tid in zip(poses, track_ids, strict=True)]
      v_ego, yaw = self._motion
      now = self.clock()
      out = self.display.update(proposals, self.shown, now, v_ego, yaw, leads, self.memory.objects)
      if scene is not None and self._fuse:
        out = self._in_lanes(out, scene, map_lanes, now)
      return [(alpha, pose) for alpha, pose, _ in out]
    except Exception:
      self._steady = False
      try:
        from openpilot.common.swaglog import cloudlog
        cloudlog.exception("3D view car steadying failed; drawing without it")
      except Exception:
        pass
      return poses

  def _in_lanes(self, out, scene, map_lanes, now):
    try:
      ph = self.display._pose[2]
      c, s = math.cos(ph), math.sin(ph)
      info = {o.track_id: o for o in self.shown}
      bodies = []
      for _, (x, y, h), key in out:
        b = self.display.bodies.get(key)
        o = info.get(b.track_id) if b is not None else None
        if b is None or (o is not None and (o.crossing or o.side)):
          continue
        vx, vy = c * b.vx + s * b.vy, -s * b.vx + c * b.vy
        bodies.append((key, x, y, h, (vx, vy) if b.moving else (0., 0.)))
      mask = self.road_mask.latest() if self.road_mask is not None else None
      if not road_mask.fresh(mask, round(now * 1e9)):
        mask = None
      elif self._motion[0]:
        mask = mask._replace(xs=mask.xs - self._motion[0] * (now - mask.stamp_ns / 1e9))
      self.lanes.saw_mask(mask, now)
      lanes = self.lanes.update(bodies, fit_road(scene, map_lanes, mask=mask), now)
      placed = []
      for alpha, (x, y, h), key in out:
        lane = lanes.get(key)
        if lane is not None:
          y, h = self.lanes.place(x, y, h, lane)
        placed.append((alpha, (x, y, h), key))
      return placed
    except Exception:
      self._fuse = False
      try:
        from openpilot.common.swaglog import cloudlog
        cloudlog.exception("3D view lane fusion failed; drawing without it")
      except Exception:
        pass
      return out
