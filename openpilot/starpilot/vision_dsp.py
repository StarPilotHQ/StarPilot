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


def interleaved_input(image: np.ndarray) -> np.ndarray:
  """Pack a planar detector or digit-reader input in the worker's NHWC byte order."""
  view = image.transpose(0, 2, 3, 1)
  if view.flags.c_contiguous:
    return view
  if image.shape[:2] == (1, 3) and image.flags.c_contiguous and image.dtype == np.float32:
    try:
      import cv2
    except ImportError:
      pass
    else:
      return cv2.merge(image[0])[None]
  return np.ascontiguousarray(view)


class ReplayNet:
  def __init__(self, runner: Path, model: Path, digest: str, image_shape: tuple, outputs: dict, *, decoder=None, driving=False,
               bgr_lut: np.ndarray | None = None, env: dict | None = None):
    with model.open("rb") as stream:
      if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
        raise ValueError(f"Unexpected DLC digest for {model.name}")
    self.image_shape = tuple(image_shape)
    self.bgr_input = bgr_lut is not None
    if bgr_lut is not None and (decoder is not None or self.image_shape != (1, 3, 256, 416) or
                           bgr_lut.shape != (256, 3) or bgr_lut.dtype != np.float32 or not np.isfinite(bgr_lut).all()):
      raise ValueError("Invalid native BGR input configuration")
    self.outputs = outputs
    self.decoder = decoder
    self.input = None
    self.socket, child = socket.socketpair()
    self.process = None
    try:
      command = [runner, model, *outputs]
      if self.bgr_input:
        command.insert(1, "--bgr-lut")
      if driving:
        stage = str(runner.resolve().parent)
        env = dict(os.environ, LD_LIBRARY_PATH=os.pathsep.join(filter(None, (stage, os.getenv("LD_LIBRARY_PATH")))),
                   ADSP_LIBRARY_PATH=f"{stage};/;/dsp/cdsp")
        command.insert(1, "--driving")
      self.process = subprocess.Popen(command, stdin=child.fileno(), stdout=child.fileno(), env=env)
      child.close()
      startup_deadline = monotonic() + 10
      if bgr_lut is not None:
        self._set_remaining_timeout(startup_deadline)
        self.socket.sendall(np.ascontiguousarray(bgr_lut, dtype='<f4'))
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
    if self.bgr_input:
      valid = image.shape == (256, 416, 3) and image.dtype == np.uint8
    else:
      valid = image.shape == self.image_shape and image.dtype == np.float32 and np.isfinite(image).all()
    if not valid:
      raise ValueError("Invalid replay image")
    self.input = image

  def forward(self, requested=None):
    if self.input is None:
      raise ValueError("Missing replay input")
    image, self.input = self.input, None
    try:
      deadline = monotonic() + 1
      self._set_remaining_timeout(deadline)
      self.socket.sendall(np.ascontiguousarray(image) if self.bgr_input else interleaved_input(image))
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
