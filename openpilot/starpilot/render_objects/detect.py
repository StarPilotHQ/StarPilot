"""Road detector pre and post processing: NV12 frame in, labelled boxes in frame pixels out.

The network is the 320x544 RTMDet-tiny road detector. It takes a BGR letterbox (0-255, normalisation inside) and
returns per-anchor class logits and (left, top, right, bottom) distances on strides 8, 16 and 32.
"""
from __future__ import annotations

from functools import lru_cache
from typing import NamedTuple

import numpy as np

try:
  import cv2
except ImportError:  # the numpy path below is slower but gives the same layout
  cv2 = None

from openpilot.starpilot.render_objects.classes import CLASSES, ON_GROUND
INPUT_W, INPUT_H = 544, 320
STRIDES = (8, 16, 32)
PAD = 114
SCORE = 0.35
NMS_IOU = 0.6
SKY_LINE = 0.38  # a vehicle, person or cyclist whose bottom edge is above this share of the frame is a false box
MAX_BOXES = 40


class Box(NamedTuple):
  cls: int
  score: float
  x0: float
  y0: float
  x1: float
  y1: float


class Letterbox(NamedTuple):
  width: int   # resized image inside the 544x320 input, even so the NV12 planes stay aligned
  height: int
  sx: float    # input pixels per frame pixel
  sy: float


def letterbox(frame_w: int, frame_h: int) -> Letterbox:
  s = min(INPUT_W / frame_w, INPUT_H / frame_h)
  w = max(2, min(INPUT_W, int(round(frame_w * s))) // 2 * 2)
  h = max(2, min(INPUT_H, int(round(frame_h * s))) // 2 * 2)
  return Letterbox(w, h, w / frame_w, h / frame_h)


@lru_cache(maxsize=4)
def _nearest(src: int, dst: int) -> np.ndarray:
  return np.minimum(((np.arange(dst) + 0.5) * src / dst).astype(np.int64), src - 1)


def _yuv_to_bgr(y: np.ndarray, uv: np.ndarray) -> np.ndarray:
  yy = y.astype(np.float32) - 16.0
  u = np.repeat(np.repeat(uv[:, :, 0].astype(np.float32) - 128.0, 2, 0), 2, 1)
  v = np.repeat(np.repeat(uv[:, :, 1].astype(np.float32) - 128.0, 2, 0), 2, 1)
  c = 1.164 * yy
  bgr = np.stack((c + 2.018 * u, c - 0.391 * u - 0.813 * v, c + 1.596 * v), axis=-1)
  return np.clip(bgr, 0, 255).astype(np.uint8)


def nv12_input(y: np.ndarray, uv: np.ndarray, out: np.ndarray) -> Letterbox:
  """Fill ``out`` (1, 3, 320, 544) float32 from an NV12 frame: y (H, W) and uv (H/2, W/2, 2) uint8 planes."""
  frame_h, frame_w = y.shape
  lb = letterbox(frame_w, frame_h)
  if cv2 is not None:
    ys = cv2.resize(y, (lb.width, lb.height), interpolation=cv2.INTER_AREA)
    uvs = cv2.resize(uv, (lb.width // 2, lb.height // 2), interpolation=cv2.INTER_AREA)
    bgr = cv2.cvtColorTwoPlane(ys, uvs, cv2.COLOR_YUV2BGR_NV12)
  else:
    ys = y[_nearest(frame_h, lb.height)][:, _nearest(frame_w, lb.width)]
    uvs = uv[_nearest(frame_h // 2, lb.height // 2)][:, _nearest(frame_w // 2, lb.width // 2)]
    bgr = _yuv_to_bgr(ys, uvs)
  out[0, :, lb.height:, :] = PAD
  out[0, :, :lb.height, lb.width:] = PAD
  out[0, :, :lb.height, :lb.width] = bgr.transpose(2, 0, 1)
  return lb


@lru_cache(maxsize=1)
def priors() -> np.ndarray:
  points = []
  for stride in STRIDES:
    ys, xs = np.meshgrid(np.arange(INPUT_H // stride), np.arange(INPUT_W // stride), indexing="ij")
    points.append(np.stack((xs.ravel() * stride, ys.ravel() * stride), 1))
  return np.concatenate(points).astype(np.float32)


def _nms(boxes: np.ndarray, scores: np.ndarray, iou: float) -> list[int]:
  keep, order = [], scores.argsort()[::-1]
  area = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
  while order.size:
    i, rest = order[0], order[1:]
    keep.append(int(i))
    w = np.clip(np.minimum(boxes[i, 2], boxes[rest, 2]) - np.maximum(boxes[i, 0], boxes[rest, 0]), 0, None)
    h = np.clip(np.minimum(boxes[i, 3], boxes[rest, 3]) - np.maximum(boxes[i, 1], boxes[rest, 1]), 0, None)
    inter = w * h
    order = rest[inter / (area[i] + area[rest] - inter + 1e-9) < iou]
  return keep


def decode(cls_logits: np.ndarray, reg: np.ndarray, lb: Letterbox, frame_h: int, score: float = SCORE) -> list[Box]:
  """Boxes in frame pixels from the raw outputs (1, N, 6) logits and (1, N, 4) distances."""
  logits = np.asarray(cls_logits, dtype=np.float32).reshape(-1, len(CLASSES))
  dist = np.asarray(reg, dtype=np.float32).reshape(-1, 4)
  pts = priors()
  if logits.shape[0] != pts.shape[0] or dist.shape[0] != pts.shape[0]:
    raise ValueError("unexpected detector output shape")
  best = logits.argmax(1)
  top = logits[np.arange(len(best)), best]
  keep = np.isfinite(top) & (top >= np.log(score / (1 - score)))
  if not keep.any():
    return []
  classes, scores = best[keep], 1 / (1 + np.exp(-top[keep]))
  p, d = pts[keep], dist[keep]
  boxes = np.concatenate((p - d[:, :2], p + d[:, 2:]), 1)
  boxes[:, (0, 2)] /= lb.sx
  boxes[:, (1, 3)] /= lb.sy
  sky = np.isin(classes, ON_GROUND) & (boxes[:, 3] < SKY_LINE * frame_h)
  valid = ~sky & np.isfinite(boxes).all(1) & (boxes[:, 2] > boxes[:, 0]) & (boxes[:, 3] > boxes[:, 1])
  classes, scores, boxes = classes[valid], scores[valid], boxes[valid]
  out: list[Box] = []
  for c in np.unique(classes):
    idx = np.nonzero(classes == c)[0]
    for i in _nms(boxes[idx], scores[idx], NMS_IOU):
      b = boxes[idx[i]]
      out.append(Box(int(c), float(scores[idx[i]]), float(b[0]), float(b[1]), float(b[2]), float(b[3])))
  out.sort(key=lambda b: -b.score)
  return out[:MAX_BOXES]
