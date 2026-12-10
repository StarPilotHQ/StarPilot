"""OpenCV-style setInput/forward adapter for an offroad SNPE replay worker."""

import hashlib
import math
import os
import socket
import subprocess
from pathlib import Path
from time import monotonic

import numpy as np


BUNDLED_DIRECTORY = Path(__file__).resolve().parents[2] / "starpilot/assets/vision_models"
# V-ASM always runs on the DSP with its own runtime (spot_monitor/dsp.py); only the sign reader is opt-in here.
KEYS = {"SIGNS": "SignReaderOnDSP"}
LABELS = {"SIGNS": "Run Sign Reader on DSP"}
DESCRIPTIONS = {
  "SIGNS": "Runs the sign detector on the comma's DSP to save CPU. Signs it finds are still read on the CPU. Applies next drive.",
}


def registered_features(params=None):
  """Only expose controls understood by the installed native Params library."""
  if params is None:
    from openpilot.common.params import Params
    params = Params()
  keys = set(params.all_keys())
  return tuple(feature for feature, key in KEYS.items() if key.encode() in keys)


def selected(feature, params=None) -> bool:
  if os.getenv(f"STARPILOT_{feature}_DSP") == "1":
    return True
  try:
    if params is None:
      from openpilot.common.params import Params
      params = Params()
    return params.get_bool(KEYS[feature])
  except Exception:
    return False


def driving_directory(feature, params=None):
  if not selected(feature, params):
    return None
  override = os.getenv("STARPILOT_DRIVING_DSP_DIR")
  directory = Path(override) if override else BUNDLED_DIRECTORY
  return directory if directory.is_absolute() else None


class ReplayNet:
  def __init__(self, runner: Path, model: Path, digest: str, image_shape: tuple, outputs: dict, *, decoder=None, driving=False):
    with model.open("rb") as stream:
      if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
        raise ValueError(f"Unexpected DLC digest for {model.name}")
    self.image_shape = tuple(image_shape)
    self.outputs = outputs
    self.decoder = decoder
    self.input = None
    self.socket, child = socket.socketpair()
    self.process = None
    try:
      command = [runner, model, *outputs]
      env = None
      if driving:
        stage = str(runner.resolve().parent)
        env = dict(os.environ, LD_LIBRARY_PATH=os.pathsep.join(filter(None, (stage, os.getenv("LD_LIBRARY_PATH")))),
                   ADSP_LIBRARY_PATH=f"{stage};/;/dsp/cdsp")
        command.insert(1, "--driving")
      self.process = subprocess.Popen(command, stdin=child, stdout=child, env=env)
      child.close()
      startup_deadline = monotonic() + 10
      header = bytearray()
      while len(header) < 512:
        self._set_remaining_timeout(startup_deadline)
        byte = self.socket.recv(1)
        if not byte:
          raise EOFError("DSP worker stopped during startup")
        if byte == b"\n":
          break
        header.extend(byte)
      else:
        raise ValueError("Invalid DSP worker header")
      sizes = [math.prod(self.image_shape), *(math.prod(shape) for shape in outputs.values())]
      if list(map(int, header.split())) != sizes:
        raise ValueError("DSP worker tensor sizes differ from the prepared ONNX graph")
    except BaseException:
      self.close()
      raise
    finally:
      child.close()

  def _set_remaining_timeout(self, deadline):
    remaining = deadline - monotonic()
    if remaining <= 0:
      raise TimeoutError("DSP worker timed out")
    self.socket.settimeout(remaining)

  def close(self):
    self.socket.close()
    if self.process is not None:
      try:
        self.process.wait(timeout=0.25)
      except subprocess.TimeoutExpired:
        self.process.kill()
        self.process.wait()

  def setInput(self, image):
    if image.shape != self.image_shape or image.dtype != np.float32 or not np.isfinite(image).all():
      raise ValueError("Invalid replay image")
    self.input = image

  def forward(self, requested=None):
    if self.input is None:
      raise ValueError("Missing replay input")
    image, self.input = self.input, None
    try:
      deadline = monotonic() + 1
      self._set_remaining_timeout(deadline)
      self.socket.sendall(np.ascontiguousarray(image.transpose(0, 2, 3, 1)))
      result = {}
      for name, shape in self.outputs.items():
        data = np.empty(math.prod(shape), dtype=np.float32)
        remaining = memoryview(data).cast("B")
        while remaining:
          self._set_remaining_timeout(deadline)
          received = self.socket.recv_into(remaining)
          if not received:
            raise EOFError("DSP worker stopped during inference")
          remaining = remaining[received:]
        if len(shape) == 4:
          batch, channels, height, width = shape
          data = data.reshape(batch, height, width, channels).transpose(0, 3, 1, 2)
        else:
          data = data.reshape(shape)
        result[name] = data
      if self.decoder is not None:
        for name, tensor in result.items():
          self.decoder.setInput(tensor, name)
        self.decoder.setInput(image, "images")
        return self.decoder.forward(requested)
      if requested is None:
        return result["output0"]
      return [result["/model.10/linear/Gemm_output_0" if name == "onnx_node!/model.10/linear/Gemm" else name]
              for name in requested]
    except Exception:
      self.close()
      raise
