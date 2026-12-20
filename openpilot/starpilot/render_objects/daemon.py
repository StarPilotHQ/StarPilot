"""render_objectsd: the road detector behind the 3D drive render's object layer. Display only.

It reads the road camera a few times a second, runs the detector on the GPU or a configured phone and writes what it found
through render_objects.channel. Nothing that drives the car reads it. It runs at the lowest CPU priority on the
little cores and the lowest GPU priority, only while the driving model is on the Chestnut, and backs off whenever
the device is hot or the driving or driver monitoring model shows any sign of slowing. Any failure leaves the render without objects and nothing else.

The network is split into short pieces. A few run right after driver monitoring finishes each frame, when the
driving model's warp is already done, so the GPU never holds one long detector batch when a driving frame arrives.
"""
from __future__ import annotations

import gc
import hashlib
import json
import math
import os
import tempfile
import threading
import time
from collections import deque
from pathlib import Path

import numpy as np

from openpilot.starpilot.galaxy.phone_offload import read_announce
from openpilot.starpilot.render_objects import channel, road_mask, student
from openpilot.starpilot.render_objects.classes import VEHICLE
from openpilot.starpilot.render_objects.telemetry import Telemetry
from openpilot.starpilot.render_objects.timings import Pipeline, MonitorPairs
from openpilot.starpilot.render_objects.cadence import MonitorCadence
from openpilot.starpilot.render_objects.crossing import silhouettes
from openpilot.starpilot.render_objects.detect import INPUT_H, INPUT_W, decode, nv12_input, observed_lamp, yellow_warning
from openpilot.starpilot.render_objects.geometry import Camera
from openpilot.starpilot.render_objects.phone_link import FRESH_NS, SILENT, PhoneFrame, PhoneLink, _thread_sched

ROOT = Path(__file__).resolve().parents[3]
ASSETS = ROOT / "starpilot/assets/render_objects"
RECEIPT = ASSETS / "receipt.json"
_telemetry = Telemetry()

GPU_PRIORITY = 15           # lowest KGSL context priority, so driver monitoring and the warps preempt it
PIECES_PER_FRAME = 3        # detector pieces run after each driver monitoring frame
GPU_WINDOW_S = 0.012        # and only this soon after it finished, well before the next camera frame
CHECK_S = 2.0
SHED_S = 30.0               # first pause; each further pause inside SHED_WINDOW_S doubles it
SHED_MAX_S = 300.0
SHED_LIMIT = 3              # this many dm_late pauses inside SHED_WINDOW_S and it stays off for the drive
SPIKE_SHED_S = 10.0         # model_spike pauses start shorter and never end the drive
SPIKE_SHED_MAX_S = 60.0
SHED_WINDOW_S = 600.0
MAX_FRAME_AGE_NS = 250_000_000
MEMORY_LIMIT = 85
CPU_LIMIT = 95
CPU_HOLD_S = 10.0           # the detector's own cores must stay over CPU_LIMIT this long
FRAME_DROP_LIMIT = 1.0      # drivingModelData.frameDropPerc, percent
EXEC_BASELINE_SAMPLES = 60
EXEC_WINDOW = 100           # about 5 s of model frames
EXEC_RISE = 1.15
EXEC_RISE_FLOOR_S = 0.002
EXEC_SPIKE_S = 0.015        # a driving model frame this much over its baseline counts as a spike
SPIKE_COUNT = 3             # this many spikes inside SPIKE_FRAMES detecting frames pause it
SPIKE_FRAMES = 200          # about 10 s of model frames
EXEC_HARD_S = 0.030         # one frame this much over its baseline pauses it at once
DM_LATE_S = 0.050           # one driver monitoring frame longer than its 50 ms period misses a camera frame
DM_MEAN_LIMIT_S = 0.030     # driver monitoring mean while detecting, whatever its phase against the driving model
LOAD_RETRY_S = 60.0
LOAD_ATTEMPTS = 3
LITTLE_CORES = (0, 1, 2)
DETECTOR_CORES = (4, 6)
FALLBACK_CORES = (1, 2)
STATS_S = 30.0


def _core_online(core: int) -> bool:
  try:
    return Path(f"/sys/devices/system/cpu/cpu{core}/online").read_text().strip() == "1"
  except OSError:
    return False


def _detector_cores(online=_core_online) -> tuple[int, ...]:
  cores = tuple(c for c in DETECTOR_CORES if online(c))
  return cores or FALLBACK_CORES


def _configure_process() -> str:
  from openpilot.common.hardware import PC
  if PC:
    return "pc"
  from openpilot.common.realtime import drop_realtime
  try:
    drop_realtime()
  except OSError:
    pass
  try:
    os.sched_setscheduler(0, os.SCHED_IDLE, os.sched_param(0))
    policy = "idle"
  except (AttributeError, OSError):
    policy = "nice19"
    try:
      os.nice(max(0, 19 - os.getpriority(os.PRIO_PROCESS, 0)))
    except (AttributeError, OSError):
      policy = "default"
  _pin_threads()
  return policy


_UNPINNED: set[int] = set()


def _phone_priority(on: bool) -> None:
  """While the phone is the source, the main loop only publishes, so it must not starve the sender's lock at SCHED_IDLE."""
  from openpilot.common.hardware import PC
  tid = threading.get_native_id()
  if PC or on == (tid in _UNPINNED):
    return
  try:
    if on:
      os.sched_setscheduler(0, os.SCHED_OTHER, os.sched_param(0))
      os.setpriority(os.PRIO_PROCESS, 0, 10)
      os.sched_setaffinity(0, range(os.sysconf("SC_NPROCESSORS_CONF")))
      _UNPINNED.add(tid)
    else:
      _UNPINNED.discard(tid)
      try:
        os.sched_setscheduler(0, os.SCHED_IDLE, os.sched_param(0))
      except OSError:
        os.setpriority(os.PRIO_PROCESS, 0, 19)
      os.sched_setaffinity(0, _detector_cores())
  except (AttributeError, OSError):
    pass


def _pin_threads(phone: PhoneLink | None = None) -> tuple[int, ...]:
  cores = _detector_cores()
  try:
    for tid in map(int, os.listdir("/proc/self/task")):
      if (phone is not None and tid == phone.sender.native_id) or tid in _UNPINNED:
        continue
      try:
        if os.sched_getaffinity(tid) != set(cores):
          os.sched_setaffinity(tid, cores)
      except (ProcessLookupError, OSError):
        continue
  except OSError:
    pass
  return cores


