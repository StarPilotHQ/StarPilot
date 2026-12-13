"""render_objectsd: the road detector behind the 3D drive render's object layer. Display only.

It reads the road camera a few times a second, runs the detector on the comma's own GPU and writes what it found
through render_objects.channel. Nothing that drives the car reads it. It runs at the lowest CPU priority on the
little cores and the lowest GPU priority, only while the driving model is on the Chestnut, and backs off whenever
the device is hot or the driving or driver monitoring model shows any sign of slowing. Any failure leaves the render without objects and nothing else.

The network is split into short pieces. A few run right after driver monitoring finishes each frame, when the
driving model's warp is already done, so the GPU never holds one long detector batch when a driving frame arrives.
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
from openpilot.starpilot.render_objects.timings import Pipeline
from openpilot.starpilot.render_objects.crossing import silhouettes
from openpilot.starpilot.render_objects.detect import INPUT_H, INPUT_W, decode, nv12_input, observed_lamp
from openpilot.starpilot.render_objects.geometry import Camera

ROOT = Path(__file__).resolve().parents[3]
ASSETS = ROOT / "starpilot/assets/render_objects"
RECEIPT = ASSETS / "receipt.json"

GPU_PRIORITY = 15           # lowest KGSL context priority, so driver monitoring and the warps preempt it
PIECES_PER_FRAME = 3        # detector pieces run after each driver monitoring frame
GPU_WINDOW_S = 0.012        # and only this soon after it finished, well before the next camera frame
CHECK_S = 2.0
SHED_S = 30.0
SHED_LIMIT = 3              # this many sheds inside SHED_WINDOW_S and it stays off for the drive
SHED_WINDOW_S = 600.0
MAX_FRAME_AGE_NS = 250_000_000
MEMORY_LIMIT = 85
CPU_LIMIT = 95
CPU_HOLD_S = 10.0           # the little cores must stay over CPU_LIMIT this long
FRAME_DROP_LIMIT = 1.0      # drivingModelData.frameDropPerc, percent
EXEC_BASELINE_SAMPLES = 60
EXEC_WINDOW = 100           # about 5 s of model frames
EXEC_RISE = 1.15
EXEC_RISE_FLOOR_S = 0.002
EXEC_SPIKE_S = 0.015        # one driving model frame this much over its baseline and it stays off for the drive
LOAD_RETRY_S = 60.0
LOAD_ATTEMPTS = 3
LITTLE_CORES = (0, 1, 2)
STATS_S = 30.0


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


def verified_pieces() -> list[tuple[Path, list[str]]]:
  """The detector's pieces in order, each with the names it reads, after checking every file against the receipt."""
  receipt = json.loads(RECEIPT.read_text())
  pieces = []
  for piece in receipt["pieces"]:
    path = ASSETS / piece["file"]
    if hashlib.sha256(path.read_bytes()).hexdigest() != piece["sha256"]:
      raise ValueError("render objects artifact does not match its receipt")
    pieces.append((path, list(piece["inputs"])))
  if not pieces:
    raise ValueError("render objects receipt lists no pieces")
  return pieces


