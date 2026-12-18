"""Selective sign acceleration for the qualified comma four runtime."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
import ctypes
import hashlib
import json
import logging
import os
from pathlib import Path
import subprocess

import numpy as np

from openpilot.starpilot.speed_limits.vision import pan96
from openpilot.starpilot.speed_limits.vision.dsp_networks import DigitModel, DigitReader, FaceVerifier, JointDetector, NativeDigitReaders
from openpilot.starpilot.speed_limits.vision.model import (
  CHANGE_SINGLE_READ_MIN_CONFIDENCE,
  DETECTOR_CLASSIFIER_STRONG_RESCUE_MAX_SCORE,
  DETECTOR_CLASSIFIER_STRONG_RESCUE_MIN_PROPOSAL_CONFIDENCE,
  Detection,
  DetectorProposal,
  VisionModelCore,
  _primary_regulatory_panel,
  require_cv2,
)
from openpilot.starpilot.speed_limits.vision.speed_face import SharedSpeedFaceVerifier
from openpilot.starpilot.speed_limits.vision.stop_signs import CapturedSignDetectorOutputs, CapturedStopDetectorOutputs
from openpilot.starpilot.speed_limits.vision.traffic_signs import TrafficSignModelCore
from openpilot.starpilot.vision_dsp import BUNDLED_DIRECTORY, ReplayNet

MANIFEST_SHA256 = TrafficSignModelCore.DSP_MANIFEST_SHA256


def supported(is_metric: bool) -> bool:
  if is_metric or os.environ.get('STARPILOT_SIGNS_DSP') == '0':
    return False
  try:
    return (
      Path('/AGNOS').is_file()
      and Path('/VERSION').read_text().strip() == '20.8.3'
      and Path('/sys/firmware/devicetree/base/model').read_text().strip('\x00') in ('comma tici', 'comma tizi', 'comma mici')
    )
  except OSError:
    return False


def checked_file(path: Path, digest: str) -> Path:
  if path.is_symlink():
    raise ValueError(f'Unexpected symlink for {path.name}')
  with path.open('rb') as stream:
    if hashlib.file_digest(stream, 'sha256').hexdigest() != digest:
      raise ValueError(f'Unexpected digest for {path.name}')
  return path


def release_freed_memory() -> None:
  # glibc keeps freed model buffers mapped until asked to return them.
  try:
    ctypes.CDLL(None).malloc_trim(0)
  except (AttributeError, OSError):
    pass


class DspBound:
  """Run CPU sign logic on DSP networks without loading the OpenCV models they replace."""

  _dsp_reader = None

  def _load_classifier_net(self):
    return self._dsp_reader

  def _classifier_logits_layer(self):
    return 'digit_scores' if self.classifier_net is not None else None

  def _validate_model_abi(self):
    # Each DSP worker checks its tensor layout during its startup handshake.
    pass


class DspSignCore(DspBound, TrafficSignModelCore):
  def __init__(self, joint, reader, face, *, speed_enabled: bool = True):
    self._dsp_joint, self._dsp_reader, self._dsp_face = joint, reader, face
    super().__init__(is_metric=False, speed_enabled=speed_enabled)

  def _load_detector_net(self):
    return (CapturedSignDetectorOutputs if self.speed_enabled else CapturedStopDetectorOutputs)(self._dsp_joint)

  def _load_identity(self):
    return SharedSpeedFaceVerifier(self._dsp_face)

  def set_speed_enabled(self, enabled):
    raise NotImplementedError('DSP sign cores keep the mode they were built with')


class ProjectedDetector(DspBound, VisionModelCore):
  PROPOSAL_LOGIT_CALIBRATION = TrafficSignModelCore.PROPOSAL_LOGIT_CALIBRATION
  PUBLISHED_SCORE_MARGIN = TrafficSignModelCore.PUBLISHED_SCORE_MARGIN

  def __init__(self, detector, reader, face):
    self._dsp_detector, self._dsp_reader = detector, reader
    super().__init__(is_metric=False)
    self._speed_face_filter = SharedSpeedFaceVerifier(face)

  def _load_detector_net(self):
    return self._dsp_detector


class FrameNetworkCache:
  """Reuse outputs only for exact matching inputs during this frame's independent reads."""

  def __init__(self, network):
    self.network = network
    self.results = {}
    self.image = None

  def __getattr__(self, name):
    if name.startswith('__') and name.endswith('__'):
      raise AttributeError(name)
    return getattr(object.__getattribute__(self, 'network'), name)

  def setInput(self, image):
    self.image = image

  def forward(self, requested=None):
    if self.image is None:
      raise ValueError('Missing image for frame network')
    key = self.image.shape, self.image.dtype, self.image.tobytes(), None if requested is None else tuple(requested)
    if key not in self.results:
      self.network.setInput(self.image)
      self.results[key] = self.network.forward(requested)
    return self.results[key]


def _row_center(row):
  # Glyphs are appended in ascending vertical order.
  middle = len(row) // 2
  if len(row) % 2:
    return row[middle][1]
  return (row[middle - 1][1] + row[middle][1]) / 2


