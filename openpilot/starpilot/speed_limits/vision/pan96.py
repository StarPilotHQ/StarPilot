"""PAN96 preprocessing and dense proposal decoding, contributed by Prabhaav Pillai."""

from __future__ import annotations

import math
from dataclasses import dataclass
import numpy as np

from openpilot.starpilot.speed_limits.vision.model import DetectorProposal, VisionModelCore, require_cv2

DETECTOR_STRIDES = (4, 8, 16, 32)
DETECTOR_INPUT_HW = (256, 416)
IMAGENET_MEAN = (0.485, 0.456, 0.406)
IMAGENET_STD = (0.229, 0.224, 0.225)
BGR_INPUT_LUT = ((np.arange(256, dtype=np.float32)[:, None] / 255.0 - np.asarray(IMAGENET_MEAN, np.float32)) /
                 np.asarray(IMAGENET_STD, np.float32))


@dataclass(frozen=True)
class SignBox:
  class_id: int
  confidence: float
  bbox: tuple[int, int, int, int]


def letterbox_hw(image: np.ndarray, target_hw: tuple[int, int] = DETECTOR_INPUT_HW, color=(114, 114, 114)):
  th, tw = target_hw
  ih, iw = image.shape[:2]
  ratio = min(th / ih, tw / iw)
  rw, rh = (max(int(round(iw * ratio)), 1), max(int(round(ih * ratio)), 1))
  cv2 = require_cv2()
  resized = cv2.resize(image, (rw, rh), interpolation=cv2.INTER_LINEAR)
  pad_w, pad_h = ((tw - rw) / 2.0, (th - rh) / 2.0)
  top, bottom = (int(round(pad_h - 0.1)), int(round(pad_h + 0.1)))
  left, right = (int(round(pad_w - 0.1)), int(round(pad_w + 0.1)))
  bordered = cv2.copyMakeBorder(resized, top, bottom, left, right, cv2.BORDER_CONSTANT, value=color)
  return (bordered, ratio, left, top)