class Runner:
  """The compiled detector on the comma's GPU, through the pinned model runtime's own bundle, one piece at a time."""

  def __init__(self, pieces: list[tuple[Path, list[str]]]):
    os.environ["QCOM_PRIORITY"] = str(GPU_PRIORITY)
    from openpilot.starpilot.models.runtime_bridge.bootstrap import LEGACY_REVISION, activate
    from openpilot.starpilot.models.runtime_bridge.runtime import BUNDLE, MANIFEST_SHA256
    activate(BUNDLE, MANIFEST_SHA256, LEGACY_REVISION, "monitoring",
             Path(tempfile.gettempdir()).resolve() / "starpilot-render-objects")
    from tinygrad import Context, Device, Tensor
    from tinygrad_repo.examples.openpilot.helpers import load_pickle
    self._device = Device["QCOM"]
    self.backend = str(getattr(self._device, "device", "QCOM"))
    self.pieces = []
    self.values = {}
    for i, (path, names) in enumerate(pieces):
      with Context(DEV="QCOM"):
        artifact = load_pickle(str(path), out_of_band=True)
      # The device keeps one program buffer per placeholder shape, so pieces of the same shape would share (and
      # overwrite) each other's GPU code. Link each piece now against a buffer of its own.
      self._device.prog_bufs.clear()
      _ = artifact["run"].captured.linear
      specs = artifact["input_specs"]
      if set(specs) != set(names):
        raise ValueError("detector piece inputs differ from the receipt")
      if i == 0:
        (name, (shape, dtype, device)), = specs.items()
        if tuple(shape) != (1, 3, INPUT_H, INPUT_W) or dtype != "float32":
          raise ValueError("unexpected detector input")
        self.name = name
        self.host = np.zeros(shape, dtype=np.float32)
        self._host_buffer = Tensor(self.host, device="NPY")._buffer()
        self.values[name] = Tensor(self.host, device=device).realize()
      outputs = {k: Tensor(np.zeros(s, dtype=d), device=dev).realize() for k, (s, d, dev) in artifact["output_specs"].items()}
      for k, tensor in outputs.items():
        self.values.setdefault(k, tensor)  # a piece that only passes a value on never replaces where it was made
      self.pieces.append((artifact["run"], names, outputs))
    if not {"cls", "reg"} <= set(self.pieces[-1][2]):
      raise ValueError("unexpected detector outputs")
    self.next = len(self.pieces)

  @property
  def busy(self) -> bool:
    return self.next < len(self.pieces)

  def start(self) -> None:
    """Upload runner.host as the next detection's input."""
    self.values[self.name]._buffer().copy_from(self._host_buffer)
    self.next = 0

  def step(self) -> bool:
    """Run the next piece to completion on the GPU. True once the last piece has run."""
    run, names, outputs = self.pieces[self.next]
    run(output_buffers=outputs, **{k: self.values[k] for k in names})
    self._device.synchronize()
    self.next += 1
    return not self.busy

  def result(self) -> tuple[np.ndarray, np.ndarray]:
    return self.values["cls"].numpy(), self.values["reg"].numpy()


class EgoMotion:
  """The car's motion since a camera frame, to bring that frame's objects to where they are now (same steps as
  ObjectMemory.advance: back by the distance driven, then turned by the yaw)."""

  def __init__(self, start: float):
    self.start = start
    self.clock = start
    self.a = np.eye(2)
    self.b = np.zeros(2)

  def advance(self, now: float, v_ego: float | None, yaw_rate: float | None) -> None:
    dt = min(max(now - self.clock, 0.0), 0.5)
    self.clock = now
    v = v_ego if v_ego is not None and math.isfinite(v_ego) else 0.0
    turn = (yaw_rate if yaw_rate is not None and math.isfinite(yaw_rate) else 0.0) * dt
    c, s = math.cos(turn), math.sin(turn)
    r = np.array([[c, s], [-s, c]])
    self.a = r @ self.a
    self.b = r @ (self.b - np.array([v * dt, 0.0]))

  def apply(self, x: float, y: float) -> tuple[float, float]:
    p = self.a @ np.array([x, y]) + self.b
    return float(p[0]), float(p[1])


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

  def mean(self) -> float | None:
    return float(np.mean(self.recent)) if self.recent else None

  def slowed(self) -> bool:
    if self.baseline is None or len(self.recent) < EXEC_WINDOW // 2:
      return False
    return float(np.mean(self.recent)) > max(self.baseline * EXEC_RISE, self.baseline + EXEC_RISE_FLOOR_S)

  def spiked(self) -> bool:
    return self.baseline is not None and self.peak > self.baseline + EXEC_SPIKE_S