class SelectiveSignals:
  def __init__(self, directory: Path = BUNDLED_DIRECTORY):
    self._workers: list[ReplayNet | NativeDigitReaders] = []
    self._listener: subprocess.Popen | None = None
    try:
      manifest = json.loads(checked_file(TrafficSignModelCore.ASSET_DIR / 'dsp_manifest.json', MANIFEST_SHA256).read_text())
      for name, digest in manifest['runtime'].items():
        checked_file(directory / name, digest)
      runner = directory / 'vision_runner'
      env = dict(os.environ, LD_LIBRARY_PATH=str(directory), ADSP_LIBRARY_PATH=f'{directory};/;/dsp/cdsp')
      # A V-ASM listener may already be serving FastRPC. Worker handshakes are authoritative.
      self._listener = subprocess.Popen([runner, '--listener'], cwd=directory, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)

      def load(cfg, *, bgr_lut=None):
        path = checked_file(directory / 'signs' / cfg['dlc'], cfg['digest'])
        net = ReplayNet(runner, path, cfg['digest'], cfg['image'], cfg['outputs'], driving=True, bgr_lut=bgr_lut)
        self._workers.append(net)
        return net

      self._pan = load(manifest['pan'], bgr_lut=pan96.BGR_INPUT_LUT)
      networks = manifest['networks']

      def load_sign(name):
        cfg = networks[name]
        path = checked_file(directory / cfg['dlc'], cfg['digest'])
        net = ReplayNet(runner, path, cfg['digest'], cfg['image'], cfg['outputs'], driving=True)
        self._workers.append(net)
        return net

      joint = JointDetector(load_sign('joint'))
      verify = joint
      roles = (networks['reader'], networks['reader_precision'], networks['reader_spatial'], networks['reader_optics'])
      models = tuple(checked_file(directory / cfg['dlc'], cfg['digest']) for cfg in roles)
      digit_group = NativeDigitReaders(directory / 'vision_readers', models)
      self._workers.append(digit_group)
      self._speed_readers = tuple(DigitReader(DigitModel(digit_group, index)) for index in range(3))
      self._supplemental_reader = DigitReader(DigitModel(digit_group, 3))
      self._selective_ensemble = True
      self._verify_stack_conflicts = True
      self._refine_unread_panel = True
      self._confirm_unread_panel = True
      self._unread_panel_tone = True
      self._rectify_unread_panel = True
      self._use_full_votes = True
      self._retry_detected_panel = True
      self._context_advisory_veto = True
      self._marker_guard = True
      self._header_guard = True
      self._resolved_marker_guard = True
      self._final_marker_check = True
      self._trust_regulatory_layout = True
      self._warm_face_corroboration = True
      self._bind_weak_agreement = True
      self._pan_advisory_veto = True
      self._semantic_amber_veto = True
      self._veto_non_speed_layout = True
      self._route_separator_veto = True
      self._cache_reader_frame = True
      self._cache_cv_facts = True
      self._cache_classifier_crops = True
      self._verify_fallback_reader = True
      self._verify_weak_pan_geometry = True
      self._shorten_negative_retries = True
      reader = self._speed_readers[0]
      face = FaceVerifier(load_sign('face'))
      self._joint = DspSignCore(joint, reader, face)
      self._stop_screen = DspSignCore(joint, None, face, speed_enabled=False)
      self._stop_cpu = DspSignCore(joint, None, face, speed_enabled=False)
      self._speed_cpu = ProjectedDetector(verify, reader, face)
      self._speed_cpu.temporal_tracking_enabled = True
      cv2 = require_cv2()
      self._plate_contrast = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(12, 8))
      release_freed_memory()
    except BaseException:
      self.close()
      raise

  def close(self) -> None:
    for worker in self._workers:
      worker.close()
    self._workers.clear()
    if self._listener is not None:
      if self._listener.poll() is None:
        self._listener.terminate()
        try:
          self._listener.wait(timeout=1)
        except subprocess.TimeoutExpired:
          self._listener.kill()
          self._listener.wait()
      self._listener = None

  def infer(self, image, on_stop_ready, *, coexistence: bool):
    self._frame_facts = {} if getattr(self, '_cache_cv_facts', False) else None
    cache_crops = getattr(self, '_cache_classifier_crops', False)
    if cache_crops:
      self._joint._frame_classifier_crops = self._speed_cpu._frame_classifier_crops = {}
      self._joint._frame_regulatory_shapes = self._speed_cpu._frame_regulatory_shapes = {}
      self._joint._frame_detector_regions = self._speed_cpu._frame_detector_regions = {}
    # Wrap shared DSP adapter workers before the stop screen so differing requested subsets reuse one IPC call.
    original: dict[tuple[int, str], tuple[object, str, object]] = {}
    holders = (
      self._stop_screen.net, self._joint.net, self._speed_cpu,
      getattr(self._stop_screen, '_stop_face_filter', None), getattr(self._joint, '_speed_face_filter', None),
      getattr(self._joint, '_stop_face_filter', None), getattr(self._speed_cpu, '_speed_face_filter', None),
    )
    for holder in holders:
      network = getattr(holder, 'net', None)
      if isinstance(network, (JointDetector, FaceVerifier)) and getattr(network, 'worker', None) is not None:
        obj, key = network, 'worker'
      else:
        obj, key = holder, 'net'
      if obj is not None and (target := getattr(obj, key, None)) is not None:
        original.setdefault((id(obj), key), (obj, key, target))
    caches: dict[int, FrameNetworkCache] = {}
    try:
      for obj, key, network in original.values():
        setattr(obj, key, caches.setdefault(id(network), FrameNetworkCache(network)))
      return self._infer_all(image, on_stop_ready, coexistence=coexistence)
    finally:
      for obj, key, network in original.values():
        setattr(obj, key, network)
      self._frame_facts = None
      if cache_crops:
        self._joint._frame_classifier_crops = self._speed_cpu._frame_classifier_crops = None
        self._joint._frame_regulatory_shapes = self._speed_cpu._frame_regulatory_shapes = None
        self._joint._frame_detector_regions = self._speed_cpu._frame_detector_regions = None

  def _infer_all(self, image, on_stop_ready, *, coexistence: bool):
    self._stop_screen.reset()
    self._stop_screen.infer(image)
    raw = self._stop_screen.net.stops
    if raw is None or not np.isfinite(raw).all():
      raise ValueError('Invalid DSP STOP screen output')
    stops = ()
    if float(raw[0, 4].max()) >= 0.20:
      stops = self._stop_screen.stop_detections
    on_stop_ready(stops)

    contest = getattr(self, '_speed_readers', ())
    read_coexistence = coexistence and not getattr(self, '_use_full_votes', False)
    supplemental = getattr(self, '_supplemental_reader', None)
    if getattr(self, '_cache_reader_frame', False):
      contest = tuple(FrameNetworkCache(reader) for reader in contest)
      if supplemental is not None:
        supplemental = FrameNetworkCache(supplemental)
    if not contest:
      result, _, _ = self._infer_speed(image, read_coexistence)
      return result, stops

    original_reader = self._joint.classifier_net
    readings = []
    stack_proposals = ()
    detector_proposals = ()
    first_read = None
    selected_panels = []
    preview_reads = []
    verified_pan = []
    lower_only = False
    bounded_read = False
    pan_boxes = pan96.frame_boxes(self._pan, image)
    try:
      for index, reader in enumerate(contest):
        self._joint.classifier_net = self._speed_cpu.classifier_net = reader
        result, panel, from_pan = self._infer_speed(image, read_coexistence and not bounded_read, pan_boxes)
        if index == 0 and read_coexistence and getattr(self, '_coexistence_confirmation', False) and (result is None or not result.strong_consensus):
          bounded_read = any(
            kind == 0 and probability >= 0.80 and 18 <= box[3] - box[1] <= 70 and box[2] - box[0] >= 14
            for probability, kind, box in self._joint.last_speed_proposals
          )
          if bounded_read:
            alternate, alternate_panel, alternate_from_pan = self._infer_speed(image, False, pan_boxes)
            if alternate is not None and (result is None or result.speed_limit_mph == alternate.speed_limit_mph):
              result, panel, from_pan = alternate, alternate_panel, alternate_from_pan
        if self._preview_read is not None:
          preview_reads.append((index, *self._preview_read))
        if panel is not None and from_pan:
          verified_pan.append(panel)
        if index == 0:
          first_read = result
          detector_proposals = stack_proposals = self._joint.last_speed_proposals
          if panel is not None:
            stack_proposals = (*stack_proposals, (panel.confidence, panel.class_id, panel.bbox))
        if result is not None:
          readings.append(result)
          selected_panels.extend(
            p
            for p in (self._joint.latest_detector_proposal, self._speed_cpu.latest_detector_proposal, panel)
            if p is not None and p.class_id == 0 and p.speed_limit_mph == result.speed_limit_mph
          )
        if index == 0 and (getattr(self, '_selective_ensemble', False)):
          if result is not None and result.strong_consensus:
            upper, lower_only = self._confirm_upper_value(image, result, self._last_advisories, stack_proposals, contest, verified_pan)
            if upper is not None and (lower_only or upper.speed_limit_mph != result.speed_limit_mph):
              return upper, stops
            selected = upper if upper is not None else result
            return (
              selected if not lower_only and self._passes_final_marker(image, selected, selected_panels, stack_proposals, verified_pan, pan_boxes) else None
            ), stops
          if result is None:
            likely_panel = self._joint.last_speed_proposals or self._joint.last_pan_candidate_confidence > 0.0
            if getattr(self, '_restrict_detector_retries', False):
              likely_panel = (
                self._joint.last_pan_candidate_confidence >= 0.45
                or any(probability >= 0.48 and kind == 0 for probability, kind, _ in stack_proposals)
                or any(box.class_id == 1 and box.confidence >= 0.66 for box in pan_boxes)
              )
            if not likely_panel:
              return None, stops
            if getattr(self, '_shorten_negative_retries', False) and self._is_isolated_nonregulatory(image, stack_proposals, pan_boxes):
              return None, stops
    finally:
      self._joint.classifier_net = self._speed_cpu.classifier_net = original_reader
    values = {value.speed_limit_mph for value in readings}
    if readings and getattr(self, '_verify_stack_conflicts', False) and readings[0].confidence >= CHANGE_SINGLE_READ_MIN_CONFIDENCE:
      upper, lower_only = self._confirm_upper_value(image, readings[0], self._last_advisories, stack_proposals, contest, verified_pan)
      if upper is not None:
        if (
          lower_only
          or upper.speed_limit_mph != readings[0].speed_limit_mph
          or self._passes_final_marker(image, upper, selected_panels, stack_proposals, verified_pan, pan_boxes)
        ):
          return upper, stops
    if getattr(self, '_bind_weak_agreement', False) and (not values or (len(values) > 1 and all(not reading.strong_consensus for reading in readings))):
      preview = self._verify_preview_agreement(image, preview_reads, self._last_advisories)
      if preview is not None and (not values or preview.speed_limit_mph in values):
        return preview, stops
    if (not values or (len(values) > 1 and all(not value.strong_consensus for value in readings))) and getattr(self, '_confirm_unread_panel', False):
      recovered = self._verify_unread_panel(image, self._last_advisories, stack_proposals, contest, values)
      if recovered is None and supplemental is not None:
        recovered = self._verify_optical_panel(image, self._last_advisories, stack_proposals, (contest[-1], supplemental), values)
      if recovered is not None:
        return recovered, stops
    if len(values) == 1:
      value = max(readings, key=lambda reading: (reading.confidence, reading.strong_consensus))
      if len(readings) == 1:
        if (
          getattr(self, '_verify_weak_pan_geometry', False)
          and not value.strong_consensus
          and not self._confirms_weak_pan_geometry(image, value, verified_pan, detector_proposals)
        ):
          return None, stops
        if first_read is None and value.speed_limit_mph <= 15:
          return None, stops
        corroborated = False
        if first_read is None and getattr(self, '_verify_fallback_reader', False):
          allowed, corroborated, tentative = self._verify_lone_read(image, value, selected_panels, stack_proposals, contest[0])
          if not allowed:
            return None, stops
          if tentative:
            value = Detection(value.speed_limit_mph, 0.64)
        if (
          not value.strong_consensus
          and not corroborated
          and not verified_pan
          and not any(kind == 0 and confidence >= DETECTOR_CLASSIFIER_STRONG_RESCUE_MIN_PROPOSAL_CONFIDENCE for confidence, kind, _ in stack_proposals)
        ):
          return None, stops
      if lower_only or not self._passes_final_marker(image, value, selected_panels, stack_proposals, verified_pan, pan_boxes):
        return None, stops
      return value, stops
    if len(values) > 1 and getattr(self, '_verify_stack_conflicts', False):
      # Conflicting digits on stacked panels need an independently isolated upper plate.
      self._joint.classifier_net = self._speed_cpu.classifier_net = contest[0]
      try:
        verified = self._recover_stacked_plate(image, self._last_advisories, stack_proposals)
        if verified is None and readings[0].confidence >= CHANGE_SINGLE_READ_MIN_CONFIDENCE:
          verified = self._verify_upper_detail(image, readings[0], self._last_advisories, stack_proposals)
      finally:
        self._joint.classifier_net = self._speed_cpu.classifier_net = original_reader
      if (
        verified is not None
        and verified.speed_limit_mph in values
        and self._passes_final_marker(image, verified, selected_panels, stack_proposals, verified_pan, pan_boxes)
      ):
        return verified, stops
    return None, stops

  def _confirms_weak_pan_geometry(self, image, result, confirmed_pan, proposals):
    matching_pan = [p for p in confirmed_pan if p.class_id == 0 and p.speed_limit_mph == result.speed_limit_mph]
    if not matching_pan:
      return True
    pan = max(matching_pan, key=lambda proposal: proposal.confidence)
    box = pan.bbox
    local = [candidate for score, kind, candidate in proposals if kind == 0 and score >= 0.45]
    if any(pan96.overlap_iou(box, other) >= 0.60 for other in local):
      return True
    self._speed_cpu.reset()
    proposals = self._speed_cpu._collect_detector_classifier_proposals(image)
    face = self._speed_cpu._speed_face_filter
    if face is not None:
      face.end_frame()
    verified = any(kind == 0 and score >= 0.48 and pan96.overlap_iou(box, other) >= 0.56 for score, kind, other in proposals)
    if not verified and pan.confidence >= 0.76 and getattr(self, '_header_guard', False):
      body = self._marker_score(image, box)
      header = self._marker_score(image, box, header=True)
      verified = (
        body is not None and body >= -1.3 and header is not None and header >= 2.8 and self._readable_upper_face(image, box, pan.confidence, local=True)
      )
    return verified

  def _is_isolated_nonregulatory(self, image, proposals, pan_boxes):
    boxes = [box for confidence, kind, box in proposals if kind == 0 and confidence >= 0.48]
    boxes.extend(proposal.bbox for proposal in pan_boxes if proposal.class_id == 0 and proposal.confidence >= 0.48)
    if not self._all_same_sign(boxes):
      return False
    box = boxes[0]
    x, y, right, bottom = box
    crop = image[y:bottom, x:right]
    if min(right - x, bottom - y) < 24 or self._has_regulatory_layout(crop):
      return False
    if getattr(self, '_route_separator_veto', False) and self._has_lit_sign_surround(image, box, minimum=0.20) and self._has_route_separator(crop):
      return True
    body = self._marker_score(image, box)
    if body is None or body >= -2.6:
      return False
    header = self._marker_score(image, box, header=True)
    return header is not None and header < -2.9

  def _verify_preview_agreement(self, image, hints, advisories):
    if len(hints) < 2 or not any(i >= 2 for i, _, _ in hints) or not any(i < 2 for i, _, _ in hints):
      return None
    values = {result.speed_limit_mph for _, result, _ in hints}
    if len(values) != 1:
      return None
    boxes = [proposal.bbox for _, _, proposal in hints]
    if not self._all_same_sign(boxes):
      return None
    score = max(p.confidence for _, _, p in hints)
    x, y, right, bottom = box = boxes[0]
    width, height = right - x, bottom - y
    if (
      score < 0.73
      or width < 18
      or not 23 <= height <= 60
      or not 0.84 * width <= height <= 1.74 * width
      or any(pan96.overlap_iou(box, advisory) >= 0.5 for advisory, _ in advisories)
      or self._joint._is_yellow_advisory(image[y:bottom, x:right])
      or self._has_context_advisory_face(image, box)
    ):
      return None
    if not self._readable_upper_face(image, box, score, local=True):
      return None
    if getattr(self, '_marker_guard', False):
      face = self._marker_score(image, box)
      head = self._marker_score(image, box, header=True) if getattr(self, '_header_guard', False) else None
      if (face is None or face < 0.7) and (head is None or head < 1.7):
        return None
    (limit,) = values
    return Detection(limit, 0.64)

  @staticmethod
  def _panel_ink_rows(crop):
    panel = _primary_regulatory_panel(crop)
    if min(panel.shape[:2]) < 24:
      return []
    cv2 = require_cv2()
    gray = cv2.cvtColor(cv2.resize(panel, (96, 112), interpolation=cv2.INTER_LINEAR), cv2.COLOR_BGR2GRAY)[6:106, 6:90]
    low, high = np.quantile(gray, (0.11, 0.88))
    if high - low < 26:
      return []
    _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    _, _, components, _ = cv2.connectedComponentsWithStats(ink, 8)
    glyphs = [
      (x, y + h / 2, w, h)
      for x, y, w, h, area in components[1:]
      if x >= 2 and y >= 1 and x + w <= 82 and y + h <= 99 and 7 <= h <= 55 and 3 <= w <= 41 and 0.21 * w * h <= area <= 0.96 * w * h
    ]
    lines = []
    for glyph in sorted(glyphs, key=lambda item: item[1]):
      row = next((items for items in lines if abs(glyph[1] - _row_center(items)) < 8), None)
      if row is None:
        lines.append([glyph])
      else:
        row.append(glyph)
    return lines

  def _has_regulatory_layout(self, crop):
    lines = self._panel_ink_rows(crop)
    if len(lines) not in (2, 3):
      return False
    upper, middle = lines[:2]
    y_top, y_middle = (_row_center(row) for row in (upper, middle))
    if not (7 <= y_top <= 24 and 28 <= y_middle <= 49 and y_middle - y_top >= 18) or not all(
      3 <= len(row) <= 6 and max(g[3] for g in row) <= 24 for row in (upper, middle)
    ):
      return False
    return len(lines) == 2 or (1 <= len(lines[2]) <= 3 and _row_center(lines[2]) >= 60 and max(g[3] for g in lines[2]) >= 25)

  def _has_non_speed_layout(self, crop):
    lines = self._panel_ink_rows(crop)
    if len(lines) < 2:
      return False

    large_digits = [row for row in lines if _row_center(row) >= 59 and 1 <= len(row) <= 3 and max(glyph[3] for glyph in row) >= 25]
    if large_digits:
      return False
    words = [row for row in lines if len(row) >= 3 and max(glyph[3] for glyph in row) <= 22]
    return any(_row_center(row) <= 45 for row in words) and any(_row_center(row) >= 49 for row in words)

  def _has_route_separator(self, crop):
    height, width = crop.shape[:2]
    if width < 24 or height < 32 or not 1.10 * width <= height <= 2.45 * width:
      return False
    cv2 = require_cv2()
    gray = cv2.cvtColor(cv2.resize(crop, (80, 96), interpolation=cv2.INTER_LINEAR), cv2.COLOR_BGR2GRAY)
    low, high = np.quantile(gray[4:92, 7:73], (0.13, 0.84))
    if high - low < 23:
      return False
    bright = gray >= low + 0.53 * (high - low)
    whole = bright[:, 8:72].mean(1)
    left = bright[:, 10:25].mean(1)
    right = bright[:, 55:70].mean(1)
    for row in range(17, 45):
      if min(whole[row - 10 : row - 3].mean(), whole[row + 7 : row + 17].mean()) < 0.42:
        continue
      if whole[row - 1 : row + 2].mean() >= 0.24 or max(left[row - 1 : row + 2].mean(), right[row - 1 : row + 2].mean()) >= 0.40:
        continue
      before = gray[row - 9 : row - 4, 9:71].mean()
      after = gray[row + 8 : row + 14, 9:71].mean()
      if min(before, after) - gray[row - 1 : row + 2, 9:71].mean() < 11.0:
        continue
      if row < 31:
        # The first word on a regulatory face can look like a dark band while the side margins stay bright.
        edges = bright[row - 1 : row + 2]
        lateral_fill = (edges[:, 3:12].mean(), edges[:, 68:77].mean())
        if min(lateral_fill) >= 0.30 or max(lateral_fill) >= 0.52:
          continue
      boundary = round(height * row / 96)
      caption = crop[:boundary]
      if self._joint._is_yellow_advisory(caption, include_dim=True) or self._has_regulatory_layout(caption):
        continue
      if not self._has_regulatory_layout(crop[boundary:]):
        return True
    return False

  @staticmethod
  def _same_route_face_extent(a, b):
    if pan96.overlap_iou(a, b) >= 0.64:
      return True
    width_a, height_a = a[2] - a[0], a[3] - a[1]
    width_b, height_b = b[2] - b[0], b[3] - b[1]
    overlap = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
    return (
      overlap >= 0.85 * min(width_a * height_a, width_b * height_b)
      and abs((a[0] + a[2]) - (b[0] + b[2])) <= 0.24 * max(width_a, width_b)
      and abs(a[3] - b[3]) <= 0.16 * max(height_a, height_b)
    )

  @staticmethod
  def _has_saturated_advisory_face(image, box, *, minimum=0.72):
    x, y, right, bottom = box
    width, height = right - x, bottom - y
    if min(width, height) < 16:
      return False
    dx, dy = round(0.10 * width), round(0.08 * height)
    core = image[y + dy : bottom - dy, x + dx : right - dx]
    if not core.size:
      return False
    cv2 = require_cv2()
    hue, saturation, value = cv2.split(cv2.cvtColor(core, cv2.COLOR_BGR2HSV))
    amber = (hue >= 12) & (hue <= 35) & (saturation >= 105) & (value >= 35)
    return amber.mean() >= minimum

  def _passes_final_marker(self, image, result, matched, proposals, confirmed_pan, pan_boxes):
    if not getattr(self, '_final_marker_check', False):
      return True
    panels = [p for p in matched if p.speed_limit_mph == result.speed_limit_mph]
    if panels:
      box = max(panels, key=lambda p: p.confidence).bbox
      boxes = [panel.bbox for panel in panels]
    else:
      boxes = [box for score, kind, box in proposals if kind == 0 and score >= 0.72]
      box = boxes[0] if boxes else None
    if box is None:
      return True
    if getattr(self, '_route_separator_veto', False) and all(self._same_route_face_extent(box, candidate) for candidate in boxes):
      extents = [box, *(other for confidence, kind, other in proposals if kind == 0 and confidence >= 0.72 and self._same_route_face_extent(box, other))]
      if extents:
        extent = max(extents, key=lambda a: (a[2] - a[0]) * (a[3] - a[1]))
        left, top, right, bottom = extent
        if self._has_route_separator(image[top:bottom, left:right]):
          if self._has_lit_sign_surround(image, extent, minimum=0.20):
            return False
          dark_face = self._marker_score(image, box)
          if dark_face is not None and dark_face < -3.7:
            return False
    if not self._all_same_sign(boxes):
      return True
    x, y, right, bottom = box
    if result.strong_consensus and getattr(self, '_trust_regulatory_layout', False):
      if self._has_regulatory_layout(image[y:bottom, x:right]):
        return True
    if getattr(self, '_semantic_amber_veto', False) and self._has_lit_sign_surround(image, box):
      regulatory = max((p.confidence for p in pan_boxes if p.class_id == 0 and pan96.overlap_iou(box, p.bbox) >= 0.56), default=0.0)
      if any(
        p.class_id == 1
        and p.confidence >= max(0.83, 1.32 * regulatory)
        and pan96.overlap_iou(box, p.bbox) >= 0.55
        and self._has_saturated_advisory_face(image, p.bbox, minimum=0.41)
        for p in pan_boxes
      ):
        return False
    body = self._marker_score(image, box)
    if body is None or body >= 2.0:
      return True
    header = self._marker_score(image, box, header=True)
    if getattr(self, '_semantic_amber_veto', False) and body < -0.6 and (header is None or header < 1.0):
      independent_advisory = any(
        proposal.class_id == 1
        and proposal.confidence >= 0.72
        and pan96.overlap_iou(box, proposal.bbox) >= 0.55
        and self._has_lit_sign_surround(image, proposal.bbox)
        and (self._has_saturated_advisory_face(image, box, minimum=0.32) or self._has_saturated_advisory_face(image, proposal.bbox, minimum=0.34))
        for proposal in pan_boxes
      )
      if independent_advisory or self._has_saturated_advisory_face(image, box):
        return False
    if header is None:
      return body >= -5.6
    if (
      not self._has_saturated_advisory_face(image, box)
      and body > -4.0
      and header > -4.0
      and any(p.confidence >= 0.90 and p.speed_limit_mph == result.speed_limit_mph and pan96.overlap_iou(box, p.bbox) >= 0.65 for p in confirmed_pan)
    ):
      return True
    if result.confidence >= 0.9 and body > -3.5 and header >= -2.0 and not self._has_saturated_advisory_face(image, box):
      pan_confidence = max(
        (candidate.confidence for candidate in pan_boxes if candidate.class_id == 0 and pan96.overlap_iou(box, candidate.bbox) >= 0.72), default=0.0
      )
      if pan_confidence >= 0.90 and self._readable_upper_face(image, box, pan_confidence, local=True):
        return True
    if getattr(self, '_veto_non_speed_layout', False) and body < 0.6 and header < 1.5 and result.speed_limit_mph < 100:
      x, y, right, bottom = box
      if self._has_non_speed_layout(image[y:bottom, x:right]):
        return False
    if header > 1.0:
      return True
    if result.strong_consensus:
      if any(p.confidence >= 0.88 for p in panels):
        return not (body < -5.5 and header < -4.0)
      return not (body < -3.0 and header < -1.5)
    return not ((body < -2.0 and header < -1.5) or (body < -0.5 and header < -3.4) or (body < -5.6 and header < 0.4))

  def _verify_lone_read(self, image, result, matched, proposals, reader):
    boxes = [p.bbox for p in matched]
    if not boxes:
      boxes = [box for confidence, kind, box in proposals if kind == 0 and confidence >= 0.62]
    if not self._all_same_sign(boxes):
      return False, False, False
    core = self._joint
    box = boxes[0]
    x1, y1, x2, y2 = box
    if getattr(self, '_resolved_marker_guard', False) and (x2 - x1 < 24 or y2 - y1 < 29):
      return True, False, False
    if min(x2 - x1, y2 - y1) < 14:
      return False, False, False
    warm_proof = False
    if core._is_yellow_advisory(image[y1:y2, x1:x2], include_dim=True):
      if not getattr(self, '_warm_face_corroboration', False) or self._has_lit_sign_surround(image, box):
        return False, False, False
      face = self._marker_score(image, box)
      bound_confidence = max(
        (p.confidence for p in matched if p.bbox == box),
        default=max((score for score, kind, candidate in proposals if kind == 0 and candidate == box), default=0.0),
      )
      if face is None or face < 2.1 or bound_confidence < 0.72 or not self._readable_upper_face(image, box, bound_confidence, local=True):
        return False, False, False
      warm_proof = bound_confidence >= 0.89 and face >= 3.0
    if result.strong_consensus and getattr(self, '_header_guard', False):
      marker = self._marker_score(image, box)
      header = self._marker_score(image, box, header=True)
      if marker is not None and header is not None and marker >= 1.8 and header >= 3.0:
        return True, True, False
    previous = core.classifier_net
    core.classifier_net = reader
    checks = []
    try:
      for margin in (0.0, 0.09):
        crop = pan96.crop(image, box, margin)
        digits = core._classify_speed_limit_from_model(crop)
        if digits is None:
          normalized = self._brighten_isolated_panel(crop)
          if normalized is not None:
            digits = core._classify_speed_limit_from_model(normalized)
        if digits is not None:
          checks.append(digits)
    finally:
      core.classifier_net = previous
    agreeing = bool(checks) and {value for value, _ in checks} == {result.speed_limit_mph}
    threshold = 0.75 if warm_proof else 0.84
    qualified = agreeing and (
      max(confidence for _, confidence in checks) >= threshold or (len(checks) == 2 and min(confidence for _, confidence in checks) >= 0.66)
    )
    if qualified:
      return True, True, False
    if agreeing and result.confidence >= 0.94 and max(confidence for _, confidence in checks) >= 0.65:
      score = max(
        (p.confidence for p in matched if p.bbox == box),
        default=max((score for score, kind, selected in proposals if kind == 0 and selected == box), default=0.0),
      )
      if score >= 0.85 and getattr(self, '_header_guard', False) and self._readable_upper_face(image, box, score, local=True):
        face = self._marker_score(image, box)
        header = self._marker_score(image, box, header=True)
        if (face is not None and face >= 1.5) or (header is not None and header >= 2.2):
          return True, True, True
    return False, False, False

  @staticmethod
  def _refine_panel_border(image, box):
    """Find a single enclosing plate edge within one current detector proposal."""
    x1, y1, x2, y2 = box
    width, height = x2 - x1, y2 - y1
    left, top = max(0, x1 - width // 4), max(0, y1 - height // 4)
    stop_x, stop_y = min(image.shape[1], x2 + width // 4), min(image.shape[0], y2 + height // 4)
    window = image[top:stop_y, left:stop_x]
    if min(window.shape[:2]) < 18:
      return box
    cv2 = require_cv2()
    gray = cv2.cvtColor(window, cv2.COLOR_BGR2GRAY)
    enlarged = cv2.resize(gray, (0, 0), fx=2, fy=2, interpolation=cv2.INTER_LINEAR)
    blurred = cv2.GaussianBlur(enlarged, (3, 3), 0)
    low, high = np.percentile(blurred, (5., 95.))
    scale = float(high - low)
    if scale < 14:
      return box
    edges = cv2.Canny(blurred, max(6.0, 0.15 * scale), max(18.0, 0.42 * scale))
    contours, _hierarchy = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    choices = []
    for contour in contours:
      perimeter = cv2.arcLength(contour, True)
      if perimeter < 2.5 * (width + height):
        continue
      polygon = cv2.approxPolyDP(contour, 0.035 * perimeter, True)
      if len(polygon) != 4 or not cv2.isContourConvex(polygon):
        continue
      bx, by, bw, bh = cv2.boundingRect(polygon)
      if (
        bx <= 1
        or by <= 1
        or bx + bw + 1 >= enlarged.shape[1]
        or by + bh + 1 >= enlarged.shape[0]
        or bw < 1.25 * width
        or bh < 1.25 * height
        or not 0.85 * bw <= bh <= 1.8 * bw
        or cv2.contourArea(polygon) < 0.66 * bw * bh
      ):
        continue
      candidate = (left + bx // 2, top + by // 2, left + (bx + bw + 1) // 2, top + (by + bh + 1) // 2)
      if pan96.overlap_iou(candidate, box) < 0.55:
        continue
      if choices and not any(pan96.overlap_iou(candidate, previous) >= 0.80 for previous in choices):
        return box
      choices.append(candidate)
    return max(choices, key=lambda bound: (bound[2] - bound[0]) * (bound[3] - bound[1])) if choices else box

  def _verify_unread_panel(self, image, advisories, proposals, readers, conflicting):
    height, width = image.shape[:2]
    for score, kind, bbox in proposals:
      x1, y1, x2, y2 = bbox
      w, h = x2 - x1, y2 - y1
      if (
        score >= 0.80
        and kind == 0
        and 16 <= w <= 50
        and 19 <= h <= 60
        and 0.82 * w <= h <= 1.7 * w
        and not any(pan96.overlap_iou(bbox, advisory) >= 0.5 for advisory, _ in advisories)
        and not self._joint._is_yellow_advisory(image[y1:y2, x1:x2])
        and not self._has_context_advisory_face(image, bbox)
      ):
        break
    else:
      return None
    if getattr(self, '_refine_unread_panel', False):
      bbox = self._refine_panel_border(image, bbox)
      x1, y1, x2, y2 = bbox
      w, h = x2 - x1, y2 - y1
    if not self._readable_upper_face(image, bbox, score, local=True):
      return None
    if getattr(self, '_marker_guard', False):
      marker = self._marker_score(image, bbox)
      if marker is not None and marker < -1.5:
        return None
    core = self._joint
    original_reader = core.classifier_net
    votes = []
    try:
      for reader in readers:
        core.classifier_net = reader
        support = []
        for pad in (0.17, 0.23) if conflicting else (0.0, 0.14):
          dx, dy = round(w * pad), round(h * pad)
          crop = image[max(0, y1 - dy) : min(height, y2 + dy), max(0, x1 - dx) : min(width, x2 + dx)]
          digits = core._classify_speed_limit_from_model(crop)
          if (digits is None or digits[1] < 0.96) and getattr(self, '_unread_panel_tone', False):
            alternate = self._rectified_panel(crop) if getattr(self, '_rectify_unread_panel', False) else None
            if alternate is None:
              alternate = self._brighten_isolated_panel(crop)
            if alternate is not None:
              digits = core._classify_speed_limit_from_model(alternate)
          if digits is not None and digits[1] >= 0.96:
            support.append(digits[0])
        if len(support) == 2 and support[0] == support[1]:
          votes.append(support[0])
    finally:
      core.classifier_net = original_reader
    if len(votes) >= 2 and len(set(votes)) == 1 and (not conflicting or votes[0] in conflicting):
      return Detection(votes[0], DETECTOR_CLASSIFIER_STRONG_RESCUE_MAX_SCORE, True)
    return None

  def _verify_optical_panel(self, image, advisories, proposals, readers, conflicting):
    candidates = [
      (score, box)
      for score, kind, box in proposals
      if kind == 0
      and score >= 0.75
      and 18 <= box[2] - box[0] <= 54
      and 20 <= box[3] - box[1] <= 65
      and (
        not any(pan96.overlap_iou(box, advisory) >= 0.5 for advisory, _ in advisories)
        or (getattr(self, '_warm_face_corroboration', False) and not self._has_lit_sign_surround(image, box))
      )
    ]
    if not self._all_same_sign([box for _, box in candidates]):
      return None
    score, box = max(candidates)
    x, y, right, bottom = box
    h, w = bottom - y, right - x
    if not 0.85 * w <= h <= 1.7 * w or self._has_context_advisory_face(image, box):
      return None
    if not self._readable_upper_face(image, box, score, local=True):
      return None
    core = self._joint
    base_crop = image[y:bottom, x:right]
    if core._is_yellow_advisory(base_crop):
      if not getattr(self, '_header_guard', False):
        return None
      head = self._marker_score(image, box, header=True)
      if head is None or head < 2.0:
        warm_cast = getattr(self, '_warm_face_corroboration', False) and not self._has_lit_sign_surround(image, box)
        if not warm_cast or head is None or head < 0.6:
          return None
    if getattr(self, '_marker_guard', False):
      face = self._marker_score(image, box)
      if face is None or face < 0.8:
        return None
    captures = []
    for pad in (0.08, 0.16):
      crop = pan96.crop(image, box, pad)
      improved = self._brighten_isolated_panel(crop)
      if improved is not None:
        captures.append(improved)
      else:
        captures.append(crop)
    if len(captures) != 2:
      return None
    previous = core.classifier_net
    evidence = []
    try:
      for reader in readers:
        core.classifier_net = reader
        independent = [core._classify_speed_limit_from_model(crop) for crop in captures]
        evidence.extend(independent)
    finally:
      core.classifier_net = previous
    votes = [(index // 2, index % 2, *read) for index, read in enumerate(evidence) if read is not None]
    values = {value for _, _, value, _ in votes}
    if len(values) != 1:
      return None
    (limit,) = values
    if conflicting and limit not in conflicting:
      return None
    if len(votes) == 4 and min(probability for _, _, _, probability in votes) >= 0.89 and max(probability for _, _, _, probability in votes) >= 0.975:
      return Detection(limit, DETECTOR_CLASSIFIER_STRONG_RESCUE_MAX_SCORE, True)
    qualified = [(reader, crop) for reader, crop, _, probability in votes if probability >= 0.86]
    if (
      len(votes) == 2
      and len(qualified) == 2
      and score >= 0.85
      and limit in conflicting
      and qualified[0][0] != qualified[1][0]
      and qualified[0][1] != qualified[1][1]
    ):
      return Detection(limit, 0.64)
    return None

  @staticmethod
  def _rectified_panel(crop):
    height, width = crop.shape[:2]
    if min(height, width) < 20:
      return None
    cv2 = require_cv2()
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    binary = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, np.ones((3, 3), dtype=np.uint8))
    outlines, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for border in sorted(outlines, key=cv2.contourArea, reverse=True)[:2]:
      if not 0.44 * width * height <= cv2.contourArea(border) <= 0.90 * width * height:
        continue
      shape = cv2.approxPolyDP(border, 0.035 * cv2.arcLength(border, True), True)
      if len(shape) != 4 or not cv2.isContourConvex(shape):
        continue
      points = shape.reshape(4, 2).astype(np.float32)
      sums = points.sum(1)
      differences = points[:, 0] - points[:, 1]
      idx = [int(sums.argmin()), int(differences.argmax()), int(sums.argmax()), int(differences.argmin())]
      if len(set(idx)) != 4:
        continue
      points = points[idx]
      left, top = points.min(0)
      right, bottom = points.max(0)
      if not (1 <= left <= 0.22 * width and 0.78 * width <= right <= width - 2 and 1 <= top <= 0.22 * height and 0.78 * height <= bottom <= height - 2):
        continue
      target_w = max(16, round(float(max(np.linalg.norm(points[0] - points[1]), np.linalg.norm(points[2] - points[3])))))
      target_h = max(16, round(float(max(np.linalg.norm(points[0] - points[3]), np.linalg.norm(points[1] - points[2])))))
      if not 0.95 * target_w <= target_h <= 1.8 * target_w:
        continue
      target = np.asarray(((0, 0), (target_w - 1, 0), (target_w - 1, target_h - 1), (0, target_h - 1)), dtype=np.float32)
      return cv2.warpPerspective(crop, cv2.getPerspectiveTransform(points, target), (target_w, target_h), flags=cv2.INTER_LINEAR)
    return None

  @staticmethod
  def _brighten_isolated_panel(crop):
    cv2 = require_cv2()
    level = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    h, w = level.shape
    low, high = np.quantile(level[h // 5 : 4 * h // 5, w // 5 : 4 * w // 5], [0.12, 0.88])
    if high < 36 or high > 148 or high - low < 27:
      return None
    gain = min(2.0, 181.0 / max(high - 0.35 * low, 1.0))
    return np.clip((crop.astype(np.float32) - 0.35 * low) * gain, 0.0, 255.0).astype(np.uint8)

  def _confirm_upper_value(self, image, original, advisories, proposals, readers, verified_pan):
    for confidence, kind, bbox in proposals:
      x1, y1, x2, y2 = bbox
      width, height = x2 - x1, y2 - y1
      if kind != 0 or width < 34 or not 1.62 * width <= height <= 2.8 * width or any(pan96.overlap_iou(bbox, advisory) >= 0.5 for advisory, _ in advisories):
        continue
      lower_only = False
      lower_top = None
      for panel in verified_pan:
        left, top, right, bottom = panel.bbox
        if (
          panel.confidence >= 0.45
          and x1 - 0.12 * width <= left < right <= x2 + 0.12 * width
          and 0.42 * height <= top - y1 <= 0.72 * height
          and y1 + 0.72 * height <= bottom <= y2 + 0.18 * height
          and panel.speed_limit_mph == original.speed_limit_mph
        ):
          lower_only = True
          lower_top = top
          break
      if confidence >= 0.78 or lower_only:
        break
    else:
      return None, False

    core = self._joint
    if lower_only:
      top_end = min(y1 + round(0.86 * height), lower_top + round(0.22 * width))
      upper_bbox = x1, y1, x2, top_end
      if not self._readable_upper_face(image, upper_bbox, confidence):
        return None, True
    previous = core.classifier_net
    votes = []
    try:
      for reader in (readers[0], readers[-1]):
        core.classifier_net = reader
        matching = []
        ends = (
          [lower_top + round(extra * width) for extra in (0.12, 0.26, 0.40)] if lower_only else [y1 + round(extent * width) for extent in (1.25, 1.43, 1.58)]
        )
        for end in ends:
          patch = image[y1 : min(end, y1 + round(0.88 * height)), x1:x2]
          if (not lower_only and not core._is_regulatory_speed_sign(patch)) or core._is_yellow_advisory(patch, include_dim=True):
            continue
          digits = core._classify_speed_limit_from_model(patch)
          if digits is not None and digits[1] >= 0.95:
            matching.append(digits)
        votes.append(matching)
    finally:
      core.classifier_net = previous
    decoded = {vote[0] for group in votes for vote in group}
    if len(decoded) != 1:
      return None, lower_only
    (candidate,) = decoded
    if candidate == original.speed_limit_mph and not lower_only and sum(value == candidate and probability >= 0.98 for value, probability in votes[0]) >= 2:
      return original, False
    if not all(len(group) >= 2 for group in votes):
      return None, lower_only
    confidence = min(original.confidence, *(vote[1] for group in votes for vote in group))
    return Detection(candidate, confidence), lower_only

  def _readable_upper_face(self, image, bbox, score, *, local=False):
    core = self._joint
    face = core._speed_face_filter
    if face is None:
      return False
    x1, y1, x2, y2 = bbox
    if local:
      context = 2 * max(x2 - x1, y2 - y1)
      left, top = max(0, x1 - context), max(0, y1 - context)
      image = image[top : y2 + context, left : x2 + context]
      x1, y1, x2, y2 = x1 - left, y1 - top, x2 - left, y2 - top
    size = core.detector_input_size
    letterbox, ratio, px, py = core._letterbox(image, shape=(size, size))
    cv2 = require_cv2()
    rgb = cv2.dnn.blobFromImage(letterbox, scalefactor=1 / 255.0, size=(size, size), swapRB=True)
    detector_box = np.asarray((x1 * ratio + px, y1 * ratio + py, x2 * ratio + px, y2 * ratio + py), dtype=np.float32)
    candidate = (score, 0, bbox)
    face.begin_frame()
    try:
      face.capture_blob(rgb)
      face.remember_box(candidate, detector_box)
      return not face.reject_once(candidate) and face.last_isolated_face and face.last_identity_logit is not None and face.last_identity_logit >= 0.0
    finally:
      face.end_frame()

  def _verify_upper_detail(self, image, original, advisories, proposals):
    for confidence, kind, bbox in proposals:
      x1, y1, x2, y2 = bbox
      width, height = x2 - x1, y2 - y1
      if (
        kind == 0
        and confidence >= 0.80
        and width >= 34
        and 1.8 * width <= height <= 2.8 * width
        and not any(pan96.overlap_iou(bbox, advisory) >= 0.5 for advisory, _ in advisories)
      ):
        break
    else:
      return None
    core = self._joint
    confirmations = []
    for extent in (1.22, 1.39, 1.56):
      y_bottom = y1 + min(round(width * extent), round(0.8 * height))
      patch = image[y1:y_bottom, x1:x2]
      if not core._is_regulatory_speed_sign(patch) or core._is_yellow_advisory(patch, include_dim=True):
        continue
      read = core._classify_speed_limit_from_model(patch)
      if read is not None and read[1] >= CHANGE_SINGLE_READ_MIN_CONFIDENCE:
        confirmations.append(read)
    if (
      len(confirmations) == 3
      and {read[0] for read in confirmations} == {original.speed_limit_mph}
      and sum(read[1] >= 0.95 for read in confirmations) >= 2
      and max(read[1] for read in confirmations) >= 0.98
    ):
      return original
    return None

  def _has_context_advisory_face(self, image, bbox):
    cache = getattr(self, '_frame_facts', None)
    if cache is None:
      return self._measure_context_advisory(image, bbox)
    key = ('advisory', id(image), bbox)
    if key not in cache:
      cache[key] = self._measure_context_advisory(image, bbox)
    return cache[key]

  @staticmethod
  def _measure_context_advisory(image, bbox):
    x1, y1, x2, y2 = bbox
    width, height = x2 - x1, y2 - y1
    if min(width, height) < 16:
      return False
    inset_x, inset_y = round(0.10 * width), round(0.08 * height)
    face = image[y1 + inset_y : y2 - inset_y, x1 + inset_x : x2 - inset_x]
    height_pad, width_pad = round(0.20 * height), round(0.25 * width)
    top, bottom = max(0, y1 - height_pad), y2 + height_pad
    left, right = max(0, x1 - width_pad), x2 + width_pad
    surround = np.concatenate((image[top:bottom, left:x1], image[top:bottom, x2:right]), axis=1)
    if not face.size or not surround.size:
      return False
    cv2 = require_cv2()
    hue, sat, val = cv2.split(cv2.cvtColor(face, cv2.COLOR_BGR2HSV))
    amber = (hue >= 12) & (hue <= 35) & (sat >= 105) & (val >= 35)
    if amber.mean() < 0.65:
      return False
    hue, sat, val = cv2.split(cv2.cvtColor(surround, cv2.COLOR_BGR2HSV))
    lit = val >= 35
    warm = (hue >= 12) & (hue <= 35) & (sat >= 105) & lit
    if lit.mean() >= 0.50:
      return warm.sum() <= 0.25 * lit.sum()
    return False

  def _is_context_advisory(self, image, result, verified):
    candidates = [
      p.bbox
      for p in (verified, self._joint.latest_detector_proposal, self._speed_cpu.latest_detector_proposal)
      if p is not None and p.class_id == 0 and p.speed_limit_mph == result.speed_limit_mph
    ]
    if not candidates:
      candidates = [box for confidence, kind, box in self._joint.last_speed_proposals if confidence >= 0.72 and kind == 0]
      if not candidates or any(pan96.overlap_iou(candidates[0], box) < 0.65 for box in candidates[1:]):
        return False
    return self._all_same_sign(candidates) and any(self._has_context_advisory_face(image, box) for box in candidates)

  @staticmethod
  def _all_same_sign(boxes):
    return bool(boxes) and all(pan96.overlap_iou(boxes[0], box) >= 0.64 for box in boxes[1:])

  def _marker_score(self, image, bbox, *, header=False):
    cache = getattr(self, '_frame_facts', None)
    if cache is None:
      return self._measure_marker(image, bbox, header)
    key = ('header' if header else 'marker', id(image), bbox)
    if key not in cache:
      cache[key] = self._measure_marker(image, bbox, header)
    return cache[key]

  def _measure_marker(self, image, bbox, header):
    x1, y1, x2, y2 = bbox
    height, width = y2 - y1, x2 - x1
    if min(height, width) < 14:
      return None
    if header and (height < 22 or width < 17):
      return None
    if header:
      y2 = y1 + round(0.52 * height)
    patch = image[y1:y2, x1:x2]
    rgb, _, _, _ = self._joint._letterbox(patch, shape=(64, 64))
    cv2 = require_cv2()
    tensor = cv2.dnn.blobFromImage(rgb, scalefactor=1 / 255.0, size=(64, 64), swapRB=True)
    face = self._joint._speed_face_filter
    if face is None or (net := face.net) is None:
      raise RuntimeError('DSP vision requires the speed face filter')
    net.setInput(tensor)
    (score,) = net.forward(['header_speed_logit' if header else 'marker_speed_logit'])
    if score.shape != (1, 1) or not np.isfinite(score).all():
      raise ValueError('Invalid DSP route-marker score')
    return float(score[0, 0])

  def _looks_like_route_marker(self, image, result, verified):
    matches = [
      p.bbox
      for p in (self._speed_cpu.latest_detector_proposal, self._joint.latest_detector_proposal, verified)
      if p is not None and p.class_id == 0 and p.speed_limit_mph == result.speed_limit_mph
    ]
    if not matches:
      matches = [box for confidence, kind, box in self._joint.last_speed_proposals if kind == 0 and confidence >= 0.68]
    if not self._all_same_sign(matches):
      return False
    box = matches[0]
    x1, y1, x2, y2 = box
    resolved_only = getattr(self, '_resolved_marker_guard', False)
    if resolved_only and (x2 - x1 < 24 or y2 - y1 < 29):
      return False
    score = self._marker_score(image, box)
    if getattr(self, '_header_guard', False) and score is not None and score < 4.0:
      header_score = self._marker_score(image, box, header=True)
      if header_score is not None:
        if header_score < -2.5 and (not resolved_only or score < 0.7):
          return True
        if resolved_only and header_score >= 1.0 and score >= -6.0:
          return False
    return score is not None and score < (-3.2 if resolved_only else -2.0)

  @staticmethod
  def _has_lit_sign_surround(image, box, *, minimum=0.36):
    x, y, right, bottom = box
    margin = max(right - x, bottom - y)
    top, end = max(0, y - margin), bottom + margin
    surround = np.concatenate((image[top:end, max(0, x - margin) : x], image[top:end, right : right + margin]), axis=1)
    if not surround.size:
      return False
    cv2 = require_cv2()
    gray = cv2.cvtColor(surround, cv2.COLOR_BGR2GRAY)
    return (gray >= 45).mean() >= minimum

  def _pan_advisory_support(self, image, result, verified, pan_boxes):
    if not pan_boxes:
      return False
    candidates = [
      proposal.bbox
      for proposal in (verified, self._joint.latest_detector_proposal, self._speed_cpu.latest_detector_proposal)
      if proposal is not None and proposal.class_id == 0 and proposal.speed_limit_mph == result.speed_limit_mph
    ]
    if not candidates:
      candidates = [box for probability, kind, box in self._joint.last_speed_proposals if kind == 0 and probability >= 0.74]
    if not self._all_same_sign(candidates):
      return False
    target = candidates[0]
    regulatory = max((p.confidence for p in pan_boxes if p.class_id == 0 and pan96.overlap_iou(target, p.bbox) >= 0.64), default=0.0)
    for proposal in pan_boxes:
      if proposal.class_id != 1 or proposal.confidence < max(0.41, 0.88 * regulatory):
        continue
      overlap = 0.57 if proposal.confidence >= 0.72 else 0.67
      if pan96.overlap_iou(target, proposal.bbox) < overlap:
        continue
      x, y, right, bottom = proposal.bbox
      if min(right - x, bottom - y) < 16:
        continue
      if not self._has_lit_sign_surround(image, proposal.bbox):
        continue
      if self._joint._is_yellow_advisory(image[y:bottom, x:right], include_dim=True):
        return True
      if proposal.confidence >= 0.72 and regulatory <= 0.74 * proposal.confidence:
        cv2 = require_cv2()
        hue, saturation, value = cv2.split(cv2.cvtColor(image[y:bottom, x:right], cv2.COLOR_BGR2HSV))
        if ((hue >= 12) & (hue <= 35) & (saturation >= 105) & (value >= 35)).mean() >= 0.34:
          return True
    return False

  def _infer_speed(self, image, coexistence, pan_boxes=None):
    self._preview_read = None
    self._speed_cpu.latest_detector_proposal = None
    self._joint.set_coexistence(coexistence)
    self._joint.reset()
    primary, raw_guess, advisories, needs_cpu, verified = pan96.read(self._pan, self._joint, image, boxes=pan_boxes)
    self._last_advisories = advisories
    result = primary
    if result is None:
      self._joint.reset()
      result = self._joint.infer(image)
      proposal = self._joint.latest_detector_proposal
      if result is not None and proposal is not None and any(pan96.overlap_iou(bbox, proposal.bbox) >= 0.6 for bbox, _ in advisories):
        result = None

    disagreement = primary is None and result is not None and result.confidence < CHANGE_SINGLE_READ_MIN_CONFIDENCE and raw_guess != result.speed_limit_mph
    if needs_cpu or disagreement:
      provisional = result
      provisional_box = self._joint.latest_detector_proposal
      self._speed_cpu.set_coexistence(coexistence)
      self._speed_cpu.reset()
      result = self._speed_cpu.infer(image)
      if (
        getattr(self, '_bind_weak_agreement', False)
        and result is None
        and disagreement
        and provisional is not None
        and provisional_box is not None
        and provisional_box.class_id == 0
        and provisional.speed_limit_mph == provisional_box.speed_limit_mph
      ):
        self._preview_read = provisional, provisional_box
    if result is None:
      result = self._recover_stacked_plate(image, advisories)
    if result is None or result.confidence < CHANGE_SINGLE_READ_MIN_CONFIDENCE:
      projected = self._speed_cpu.latest_detector_proposal
      seed = projected if projected is not None and projected.class_id == 0 and projected.confidence >= 0.80 else verified
      pending_tiny = False
      if (
        result is not None
        and not result.strong_consensus
        and result.confidence < DETECTOR_CLASSIFIER_STRONG_RESCUE_MAX_SCORE
        and projected is not None
        and projected.class_id == 0
      ):
        x1, y1, x2, y2 = projected.bbox
        tiny = (x2 - x1 < 20 or y2 - y1 < 24) and y2 - y1 <= 32
        strong_geometry = any(
          kind == 0
          and (score >= 0.80 or (score >= 0.78 and box[2] - box[0] >= 18 and box[3] - box[1] >= 22))
          and pan96.overlap_iou(box, projected.bbox) >= 0.65
          for score, kind, box in self._joint.last_speed_proposals
        )
        pending_tiny = tiny and not strong_geometry
        if pending_tiny:
          seed = projected
      recovered = self._verify_small_panel(image, advisories, result, seed, coexistence=coexistence)
      if recovered is None and result is None and getattr(self, '_retry_detected_panel', False):
        proposal = next(
          (
            candidate
            for candidate in self._joint.last_speed_proposals
            if candidate[1] == 0 and candidate[0] >= 0.80 and (seed is None or pan96.overlap_iou(candidate[2], seed.bbox) < 0.90)
          ),
          None,
        )
        if proposal is not None:
          recovered = self._verify_small_panel(image, advisories, None, DetectorProposal(*proposal), coexistence=coexistence)
      if recovered is not None or pending_tiny:
        result = recovered
    if result is not None and (
      (getattr(self, '_context_advisory_veto', False) and self._is_context_advisory(image, result, verified))
      or (getattr(self, '_pan_advisory_veto', False) and self._pan_advisory_support(image, result, verified, pan_boxes))
      or (getattr(self, '_marker_guard', False) and not getattr(self, '_final_marker_check', False) and self._looks_like_route_marker(image, result, verified))
    ):
      result = None
    return result, verified, primary is not None

  def _verify_small_panel(self, image, advisories, original, proposal, *, coexistence):
    if proposal is None:
      return None
    bbox = proposal.bbox
    expected = proposal.speed_limit_mph
    x1, y1, x2, y2 = bbox
    width, height = x2 - x1, y2 - y1
    if (
      width < 14
      or not 18 <= height <= 60
      or not 0.78 * width <= height <= 1.8 * width
      or any(pan96.overlap_iou(box, bbox) >= 0.5 for box, _ in advisories)
      or self._speed_cpu._is_yellow_advisory(image[y1:y2, x1:x2], include_dim=True)
    ):
      return None

    # A bounded local view resolves plate edges that are only a few cells wide in the road detector input.
    side = 8 * max(width, height)
    frame_height, frame_width = image.shape[:2]
    if side > min(frame_width, frame_height):
      return None
    left = max(0, min((x1 + x2 - side) // 2, frame_width - side))
    top = max(0, min((y1 + y2 - side) // 2, frame_height - side))
    detector = self._speed_cpu
    detector.reset()
    detector.set_coexistence(False)
    face = detector._speed_face_filter
    face.begin_frame()
    try:
      candidates = detector._collect_detector_classifier_proposals_from_region(
        image[top : top + side, left : left + side],
        left,
        top,
        frame_width,
        frame_height,
        0.20,
      )
      same_plate = sorted([candidate for candidate in candidates if candidate[1] == 0 and pan96.overlap_iou(candidate[2], bbox) >= 0.65], reverse=True)
      if not same_plate:
        return None
      confirmed = detector._detect_sign_from_detector_classifier(image, proposals=same_plate)
      if (
        confirmed is None
        or not confirmed.strong_consensus
        or confirmed.confidence < DETECTOR_CLASSIFIER_STRONG_RESCUE_MAX_SCORE
        or (original is not None and confirmed.speed_limit_mph != original.speed_limit_mph)
        or (expected and confirmed.speed_limit_mph != expected)
      ):
        return None
      return confirmed
    finally:
      face.end_frame()
      detector.set_coexistence(coexistence)

  def _recover_stacked_plate(self, image, advisories, proposals=None):
    current_proposals = self._joint.last_speed_proposals if proposals is None else proposals
    for score, kind, box in current_proposals:
      x1, y1, x2, y2 = box
      width, height = x2 - x1, y2 - y1
      if (
        kind == 0
        and score >= 0.65
        and width >= 38
        and 1.8 * width <= height <= 2.8 * width
        and not any(pan96.overlap_iou(box, advisory) >= 0.6 for advisory, _ in advisories)
      ):
        break
    else:
      return None

    # Improve the panel edges so the detector can separate the speed plate from the placard below it.
    cache = getattr(self, '_frame_facts', None)
    key = ('stack_contrast', id(image))
    if cache is not None and key in cache:
      contrast = cache[key]
    else:
      cv2 = require_cv2()
      contrast = cv2.cvtColor(image, cv2.COLOR_BGR2YCrCb)
      contrast[:, :, 0] = self._plate_contrast.apply(contrast[:, :, 0])
      contrast = cv2.cvtColor(contrast, cv2.COLOR_YCrCb2BGR)
      if cache is not None:
        cache[key] = contrast
    self._speed_cpu.reset()
    self._speed_cpu.set_coexistence(False)
    result = self._speed_cpu.infer(contrast)
    plate = self._speed_cpu.latest_detector_proposal
    if (
      result is None
      or result.confidence < CHANGE_SINGLE_READ_MIN_CONFIDENCE
      or plate is None
      or plate.class_id != 0
      or plate.speed_limit_mph != result.speed_limit_mph
    ):
      return None
    left, top, right, bottom = plate.bbox
    if (
      abs(left - x1) <= 0.2 * width
      and abs(right - x2) <= 0.2 * width
      and abs(top - y1) <= 0.35 * width
      and 0.8 * width <= bottom - top <= 1.65 * width
      and bottom <= y1 + 0.78 * height
      and not self._speed_cpu._is_yellow_advisory(image[top:bottom, left:right], include_dim=True)
    ):
      return result
    return None


class Startup:
  """Own a single asynchronous runtime startup and retire it on mode changes."""

  def __init__(self):
    self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='sign-dsp')
    self.future: Future[SelectiveSignals] = self._executor.submit(SelectiveSignals)

  def close(self) -> None:
    def retire(future):
      if not future.cancelled() and future.exception() is None:
        future.result().close()

    self.future.add_done_callback(retire)
    self._executor.shutdown(wait=False, cancel_futures=True)


class AcceleratedSignCore(TrafficSignModelCore):
  """Keep the producer's normal observation and fallback behavior."""

  def __init__(self, *, is_metric: bool, speed_enabled: bool = True):
    super().__init__(is_metric=is_metric, speed_enabled=speed_enabled)
    self._startup: Startup | None = None
    self._disabled = not supported(is_metric)
    self._coexistence = False
    self.last_inference_used_dsp = False

  def set_coexistence(self, enabled: bool) -> None:
    super().set_coexistence(enabled)
    self._coexistence = enabled

  def close(self) -> None:
    if self._startup is not None:
      self._startup.close()
      self._startup = None

  def set_speed_enabled(self, enabled) -> None:
    if not enabled:
      self.close()
    super().set_speed_enabled(enabled)

  def infer(self, frame_bgr):
    self.last_inference_used_dsp = False
    if self._disabled or self.is_metric or not self.speed_enabled:
      self.close()
      return super().infer(frame_bgr)

    if self._startup is None:
      self._startup = Startup()
    if not self._startup.future.done():
      return super().infer(frame_bgr)

    original_callback = getattr(self, '_stop_ready_callback', None)
    stop_delivered = False

    def stop_ready(stops):
      nonlocal stop_delivered
      if original_callback is not None:
        original_callback(stops)
        stop_delivered = True

    try:
      result, stops = self._startup.future.result().infer(frame_bgr, stop_ready, coexistence=self._coexistence)
    except Exception as error:
      self._disabled = True
      self.close()
      logging.getLogger(__name__).warning('Vision DSP unavailable; using CPU inference: %s', error)
      if stop_delivered:
        self._stop_ready_callback = None
      try:
        return super().infer(frame_bgr)
      finally:
        self._stop_ready_callback = original_callback

    self.stop_detections = stops
    self.last_inference_used_dsp = True
    return result