def preprocess_nchw(image_bgr: np.ndarray, target_hw: tuple[int, int]) -> tuple[np.ndarray, float, int, int]:
  bordered, ratio, pad_x, pad_y = letterbox_hw(image_bgr, target_hw)
  cv2 = require_cv2()
  if bordered.dtype == np.uint8 and bordered.ndim == 3 and bordered.shape[2] == 3:
    # The DSP input table already contains the exact float32 normalization for each byte.
    tensor = np.empty((1, 3, *bordered.shape[:2]), dtype=np.float32)
    for channel, plane in enumerate(reversed(cv2.split(bordered))):
      cv2.LUT(plane, BGR_INPUT_LUT[:, channel], dst=tensor[0, channel])
    return tensor, ratio, pad_x, pad_y

  rgb = cv2.cvtColor(bordered, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
  norm = ((rgb - np.asarray(IMAGENET_MEAN, np.float32)) / np.asarray(IMAGENET_STD, np.float32)).transpose(2, 0, 1)[None, ...]
  return (np.ascontiguousarray(norm, dtype=np.float32), ratio, pad_x, pad_y)


def _nms_boxes(boxes: np.ndarray, scores: np.ndarray, iou_thresh: float = 0.45) -> list[int]:
  order = scores.argsort()[::-1]
  keep = []
  while order.size > 0:
    i = int(order[0])
    keep.append(i)
    if order.size == 1:
      break
    xx1 = np.maximum(boxes[i, 0], boxes[order[1:], 0])
    yy1 = np.maximum(boxes[i, 1], boxes[order[1:], 1])
    xx2 = np.minimum(boxes[i, 2], boxes[order[1:], 2])
    yy2 = np.minimum(boxes[i, 3], boxes[order[1:], 3])
    inter = np.maximum(0.0, xx2 - xx1) * np.maximum(0.0, yy2 - yy1)
    area_i = (boxes[i, 2] - boxes[i, 0]) * (boxes[i, 3] - boxes[i, 1])
    area_j = (boxes[order[1:], 2] - boxes[order[1:], 0]) * (boxes[order[1:], 3] - boxes[order[1:], 1])
    order = order[1:][inter / np.maximum(area_i + area_j - inter, 1e-06) <= iou_thresh]
  return keep


def decode_detector_outputs(
  outputs: list[np.ndarray] | tuple[np.ndarray, ...],
  orig_hw: tuple[int, int],
  ratio: float,
  pad_x: int,
  pad_y: int,
  score_thresh: float = 0.15,
  nms_iou: float = 0.45,
  min_box_px: float = 8.0,
  stop_nms_iou: float | None = None,
  cross_class_iou: float | None = None,
  stop_aspect_filter: bool = False,
) -> list[SignBox]:
  orig_h, orig_w = orig_hw
  logit_thresh = math.log(score_thresh / max(1.0 - score_thresh, 1e-06))
  all_boxes, all_scores, all_classes = ([], [], [])
  for lvl_idx, stride in enumerate(DETECTOR_STRIDES):
    cls_map = outputs[2 * lvl_idx][0]
    box_map = outputs[2 * lvl_idx + 1][0]
    # DSP heads arrive as interleaved channels. Skip empty levels before
    # reducing the four class scores separately at every pixel.
    if cls_map.size and cls_map.max(keepdims=True) < logit_thresh:
      continue
    if len(cls_map) == 4:
      peak = np.maximum(np.maximum(cls_map[0], cls_map[1]), np.maximum(cls_map[2], cls_map[3]))
    else:
      peak = cls_map.max(axis=0)
    ys, xs = np.where(peak >= logit_thresh)
    if ys.size == 0:
      continue
    sel_logits = cls_map[:, ys, xs]
    cls_ids = sel_logits.argmax(axis=0)
    best_logits = sel_logits[cls_ids, np.arange(ys.size)]
    scores = 1.0 / (1.0 + np.exp(-np.clip(best_logits, -20.0, 20.0)))
    ltrb = box_map[:, ys, xs]
    x1 = np.clip(((xs + 1.0 - ltrb[0]) * stride - pad_x) / ratio, 0, orig_w - 1)
    y1 = np.clip(((ys + 1.0 - ltrb[1]) * stride - pad_y) / ratio, 0, orig_h - 1)
    x2 = np.clip(((xs + ltrb[2]) * stride - pad_x) / ratio, 1, orig_w)
    y2 = np.clip(((ys + ltrb[3]) * stride - pad_y) / ratio, 1, orig_h)
    valid = (x2 - x1 >= min_box_px) & (y2 - y1 >= min_box_px)
    if np.any(valid):
      all_boxes.append(np.stack([x1[valid], y1[valid], x2[valid], y2[valid]], axis=1))
      all_scores.append(scores[valid])
      all_classes.append(cls_ids[valid])
  if not all_boxes:
    return []
  boxes, scores, classes = (np.concatenate(all_boxes), np.concatenate(all_scores), np.concatenate(all_classes))
  results = []
  for cls_id in np.unique(classes):
    mask = classes == cls_id
    class_boxes, class_scores = boxes[mask], scores[mask]
    for idx in _nms_boxes(class_boxes, class_scores, iou_thresh=stop_nms_iou if cls_id == 3 and stop_nms_iou is not None else nms_iou):
      b = class_boxes[idx]
      if cls_id == 3 and stop_aspect_filter and (not 0.55 <= (b[2] - b[0]) / max(b[3] - b[1], 1e-06) <= 1.55):
        continue
      results.append(SignBox(int(cls_id), float(class_scores[idx]), (int(round(b[0])), int(round(b[1])), int(round(b[2])), int(round(b[3])))))
  results.sort(key=lambda item: item.confidence, reverse=True)
  if cross_class_iou is not None and results:
    arr = np.asarray([r.bbox for r in results], dtype=np.float32)
    keep = _nms_boxes(arr, np.asarray([r.confidence for r in results]), cross_class_iou)
    results = [results[i] for i in keep]
  return results


def crop(image, bbox, pad):
  x1, y1, x2, y2 = bbox
  height, width = image.shape[:2]
  dx, dy = (x2 - x1) * pad, (y2 - y1) * pad
  return image[max(0, int(y1 - dy)) : min(height, int(np.ceil(y2 + dy))), max(0, int(x1 - dx)) : min(width, int(np.ceil(x2 + dx)))]


def verify_proposals(reader, image, proposals):
  if not proposals:
    return None, None

  letterboxed, ratio, px, py = reader._letterbox(image, shape=(256, 256))
  cv2 = require_cv2()
  blob = cv2.dnn.blobFromImage(letterboxed, scalefactor=1 / 255.0, size=(256, 256), swapRB=True)
  face = reader._speed_face_filter
  assert face is not None
  face.begin_frame()
  try:
    face.capture_blob(blob)
    for proposal in proposals:
      x1, y1, x2, y2 = proposal[2]
      if x2 <= x1 or y2 <= y1:
        raise ValueError('Invalid selected DSP proposal')
      actual_box = np.array((x1 * ratio + px, y1 * ratio + py, x2 * ratio + px, y2 * ratio + py), np.float32)
      # The external proposal has real frame coordinates and no dense-anchor ID.
      face.remember_box(proposal, actual_box)
    result = reader._publishable_detection(VisionModelCore._detect_sign_from_detector_classifier(reader, image, proposals=proposals))
    verified = face.last_verified_candidate
    identity = face.last_identity_logit
    if face.last_rejected or not face.last_isolated_face or identity is None or identity < 0.:
      verified = None
    return result, verified
  finally:
    face.end_frame()


def overlap_iou(a, b):
  overlap = max(min(a[2], b[2]) - max(a[0], b[0]), 0) * max(min(a[3], b[3]) - max(a[1], b[1]), 0)
  return overlap / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - overlap) if overlap else 0


