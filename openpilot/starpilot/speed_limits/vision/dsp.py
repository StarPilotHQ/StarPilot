"""Run the sign detector on the DSP to clear frames; any possible sign is decided by the CPU detector."""

from concurrent.futures import ThreadPoolExecutor
from time import monotonic
import hashlib
import json
import logging

import cv2
import numpy as np

from openpilot.starpilot.vision_dsp import ReplayNet

# Below the .6 STOP threshold, so every STOP box comes from the CPU detector.
CONFIRM_SCORE = 0.5
# Frames to skip the DSP after the CPU saw a possible sign.
CPU_HOLD_FRAMES = 1


class DrivingSignNetworks:
  def __init__(self, directory):
    self.directory = directory
    self.pending = []
    self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sign-dsp")
    self.failed = False

  def close(self):
    for future in self.pending:
      if not future.cancel():
        self.executor.submit(self._retire, future)
    self.pending.clear()

  @staticmethod
  def _retire(future):
    if future.exception() is None:
      future.result().close()

  def disable(self, error):
    self.failed = True
    self.close()
    logging.getLogger(__name__).warning("Sign inference switched to OpenCV: %s", error)

  def _load(self, key, decoder_key):
    started = monotonic()
    assets = self.directory / "signs"
    raw = (assets / "manifest.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != "5964001f70faebd5fbbbb36be5614fddf43f415993bd1316d3b6dbc02cc6cb85":
      raise ValueError("Unexpected driving sign manifest")
    manifest = json.loads(raw)
    cfg = manifest[decoder_key]
    path = assets / cfg["file"]
    if hashlib.sha256(path.read_bytes()).hexdigest() != cfg["digest"]:
      raise ValueError("Unexpected sign decoder digest")
    decoder = cv2.dnn.readNetFromONNX(str(path))
    cfg = manifest[key]
    worker = ReplayNet(self.directory / "vision_runner", assets / cfg["dlc"], cfg["digest"], cfg["image"],
                       cfg["outputs"], decoder=decoder, driving=True)
    logging.getLogger(__name__).info("Sign DSP %s ready in %.0f ms", key, 1000 * (monotonic() - started))
    return worker

  def install(self, core):
    self.close()
    if self.failed:
      return
    cpu = core.net.net.cpu if isinstance(core.net.net, FallbackNet) else core.net.net
    key, decoder_key = ("detector", "decoder") if core.speed_enabled else ("stop_detector", "stop_decoder")
    future = self.executor.submit(self._load, key, decoder_key)
    self.pending.append(future)
    net = FallbackNet(cpu, future, self)
    core.net.net = net
    infer = type(core).infer.__get__(core)

    def confirmed_infer(frame_bgr):
      net.begin_frame(cpu_only=net.hold > 0)
      net.hold = max(net.hold - 1, 0)
      proposal = getattr(core, "latest_detector_proposal", None)
      callback = getattr(core, "_stop_ready_callback", None)
      detection = infer(frame_bgr)
      if detection is not None and net.used_dsp:
        # Repeat speed reads from DSP regions on the CPU.
        core.latest_detector_proposal = proposal
        core._stop_ready_callback = None
        try:
          net.begin_frame(cpu_only=True)
          net.saw_sign = True
          detection = infer(frame_bgr)
        finally:
          core._stop_ready_callback = callback
      if net.saw_sign:
        net.hold = CPU_HOLD_FRAMES
      return detection
    core.infer = confirmed_infer


def _peak(outputs):
  peak = 0.0
  for output in outputs if isinstance(outputs, (list, tuple)) else (outputs,):
    output = np.asarray(output)
    if output.ndim == 3 and output.shape[1] >= 5:
      peak = max(peak, float(output[0, 4].max()))
    elif output.size:
      peak = max(peak, float(output.max()))
  return peak


class FallbackNet:
  def __init__(self, cpu, worker, session):
    self.cpu = cpu
    self.worker = worker
    self.session = session
    self.cpu_only = False
    self.used_dsp = False
    self.saw_sign = False
    self.hold = 0

  def begin_frame(self, cpu_only=False):
    self.cpu_only = cpu_only
    self.used_dsp = False
    self.saw_sign = False

  def setInput(self, blob):
    self.blob = blob

  def forward(self, *outputs):
    if not self.cpu_only and not self.session.failed and self.worker.done():
      try:
        worker = self.worker.result()
        worker.setInput(self.blob)
        result = worker.forward(*outputs)
        peak = _peak(result)
      except Exception as error:
        self.session.disable(error)
      else:
        if peak < CONFIRM_SCORE:
          self.used_dsp = True
          return result
        self.cpu_only = True
    self.cpu.setInput(self.blob)
    result = self.cpu.forward(*outputs)
    self.saw_sign = self.saw_sign or _peak(result) >= CONFIRM_SCORE
    return result
