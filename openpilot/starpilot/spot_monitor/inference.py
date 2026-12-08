"""VASM binary ShuffleNet: exact training geometry and DSP-only batch-2 logits."""

import hashlib
import os
from pathlib import Path
import stat

import numpy as np

from openpilot.starpilot.spot_monitor.dsp import ASSETS, DSPWorker
from openpilot.starpilot.spot_monitor.policy import Annotation, crop_for_side, polygon_pixels


MODEL_SIZE_BYTES = 3_113_721
MODEL_SHA256 = 'fcbf99ef60017ca6bfff0632638daf815343d0a3148dcc4688f9f91078d848f5'
DEFAULT_MODEL_PATH = ASSETS / 'vasm.dlc'
MEAN = np.asarray((0.485, 0.456, 0.406), dtype=np.float32)
STD = np.asarray((0.229, 0.224, 0.225), dtype=np.float32)


def _verified_model_bytes(path: Path) -> bytes:
  fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
  with os.fdopen(fd, 'rb') as source:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_size != MODEL_SIZE_BYTES:
      raise ValueError('Unsupported VASM model size or file type')
    raw = source.read(MODEL_SIZE_BYTES + 1)
    if len(raw) != MODEL_SIZE_BYTES or hashlib.sha256(raw).hexdigest() != MODEL_SHA256:
      raise ValueError('VASM model hash changed')
    return raw


def prepare_nv12(frame: np.ndarray, *, width: int, height: int, annotation: Annotation, side: str, cv2_module) -> np.ndarray:
  crop = crop_for_side(annotation, side, width, height)
  if crop is None or type(frame) is not np.ndarray or frame.dtype != np.uint8 or frame.ndim != 2 or \
     frame.shape[0] != height * 3 // 2 or frame.shape[1] < width:
    raise ValueError('Unsupported NV12 frame or unconfigured polygon')
  x, y, w, h = crop.x, crop.y, crop.width, crop.height
  nv12 = np.vstack((frame[y:y + h, x:x + w], frame[height + y // 2:height + (y + h) // 2, x:x + w]))
  rgb = cv2_module.cvtColor(nv12, cv2_module.COLOR_YUV2RGB_NV12)
  # NV12 requires even-aligned extraction. Trim back to the exact training
  # boundingRect before masking/letterboxing, including odd polygon origins.
  points = np.asarray(polygon_pixels(annotation, side, width, height), dtype=np.int32)
  points[:, 0] = np.clip(points[:, 0], 0, width - 1)
  points[:, 1] = np.clip(points[:, 1], 0, height - 1)
  left, top = points.min(axis=0)
  right, bottom = points.max(axis=0) + 1
  rgb = rgb[top - y:bottom - y, left - x:right - x]
  if rgb.shape != (bottom - top, right - left, 3) or rgb.dtype != np.uint8:
    raise ValueError('Invalid VASM RGB crop')
  mask = np.zeros(rgb.shape[:2], dtype=np.uint8)
  cv2_module.fillPoly(mask, [points - (left, top)], 255)
  rgb = cv2_module.bitwise_and(rgb, rgb, mask=mask)
  if side == 'left':
    rgb = cv2_module.flip(rgb, 1)
  h, w = rgb.shape[:2]
  scale = min(192 / w, 128 / h)
  nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
  resized = cv2_module.resize(rgb, (nw, nh), interpolation=cv2_module.INTER_AREA if scale < 1 else cv2_module.INTER_LINEAR)
  image = np.zeros((128, 192, 3), dtype=np.uint8)
  ox, oy = (192 - nw) // 2, (128 - nh) // 2
  image[oy:oy + nh, ox:ox + nw] = resized
  return np.ascontiguousarray((image.astype(np.float32) / 255 - MEAN) / STD)


class VASMInference:
  def __init__(self, model_path: Path, *, cv2_module=None, worker_factory=DSPWorker):
    self.model_path, self.cv2, self.worker_factory = model_path, cv2_module, worker_factory
    self.net = None
    self.loaded_sha256: str | None = None
    self.last_error = ''

  def close(self) -> None:
    if self.net is not None:
      self.net.close()
    self.net = None
    self.loaded_sha256 = None

  def load(self) -> bool:
    self.close()
    try:
      raw = _verified_model_bytes(self.model_path)
      if self.cv2 is None:
        import cv2
        self.cv2 = cv2
      self.cv2.setNumThreads(1)
      self.net = self.worker_factory(raw)
      self.loaded_sha256 = MODEL_SHA256
      self.last_error = ''
      return True
    except Exception as error:
      self.last_error = f'VASM DSP unavailable: {error}'
      return False

  def infer_nv12(self, frame: np.ndarray, *, width: int, height: int, annotation: Annotation) -> dict[str, float] | None:
    if self.net is None:
      return None
    try:
      sides = annotation.configured_sides
      crops = [prepare_nv12(frame, width=width, height=height, annotation=annotation, side=side, cv2_module=self.cv2) for side in sides]
      # A one-sided annotation duplicates its crop; only its real side is published.
      batch = np.stack(crops if len(crops) == 2 else crops * 2)
      logits = np.asarray(self.net.infer(batch), dtype=np.float32)
      if logits.shape != (2, 2) or not np.isfinite(logits).all():
        raise ValueError('Unexpected binary VASM logits')
      exp = np.exp(logits - logits.max(axis=1, keepdims=True))
      probabilities = exp[:, 1] / exp.sum(axis=1)
      return {side: float(probabilities[i]) for i, side in enumerate(sides)}
    except Exception as error:
      self.close()
      self.last_error = f'VASM DSP inference unavailable: {error}'
      return None
