"""Bundled QCOM inference using the catalog parser and the stock monitoring outputs."""

import base64
import pickle
import time
import os

import numpy as np

from openpilot.starpilot.models.runtime_bridge.execution import NativeInference
from openpilot.starpilot.models.runtime_bridge.native import load


def slices(model):
  return pickle.loads(base64.b64decode(model['metadata']['metadata']['output_slices']))


def warp_for(prefix, w, h):
  if (w, h) not in ((1928, 1208), (1344, 760)):
    raise ValueError("Unsupported camera geometry")
  return load(f'{prefix}-{w}')[0]


class Monitoring:
  def __init__(self, w, h):
    model, _ = load('dm')
    warp = warp_for('dm', w, h)
    self.output_slices = slices(model)
    self.numpy_inputs = {'calib': np.zeros((1, 3), np.float32), 'M_inv': np.eye(3, dtype=np.float32)}
    self.graph = NativeInference(model, warp, 'input_img', self.numpy_inputs)
    blank = np.zeros(warp['input_specs']['input_frame'][0], dtype=np.uint8)
    self.run(blank, self.numpy_inputs['calib'][0], self.numpy_inputs['M_inv'])
    self.graph.warps.clear()

  def run(self, buf, calib, transform):
    start = time.perf_counter()
    self.numpy_inputs['calib'][0] = calib
    self.numpy_inputs['M_inv'][:] = transform
    self.graph.enqueue(input_frame=buf)
    output = self.graph.read()
    return output, time.perf_counter() - start


def driving(w, h):
  from openpilot.starpilot.models.catalog import DEFAULT_SMALL
  from openpilot.starpilot.models.runner import CatalogModelState, REQUIRED_OUTPUTS, Parser
  from openpilot.starpilot.models.personality_inputs import loaded_personality_inputs
  from openpilot.system.camerad.cameras.nv12_info import get_nv12_info

  class Scarab(CatalogModelState):
    def __init__(self):
      model, self.receipt = load('scarab')
      warp = warp_for('road', w, h)
      self.behavior_version = 'v16'
      self.chestnut = False
      self.model_id = DEFAULT_SMALL
      self.model_type = 'supercombo'
      self.parser = Parser()
      self.output_slices = slices(model)
      self.npy = {name: np.zeros(model['input_specs'][name][0], np.float32) for name in ('desire', 'traffic_convention', 'action_t')}
      self.npy['M_inv'] = np.zeros((2, 3, 3), np.float32)
      self.personality_inputs = loaded_personality_inputs(DEFAULT_SMALL, self.npy)
      self.prev_desire = np.zeros(8, np.float32)
      self.graph = NativeInference(model, warp, 'new_img', self.npy)

    def warmup(self):
      frames = {name: np.zeros(get_nv12_info(w, h)[3], np.uint8) for name in self.vision_input_names}
      self.run(frames, dict.fromkeys(self.vision_input_names, np.eye(3, dtype=np.float32)), {'desire_pulse': self.prev_desire})
      self.graph.reset()
      self.prev_desire.fill(0)

    def run(self, bufs, transforms, inputs, after_enqueue=None, *, timing=None, shared_warp=None):
      if shared_warp is not None:
        raise ValueError('Bundled inference requires its own camera warp')
      desire = inputs['desire_pulse'].copy()
      desire[0] = 0
      self.npy['desire'][:] = np.where(desire - self.prev_desire > 0.99, desire, 0)
      self.prev_desire[:] = desire
      for name in ('traffic_convention', 'action_t'):
        if name in inputs:
          self.npy[name][:] = inputs[name]
      for i, name in enumerate(self.vision_input_names):
        self.npy['M_inv'][i] = transforms[name]
      if timing is not None:
        timing.mark()
      self.graph.enqueue(timing=timing, frame=bufs['img'], big_frame=bufs['big_img'])
      if after_enqueue is not None:
        after_enqueue()
      if timing is not None:
        timing.mark()
      raw = self.graph.read()
      if timing is not None:
        timing.mark()
      parsed = self._parse([raw])
      if not REQUIRED_OUTPUTS <= parsed.keys() or not np.isfinite(np.concatenate(tuple(parsed.values()), axis=None)).all():
        raise ValueError('Invalid native model outputs')
      if os.getenv('SEND_RAW_PRED'):
        parsed['raw_pred'] = raw.copy()
      if timing is not None:
        timing.mark()
      return parsed

  model = Scarab()
  model.warmup()
  return model, model.receipt
