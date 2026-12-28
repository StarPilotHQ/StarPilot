from collections import OrderedDict

from tinygrad.tensor import Tensor
from tinygrad.engine import jit as jit_module
from tinygrad.helpers import disable_gc


class AdmittedReplay:
  """Reuse validated bindings only while the exact captured graph and input UOps remain unchanged."""
  def __init__(self, jit):
    self.jit = jit
    self.cache = OrderedDict()
    self.epoch = None

  def __getattr__(self, name):
    return getattr(self.jit, name)

  def clear(self):
    self.cache.clear()
    self.epoch = None

  def reset(self):
    self.clear()
    return self.jit.reset()

  @disable_gc()
  def __call__(self, *args, **kwargs):
    try:
      return self._run(*args, **kwargs)
    except Exception:
      self.clear()
      raise

  def _run(self, *args, **kwargs):
    captured = self.jit.captured
    modern = hasattr(self.jit, 'run')
    epoch = (captured, captured.src[0] if modern else captured._linear) if captured is not None else None
    if self.epoch is None or epoch is None or any(a is not b for a, b in zip(epoch, self.epoch, strict=True)):
      if modern and self.epoch is not None:
        self.jit.free_intermediates()
      self.clear()
      self.epoch = epoch
    if (args or not kwargs or any(value.__class__ is not Tensor for value in kwargs.values()) or
        captured is None or self.jit.cnt < 2 or not jit_module.JIT or jit_module.capturing):
      return self.jit(*args, **kwargs)
    ordered = tuple(sorted(kwargs.items()))
    key = tuple((name, id(value), id(value.uop)) for name, value in ordered)
    if (entry := self.cache.get(key)) is not None:
      tensors, uops, names, info, inputs, variables = entry
      valid = (captured.src[1] is info if modern else
               tuple(captured.expected_names) == names and tuple(captured.expected_input_info) == info)
      if (valid and
          all(value is old and value.uop is uop and uop.is_realized
              for (_, value), old, uop in zip(ordered, tensors, uops, strict=True))):
        self.cache.move_to_end(key)
        result = self.jit.run(inputs, variables) if modern else captured(inputs, variables)
        self.jit.cnt += 1
        return result
      del self.cache[key]
    result = self.jit(*args, **kwargs)
    if modern:
      inputs, variables, info = jit_module._prepare_jit_inputs((), kwargs)
      names = ()
      valid = captured.src[1] is info
    else:
      inputs, variables, names, info = jit_module._prepare_jit_inputs((), kwargs)
      valid = captured.expected_names == names and captured.expected_input_info == info
    if not variables and self.jit.captured is captured and valid:
      self.cache[key] = (tuple(value for _, value in ordered), tuple(value.uop for _, value in ordered),
                         tuple(names), info if modern else tuple(info), inputs, variables)
      if len(self.cache) > 32:
        self.cache.popitem(last=False)
    return result


def enable_replay(model):
  replays = []
  for name in ('warp_enqueue', 'run_policy'):
    jit = getattr(model, name)
    if type(jit) is jit_module._TinyJit:
      replay = AdmittedReplay(jit)
      setattr(model, name, replay)
      replays.append(replay)
  model._laboratory_replays = tuple(replays)


def keep_mapped_image_on_qcom(model):
  """Collapse the private host staging copies in a verified stateful QCOM policy."""
  from openpilot.starpilot.models.runtime_bridge.runtime import selected_legacy

  if (not selected_legacy() or model.chestnut or not model.onnx_history or model.queue_device != "QCOM" or
      model.warp_device != "QCOM" or not model.metadata["model"].get("mapped_image_input")):
    return
  jit = model.run_policy
  if type(jit) is not jit_module._TinyJit or (capture := jit.captured) is None:
    return

  from tinygrad.dtype import dtypes
  from tinygrad.engine.realize import get_call_arg_uops
  from tinygrad.runtime.support.hcq2 import HCQInfo
  from tinygrad.uop.ops import Ops

  linear = capture.linear
  if len(linear.src) != 4:
    return
  scalar_copy, stage, upload, submit = (item.without_after for item in linear.src)
  if (any(call.op is not Ops.CALL or call.body.op is not Ops.COPY or len(call.src) != 3
          for call in (scalar_copy, stage, upload)) or
      submit.op is not Ops.CALL or not isinstance(info := submit.arg.aux, HCQInfo) or info.device != ("QCOM",)):
    return
  host, warped = stage.src[1:]
  mapped, staging_input = upload.src[1:]
  if (host.device, warped.device, mapped.device, staging_input.device) != ("CPU", "QCOM", "QCOM", "CPU"):
    return
  if any(arg.dtype != dtypes.uint8 or arg.shape != warped.shape for arg in (host, warped, mapped, staging_input)):
    return
  if warped.op is not Ops.PARAM or mapped.op is not Ops.PARAM:
    return
  names = capture.expected_names
  if (not 0 <= warped.arg.slot < len(names) or names[warped.arg.slot] != "warped" or
      not 0 <= mapped.arg.slot < len(names) or names[mapped.arg.slot] != "mapped_gpu_image"):
    return
  host_view = host.contiguous_view()
  if host_view is None or host_view != staging_input.contiguous_view():
    return
  scratch, _ = host_view
  independent = (*get_call_arg_uops(scalar_copy), *get_call_arg_uops(submit),
                 *(arg for arg, _, _ in info.inputs))
  if any(arg.storage_base is scratch for arg in independent):
    return
  if (not isinstance(capture.ret, tuple) or len(capture.ret) != 1 or
      not isinstance(capture.ret[0], Tensor) or capture.ret[0].device != "QCOM"):
    return

  # Keep the runtime's COPY dispatch and synchronization, the mapped destination,
  # and the original guarded policy submission.
  direct = upload.replace(src=(upload.body, mapped, warped))
  capture.linear = linear.replace(src=(linear.src[0], direct, linear.src[3]))
