"""Selective sign acceleration for the qualified comma four runtime."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
import hashlib
import json
import logging
import os
from pathlib import Path
import subprocess

import numpy as np

from openpilot.starpilot.speed_limits.vision import pan96
from openpilot.starpilot.speed_limits.vision.model import CHANGE_SINGLE_READ_MIN_CONFIDENCE, VisionModelCore, cv2
from openpilot.starpilot.speed_limits.vision.speed_face import MODEL_FILE, MODEL_SHA256, SpeedFaceVerifier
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
      and Path('/sys/firmware/devicetree/base/model').read_text().strip('\x00') == 'comma mici'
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


class ProjectedDetector(VisionModelCore):
  PROPOSAL_LOGIT_CALIBRATION = TrafficSignModelCore.PROPOSAL_LOGIT_CALIBRATION
  PUBLISHED_SCORE_MARGIN = TrafficSignModelCore.PUBLISHED_SCORE_MARGIN

  def __init__(self, projection: Path):
    self._projection = projection
    super().__init__(is_metric=False)
    self._speed_face_filter = SpeedFaceVerifier(self._verified_model_path(MODEL_FILE, MODEL_SHA256))

  def _load_detector_net(self):
    return cv2.dnn.readNetFromONNX(str(self._projection))


class SelectiveSignals:
  def __init__(self, directory: Path = BUNDLED_DIRECTORY):
    self._workers: list[ReplayNet] = []
    self._listener: subprocess.Popen | None = None
    try:
      manifest = json.loads(checked_file(TrafficSignModelCore.ASSET_DIR / 'dsp_manifest.json', MANIFEST_SHA256).read_text())
      for name, digest in manifest['runtime'].items():
        checked_file(directory / name, digest)
      projection = checked_file(TrafficSignModelCore.ASSET_DIR / 'traffic_signs_us_speed_projection.onnx', manifest['speed_projection_sha256'])
      signs = directory / 'signs'
      configs = json.loads(checked_file(signs / 'manifest.json', manifest['bundled_signs_sha256']).read_text())
      runner = directory / 'vision_runner'
      env = dict(os.environ, LD_LIBRARY_PATH=str(directory), ADSP_LIBRARY_PATH=f'{directory};/;/dsp/cdsp')
      # A V-ASM listener may already be serving FastRPC. Worker handshakes are authoritative.
      self._listener = subprocess.Popen([runner, '--listener'], cwd=directory, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)

      def load(cfg, decoder_config=None):
        decoder = None
        if decoder_config:
          path = checked_file(signs / decoder_config['file'], decoder_config['digest'])
          decoder = cv2.dnn.readNetFromONNX(str(path))
        net = ReplayNet(runner, signs / cfg['dlc'], cfg['digest'], cfg['image'], cfg['outputs'], decoder=decoder, driving=True)
        self._workers.append(net)
        return net

      self._pan = load(manifest['pan'])
      self._joint = TrafficSignModelCore(is_metric=False)
      self._joint.net.net = load(configs['detector'], configs['decoder'])
      self._stop_screen = TrafficSignModelCore(is_metric=False, speed_enabled=False)
      self._stop_screen.net.net = load(configs['stop_detector'], configs['stop_decoder'])
      self._stop_cpu = TrafficSignModelCore(is_metric=False, speed_enabled=False)
      self._speed_cpu = ProjectedDetector(projection)
      self._speed_cpu.temporal_tracking_enabled = True
      self._plate_contrast = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(12, 8))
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
    self._stop_screen.reset()
    self._stop_screen.infer(image)
    raw = self._stop_screen.net.stops
    if raw is None or not np.isfinite(raw).all():
      raise ValueError('Invalid DSP STOP screen output')
    stops = ()
    if float(raw[0, 4].max()) >= 0.20:
      self._stop_cpu.reset()
      stops = self._stop_cpu.infer_signs(image).stops
    on_stop_ready(stops)

    self._joint.set_coexistence(coexistence)
    self._joint.reset()
    primary, raw_guess, advisories, needs_cpu = pan96.read(self._pan, self._joint, image)
    result = primary
    if result is None:
      self._joint.reset()
      result = self._joint.infer(image)
      proposal = self._joint.latest_detector_proposal
      if result is not None and proposal is not None and any(pan96.overlap_iou(bbox, proposal.bbox) >= 0.6 for bbox, _ in advisories):
        result = None

    disagreement = primary is None and result is not None and result.confidence < CHANGE_SINGLE_READ_MIN_CONFIDENCE and raw_guess != result.speed_limit_mph
    if needs_cpu or disagreement:
      self._speed_cpu.set_coexistence(coexistence)
      self._speed_cpu.reset()
      result = self._speed_cpu.infer(image)
    if result is None:
      result = self._recover_stacked_plate(image, advisories)
    return result, stops

  def _recover_stacked_plate(self, image, advisories):
    for score, kind, box in self._joint.last_speed_proposals:
      x1, y1, x2, y2 = box
      width, height = x2 - x1, y2 - y1
      if (kind == 0 and score >= .65 and width >= 38 and 1.8 * width <= height <= 2.8 * width and
          not any(pan96.overlap_iou(box, advisory) >= .6 for advisory, _ in advisories)):
        break
    else:
      return None

    # Improve the panel edges so the detector can separate the speed plate from the placard below it.
    contrast = cv2.cvtColor(image, cv2.COLOR_BGR2YCrCb)
    contrast[:, :, 0] = self._plate_contrast.apply(contrast[:, :, 0])
    self._speed_cpu.reset()
    self._speed_cpu.set_coexistence(False)
    result = self._speed_cpu.infer(cv2.cvtColor(contrast, cv2.COLOR_YCrCb2BGR))
    plate = self._speed_cpu.latest_detector_proposal
    if (result is None or result.confidence < CHANGE_SINGLE_READ_MIN_CONFIDENCE or
        plate is None or plate.class_id != 0 or plate.speed_limit_mph != result.speed_limit_mph):
      return None
    left, top, right, bottom = plate.bbox
    if (abs(left - x1) <= .2 * width and abs(right - x2) <= .2 * width and abs(top - y1) <= .35 * width and
        .8 * width <= bottom - top <= 1.65 * width and bottom <= y1 + .78 * height and
        not self._speed_cpu._is_yellow_advisory(image[top:bottom, left:right], include_dim=True)):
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
