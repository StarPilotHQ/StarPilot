"""Head position for road display extensions. Read the current UI frame without subscribing or retaining samples."""
import math
import time
from typing import NamedTuple


class HeadPose(NamedTuple):
  x: float
  y: float
  pitch: float
  yaw: float
  roll: float


def geometry(x, y, pitch, yaw, roll):
  pose = HeadPose(x, y, pitch, yaw, roll)
  if all(type(v) in (float, int) and math.isfinite(v) for v in pose) and max(abs(x), abs(y)) <= 0.5 and max(abs(pitch), abs(yaw), abs(roll)) <= math.pi:
    return pose
  return None


def sample(ui, now_ns):
  from openpilot.starpilot.ui.runtime_snapshot import display_message
  if not ui.started:
    return None
  monitor = display_message(ui.sm, "driverMonitoringState", now_ns, after_frame=ui.started_frame)
  driver = display_message(ui.sm, "driverStateV2", now_ns, after_frame=ui.started_frame)
  if monitor is None or driver is None:
    return None
  try:
    vision = monitor.visionPolicyState
    if not vision.faceDetected or not 0 <= vision.pose.uncertainty < 0.3:
      return None
    face = driver.rightDriverData if monitor.isRHD else driver.leftDriverData
    if not 0.7 < face.faceProb <= 1:
      return None
    x, y = face.facePosition
    pitch, yaw, roll = face.faceOrientation
    return geometry(x, y, pitch, yaw, roll)
  except (AttributeError, TypeError, ValueError, OverflowError):
    return None


def with_head_pose(callback):
  def render(next_call, settings, *args, **kwargs):
    from openpilot.selfdrive.ui.ui_state import ui_state
    next_call.head_pose = sample(ui_state, time.monotonic_ns())
    return callback(next_call, settings, *args, **kwargs)
  return render
