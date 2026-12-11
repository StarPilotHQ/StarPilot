"""render_objectsd: the road detector behind the 3D drive render's object layer. Display only.

It reads the road camera a few times a second, runs the detector on the comma's own GPU and writes what it found
through render_objects.channel. Nothing that drives the car reads it. It runs at the lowest CPU priority on the
little cores and the lowest GPU priority, only while the driving model is on the Chestnut, and backs off whenever
the device is hot or the driving or driver monitoring model shows any sign of slowing. Any failure leaves the render without objects and nothing else.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
import time
from collections import deque
from pathlib import Path

import numpy as np

from openpilot.starpilot.render_objects import channel
from openpilot.starpilot.render_objects.detect import INPUT_H, INPUT_W, decode, nv12_input
from openpilot.starpilot.render_objects.geometry import Camera

ROOT = Path(__file__).resolve().parents[3]
ASSETS = ROOT / "starpilot/assets/render_objects"
RECEIPT = ASSETS / "receipt.json"

MIN_INTERVAL_S = 0.5        # at most 2 detections a second
GPU_PRIORITY = 15           # lowest KGSL context priority, so driver monitoring and the warps preempt it
INTERVAL_PER_RUN = 3.0      # and never more than a third of the time busy
CHECK_S = 2.0
SHED_S = 30.0
SHED_LIMIT = 3              # this many sheds inside SHED_WINDOW_S and it stays off for the drive
SHED_WINDOW_S = 600.0
MAX_FRAME_AGE_NS = 250_000_000
MEMORY_LIMIT = 85
CPU_LIMIT = 85
FRAME_DROP_LIMIT = 1.0      # drivingModelData.frameDropPerc, percent
EXEC_BASELINE_SAMPLES = 60
EXEC_WINDOW = 100           # about 5 s of model frames
EXEC_RISE = 1.15
EXEC_RISE_FLOOR_S = 0.002
EXEC_SPIKE_S = 0.015        # one driving model frame this much over its baseline and it stays off for the drive
LOAD_RETRY_S = 60.0
LOAD_ATTEMPTS = 3
LITTLE_CORES = (0, 1, 2)


def _configure_process() -> None:
  from openpilot.common.hardware import PC
  if PC:
    return
  from openpilot.common.realtime import drop_realtime, set_core_affinity
  for configure in (drop_realtime, lambda: set_core_affinity(list(LITTLE_CORES))):
    try:
      configure()
    except OSError:
      pass
  try:
    os.nice(max(0, 19 - os.getpriority(os.PRIO_PROCESS, 0)))
  except (AttributeError, OSError):
    pass


def _pin_threads() -> None:
  try:
    for tid in os.listdir("/proc/self/task"):
      try:
        os.sched_setaffinity(int(tid), LITTLE_CORES)
      except (ProcessLookupError, OSError):
        continue
  except OSError:
    pass


def verified_model() -> Path:
  receipt = json.loads(RECEIPT.read_text())
  path = ASSETS / receipt["artifact"]
  digest = hashlib.sha256(path.read_bytes()).hexdigest()
  if digest != receipt["artifact_sha256"]:
    raise ValueError("render objects artifact does not match its receipt")
  return path


class Runner:
  """The compiled detector on the comma's GPU, through the pinned model runtime's own bundle."""

  def __init__(self, path: Path):
    os.environ["QCOM_PRIORITY"] = str(GPU_PRIORITY)
    from openpilot.starpilot.models.runtime_bridge.bootstrap import LEGACY_REVISION, activate
    from openpilot.starpilot.models.runtime_bridge.runtime import BUNDLE, MANIFEST_SHA256
    activate(BUNDLE, MANIFEST_SHA256, LEGACY_REVISION, "monitoring",
             Path(tempfile.gettempdir()).resolve() / "starpilot-render-objects")
    from tinygrad import Context, Tensor
    from tinygrad_repo.examples.openpilot.helpers import load_pickle
    with Context(DEV="QCOM"):
      artifact = load_pickle(str(path), out_of_band=True)
    (name, (shape, dtype, device)), = artifact["input_specs"].items()
    if tuple(shape) != (1, 3, INPUT_H, INPUT_W) or dtype != "float32":
      raise ValueError("unexpected detector input")
    self.name = name
    self.host = np.zeros(shape, dtype=np.float32)
    self._host_buffer = Tensor(self.host, device="NPY")._buffer()
    self.input = Tensor(self.host, device=device).realize()
    self.outputs = {k: Tensor(np.zeros(s, dtype=d), device=dev).realize() for k, (s, d, dev) in artifact["output_specs"].items()}
    if set(self.outputs) != {"cls", "reg"}:
      raise ValueError("unexpected detector outputs")
    self.run_jit = artifact["run"]

  def __call__(self) -> tuple[np.ndarray, np.ndarray]:
    self.input._buffer().copy_from(self._host_buffer)
    self.run_jit(output_buffers=self.outputs, **{self.name: self.input})
    return self.outputs["cls"].numpy(), self.outputs["reg"].numpy()


class ExecWatch:
  """A model's execution time: a baseline taken before the detector runs, then a rolling mean against it."""

  def __init__(self):
    self.baseline: float | None = None
    self._baseline_samples: list[float] = []
    self.recent: deque[float] = deque(maxlen=EXEC_WINDOW)
    self.peak = 0.0
    self._last_frame = -1

  def sample(self, frame: int, exec_time: float, inferring: bool) -> None:
    if frame == self._last_frame or not math.isfinite(exec_time) or exec_time <= 0:
      return
    self._last_frame = frame
    if self.baseline is None:
      if not inferring:
        self._baseline_samples.append(exec_time)
        if len(self._baseline_samples) >= EXEC_BASELINE_SAMPLES:
          self.baseline = float(np.median(self._baseline_samples))
      return
    self.recent.append(exec_time)
    self.peak = max(self.peak, exec_time)

  def slowed(self) -> bool:
    if self.baseline is None or len(self.recent) < EXEC_WINDOW // 2:
      return False
    return float(np.mean(self.recent)) > max(self.baseline * EXEC_RISE, self.baseline + EXEC_RISE_FLOOR_S)

  def spiked(self) -> bool:
    return self.baseline is not None and self.peak > self.baseline + EXEC_SPIKE_S


