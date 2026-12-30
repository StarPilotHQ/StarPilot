"""Bundled QCOM inference using the catalog parser and the stock monitoring outputs."""

import base64
import io
import time
import os

import numpy as np

from openpilot.common.swaglog import cloudlog
from openpilot.starpilot.models.chronos_plan import _MetadataUnpickler
from openpilot.starpilot.models.runtime_bridge.execution import NativeInference
from openpilot.starpilot.models.runtime_bridge.native import load, load_download, selected_download


def slices(model):
  return _MetadataUnpickler(io.BytesIO(base64.b64decode(model['metadata']['metadata']['output_slices']))).load()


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


def small(w, h, selection=None, graph='scarab'):
  """Start a downloaded native build, or a pinned graph without a selection."""
  from openpilot.common.realtime import DT_MDL
  from openpilot.common.transformations.model import calib_from_wide_framing
  from openpilot.starpilot.models.catalog import DEFAULT_SMALL, SMALL_NAV
  from openpilot.starpilot.models.runner import BEHAVIOR_COND, CatalogModelState, REQUIRED_OUTPUTS, Parser
  from openpilot.starpilot.models.personality_inputs import loaded_personality_inputs
  from openpilot.starpilot.models.runtime_bridge.start_hold import StartHold
  from openpilot.system.camerad.cameras.nv12_info import get_nv12_info

  class NativeSmall(CatalogModelState):
    wide_calib = None

    def __init__(self):
      model, self.receipt = load(graph) if selection is None else load_download(selection)
      warp = warp_for('road', w, h)
      self.model_id, self.behavior_version = (DEFAULT_SMALL if graph == 'scarab' else graph, 'v16') if selection is None else (selection.small_id, selection.small_version)
      self.chestnut = False
      self.model_type = 'supercombo'
      self.parser = Parser()
      self.output_slices = slices(model)
      if (self.behavior_version in ('v14', 'v15', 'v16') and 'action' not in self.output_slices or
          model['metadata']['metadata'].get('view') not in (None, 'standard')):
        raise ValueError('Unsupported native model outputs or camera view')
      self.configure(model)
      self.npy = {name: np.zeros(shape, dtype) for name, (shape, dtype, _) in model['input_specs'].items()
                  if name != 'new_img' and f'next_{name}' not in model['output_specs']}
      if 'behavior_cond' in self.npy:
        self.npy['behavior_cond'][:] = BEHAVIOR_COND
      self.npy['M_inv'] = np.zeros((2, 3, 3), np.float32)
      self.personality_inputs = loaded_personality_inputs(self.model_id, self.npy)
      self.prev_desire = np.zeros(8, np.float32)
      self.graph = NativeInference(model, warp, 'new_img', self.npy)

    def configure(self, model):
      pass

    def pulse(self, desire):
      return np.where(desire - self.prev_desire > 0.99, desire, 0)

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
      self.npy['desire'][:] = self.pulse(desire)
      self.prev_desire[:] = desire
      for name, value in self.npy.items():
        if name not in ('desire', 'M_inv') and name in inputs:
          value[:] = inputs[name]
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

  class SmallNav(NativeSmall):
    """comma's small nav model: a map and road changes around the car, turn requests held while signaling, its own wide framing."""
    def configure(self, model):
      metadata = model['metadata']['metadata']
      if metadata.get('nav_mode') != 'around_car' or not {'nav_map', 'navigation'} <= model['input_specs'].keys():
        raise ValueError('Unexpected navigation inputs')
      self.wide_calib = calib_from_wide_framing(float(metadata['sbigmodel_fl']), float(metadata['sbigmodel_cy']))
      self.start = StartHold()

    def pulse(self, desire):
      pulsed = super().pulse(desire)
      pulsed[[1, 2]] = desire[[1, 2]]
      return pulsed

    def get_action_from_model(self, outputs, previous, lat_action_t, long_action_t, v_ego):
      action = super().get_action_from_model(outputs, previous, lat_action_t, long_action_t, v_ego)
      if self.start.holds(v_ego, float(outputs['action'][0, 1]), DT_MDL):
        action.desiredAcceleration = min(action.desiredAcceleration, 0.0)
        action.shouldStop = True
      return action

  model = SmallNav() if selection is None and graph == SMALL_NAV else NativeSmall()
  model.warmup()
  return model, model.receipt


def driving(w, h, graph='scarab'):
  if graph != 'scarab':
    return small(w, h, graph=graph)
  selection = selected_download()
  if selection is not None:
    try:
      return small(w, h, selection)
    except Exception:
      cloudlog.exception("selected small model load failed, using shipped Scarab")
  return small(w, h)