def needs_panel_confirmation(image, box):
  patch = crop(image, box, 0.10)
  if min(patch.shape[:2]) < 20:
    return False
  h, w = patch.shape[:2]
  context = crop(image, box, 0.24)
  height, width = context.shape[:2]
  cv2 = require_cv2()
  hsv = cv2.cvtColor(context[: height * 2 // 5], cv2.COLOR_BGR2HSV)
  hue, sat, value = cv2.split(hsv)
  amber = (hue >= 14) & (hue <= 39) & (sat >= 95) & (value >= 55)
  if min(width // 2, height // 3) > 0 and (amber[:, : width // 2].mean() >= 0.18 or amber[:, width // 2 :].mean() >= 0.18):
    return True
  gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
  _, dark = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
  _, _, components, _ = cv2.connectedComponentsWithStats(dark)
  upper = lower = 0
  for _, y, width, height, area in components[1:]:
    if not (0.12 * w <= width <= 0.38 * w and 0.25 * width * height <= area <= 0.85 * width * height):
      continue
    upper += y < 0.20 * h and height >= 0.15 * h and y + height < 0.40 * h
    lower += y >= 0.38 * h and height >= 0.20 * h
  return upper >= 2 and lower >= 2


def frame_boxes(net, image):
  if getattr(net, 'bgr_input', False):
    tensor, ratio, px, py = letterbox_hw(image)
  else:
    tensor, ratio, px, py = preprocess_nchw(image, DETECTOR_INPUT_HW)
  net.setInput(tensor)
  heads = net.forward(list(net.outputs))
  if not all(np.isfinite(head).all() for head in heads):
    raise ValueError('Invalid DSP speed proposal output')
  return decode_detector_outputs(heads, image.shape[:2], ratio, px, py, score_thresh=0.22)


def read(net, reader, image, *, boxes=None):
  if boxes is None:
    boxes = frame_boxes(net, image)
  advisories = [(box.bbox, box.confidence) for box in boxes if box.class_id == 1 and box.confidence >= 0.5]
  candidates = [box for box in boxes if box.class_id == 0 and box.confidence >= 0.25][:4]
  reader.last_pan_candidate_confidence = max((box.confidence for box in candidates), default=0.)
  choices = {}
  unresolved = None
  for box in candidates:
    if any(score > box.confidence and overlap_iou(bbox, box.bbox) >= 0.6 for bbox, score in advisories):
      continue
    patch = crop(image, box.bbox, 0.06)
    readout = reader._classify_speed_limit_from_model(patch) if patch.size else None
    if readout is not None and readout[1] >= 0.98:
      choices[(box.confidence, 0, box.bbox)] = readout
    elif unresolved is None and box.confidence >= .78:
      value=readout[0] if readout is not None and readout[1] >= .76 else None
      unresolved = DetectorProposal(box.confidence, box.class_id, box.bbox, value)

  raw_guess = max(choices.values(), key=lambda readout: readout[1])[0] if choices else None
  result, verified = verify_proposals(reader, image, list(choices))
  seed = DetectorProposal(*verified, choices[verified][0]) if verified is not None and verified in choices else None
  if result is None or result.speed_limit_mph != raw_guess:
    return None, raw_guess, advisories, False, seed or unresolved
  needs_cpu = any(needs_panel_confirmation(image, proposal[2]) for proposal in choices)
  return result, raw_guess, advisories, needs_cpu, seed
