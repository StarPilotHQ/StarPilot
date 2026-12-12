"""The 3D view's detected-object layer: render_objectsd's latest frame, kept on the road by ObjectMemory.

Costs one stat() a frame while the detector is off. Any failure turns the layer off for the rest of the view's life
and the render carries on without it.
"""
from __future__ import annotations

import time

from openpilot.starpilot.render_objects.channel import MAX_CAPTURE_AGE_S, Reader
from openpilot.starpilot.render_objects.memory import ObjectMemory, Shown


def _gyro():
  from openpilot.starpilot.ui.birds_eye_map import pose_yaw_rate
  return pose_yaw_rate()


class ObjectLayer:
  def __init__(self, reader=None, gyro=_gyro, clock=time.monotonic):
    self.reader = reader if reader is not None else Reader()
    self.memory = ObjectMemory()
    self.clock = clock
    self._gyro_factory = gyro
    self._gyro = None
    self.shown: list[Shown] = []
    self.failed = False

  def _yaw_rate(self) -> float | None:
    if self._gyro is None and self._gyro_factory is not None:
      self._gyro, self._gyro_factory = self._gyro_factory(), None
    return self._gyro() if self._gyro is not None else None

  def update(self, v_ego: float | None, active: bool) -> list[Shown]:
    if self.failed:
      return []
    try:
      if not active:
        if self.memory.objects:
          self.memory.clear()
        self.shown = []
        return self.shown
      frame = self.reader.latest()
      if frame is None and not self.memory.objects:
        self.shown = []
        return self.shown
      now = self.clock()
      yaw = self._yaw_rate()
      self.memory.advance(now, v_ego, yaw)
      if frame is not None:
        delay = max(0.0, now - frame.stamp_ns * 1e-9) if frame.stamp_ns else 0.0
        if frame.shed or frame.age_s + delay <= MAX_CAPTURE_AGE_S:
          self.memory.observe(now, frame.frame_id, frame.objects, frame.shed, age_s=frame.age_s + delay, delay=delay, yaw_rate=yaw)
      self.shown = self.memory.visible(now)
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