class Shedder:
  """Decides, from what the device and the models report, whether the detector should pause."""

  def __init__(self, clock=time.monotonic):
    self.clock = clock
    self.until = 0.0
    self.history: deque[float] = deque()
    self.off_for_drive = False
    self.model = ExecWatch()
    self.dm = ExecWatch()
    self.reason = ""

  @property
  def baseline(self) -> float | None:
    return self.model.baseline

  def model_sample(self, frame: int, exec_time: float, inferring: bool) -> None:
    self.model.sample(frame, exec_time, inferring)

  def dm_sample(self, frame: int, exec_time: float, inferring: bool) -> None:
    self.dm.sample(frame, exec_time, inferring)

  def model_slowed(self) -> bool:
    return self.model.slowed()

  def check(self, device_state, model_data) -> str:
    """A reason to pause now, or ''."""
    if self.model.spiked():
      return "model_spike"
    if device_state is not None:
      if str(device_state.thermalStatus) != "ok":
        return "thermal"
      if device_state.memoryUsagePercent > MEMORY_LIMIT:
        return "memory"
      little = [c for i, c in enumerate(device_state.cpuUsagePercent) if i in LITTLE_CORES]
      if little and sum(little) / len(little) > CPU_LIMIT:
        return "cpu"
    if model_data is not None and model_data.frameDropPerc > FRAME_DROP_LIMIT:
      return "frame_drops"
    if self.model.slowed():
      return "model_slower"
    if self.dm.slowed():
      return "dm_slower"
    return ""

  def paused(self) -> bool:
    return self.off_for_drive or self.clock() < self.until

  def shed(self, reason: str) -> None:
    now = self.clock()
    self.reason = reason
    self.until = now + SHED_S
    self.model.recent.clear()
    self.dm.recent.clear()
    self.model.peak = self.dm.peak = 0.0
    self.history.append(now)
    while self.history and now - self.history[0] > SHED_WINDOW_S:
      self.history.popleft()
    if len(self.history) >= SHED_LIMIT or reason == "model_spike":
      self.off_for_drive = True


def interval(run_s: float) -> float:
  return max(MIN_INTERVAL_S, INTERVAL_PER_RUN * run_s)