def _ms(seconds: float | None) -> float | None:
  return round(seconds * 1000, 1) if seconds is not None else None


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
    self.cpu_since: float | None = None

  @property
  def baseline(self) -> float | None:
    return self.model.baseline

  def ready(self) -> bool:
    return self.model.baseline is not None and self.dm.baseline is not None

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
        if self.cpu_since is None:
          self.cpu_since = self.clock()
        if self.clock() - self.cpu_since >= CPU_HOLD_S:
          return "cpu"
      else:
        self.cpu_since = None
    if model_data is not None and model_data.frameDropPerc > FRAME_DROP_LIMIT:
      return "frame_drops"
    if self.model.slowed():
      return "model_slower"
    if self.dm.slowed():
      return "dm_slower"
    return ""

  def readings(self, device_state, model_data) -> dict:
    """What check() looked at, for the log line that says why it paused."""
    out = {"model_ms": _ms(self.model.mean()), "model_base_ms": _ms(self.model.baseline),
           "dm_ms": _ms(self.dm.mean()), "dm_base_ms": _ms(self.dm.baseline)}
    if self.dm.recent:
      times = sorted(self.dm.recent)
      out.update(dm_samples=len(times), dm_p50_ms=_ms(times[len(times) // 2]), dm_p95_ms=_ms(times[int(0.95 * len(times))]),
                 dm_peak_ms=_ms(self.dm.peak))
      if self.dm.baseline is not None:
        limit = max(self.dm.baseline * EXEC_RISE, self.dm.baseline + EXEC_RISE_FLOOR_S)
        out.update(dm_limit_ms=_ms(limit), dm_over=sum(t > limit for t in times))
    if self.model.peak:
      out["model_peak_ms"] = _ms(self.model.peak)
    if device_state is not None:
      little = [c for i, c in enumerate(device_state.cpuUsagePercent) if i in LITTLE_CORES]
      out.update(thermal=str(device_state.thermalStatus), memory_pct=int(device_state.memoryUsagePercent),
                 little_cpu_pct=round(sum(little) / len(little)) if little else None)
    if model_data is not None:
      out["frame_drop_pct"] = round(float(model_data.frameDropPerc), 2)
    return out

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


class RunStats:
  """Detector runs over the last STATS_S, as one log line."""

  def __init__(self, now: float, interval: float = STATS_S):
    self.interval = interval
    self.reset(now)

  def reset(self, now: float) -> None:
    self.started = now
    self.pipeline = Pipeline()
    self.runs: list[float] = []
    self.ages: list[float] = []
    self.objects = 0
    self.objects_max = 0
    self.stale = 0
    self.paused_s = 0.0

  def run(self, run_s: float, objects: int, age_s: float) -> None:
    self.runs.append(run_s)
    self.ages.append(age_s)
    self.objects += objects
    self.objects_max = max(self.objects_max, objects)

  def report(self, now: float) -> dict | None:
    if now - self.started < self.interval:
      return None
    runs = sorted(self.runs)
    ages = sorted(self.ages)
    out = {"window_s": round(now - self.started), "runs": len(runs), "stale_frames": self.stale,
           "paused_s": round(self.paused_s), "objects_max": self.objects_max,
           "objects_mean": round(self.objects / len(runs), 1) if runs else None,
           "age_ms_p50": _ms(ages[len(ages) // 2]) if ages else None, "age_ms_max": _ms(ages[-1]) if ages else None,
           "run_ms_p50": _ms(runs[len(runs) // 2]) if runs else None, "run_ms_max": _ms(runs[-1]) if runs else None}
    if self.pipeline.samples or self.pipeline.late_slots or self.pipeline.accepted_slots or self.pipeline.stale_input:
      out.update(self.pipeline.summary())
    self.reset(now)
    return out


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


def _yaw_rate(sm) -> float | None:
  if not sm.seen["deviceMotion"] or not sm.valid["deviceMotion"]:
    return None
  rate = sm["deviceMotion"].angularVelocityDevice
  return float(rate.z) if rate.valid and math.isfinite(rate.z) else None


def allowed(params) -> bool:
  from openpilot.starpilot.ui.render_objects import saved
  return saved(params) and params.get_bool("ChestnutActive")


def main() -> None:
  import openpilot.cereal.messaging as messaging
  from openpilot.cereal.visionipc import VisionStreamType
  from msgq.visionipc import VisionIpcClient
  from openpilot.common.params import Params
  from openpilot.common.swaglog import cloudlog
  from openpilot.starpilot.ui import view3d_log

  view3d_log.set_process("render_objectsd")
  view3d_log.write("detector_start", **view3d_log.versions(), detector_target="QCOM", pieces_per_frame=PIECES_PER_FRAME, gpu_window_ms=GPU_WINDOW_S * 1000, gpu_priority=GPU_PRIORITY,
                   shed_s=SHED_S, shed_limit=SHED_LIMIT, memory_limit=MEMORY_LIMIT, cpu_limit=CPU_LIMIT, cpu_hold_s=CPU_HOLD_S,
                   frame_drop_limit=FRAME_DROP_LIMIT, exec_rise=EXEC_RISE, exec_spike_ms=EXEC_SPIKE_S * 1000)
  _configure_process()
  try:
    import cv2
    cv2.setNumThreads(1)
  except ImportError:
    pass
  params = Params()
  sm = messaging.SubMaster(["deviceState", "drivingModelData", "driverStateV2", "extrinsicsCalibration", "carState", "deviceMotion"])
  shedder = Shedder()
  runner = None
  attempts = 0
  next_load = 0.0
  client = None
  camera = None
  rpy = (0.0, 0.0, 0.0)
  next_check = 0.0
  ok = False
  pending = None
  dm_done = False
  gpu_s = 0.0
  shed_note = 0.0
  stats = RunStats(time.monotonic())
  demand = channel.view_demand()
  viewing = None
  next_wait_log = 0.0
  was_ok = None
  was_paused = False
  last_loop = time.monotonic()
  channel.clear()
  while True:
    sm.update(20 if pending is not None or not viewing or not shedder.ready() else 0)
    now = time.monotonic()
    if was_paused:
      stats.paused_s += now - last_loop
    last_loop = now
    if ok and runner is not None and (report := stats.report(now)) is not None:
      report.update(off_for_drive=shedder.off_for_drive, **shedder.readings(
        sm["deviceState"] if sm.seen["deviceState"] else None, sm["drivingModelData"] if sm.seen["drivingModelData"] else None))
      cloudlog.event("render_objectsd_stats", **report)
      view3d_log.write("detector_stats", **report)
    if sm.updated["extrinsicsCalibration"]:
      calib = list(sm["extrinsicsCalibration"].rpyCalib)
      if len(calib) == 3 and all(math.isfinite(a) for a in calib):
        rpy = tuple(calib)
        camera = None
    if sm.updated["drivingModelData"]:
      data = sm["drivingModelData"]
      shedder.model_sample(sm.recv_frame["drivingModelData"], float(data.modelExecutionTime), runner is not None and ok and shedder.ready())
    if sm.updated["driverStateV2"]:
      ds = sm["driverStateV2"]
      shedder.dm_sample(int(ds.frameId), float(ds.modelExecutionTime), runner is not None and ok and shedder.ready())
      dm_done = True
    if now >= next_check:
      next_check = now + CHECK_S
      try:
        ok = allowed(params)
      except Exception:
        ok = False
      if not ok:
        channel.clear()
      if ok != was_ok:
        was_ok = ok
        cloudlog.warning("render_objectsd: %s", "allowed" if ok else "off (toggle off or not on the Chestnut model)")
        view3d_log.write("detector_allowed" if ok else "detector_off", chestnut_active=True if ok else None, why="" if ok else "toggle off or not on the Chestnut model")
        stats.reset(now)
    if not ok or shedder.off_for_drive:
      pending = None
      if runner is not None:
        runner.next = len(runner.pieces)
      time.sleep(0.5)
      continue
    if not shedder.ready():
      dm_done = False
      continue
    # Keep sampling model timing while idle. Never reset a peak or a drive lockout on reconnect.
    active = demand()
    if active != viewing:
      viewing = active
      view3d_log.write("detector_view", active=active, loaded=runner is not None, **shedder.readings(
        sm["deviceState"] if sm.seen["deviceState"] else None, sm["drivingModelData"] if sm.seen["drivingModelData"] else None))
      next_wait_log = now + 10.0
      if not active:
        channel.clear()
        pending = None
        dm_done = False
        if runner is not None:
          runner.next = len(runner.pieces)
    device_state = sm["deviceState"] if sm.seen["deviceState"] else None
    model_data = sm["drivingModelData"] if sm.seen["drivingModelData"] else None
    if runner is None and not active:
      if now >= next_wait_log:
        view3d_log.write("detector_wait", **shedder.readings(device_state, model_data))
        next_wait_log = now + (10.0 if now - stats.started < 60.0 else 60.0)
      continue
    reason = shedder.check(device_state, model_data)
    if reason and not shedder.paused():
      readings = shedder.readings(device_state, model_data)
      shedder.shed(reason)
      paused_info = {"reason": reason, "loaded": runner is not None, "view_active": active, "off_for_drive": shedder.off_for_drive, "pauses_10min": len(shedder.history), **readings}
      cloudlog.warning({"event": "render_objectsd_paused", **paused_info})
      view3d_log.write("detector_paused", **paused_info, **stats.pipeline.summary())
    paused = shedder.paused()
    if was_paused and not paused:
      cloudlog.warning("render_objectsd: resumed after %s pause", shedder.reason)
      view3d_log.write("detector_resumed", after=shedder.reason)
    was_paused = paused
    if paused:
      pending = None
      if runner is not None:
        runner.next = len(runner.pieces)
      if now >= shed_note:
        shed_note = now + 1.0
        channel.publish([], stamp_ns=time.monotonic_ns(), frame_id=-1, shed=True)
      time.sleep(0.5)
      continue
    if not active:
      dm_done = False
      continue
    if runner is None:
      if attempts >= LOAD_ATTEMPTS or now < next_load:
        time.sleep(0.5)
        continue
      attempts += 1
      try:
        load_t0 = time.monotonic()
        view3d_log.write("detector_loading", **shedder.readings(device_state, model_data))
        load_cpu = time.thread_time()
        pieces = verified_pieces()
        verified = time.monotonic()
        runner = Runner(pieces)
        _pin_threads()
        cloudlog.warning("render_objectsd: detector loaded in %.1f s", time.monotonic() - load_t0)
        view3d_log.write("detector_loaded", detector_device=runner.backend, pieces=len(pieces), input_wh=[INPUT_W, INPUT_H],
                         load_s=round(time.monotonic() - load_t0, 1),
                         verify_ms=_ms(verified - load_t0), thread_cpu_ms=_ms(time.thread_time() - load_cpu))
        stats.reset(time.monotonic())
        dm_done = False
        continue
      except Exception:
        cloudlog.exception("render_objectsd: detector unavailable (attempt %d of %d)", attempts, LOAD_ATTEMPTS)
        view3d_log.exception("detector_load_failed", attempt=attempts, of=LOAD_ATTEMPTS)
        runner = None
        next_load = now + LOAD_RETRY_S
        continue
    try:
      if pending is None:
        if client is None:
          client = VisionIpcClient("camerad", VisionStreamType.VISION_STREAM_NARROW_ROAD, True)
        if not client.is_connected() and not client.connect(False):
          client = None
          time.sleep(0.5)
          continue
        got = _frame(client)
        if got is None:
          continue
        received = time.monotonic()
        y, uv, frame_id, eof_ns = got
        if eof_ns > 0 and time.monotonic_ns() - eof_ns > MAX_FRAME_AGE_NS:
          stats.stale += 1
          stats.pipeline.stale_input += 1
          continue
        if camera is None or (camera.width, camera.height) != (y.shape[1], y.shape[0]):
          camera = Camera(y.shape[1], y.shape[0], rpy)
        lb = nv12_input(y, uv, runner.host)
        start = eof_ns / 1e9 if eof_ns > 0 else time.monotonic()
        prepared = time.monotonic()
        upload_s = 0.
        pending = (lb, frame_id, y.shape[0], camera, EgoMotion(start))
        continue
      lb, frame_id, frame_h, frame_camera, ego = pending
      ego.advance(time.monotonic(), sm["carState"].vEgo if sm.seen["carState"] else None, _yaw_rate(sm))
      if not dm_done:
        continue
      dm_done = False
      if time.monotonic_ns() - sm.logMonoTime["driverStateV2"] > GPU_WINDOW_S * 1e9:
        stats.pipeline.late_slots += 1
        continue
      if not runner.busy:
        upload_start = time.monotonic()
        runner.start()
        upload_s = time.monotonic() - upload_start
        gpu_s = 0.0
      first = runner.next
      step_t0 = time.monotonic()
      for _ in range(PIECES_PER_FRAME):
        if time.monotonic_ns() - sm.logMonoTime["driverStateV2"] > GPU_WINDOW_S * 1e9 or runner.step():
          break
      step_end = time.monotonic()
      gpu_s += step_end - step_t0
      stats.pipeline.slot(step_end - step_t0, runner.next - first)
      if runner.busy:
        continue
      cls, reg = runner.result()
      ego.advance(time.monotonic(), sm["carState"].vEgo if sm.seen["carState"] else None, _yaw_rate(sm))
      seen = []
      speed = sm["carState"].vEgo if sm.seen["carState"] else None
      rate = _yaw_rate(sm)
      boxes = decode(cls, reg, lb, frame_h)
      for box in boxes:
        place, side, hint = frame_camera.locate(box, speed, yaw_rate=rate)
        if hint is not None:
          seen.append(channel.Seen(box.cls, box.score, *ego.apply(*hint), hint=True))
        if place is not None:
          lamp = observed_lamp(runner.host, lb, box) if ego.clock - ego.start < .30 else 0
          seen.append(channel.Seen(box.cls, box.score, *ego.apply(*place), side=side, lamp=lamp))
      age_s = max(0.0, ego.clock - ego.start)
      stats.pipeline.result(ego.start, received, prepared, upload_s, gpu_s, step_end, ego.clock, time.monotonic(),
                            age_s <= channel.MAX_CAPTURE_AGE_S)
      stats.run(gpu_s, len(seen), age_s)
      if age_s > channel.MAX_CAPTURE_AGE_S:
        stats.stale += 1
      else:
        channel.publish(seen, stamp_ns=int(ego.clock * 1e9), frame_id=frame_id, age_s=age_s,
                        profiles=silhouettes(frame_camera, boxes, speed))
      pending = None
    except Exception:
      cloudlog.exception("render_objectsd: detection failed")
      view3d_log.exception("detector_error")
      channel.clear()
      pending = None
      runner.next = len(runner.pieces)
      time.sleep(5.0)

if __name__ == "__main__":
  main()
