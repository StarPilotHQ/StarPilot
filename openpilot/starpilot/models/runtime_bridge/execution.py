"""Bind a fixed QCOM model once per recurrent state bank and camera buffer."""

from typing import Any
import numpy as np
from tinygrad import Tensor, dtypes
from tinygrad.device import Buffer
from tinygrad.engine.jit import _prepare_jit_inputs
from tinygrad import Device
from tinygrad.uop.ops import UOp


def bind(jit, **kwargs):
  buffers, variables, spec = _prepare_jit_inputs((), kwargs)
  if spec is not jit.captured.src[1] or variables:
    raise ValueError("Unexpected native input binding")
  return lambda: jit.run(buffers, variables)


def allocate_inputs(specs):
  tensors = {}
  for name, (shape, dtype, device) in specs.items():
    if device != 'QCOM' or dtype not in ('uint8', 'float16', 'float32'):
      raise ValueError("Unsupported baked input")
    size = int(np.prod(shape)) * np.dtype(dtype).itemsize
    buffer = Buffer(device, size, initial_value=bytes(size))
    tensors[name] = Tensor(UOp.from_buffer(buffer, getattr(dtypes, dtype))).reshape(tuple(shape))
  return tensors


class NativeInference:
  def __init__(self, model: dict, warp: dict, image: str, hosts: dict[str, np.ndarray]):
    self.model, self.warp, self.image = model, warp, image
    self.hosts = hosts
    self.matrix = Tensor(hosts['M_inv'], device='NPY')
    self.warps: dict[tuple, Any] = {}
    self.reset()

  def reset(self):
    self.inputs = allocate_inputs(self.model['input_specs'])
    self.outputs = allocate_inputs(self.model['output_specs'])
    self.readout = self.outputs['outputs']._buffer()
    self.uploads = [
      (self.inputs[key]._buffer().get_storage().host.view(fmt='B').mv, memoryview(x).cast("B")) for key, x in self.hosts.items() if key != 'M_inv'
    ]
    self.bank = 0
    self.policies: list[Any] = []
    self.warps.clear()

  def enqueue(self, timing=None, **frames):
    pointers = tuple((name, np.frombuffer(buf.data, dtype=np.uint8).ctypes.data) for name, buf in frames.items())
    if pointers not in self.warps:
      buffers = {}
      for (name, ptr), buf in zip(pointers, frames.values(), strict=True):
        shape, _, device = self.warp['input_specs'][name]
        if len(np.frombuffer(buf.data, dtype=np.uint8)) < shape[0]:
          raise ValueError("Short camera frame")
        buffers[name] = Tensor.from_blob(ptr, tuple(shape), dtype='uint8', device=device)
      self.warps[pointers] = bind(self.warp['run'], M_inv=self.matrix, **buffers)
    Device["QCOM"].synchronize()
    for dst, src in self.uploads:
      dst[:] = src
    warped = self.warps[pointers]()
    if timing is not None:
      timing.mark()
    if not self.policies:
      self.inputs[self.image] = warped
      for _ in range(2):
        self.policies.append(bind(self.model['run'], output_buffers=self.outputs, **self.inputs))
        for name in self.inputs:
          nxt = 'next_' + name
          if nxt in self.outputs:
            self.inputs[name], self.outputs[nxt] = self.outputs[nxt], self.inputs[name]
    elif self.inputs[self.image]._buffer() is not warped._buffer():
      raise RuntimeError("Native warp changed its output allocation")
    self.policies[self.bank]()
    self.bank ^= 1

  def read(self):
    data = np.frombuffer(self.readout.as_memoryview(), dtype=np.float32)
    if not np.isfinite(data).all():
      raise ValueError("Nonfinite native model output")
    return data