def _frame(client):
  buf = client.recv(100)
  if buf is None:
    return None
  w, h, stride, uv_offset = int(client.width), int(client.height), int(client.stride), int(client.uv_offset)
  if w <= 0 or h <= 0 or w % 2 or h % 2 or stride < w or uv_offset < stride * h:
    return None
  raw = np.frombuffer(buf.data, dtype=np.uint8)
  if raw.size < uv_offset + stride * (h // 2):
    return None
  y = raw[:stride * h].reshape(h, stride)[:, :w].copy()
  uv = raw[uv_offset:uv_offset + stride * (h // 2)].reshape(h // 2, stride)[:, :w].copy().reshape(h // 2, w // 2, 2)
  return y, uv, int(client.frame_id), int(client.timestamp_eof)


def allowed(params) -> bool:
  from openpilot.starpilot.ui.render_objects import saved
  return saved(params) and params.get_bool("ChestnutActive")


def main() -> None:
  import openpilot.cereal.messaging as messaging
  from openpilot.cereal.visionipc import VisionStreamType
  from msgq.visionipc import VisionIpcClient
  from openpilot.common.params import Params
  from openpilot.common.swaglog import cloudlog

  _configure_process()
  try:
    import cv2
    cv2.setNumThreads(1)
  except ImportError:
    pass
  params = Params()
  sm = messaging.SubMaster(["deviceState", "drivingModelData", "driverStateV2", "extrinsicsCalibration"])
  shedder = Shedder()
  runner = None
  attempts = 0
  next_load = 0.0
  client = None
  camera = None
  rpy = (0.0, 0.0, 0.0)
  next_check = 0.0
  ok = False
  next_run = 0.0
  shed_note = 0.0
  channel.clear()
  while True:
    now = time.monotonic()
    sm.update(0)
    if sm.updated["extrinsicsCalibration"]:
      calib = list(sm["extrinsicsCalibration"].rpyCalib)
      if len(calib) == 3 and all(math.isfinite(a) for a in calib):
        rpy = tuple(calib)
        camera = None
    if sm.updated["drivingModelData"]:
      data = sm["drivingModelData"]
      shedder.model_sample(sm.recv_frame["drivingModelData"], float(data.modelExecutionTime), runner is not None and ok)
    if sm.updated["driverStateV2"]:
      ds = sm["driverStateV2"]
      shedder.dm_sample(int(ds.frameId), float(ds.modelExecutionTime), runner is not None and ok)
    if now >= next_check:
      next_check = now + CHECK_S
      try:
        ok = allowed(params)
      except Exception:
        ok = False
      if not ok:
        channel.clear()
    if not ok or shedder.off_for_drive:
      time.sleep(0.5)
      continue
    if runner is None:
      if attempts >= LOAD_ATTEMPTS or now < next_load:
        time.sleep(0.5)
        continue
      attempts += 1
      try:
        runner = Runner(verified_model())
        _pin_threads()
        cloudlog.warning("render_objectsd: detector loaded")
      except Exception:
        cloudlog.exception("render_objectsd: detector unavailable")
        runner = None
        next_load = now + LOAD_RETRY_S
        continue
    reason = shedder.check(sm["deviceState"] if sm.seen["deviceState"] else None,
                           sm["drivingModelData"] if sm.seen["drivingModelData"] else None)
    if reason and not shedder.paused():
      shedder.shed(reason)
      cloudlog.warning("render_objectsd: paused (%s)%s", reason, ", off for this drive" if shedder.off_for_drive else "")
    if shedder.paused():
      if now >= shed_note:
        shed_note = now + 1.0
        channel.publish([], stamp_ns=time.monotonic_ns(), frame_id=-1, shed=True)
      time.sleep(0.5)
      continue
    if now < next_run:
      time.sleep(min(0.1, next_run - now))
      continue
    try:
      if client is None:
        client = VisionIpcClient("camerad", VisionStreamType.VISION_STREAM_NARROW_ROAD, True)
      if not client.is_connected() and not client.connect(False):
        client = None
        time.sleep(0.5)
        continue
      got = _frame(client)
      if got is None:
        continue
      y, uv, frame_id, eof_ns = got
      if eof_ns > 0 and time.monotonic_ns() - eof_ns > MAX_FRAME_AGE_NS:
        continue
      if camera is None or (camera.width, camera.height) != (y.shape[1], y.shape[0]):
        camera = Camera(y.shape[1], y.shape[0], rpy)
      t0 = time.monotonic()
      lb = nv12_input(y, uv, runner.host)
      cls, reg = runner()
      boxes = decode(cls, reg, lb, y.shape[0])
      seen = []
      for box in boxes:
        place = camera.place(box)
        if place is not None:
          seen.append(channel.Seen(box.cls, box.score, *place))
      run_s = time.monotonic() - t0
      channel.publish(seen, stamp_ns=time.monotonic_ns(), frame_id=frame_id)
      next_run = now + interval(run_s)
    except Exception:
      cloudlog.exception("render_objectsd: detection failed")
      channel.clear()
      next_run = now + 5.0


if __name__ == "__main__":
  main()