def _poll_timeout(pending, dm_done: bool, viewing: bool | None, ready: bool) -> int:
  # A monitoring sample can arrive in the same iteration that prepares the camera frame.
  # Poll once without waiting, then recheck all guards and the original timestamp before upload.
  if not viewing or not ready:
    return 20
  return 0 if pending is None or dm_done else 20


def verified_pieces() -> list[tuple[Path, list[str]]]:
  """The detector's pieces in order, each with the names it reads, after checking every file against the receipt."""
  raw = RECEIPT.read_bytes()
  if hashlib.sha256(raw).hexdigest() != "87b2ba5bc413acf831e61f5480ff819a5ae9f6932f0bb53c0f1f9b71b9cfeca3":
    raise ValueError("unrecognized display detector receipt")
  receipt = json.loads(raw)
  _telemetry.set_model(raw)
  pieces = []
  for piece in receipt["pieces"]:
    path = ASSETS / piece["file"]
    if hashlib.sha256(path.read_bytes()).hexdigest() != piece["sha256"]:
      raise ValueError("render objects artifact does not match its receipt")
    pieces.append((path, list(piece["inputs"])))
  if not pieces:
    raise ValueError("render objects receipt lists no pieces")
  return pieces


def _prepare_host(capture):
  """Resolve the launcher's host program without submitting GPU work."""
  from tinygrad.engine import realize
  for node in capture.linear.src:
    call = node.without_after
    if call.op is not realize.Ops.CALL or call.body.op is not realize.Ops.PROGRAM:
      continue
    info = call.arg.aux
    if isinstance(info, realize.HCQInfo) and info.device and info.device[0] == "QCOM":
      host = realize.Device[info.device[0]].host
      realize.get_runtime(host, call.body)


class _SlotExpired(Exception):
  pass


class _Submission:
  deadline_ns = 0

  def check(self):
    if time.monotonic_ns() > self.deadline_ns:
      raise _SlotExpired


def _bind_piece(run, initial, outputs, submission=None):
  """Reuse one validated static argument layout. Never store image bytes or skip a GPU call."""
  from threading import get_ident
  from tinygrad import Tensor
  from tinygrad.engine import jit

  # Unsupported or changed layouts still need a deadline check immediately
  # before handing the piece to the ordinary JIT.
  def checked(*, output_buffers, **inputs):
    submission.check()
    return run(output_buffers=output_buffers, **inputs)

  standard = run if submission is None else checked
  prepare = getattr(jit, "_prepare_jit_inputs", None)
  if (type(run) is not getattr(jit, "_TinyJit", None) or not callable(prepare) or run.cnt < 2
      or run.captured is None or not callable(getattr(jit, "disable_gc", None))):
    return standard

  capture = run.captured
  owner = get_ident()
  # Resolve static metadata at load time, only for buffers already materialized.
  if not jit.JIT or jit.capturing or type(outputs) is not dict or not outputs:
    return standard
  tensors = (*initial.values(), *outputs.values())
  if any(type(t) is not Tensor or not t.uop.is_realized for t in tensors):
    return standard
  args = prepare((), dict(output_buffers=outputs, **initial))
  if args[1] or len(args[0]) != len(tensors):
    return standard
  if args[2] != capture.expected_names or args[3] != capture.expected_input_info:
    raise jit.JitError("detector argument layout changed")
  _ = capture._written_uops
  _prepare_host(capture)
  old_keys = (tuple(initial), tuple(outputs))
  binding = tuple((t, t.uop, t.uop.base) for t in tensors)
  hits = 0

  @jit.disable_gc()
  def invoke(*, output_buffers, **inputs):
    nonlocal hits
    if get_ident() != owner or run.captured is not capture or run.cnt < 2:
      raise RuntimeError("detector GPU binding owner or capture changed")
    if not jit.JIT or jit.capturing or prepare is not jit._prepare_jit_inputs or type(output_buffers) is not dict or not output_buffers:
      return standard(output_buffers=output_buffers, **inputs)
    tensors = (*inputs.values(), *output_buffers.values())
    keys = (tuple(inputs), tuple(output_buffers))
    if not tensors or any(type(t) is not Tensor or not t.uop.is_realized for t in tensors):
      return standard(output_buffers=output_buffers, **inputs)
    if keys != old_keys or not all(t is old and t.uop is u and u.base is base
                                  for t, (old, u, base) in zip(tensors, binding, strict=True)):
      return standard(output_buffers=output_buffers, **inputs)
    if (hits + 1) % 101 == 0 and prepare((), dict(output_buffers=output_buffers, **inputs)) != args:
      raise RuntimeError("detector GPU binding drift")
    buffers, values, names, info = args
    if names != capture.expected_names or info != capture.expected_input_info:
      raise jit.JitError("detector argument layout changed")
    # Argument verification may itself consume the remaining launch budget.
    if submission is not None:
      submission.check()
    hits += 1
    result = capture(buffers, values)
    run.cnt += 1
    return result

  return invoke


def _upload(dest, src, submission=None):
  """Specialize the pinned runtime's synchronized host copy for the packed input only."""
  if (dest.device == 'QCOM' and src.device == 'NPY' and dest.nbytes == src.nbytes == 6 * 192 * 320
      and dest.is_allocated() and src.is_allocated() and dest.get_storage().host is not None
      and src.get_storage().host is not None):
    for buf in (dest, src):
      buf.allocator.dev.synchronize()
    # A buffer fence can consume the rest of the launch window.
    if submission is not None:
      submission.check()
    dest.host[:] = src.host[:]
    return True
  if submission is not None:
    submission.check()
  dest.copy_from(src)
  return False


