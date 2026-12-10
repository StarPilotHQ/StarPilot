"""Install the driving DSP networks behind the sign reader's existing CPU decoders."""

from concurrent.futures import ThreadPoolExecutor
from time import monotonic
import hashlib
import json
import logging

import cv2

from openpilot.starpilot.vision_dsp import ReplayNet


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
    if hashlib.sha256(raw).hexdigest() != "2203adc1591ad14fccba11d426bcc1b5badae143ac5f27c4d965558f74173cd4":
      raise ValueError("Unexpected driving sign manifest")
    manifest = json.loads(raw)
    decoder = None
    if decoder_key:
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

    def wrap(cpu, key, decoder_key=None):
      future = self.executor.submit(self._load, key, decoder_key)
      self.pending.append(future)
      return FallbackNet(cpu.cpu if isinstance(cpu, FallbackNet) else cpu, future, self)

    core.net.net = wrap(core.net.net, "detector" if core.speed_enabled else "stop_detector",
                        "decoder" if core.speed_enabled else "stop_decoder")
    if core.speed_enabled:
      core.classifier_net = wrap(core.classifier_net, "classifier")
    identity = wrap(core._stop_face_filter.net, "identity")
    core._stop_face_filter.net = identity
    if core._speed_face_filter is not None:
      core._speed_face_filter.net = identity


class FallbackNet:
  def __init__(self, cpu, worker, session):
    self.cpu = cpu
    self.worker = worker
    self.session = session

  def setInput(self, blob):
    self.blob = blob

  def forward(self, *outputs):
    if not self.session.failed and self.worker.done():
      try:
        worker = self.worker.result()
        worker.setInput(self.blob)
        return worker.forward(*outputs)
      except Exception as error:
        self.session.disable(error)
    self.cpu.setInput(self.blob)
    return self.cpu.forward(*outputs)
