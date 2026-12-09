"""VASM binary ShuffleNet: exact training geometry and DSP-only batch-2 logits."""

from dataclasses import dataclass
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import stat

import numpy as np

from openpilot.starpilot.spot_monitor.dsp import ASSETS, NORMALIZE, DSPWorker
from openpilot.starpilot.spot_monitor.dsp import MEAN as MEAN, STD as STD  # re-exported: the training normalization
from openpilot.starpilot.spot_monitor.policy import Annotation, crop_for_side, polygon_pixels


MODEL_SIZE_BYTES = 3_113_721
MODEL_SHA256 = 'fcbf99ef60017ca6bfff0632638daf815343d0a3148dcc4688f9f91078d848f5'
DEFAULT_MODEL_PATH = ASSETS / 'vasm.dlc'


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


@dataclass(frozen=True)
class _Geometry:
  x: int
  y: int
  width: int
  height: int
  rows: slice
  columns: slice
  mask: np.ndarray
  size: tuple[int, int]
  interpolation: int
  offset: tuple[int, int]


@lru_cache(maxsize=8)
def _geometry(annotation: Annotation, side: str, width: int, height: int, cv2_module) -> _Geometry | None:
  # The polygons only change when the annotation does, so the crop, trim, mask
  # and letterbox are worked out once instead of on every 20 Hz frame.
  crop = crop_for_side(annotation, side, width, height)
  if crop is None:
    return None
  # NV12 requires even-aligned extraction. Trim back to the exact training
  # boundingRect before masking/letterboxing, including odd polygon origins.
  points = np.asarray(polygon_pixels(annotation, side, width, height), dtype=np.int32)
  points[:, 0] = np.clip(points[:, 0], 0, width - 1)
  points[:, 1] = np.clip(points[:, 1], 0, height - 1)
  left, top = (int(v) for v in points.min(axis=0))
  right, bottom = (int(v) + 1 for v in points.max(axis=0))
  w, h = right - left, bottom - top
  if left < crop.x or top < crop.y or right > crop.x + crop.width or bottom > crop.y + crop.height:
    raise ValueError('Invalid VASM RGB crop')
  mask = np.zeros((h, w), dtype=np.uint8)
  cv2_module.fillPoly(mask, [points - (left, top)], 255)
  mask.flags.writeable = False
  scale = min(192 / w, 128 / h)
  nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
  return _Geometry(crop.x, crop.y, crop.width, crop.height, slice(top - crop.y, bottom - crop.y), slice(left - crop.x, right - crop.x),
                   mask, (nw, nh), cv2_module.INTER_AREA if scale < 1 else cv2_module.INTER_LINEAR, ((192 - nw) // 2, (128 - nh) // 2))


def nv12_crop(frame: np.ndarray, *, width: int, height: int, x: int, y: int, w: int, h: int) -> np.ndarray:
  """The crop of a whole NV12 frame (Y rows over UV rows) as one packed NV12 image."""
  if type(frame) is not np.ndarray or frame.dtype != np.uint8 or frame.ndim != 2 or \
     frame.shape[0] != height * 3 // 2 or frame.shape[1] < width:
    raise ValueError('Unsupported NV12 frame')
  return np.vstack((frame[y:y + h, x:x + w], frame[height + y // 2:height + (y + h) // 2, x:x + w]))


def prepare_nv12(frame: np.ndarray, *, width: int, height: int, annotation: Annotation, side: str, cv2_module,
                 out: np.ndarray | None = None) -> np.ndarray:
  geometry = _geometry(annotation, side, width, height, cv2_module)
  if geometry is None:
    raise ValueError('Unconfigured polygon')
  crop = nv12_crop(frame, width=width, height=height, x=geometry.x, y=geometry.y, w=geometry.width, h=geometry.height)
  return prepare_crop(crop, width=width, height=height, annotation=annotation, side=side, cv2_module=cv2_module, out=out)


def prepare_crop(nv12: np.ndarray, *, width: int, height: int, annotation: Annotation, side: str, cv2_module,
                 out: np.ndarray | None = None) -> np.ndarray:
  """One side's normalized float32 model input from its packed NV12 crop (crop_for_side's region, Y rows over UV rows)."""
  image = prepare_image(nv12, width=width, height=height, annotation=annotation, side=side, cv2_module=cv2_module)
  if out is None:
    out = np.empty((128, 192, 3), dtype=np.float32)
  return cv2_module.LUT(image, NORMALIZE, dst=out)


def prepare_image(nv12: np.ndarray, *, width: int, height: int, annotation: Annotation, side: str, cv2_module,
                  out: np.ndarray | None = None) -> np.ndarray:
  """One side's letterboxed uint8 RGB image before normalization, which the DSP runner applies (see DSPWorker)."""
  geometry = _geometry(annotation, side, width, height, cv2_module)
  if geometry is None or type(nv12) is not np.ndarray or nv12.dtype != np.uint8 or \
     nv12.shape != (geometry.height * 3 // 2, geometry.width):
    raise ValueError('Unsupported NV12 crop or unconfigured polygon')
  rgb = cv2_module.cvtColor(nv12, cv2_module.COLOR_YUV2RGB_NV12)[geometry.rows, geometry.columns]
  rgb = cv2_module.bitwise_and(rgb, rgb, mask=geometry.mask)
  if side == 'left':
    rgb = cv2_module.flip(rgb, 1)
  (nw, nh), (ox, oy) = geometry.size, geometry.offset
  if out is None:
    image = np.zeros((128, 192, 3), dtype=np.uint8)
  else:
    image = out
    image.fill(0)
  cv2_module.resize(rgb, (nw, nh), dst=image[oy:oy + nh, ox:ox + nw], interpolation=geometry.interpolation)
  return image


class VASMInference:
  def __init__(self, model_path: Path, *, cv2_module=None, worker_factory=DSPWorker):
    self.model_path, self.cv2, self.worker_factory = model_path, cv2_module, worker_factory
    self.net = None
    self.loaded_sha256: str | None = None
    self.last_error = ''
    self.batch = np.empty((2, 128, 192, 3), dtype=np.uint8)  # images; the worker normalizes them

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
    """Scores from a whole NV12 frame; the runtime hands infer_crops just the crops instead."""
    try:
      crops = {}
      for side in annotation.configured_sides:
        crop = crop_for_side(annotation, side, width, height)
        if crop is None:
          raise ValueError('Unconfigured polygon')
        crops[side] = nv12_crop(frame, width=width, height=height, x=crop.x, y=crop.y, w=crop.width, h=crop.height)
    except ValueError as error:
      if self.net is not None:
        self.close()
        self.last_error = f'VASM DSP inference unavailable: {error}'
      return None
    return self.infer_crops(crops, width=width, height=height, annotation=annotation)

  def infer_crops(self, crops: dict[str, np.ndarray], *, width: int, height: int,
                  annotation: Annotation) -> dict[str, float] | None:
    """Scores from each configured side's packed NV12 crop of a width x height frame (see capture_regions)."""
    if self.net is None:
      return None
    try:
      sides = annotation.configured_sides
      batch = self.batch
      for i, side in enumerate(sides):
        if side not in crops:
          raise ValueError(f'No {side} crop')
        prepare_image(crops[side], width=width, height=height, annotation=annotation, side=side, cv2_module=self.cv2,
                      out=batch[i])
      if len(sides) == 1:
        # A one-sided annotation duplicates its crop; only its real side is published.
        batch[1] = batch[0]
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