def _student_encoder():
  from openpilot.starpilot.render_objects.encoder import Encoder
  lib = ROOT / "starpilot/assets/render_encoder/nv12_area.so"
  if hashlib.sha256(lib.read_bytes()).hexdigest() != "9aae817e4841b61fb4c5d3ab7d4eded26617f3c6fc9949ef6ca995fb1c475383":
    raise ValueError("unrecognized camera encoder")
  return Encoder(lib)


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
    self.submission = _Submission()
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
        self.student = tuple(shape) == student.INPUT and dtype == "uint8"
        if not self.student and (tuple(shape) != (1, 3, INPUT_H, INPUT_W) or dtype != "float32"):
          raise ValueError("unexpected detector input")
        self.name = name
        self.host = np.zeros(shape, dtype=dtype)
        self._host_buffer = Tensor(self.host, device="NPY")._buffer()
        self.values[name] = Tensor(self.host, device=device).realize()
      outputs = {k: Tensor(np.zeros(s, dtype=d), device=dev).realize() for k, (s, d, dev) in artifact["output_specs"].items()}
      for k, tensor in outputs.items():
        self.values.setdefault(k, tensor)  # a piece that only passes a value on never replaces where it was made
      self.pieces.append((artifact["run"], names, outputs))
    if self.student:
      if len(pieces) != 5 or set(self.pieces[-1][2]) != {"packed"} or self.name != "images":
        raise ValueError("unexpected student graph")
      shape, dtype, _ = artifact["output_specs"]["packed"]
      if tuple(shape) != student.OUTPUT or dtype != "float32":
        raise ValueError("unexpected student output")
      self.encoder = _student_encoder()
      self.pieces = [(_bind_piece(run, {k: self.values[k] for k in names}, outputs, self.submission), names, outputs) for run, names, outputs in self.pieces]
    elif not {"cls", "reg"} <= set(self.pieces[-1][2]):
      raise ValueError("unexpected detector outputs")
    self.next = len(self.pieces)

  @property
  def busy(self) -> bool:
    return self.next < len(self.pieces)

  def start(self, submission=None) -> None:
    """Upload runner.host as the next detection's input."""
    dest = self.values[self.name]._buffer()
    if submission is not None:
      submission.check()
    if self.student:
      _upload(dest, self._host_buffer, submission)
    else:
      dest.copy_from(self._host_buffer)
    self.next = 0

  def step(self) -> bool:
    """Run the next piece to completion on the GPU. True once the last piece has run."""
    # The JIT suppresses cyclic collection during submission. Keep the same
    # scope through synchronization, then restore it before any next stage.
    enabled = gc.isenabled()
    if enabled:
      gc.disable()
    try:
      run, names, outputs = self.pieces[self.next]
      run(output_buffers=outputs, **{k: self.values[k] for k in names})
      self._device.synchronize()
      self.next += 1
    finally:
      if enabled:
        gc.enable()
    return not self.busy

  def result(self) -> tuple[np.ndarray, np.ndarray | None]:
    if self.student:
      return self.values["packed"].numpy(), None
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

  def __init__(self, baseline: float | None = None, typical=np.mean):
    self.baseline = baseline
    self.typical = typical
    self._baseline_samples: list[float] = []
    self.recent: deque[float] = deque(maxlen=EXEC_WINDOW)
    self.peak = 0.0
    self.spikes: deque[int] = deque()
    self.seen = 0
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
    if not inferring:
      return
    self.recent.append(exec_time)
    self.peak = max(self.peak, exec_time)
    self.seen += 1
    if exec_time > self.baseline + EXEC_SPIKE_S:
      self.spikes.append(self.seen)
    while self.spikes and self.seen - self.spikes[0] >= SPIKE_FRAMES:
      self.spikes.popleft()

  def mean(self) -> float | None:
    return float(np.mean(self.recent)) if self.recent else None

  def slowed(self) -> bool:
    if self.baseline is None or len(self.recent) < EXEC_WINDOW // 2:
      return False
    return float(self.typical(self.recent)) > max(self.baseline * EXEC_RISE, self.baseline + EXEC_RISE_FLOOR_S)

  def spiked(self) -> bool:
    if self.baseline is None:
      return False
    return self.peak > self.baseline + EXEC_HARD_S or len(self.spikes) >= SPIKE_COUNT


def _ms(seconds: float | None) -> float | None:
  return round(seconds * 1000, 1) if seconds is not None else None


