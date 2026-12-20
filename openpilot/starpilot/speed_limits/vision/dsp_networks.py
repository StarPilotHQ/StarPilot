"""Adapt DSP sign-model tensors to the existing driving vision interfaces."""

import os
import socket
import subprocess
from time import monotonic

import numpy as np

from openpilot.starpilot.vision_dsp import interleaved_input


def _anchors(sizes: tuple[int, ...]) -> tuple[np.ndarray, np.ndarray]:
  coords, strides = [], []
  for size in sizes:
    axis = np.arange(size, dtype=np.float32) + .5
    grid = np.stack(np.meshgrid(axis, axis)).reshape(2, -1)
    coords.append(grid)
    strides.append(np.full(size * size, 256 // size, dtype=np.float32))
  return np.concatenate(coords, axis=1)[None], np.concatenate(strides)[None]


_SPEED_ANCHORS = _anchors((32, 16, 8))
_STOP_ANCHORS = _anchors((64,))


def _detections(distances: np.ndarray, logits: np.ndarray, anchors: tuple[np.ndarray, np.ndarray]) -> np.ndarray:
  grid, stride = anchors
  if distances.shape[1] != 4:
    raise ValueError('Expected four box distances')
  left_top, right_bottom = distances[:, :2], distances[:, 2:]
  corners_low, corners_high = grid - left_top, grid + right_bottom
  centers = corners_low + corners_high
  centers *= .5
  centers *= stride
  sizes = corners_high - corners_low
  sizes *= stride
  probabilities = 1. / (1. + np.exp(-np.clip(logits, -80., 80.)))
  return np.concatenate((centers, sizes, probabilities), axis=1)


class JointDetector:
  def __init__(self, worker):
    self.worker = worker

  def setInput(self, image):
    self.worker.setInput(image)

  def forward(self, requested=None):
    tensors = self.worker.forward(list(self.worker.outputs))
    raw = dict(zip(self.worker.outputs, tensors, strict=True))
    if not all(np.isfinite(value).all() for value in tensors):
      raise ValueError('Invalid DSP detector tensors')
    if requested is None or 'output0' in requested:
      speed = _detections(raw['speed_distance'], raw['speed_logits'], _SPEED_ANCHORS)
      if requested is None:
        return speed
    result = {}
    if 'output0' in requested:
      result['output0'] = speed
    if 'stop/output0' in requested:
      rejected_logits = raw['stop_logits'] - np.logaddexp(0., raw['stop_rejection'].reshape(1, 1, -1))
      result['stop/output0'] = _detections(raw['stop_distance'], rejected_logits, _STOP_ANCHORS)
    if 'tiny/scores' in requested:
      result['tiny/scores'] = raw['tiny'].reshape(1, 1, -1)
    return [result[name] for name in requested]


class SpeedProjection:
  def __init__(self, worker):
    self.worker = worker

  def setInput(self, image):
    self.worker.setInput(image)

  def forward(self):
    distances, logits = self.worker.forward(['speed_distance', 'logits'])
    if not np.isfinite(distances).all() or not np.isfinite(logits).all():
      raise ValueError('Invalid DSP speed verification tensors')
    return _detections(distances, logits, _SPEED_ANCHORS)


class NativeDigitReaders:
  def __init__(self, runner, models):
    self.process = None
    self.connection, child = socket.socketpair()
    try:
      directory = str(runner.resolve().parent)
      env = dict(os.environ, LD_LIBRARY_PATH=directory, ADSP_LIBRARY_PATH=f'{directory};/;/dsp/cdsp')
      self.process = subprocess.Popen([runner, '--driving', *models], stdin=child.fileno(), stdout=child.fileno(), env=env)
      child.close()
      header = b'49152 19 1\n'
      received = bytearray(len(header))
      self._read(received, monotonic() + 15)
      if received != header:
        raise ValueError('Invalid DSP digit reader ABI')
    except BaseException:
      self.close()
      raise
    finally:
      child.close()

  def _read(self, data, deadline):
    pending = memoryview(data).cast('B')
    while pending:
      remaining = deadline - monotonic()
      if remaining <= 0:
        raise TimeoutError('DSP digit reader timed out')
      self.connection.settimeout(remaining)
      count = self.connection.recv_into(pending)
      if not count:
        raise EOFError('DSP digit worker stopped')
      pending = pending[count:]

  def read(self, index, image):
    if image.shape != (1, 3, 128, 128) or image.dtype != np.float32 or not np.isfinite(image).all():
      raise ValueError('Invalid DSP digit reader input')
    try:
      deadline = monotonic() + 1.
      self.connection.settimeout(1.)
      self.connection.sendall(bytes((index,)))
      self.connection.sendall(interleaved_input(image))
      result = np.empty((1, 20), dtype=np.float32)
      self._read(result, deadline)
      return result[:, :19], result[:, 19:]
    except BaseException:
      self.close()
      raise

  def close(self):
    self.connection.close()
    if self.process is not None:
      try:
        self.process.wait(timeout=.25)
      except subprocess.TimeoutExpired:
        self.process.kill()
        self.process.wait()
      self.process = None


class DigitModel:
  def __init__(self, worker, index):
    self.worker = worker
    self.index = index
    self.image = None

  def setInput(self, image):
    self.image = image

  def forward(self, _names):
    if self.image is None:
      raise ValueError('Missing DSP digit crop')
    image, self.image = self.image, None
    return self.worker.read(self.index, image)


class DigitReader:
  def __init__(self, worker, tensor_prefix='', digit_scale=1.):
    self.worker = worker
    self.names = [tensor_prefix + 'digit_scores', tensor_prefix + 'advisory']
    self.digit_scale = np.float32(digit_scale)

  def setInput(self, image):
    self.worker.setInput(image)

  def forward(self, requested=None):
    inverted, advisory = self.worker.forward(self.names)
    digits = -inverted.reshape(-1) * self.digit_scale
    if not np.isfinite(digits).all() or not np.isfinite(advisory).all():
      raise ValueError('Invalid DSP digit scores')
    logits = digits.copy()
    logits[-1] += np.float32(.9) * np.logaddexp(np.float32(0), advisory.item())
    scores = np.exp(logits - logits.max())
    scores /= scores.sum()
    if requested is None:
      return scores
    names = {'output0': scores, 'digit_scores': digits}
    return [names[name] for name in requested]


class FaceVerifier:
  def __init__(self, worker):
    self.worker = worker

  def setInput(self, image):
    self.worker.setInput(image)

  def forward(self, requested):
    if requested in (['marker_speed_logit'], ['header_speed_logit']):
      return self.worker.forward(requested)
    scores, = self.worker.forward(['output0'])
    if not np.isfinite(scores).all():
      raise ValueError('Invalid DSP sign face scores')
    names = {'speed_face_logit': 0, 'stop_face_logit': 1}
    return [scores[:, names[name]:names[name] + 1] for name in requested]