class Shedder:
  """Decides, from what the device and the models report, whether the detector should pause."""

  def __init__(self, clock=time.monotonic):
    self.clock = clock
    self.until = 0.0
    self.history: deque[float] = deque()
    self.off_for_drive = False
    self.pause_s = 0.0
    self.model = ExecWatch()
    self.dm = ExecWatch(typical=np.median)
    self.dm_early = ExecWatch(typical=np.median)
    self.dm_all = ExecWatch(baseline=0.0)
    self.reason = ""
    self.cpu_since: float | None = None
    self.idle_spikes: deque[float] = deque()

  @property
  def baseline(self) -> float | None:
    return self.model.baseline

  def ready(self) -> bool:
    return self.model.baseline is not None and (self.dm.baseline is not None or self.dm_early.baseline is not None)

  def model_sample(self, frame: int, exec_time: float, inferring: bool) -> None:
    base = self.model.baseline
    if not inferring and base is not None and frame != self.model._last_frame and exec_time > base + EXEC_SPIKE_S:
      now = self.clock()
      self.idle_spikes.append(now)
      while now - self.idle_spikes[0] > SHED_WINDOW_S:
        self.idle_spikes.popleft()
    self.model.sample(frame, exec_time, inferring)

  def dm_sample(self, frame: int, exec_time: float, inferring: bool, early: bool | None = False) -> None:
    """early: the driving model published within 6.8 ms of this frame starting, which slows it without the detector."""
    self.dm_all.sample(frame, exec_time, inferring)
    if early is not None:
      (self.dm_early if early else self.dm).sample(frame, exec_time, inferring)

  def model_slowed(self) -> bool:
    return self.model.slowed()

  def check(self, device_state, model_data, *, phone=False) -> str:
    """A reason to pause now, or ''. The phone path does not run on the detector cores, so their load cannot pause it."""
    if self.model.spiked():
      return "dm_late" if self.dm_late() else "model_spike"
    if device_state is not None:
      if str(device_state.thermalStatus) != "ok":
        return "thermal"
      if device_state.memoryUsagePercent > MEMORY_LIMIT:
        return "memory"
      own = [c for i, c in enumerate(device_state.cpuUsagePercent) if i in _detector_cores()]
      if own and not phone and sum(own) / len(own) > CPU_LIMIT:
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
    if self.dm.slowed() or self.dm_early.slowed():
      return "dm_slower"
    if self.dm_late():
      return "dm_late"
    return ""

  def dm_late(self) -> bool:
    return self.dm_all.peak > DM_LATE_S or (len(self.dm_all.recent) >= EXEC_WINDOW // 2 and self.dm_all.mean() > DM_MEAN_LIMIT_S)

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
    if self.dm_early.baseline is not None or self.dm_early.recent:
      out.update(dm_early_ms=_ms(self.dm_early.mean()), dm_early_base_ms=_ms(self.dm_early.baseline))
    if self.dm_all.recent:
      out.update(dm_all_ms=_ms(self.dm_all.mean()), dm_all_peak_ms=_ms(self.dm_all.peak),
                 dm_all_over_40=sum(t > 0.040 for t in self.dm_all.recent))
    if self.model.peak:
      out["model_peak_ms"] = _ms(self.model.peak)
    if self.model.spikes:
      out["model_spikes"] = len(self.model.spikes)
    if self.idle_spikes:
      out["model_spikes_detector_off"] = len(self.idle_spikes)
    if device_state is not None:
      little = [c for i, c in enumerate(device_state.cpuUsagePercent) if i in LITTLE_CORES]
      out.update(thermal=str(device_state.thermalStatus), memory_pct=int(device_state.memoryUsagePercent),
                 little_cpu_pct=round(sum(little) / len(little)) if little else None)
      own = [c for i, c in enumerate(device_state.cpuUsagePercent) if i in _detector_cores()]
      if own:
        out["detector_cpu_pct"] = round(sum(own) / len(own))
    if model_data is not None:
      out["frame_drop_pct"] = round(float(model_data.frameDropPerc), 2)
    return out

  def paused(self) -> bool:
    return self.off_for_drive or self.clock() < self.until

  def shed(self, reason: str) -> None:
    now = self.clock()
    self.reason = reason
    for watch in (self.model, self.dm, self.dm_early, self.dm_all):
      watch.recent.clear()
      watch.peak = 0.0
      watch.spikes.clear()
    self.history.append((now, reason))
    while self.history and now - self.history[0][0] > SHED_WINDOW_S:
      self.history.popleft()
    if reason == "model_spike":
      n = sum(r == reason for _, r in self.history)
      self.pause_s = min(SPIKE_SHED_S * 2 ** (n - 1), SPIKE_SHED_MAX_S)
    else:
      self.pause_s = min(SHED_S * 2 ** (sum(r != "model_spike" for _, r in self.history) - 1), SHED_MAX_S)
    self.until = now + self.pause_s
    while self.idle_spikes and now - self.idle_spikes[0] > SHED_WINDOW_S:
      self.idle_spikes.popleft()
    if sum(r == "dm_late" for _, r in self.history) >= SHED_LIMIT:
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
    self.drive_holds = 0
    self.health_holds = {}
    self.upload_holds = 0
    self.phone_frames = 0
    self.phone_boxes = {False: [], True: []}
    self.phone_cars = {wide: dict(frames=0, decoded=0, overlap=0, unplaced=0, placed=0, weak=0, published=0, frames_with_cars=0)
                       for wide in (False, True)}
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
           "phone_frames": self.phone_frames,
           **{f"phone_{'wide' if wide else 'narrow'}_boxes_mean_max": [round(sum(v) / len(v), 2), max(v)] for wide, v in self.phone_boxes.items() if v},
           "paused_s": round(self.paused_s), "objects_max": self.objects_max,
           "objects_mean": round(self.objects / len(runs), 1) if runs else None,
           "age_ms_p50": _ms(ages[len(ages) // 2]) if ages else None, "age_ms_max": _ms(ages[-1]) if ages else None,
           "run_ms_p50": _ms(runs[len(runs) // 2]) if runs else None, "run_ms_max": _ms(runs[-1]) if runs else None}
    for wide, totals in self.phone_cars.items():
      if totals["frames"]:
        out["phone_wide_cars" if wide else "phone_narrow_cars"] = totals
    if self.upload_holds:
      out["upload_expired_slots"] = self.upload_holds
    if self.health_holds:
      out["health_holds"] = self.health_holds
    if self.drive_holds:
      out["drive_unconfirmed_slots"] = self.drive_holds
    if self.pipeline.samples or self.pipeline.deferred or self.pipeline.late_slots or self.pipeline.accepted_slots or self.pipeline.stale_input or self.pipeline.stale_pending or self.pipeline.pickups:
      out.update(self.pipeline.summary())
    self.reset(now)
    return out


class _PhoneOnly:
  """Stands in for the GPU runner when the phone is the only detector, so nothing loads on the comma GPU."""
  student = True
  host = None
  pieces = ()
  next = 0
  busy = False
  backend = "phone"


PHONE_ONLY = _PhoneOnly()


class _PhoneCamera:
  def __init__(self, stream=None):
    from openpilot.cereal.visionipc import VisionStreamType
    self.stream = VisionStreamType.VISION_STREAM_NARROW_ROAD if stream is None else stream
    self.wide = self.stream == VisionStreamType.VISION_STREAM_WIDE_ROAD
    self.client = None
    self.encoder = _student_encoder()
    self.host = np.empty(student.INPUT, np.uint8)

  def read(self):
    if self.client is None or not self.client.is_connected():
      from msgq.visionipc import VisionIpcClient
      if self.wide and self.stream not in VisionIpcClient.available_streams("camerad", block=False):
        return None
      client = VisionIpcClient("camerad", self.stream, True)
      if not client.connect(False):
        if not self.wide:
          time.sleep(.1)
        return None
      if self.wide and (client.width, client.height) != (1344, 760):
        return None
      self.client = client
    got = _frame(self.client, timeout_ms=20, pack=self)
    if got is None or got[-1] is None:
      return None
    width, height, frame_id, eof_ns, _ = got
    frame = PhoneFrame(self.host, width, height, frame_id, eof_ns, self.wide)
    self.host = np.empty(student.INPUT, np.uint8)
    return frame


def _frame(client, *, immediate=False, deadline_ns=0, probe=None, pack=None, timeout_ms=100):
  buf = client.recv(0 if immediate else timeout_ms)
  if buf is None:
    return None
  if immediate and deadline_ns:
    # A queued prior frame can arrive one tick before the new narrow camera packet.
    # Leave at least 7 ms budgeted for copy, encode, health checks and upload.
    now = time.monotonic_ns()
    old = int(client.timestamp_eof)
    if 0 < old < now - 48_000_000 and deadline_ns - now >= 9_000_000:
      old_id = int(client.frame_id)
      before = time.monotonic_ns()
      newer = client.recv(2)
      if probe is not None:
        probe[0] = (time.monotonic_ns() - before) / 1e6
        probe[1] = (int(client.timestamp_eof) - old) / 1e6 if newer is not None else 0.
      if newer is not None:
        if int(client.timestamp_eof) <= old:
          return None
        buf = newer
      elif not client.is_connected() or int(client.frame_id) != old_id or int(client.timestamp_eof) != old:
        return None
  w, h, stride, uv_offset = int(client.width), int(client.height), int(client.stride), int(client.uv_offset)
  if w <= 0 or h <= 0 or w % 2 or h % 2 or stride < w or uv_offset < stride * h:
    return None
  frame_id = int(client.frame_id)
  if int(buf.frame_id) != frame_id:
    return None
  raw = np.frombuffer(buf.data, dtype=np.uint8)
  if raw.size < uv_offset + stride * (h // 2):
    return None
  y = raw[:stride * h].reshape(h, stride)[:, :w]
  uv = raw[uv_offset:uv_offset + stride * (h // 2)].reshape(h // 2, stride)[:, :w].reshape(h // 2, w // 2, 2)
  eof = int(client.timestamp_eof)
  if pack is None:
    y, uv = y.copy(), uv.copy()
    return (y, uv, frame_id, eof) if int(buf.frame_id) == frame_id else None

  # Keep the IPC owner alive through the synchronous native read. Only the
  # runner's private tensor and scalar metadata may survive this call.
  received = time.monotonic()
  age_ns = time.monotonic_ns() - eof
  if eof <= 0 or age_ns <= MAX_FRAME_AGE_NS:
    # Spectra cycles 18 buffers. The writer can touch pixels before it sets
    # the new frame ID, so retain the snapshot path for short or unknown rings.
    if (getattr(client, "num_buffers", 0) or 0) < 18 or stride > 16384 or eof <= 0 or age_ns < 0:
      y, uv = y.copy(), uv.copy()
      if int(buf.frame_id) != frame_id:
        return None
    pack.encoder.encode(y, uv, pack.host)
  else:
    received = None
  if int(buf.frame_id) != frame_id or int(client.frame_id) != frame_id or int(client.timestamp_eof) != eof:
    return None
  return w, h, frame_id, eof, received


def _yaw_rate(sm) -> float | None:
  if not sm.seen["deviceMotion"] or not sm.valid["deviceMotion"]:
    return None
  rate = sm["deviceMotion"].angularVelocityDevice
  return float(rate.z) if rate.valid and math.isfinite(rate.z) else None


def allowed(params) -> bool:
  from openpilot.starpilot.ui.render_objects import saved
  return saved(params) and params.get_bool("ChestnutActive")


def _phone_host(params):
  return (params.get("PhoneOffloadHost") or "").strip() if params.get_bool("PhoneOffload") else ""


def _shed(now, next_note, cloudlog):
  if now < next_note:
    return next_note
  try:
    channel.publish([], stamp_ns=time.monotonic_ns(), frame_id=-1, shed=True, stats=_telemetry.snapshot())
  except Exception:
    cloudlog.exception("render_objectsd: shed publication failed")
  return now + 1.0


def _finish(runner, pending, sm, cls, reg, drive_deadline, *, packed=None, counts=None, cars=None):
  lb, frame_id, frame_h, frame_camera, ego = pending
  ego.advance(time.monotonic(), sm["carState"].vEgo if sm.seen["carState"] else None, _yaw_rate(sm))
  seen = []
  speed = sm["carState"].vEgo if sm.seen["carState"] else None
  rate = _yaw_rate(sm)
  boxes = student.decode(cls, lb, frame_h) if runner.student else decode(cls, reg, lb, frame_h)
  read_lamps = not frame_camera.wide and ego.clock - ego.start < .30 and (not runner.student or student.cv2 is not None)
  if read_lamps:
    pixels = student.Regions(runner.host if packed is None else packed, lb) if runner.student else runner.host
  if counts is not None:
    counts.append(len(boxes))
  placed = 0
  if cars is not None:
    cars["frames"] += 1
  for box in boxes:
    vehicle = cars is not None and box.cls == VEHICLE
    if vehicle:
      cars["decoded"] += 1
    if frame_camera.wide and speed is not None and speed > 15. and frame_camera.passing_fragment(box, boxes):
      continue
    if frame_camera.wide and frame_camera.in_narrow_view(box):
      if vehicle:
        cars["overlap"] += 1
      continue
    if read_lamps and yellow_warning(pixels, lb, box):
      continue
    place, side, hint = frame_camera.locate(box, speed, yaw_rate=rate)
    if vehicle:
      if place is None:
        cars["unplaced"] += 1
      else:
        placed += 1
        cars["weak"] += int(box.score < .55)
    if hint is not None:
      seen.append(channel.Seen(box.cls, box.score, *ego.apply(*hint), hint=True))
    if place is not None:
      lamp = observed_lamp(pixels, lb, box) if read_lamps else 0
      seen.append(channel.Seen(box.cls, box.score, *ego.apply(*place), side=side, lamp=lamp))
  decoded = time.monotonic()
  published = _publish_fresh(seen, ego, frame_id, frame_camera, boxes, speed, drive_deadline=drive_deadline)
  if cars is not None:
    cars["placed"] += placed
    if published:
      cars["published"] += placed
      cars["frames_with_cars"] += int(placed > 0)
  return decoded, published, len(seen)


def _expired_pending(runner, stats, exposure, now):
  if now - exposure <= channel.MAX_CAPTURE_AGE_S:
    return False
  # Each step is synchronous. Discard partial results before accepting another upload.
  runner.next = len(runner.pieces)
  stats.stale += 1
  stats.pipeline.stale_pending += 1
  return True


def _sent_letterbox(width, height):
  scale = min(640 / width, 384 / height)
  w, h = int(round(width * scale)) // 2 * 2, int(round(height * scale)) // 2 * 2
  return student.detect.Letterbox(w, h, w / width, h / height)


def _publish_mask(got, grids, cameras, rpy, wide_from_device):
  """The phone's road mask, projected onto the ground with the geometry of the frame it was made from. Display only."""
  if got is None:
    return
  mask, frame, _ = got
  if not 0 <= time.monotonic_ns() - frame.eof_ns < road_mask.MAX_AGE_NS:
    return
  camera = cameras.get(frame.wide)
  if camera is None or (camera.width, camera.height) != (frame.width, frame.height):
    camera = Camera(frame.width, frame.height, rpy, wide=frame.wide, wide_from_device=wide_from_device)
    cameras[frame.wide] = camera
  grid = grids.get(frame.wide)
  if grid is None or grid[0] is not camera:
    h, w = mask.codes.shape
    grid = camera, road_mask.SentGrid(camera, _sent_letterbox(frame.width, frame.height), w, h)
    grids[frame.wide] = grid
  out = grid[1].mask(mask.codes, frame.eof_ns)
  if out is not None:
    try:
      road_mask.publish(out, frame.wide)
    except OSError:
      pass


def _publish_fresh(seen, ego, frame_id, frame_camera, boxes, speed, *, drive_deadline=None):
  if time.monotonic() - ego.start > channel.MAX_CAPTURE_AGE_S:
    return False
  if frame_camera is not None and frame_camera.wide:
    frame_id |= channel.WIDE_FRAME
    profiles = ()
  else:
    profiles = silhouettes(frame_camera, boxes, speed)
  if time.monotonic() - ego.start > channel.MAX_CAPTURE_AGE_S:
    return False
  if drive_deadline is not None and time.monotonic_ns() > drive_deadline:
    return False
  # Positions are compensated to ego.clock. Preserve that time reference for consumers.
  _telemetry.published(_telemetry.source)
  channel.publish(seen, stamp_ns=int(ego.clock * 1e9), frame_id=frame_id,
                  age_s=max(0., ego.clock - ego.start), profiles=profiles, stats=_telemetry.snapshot(len(seen)))
  return True


def _driving_deadline(sm, now_ns: int) -> int:
  """A display slot also needs recent confirmation that the driving GPU is external."""
  key = "drivingModelData"
  if not sm.seen[key] or not sm.valid[key] or not sm[key].big:
    return 0
  stamp = int(sm.logMonoTime[key])
  if stamp <= 0 or not 0 <= now_ns - stamp < 75_000_000:
    return 0
  return stamp + 74_999_999


def _health_deadline(sm, now_ns: int) -> tuple[int, str]:
  """Only shorten the driving deadline. Neither a late nor a missing report grants GPU time."""
  deadline = _driving_deadline(sm, now_ns)
  if not deadline:
    return 0, "driving"
  # Two nominal periods. The much shorter monitoring launch window still applies.
  for key, limit in (("driverStateV2", 100_000_000), ("deviceState", 1_000_000_000)):
    stamp = int(sm.logMonoTime[key])
    if not sm.seen[key] or not sm.valid[key] or stamp <= 0 or not 0 <= now_ns - stamp < limit:
      return 0, key
    deadline = min(deadline, stamp + limit - 1)
  return deadline, ""


class _FullCollections:
  """Track generation 2 pauses only. No allocation samples or collection policy changes."""
  def __init__(self):
    self.start = None
    self.count = self.peak = 0

  def observe(self, phase, info):
    if info.get("generation") != 2:
      return
    if phase == "start":
      self.start = time.monotonic_ns()
    elif phase == "stop" and self.start is not None:
      self.peak = max(self.peak, time.monotonic_ns() - self.start)
      self.count += 1
      self.start = None

  def take(self):
    count, peak = self.count, self.peak
    self.count = self.peak = 0
    return {"gc_full_count": count, "gc_full_peak_ms": round(peak / 1e6, 1) if count else None}


def main() -> None:
  pauses = _FullCollections()
  callback = pauses.observe
  gc.callbacks.append(callback)
  try:
    _run_detector(pauses)
  finally:
    gc.callbacks.remove(callback)


def _run_detector(pauses) -> None:
  import openpilot.cereal.messaging as messaging
  from openpilot.cereal.visionipc import VisionStreamType
  from msgq.visionipc import VisionIpcClient
  from openpilot.common.params import Params
  from openpilot.common.swaglog import cloudlog
  from openpilot.starpilot.ui import view3d_log

  view3d_log.set_process("render_objectsd")
  view3d_log.write("detector_start", **view3d_log.versions(), detector_target="QCOM", pieces_per_frame=PIECES_PER_FRAME, gpu_window_ms=GPU_WINDOW_S * 1000, gpu_priority=GPU_PRIORITY,
                   shed_s=SHED_S, shed_max_s=SHED_MAX_S, shed_limit=SHED_LIMIT, memory_limit=MEMORY_LIMIT, cpu_limit=CPU_LIMIT, cpu_hold_s=CPU_HOLD_S,
                   frame_drop_limit=FRAME_DROP_LIMIT, exec_rise=EXEC_RISE, exec_spike_ms=EXEC_SPIKE_S * 1000,
                   spike_count=SPIKE_COUNT, spike_frames=SPIKE_FRAMES, exec_hard_ms=EXEC_HARD_S * 1000, spike_shed_s=SPIKE_SHED_S)
  view3d_log.write("detector_placement", policy=_configure_process(), cores=list(_detector_cores()))
  try:
    import cv2
    cv2.setNumThreads(1)
  except ImportError:
    pass
  params = Params()
  phone = None
  sm = messaging.SubMaster(["deviceState", "drivingModelData", "driverStateV2", "extrinsicsCalibration", "carState", "deviceMotion"])
  shedder = Shedder()
  cadence = MonitorCadence()
  pairs = MonitorPairs()
  runner = None
  attempts = 0
  next_load = 0.0
  client = None
  camera = None
  phone_cameras = {}
  rpy = (0.0, 0.0, 0.0)
  wide_from_device = (0.0, 0.0, 0.0)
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
  drive_confirmed = False
  was_paused = False
  last_loop = time.monotonic()
  channel.clear()
  road_mask.clear()
  mask_grids = {}
  while True:
    # Wait for the next monitor sample before selecting a new student input.
    wait_camera = pending is None and runner is not None and runner.student and not dm_done
    sm.update(20 if wait_camera else _poll_timeout(pending, dm_done, viewing, shedder.ready()))
    now = time.monotonic()
    detecting = runner is not None and ok and bool(viewing) and shedder.ready() and not was_paused
    if was_paused:
      stats.paused_s += now - last_loop
    last_loop = now
    if ok and runner is not None and (report := stats.report(now)) is not None:
      report.update(pauses.take())
      if phone is not None:
        report.update(phone.health())
        announced = read_announce()
        report.update(phone_model=announced.get("model"), phone_road_mask=announced.get("roadMask"))
        report.update(phone.window(), phone_main_sched=_thread_sched(threading.get_native_id()))
      report.update(cores=list(_pin_threads(phone)))
      report.update(off_for_drive=shedder.off_for_drive, **shedder.readings(
        sm["deviceState"] if sm.seen["deviceState"] else None, sm["drivingModelData"] if sm.seen["drivingModelData"] else None))
      cloudlog.event("render_objectsd_stats", **report)
      view3d_log.write("detector_stats", **pairs.summary(), **report)
    if sm.updated["extrinsicsCalibration"]:
      extrinsics = sm["extrinsicsCalibration"]
      calib = tuple(extrinsics.rpyCalib)
      if calib != rpy and len(calib) == 3 and all(math.isfinite(a) for a in calib):
        rpy = calib
        camera = None
        phone_cameras.clear()
      wide = tuple(getattr(extrinsics, "wideFromDeviceEuler", ()))
      if wide != wide_from_device and len(wide) == 3 and all(math.isfinite(a) for a in wide):
        wide_from_device = wide
        phone_cameras.pop(True, None)
    if sm.updated["drivingModelData"]:
      data = sm["drivingModelData"]
      shedder.model_sample(sm.recv_frame["drivingModelData"], float(data.modelExecutionTime), detecting)
    if sm.updated["driverStateV2"]:
      ds = sm["driverStateV2"]
      cadence.observe(int(ds.frameId), int(sm.logMonoTime["driverStateV2"]), float(ds.modelExecutionTime))
      pair = pairs.observe(int(ds.frameId), int(sm.logMonoTime["driverStateV2"]),
                           float(ds.modelExecutionTime) if sm.valid["driverStateV2"] else 0.,
                           int(sm.logMonoTime["drivingModelData"]) if sm.valid["drivingModelData"] else 0)
      shedder.dm_sample(int(ds.frameId), float(ds.modelExecutionTime), detecting, pair[0] if pair is not None else None)
      dm_done = True
    if now >= next_check:
      next_check = now + CHECK_S
      try:
        ok = allowed(params)
      except Exception:
        ok = False
      try:
        host = _phone_host(params) if ok else ""
        if phone is not None and phone.host != host:
          phone.close()
          phone = None
        if host and phone is None:
          phone = PhoneLink(host, _PhoneCamera, lambda: _PhoneCamera(VisionStreamType.VISION_STREAM_WIDE_ROAD))
        if phone is not None:
          phone.set_only(not params.get_bool("PhoneOffloadFallback"))
        if runner is None and phone is not None and phone.only:
          runner = PHONE_ONLY
        elif runner is PHONE_ONLY and (phone is None or not phone.only):
          runner = None
      except Exception:
        cloudlog.exception("render_objectsd: phone configuration failed")
        if phone is not None:
          phone.close()
          phone = None
      if not ok:
        channel.clear()
      if ok != was_ok:
        was_ok = ok
        cloudlog.warning("render_objectsd: %s", "allowed" if ok else "off (toggle off or not on the Chestnut model)")
        view3d_log.write("detector_allowed" if ok else "detector_off", chestnut_active=True if ok else None, why="" if ok else "toggle off or not on the Chestnut model")
        stats.reset(now)
    if phone is not None and (not ok or shedder.off_for_drive or not shedder.ready()):
      phone.update(0)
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
    if phone is not None and not active:
      phone.update(0)
    if active != viewing:
      viewing = active
      view3d_log.write("detector_view", **pairs.summary(), active=active, loaded=runner is not None, **shedder.readings(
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
    if runner is None and not active and now >= next_wait_log:
      view3d_log.write("detector_wait", **pairs.summary(), **shedder.readings(device_state, model_data))
      next_wait_log = now + (10.0 if now - stats.started < 60.0 else 60.0)
    phone_source = phone is not None and phone.mode == "phone" and runner is not None and runner.student
    _phone_priority(phone_source)
    reason = shedder.check(device_state, model_data, phone=phone_source) if runner is not None or active else ""
    if reason and not shedder.paused():
      readings = shedder.readings(device_state, model_data)
      shedder.shed(reason)
      _telemetry.why = reason
      paused_info = {"reason": reason, "loaded": runner is not None, "view_active": active, "off_for_drive": shedder.off_for_drive, "pauses_10min": len(shedder.history),
                    "pause_s": shedder.pause_s, **readings}
      cloudlog.warning({"event": "render_objectsd_paused", **paused_info})
      view3d_log.write("detector_paused", **pairs.summary(), **paused_info, **stats.pipeline.summary())
    paused = shedder.paused() and (runner is not None or active)
    if was_paused and not paused:
      cloudlog.warning("render_objectsd: resumed after %s pause", shedder.reason)
      view3d_log.write("detector_resumed", after=shedder.reason)
    was_paused = paused
    if paused:
      if phone is not None:
        phone.update(0)
      pending = None
      if runner is not None:
        runner.next = len(runner.pieces)
      shed_note = _shed(now, shed_note, cloudlog)
      time.sleep(0.5)
      continue
    # Load during the drive even before the view opens, so it is ready when it does.
    if not active and runner is not None:
      dm_done = False
      continue
    drive_deadline, hold = _health_deadline(sm, time.monotonic_ns())
    mode, result = phone.update(drive_deadline, hold=False) if phone is not None and runner is not None and runner.student else (None, None)
    if phone is not None and drive_deadline:
      _publish_mask(phone.take_mask(), mask_grids, phone_cameras, rpy, wide_from_device)
    if not drive_deadline:
      if phone is not None and active:
        shed_note = _shed(now, shed_note, cloudlog)
      elif drive_confirmed:
        channel.clear()
      drive_confirmed = False
      if dm_done:
        if hold == "driving":
          stats.drive_holds += 1
        else:
          stats.health_holds[hold] = stats.health_holds.get(hold, 0) + 1
      pending = None
      dm_done = False
      if runner is not None:
        runner.next = len(runner.pieces)
      else:
        time.sleep(.02)
      continue
    drive_confirmed = True
    if runner is None:
      if attempts >= LOAD_ATTEMPTS or now < next_load:
        if phone is not None and active:
          shed_note = _shed(now, shed_note, cloudlog)
        time.sleep(0.5)
        continue
      attempts += 1
      try:
        load_t0 = time.monotonic()
        view3d_log.write("detector_loading", **pairs.summary(), **shedder.readings(device_state, model_data))
        load_cpu = time.thread_time()
        pieces = verified_pieces()
        verified = time.monotonic()
        runner = Runner(pieces)
        _pin_threads(phone)
        cloudlog.warning("render_objectsd: detector loaded in %.1f s", time.monotonic() - load_t0)
        view3d_log.write("detector_loaded", detector_device=runner.backend, pieces=len(pieces), input_wh=[student.WIDTH, student.HEIGHT] if runner.student else [INPUT_W, INPUT_H],
                         input_layout="nv12_6" if runner.student else "bgr",
                         load_s=round(time.monotonic() - load_t0, 1),
                         verify_ms=_ms(verified - load_t0), thread_cpu_ms=_ms(time.thread_time() - load_cpu))
        pauses.take()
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
      if mode == "phone":
        if pending is not None:
          pending = None
          runner.next = len(runner.pieces)
        dm_done = False
        if result is None:
          if phone.reason == SILENT:
            shed_note = _shed(now, shed_note, cloudlog)
          continue
        frame, head, rtt = result
        deadline = min(drive_deadline, frame.eof_ns + FRESH_NS - 1)
        if time.monotonic_ns() > deadline:
          continue
        phone_camera = phone_cameras.get(frame.wide)
        if phone_camera is None or (phone_camera.width, phone_camera.height) != (frame.width, frame.height):
          phone_camera = Camera(frame.width, frame.height, rpy, wide=frame.wide, wide_from_device=wide_from_device)
          phone_cameras[frame.wide] = phone_camera
        lb = student.detect.Letterbox(640, 362, 640/1344, 362/760)
        packet = (lb, frame.frame_id, frame.height, phone_camera, EgoMotion(frame.eof_ns / 1e9))
        _telemetry.source = "phone"
        _telemetry.phone(dict(phone.health(), phone_rtt_ms=rtt))
        boxes = stats.phone_boxes[frame.wide]
        _, published, _ = _finish(runner, packet, sm, head, None, deadline, packed=frame.packed,
                                  counts=boxes if len(boxes) < 2000 else None, cars=stats.phone_cars[frame.wide])
        if published:
          stats.phone_frames += 1
          shed_note = 0.
        continue
      if pending is None:
        if runner.student:
          if not dm_done:
            continue
          dm_done = False
          if time.monotonic_ns() - sm.logMonoTime["driverStateV2"] > GPU_WINDOW_S * 1e9:
            stats.pipeline.late_slots += 1
            continue
          if not cadence.permits(time.monotonic_ns()):
            stats.pipeline.deferred += 1
            continue
        if client is None:
          client = VisionIpcClient("camerad", VisionStreamType.VISION_STREAM_NARROW_ROAD, True)
        if not client.is_connected() and not client.connect(False):
          client = None
          time.sleep(0.5)
          continue
        limit = min(drive_deadline, cadence.deadline, sm.logMonoTime["driverStateV2"] + int(GPU_WINDOW_S * 1e9)) if runner.student else 0
        probe = [None, 0.] if runner.student else None
        pickup_dm = sm.logMonoTime["driverStateV2"]
        pickup = time.monotonic_ns()
        got = _frame(client, immediate=runner.student, deadline_ns=limit, probe=probe, pack=runner if runner.student else None)
        if probe is not None:
          stats.pipeline.pickup(pickup - pickup_dm, pickup, got, probe)
        if got is None:
          continue
        if runner.student:
          width, height, frame_id, eof_ns, received = got
        else:
          received = time.monotonic()
          y, uv, frame_id, eof_ns = got
          height, width = y.shape
        if received is None or (eof_ns > 0 and time.monotonic_ns() - eof_ns > MAX_FRAME_AGE_NS):
          stats.stale += 1
          stats.pipeline.stale_input += 1
          continue
        if camera is None or (camera.width, camera.height) != (width, height):
          camera = Camera(width, height, rpy)
        if runner.student:
          lb = student.detect.Letterbox(640, 362, 640/1344, 362/760)
        else:
          lb = nv12_input(y, uv, runner.host)
        start = eof_ns / 1e9 if eof_ns > 0 else time.monotonic()
        prepared = time.monotonic()
        upload_s = 0.
        pending = (lb, frame_id, height, camera, EgoMotion(start))
        if runner.student:
          # Force an immediate re-poll of all health signals before the unchanged GPU checks.
          dm_done = True
        continue
      ego = pending[-1]
      if _expired_pending(runner, stats, ego.start, time.monotonic()):
        pending = None
        continue
      ego.advance(time.monotonic(), sm["carState"].vEgo if sm.seen["carState"] else None, _yaw_rate(sm))
      if not dm_done:
        continue
      dm_done = False
      if time.monotonic_ns() - sm.logMonoTime["driverStateV2"] > GPU_WINDOW_S * 1e9:
        stats.pipeline.late_slots += 1
        continue
      if not cadence.permits(time.monotonic_ns()):
        stats.pipeline.deferred += 1
        continue
      starting = not runner.busy
      if starting:
        if time.monotonic_ns() > drive_deadline:
          stats.drive_holds += 1
          continue
        upload_start = time.monotonic()
        runner.submission.deadline_ns = min(drive_deadline, cadence.deadline, sm.logMonoTime["driverStateV2"] + int(GPU_WINDOW_S * 1e9))
        try:
          runner.start(runner.submission)
        except _SlotExpired:
          stats.pipeline.deferred += 1
          stats.upload_holds += 1
          continue
        upload_s = time.monotonic() - upload_start
        gpu_s = 0.0
      first = runner.next
      step_t0 = time.monotonic()
      for _ in range(PIECES_PER_FRAME):
        if time.monotonic_ns() - sm.logMonoTime["driverStateV2"] > GPU_WINDOW_S * 1e9:
          break
        if not cadence.permits(time.monotonic_ns()):
          stats.pipeline.deferred += 1
          break
        runner.submission.deadline_ns = min(drive_deadline, cadence.deadline, sm.logMonoTime["driverStateV2"] + int(GPU_WINDOW_S * 1e9))
        try:
          if runner.step():
            break
        except _SlotExpired:
          stats.pipeline.deferred += 1
          stats.pipeline.submit_expired += 1
          break
      step_end = time.monotonic()
      gpu_s += step_end - step_t0
      if starting:
        dm_at = sm.logMonoTime["driverStateV2"] * 1e-9
        deadline = min(dm_at + GPU_WINDOW_S, cadence.deadline * 1e-9, drive_deadline * 1e-9)
        stats.pipeline.start_slot(ego.start, prepared, dm_at, step_t0, deadline, runner.next - first)
      stats.pipeline.slot(step_end - step_t0, runner.next - first, step_end - sm.logMonoTime["driverStateV2"] * 1e-9)
      if runner.next > first and cadence.deadline:
        stats.pipeline.monitor_gap((cadence.deadline + cadence.RESERVE) * 1e-9 - step_end, first, runner.next)
      if starting and probe is not None:
        stats.pipeline.launch(probe, pickup_dm == sm.logMonoTime["driverStateV2"] and runner.next > first)
      if runner.busy:
        continue
      if _expired_pending(runner, stats, ego.start, step_end):
        pending = None
        continue
      cls, reg = runner.result()
      _telemetry.source = "gpu"
      _telemetry.run_ms = gpu_s * 1000.
      if phone is not None:
        _telemetry.phone(phone.health())
      decoded, published, object_count = _finish(runner, pending, sm, cls, reg, drive_deadline)
      stats.pipeline.result(ego.start, received, prepared, upload_s, gpu_s, step_end, ego.clock, decoded, published)
      stats.run(gpu_s, object_count, max(0., decoded - ego.start))
      if not published:
        stats.stale += 1
      else:
        shed_note = 0.
      pending = None
    except Exception:
      if phone is not None:
        phone.update(0)
      cloudlog.exception("render_objectsd: detection failed")
      view3d_log.exception("detector_error")
      channel.clear()
      pending = None
      runner.next = len(runner.pieces)
      time.sleep(5.0)

if __name__ == "__main__":
  main()
