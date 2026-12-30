"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""

"""Rebuild sunnypilot's compiled model plans on the bundled tinygrad, with StarPilot's bounded submission wait.

A plan holds GPU kernels and weights as plain data. A tinygrad update can need changes here, never a recompiled model."""
import dataclasses

import numpy as np

from openpilot.starpilot.models.chronos_plan import _dtype, _program_uop, read_part

DEVICE = "QCOM"


def _bound_waits():
  """Stock tinygrad submits anyway once its wait times out. Every graph compiled after this waits like the bundled ones."""
  from tinygrad.codegen import hcq2
  from tinygrad.dtype import dtypes
  from tinygrad.uop.ops import UOp, uopfunc

  @uopfunc
  def hcq_fence(slot, tl):
    tl = tl.replace(arg=dataclasses.replace(tl.arg, volatile=True))
    return UOp.native("starpilot_bounded_wait", dtype=dtypes.u64).call(tl.index(0), slot.index(0).load()).sink()

  hcq2.hcq_fence = hcq_fence


def _require_bounded_waits(linear):
  from tinygrad.uop.ops import Ops

  if not linear.src:
    raise ValueError("Plan has no submission")
  for call in (submission.without_after for submission in linear.src):
    host = [u.src[-1].arg for u in call.toposort(enter_calls=True) if u.op is Ops.PROGRAM and u.arg.target.device == "CPU"]
    # Stock tinygrad's own wait reads the clock.
    if call.arg.hcq is None or not any(b"starpilot_bounded_wait" in binary for binary in host) or any(b"clock_gettime" in binary for binary in host):
      raise ValueError("Plan submission has no bounded wait")


def _buffers(header, blob):
  from tinygrad.device import Buffer

  arena = Buffer(DEVICE, len(blob), preallocate=True)
  arena.host[:] = blob
  written = {call["args"][i].get("buffer") for call in header["calls"] for i in (call["outs"] if call["kind"] == "program" else (0,))}
  buffers = []
  for index, entry in enumerate(header["buffers"]):
    size, (start, end) = entry["nbytes"], entry.get("init", (0, 0))
    if entry["device"] != DEVICE or "init" in entry and not 0 <= start < end == start + size <= len(blob):
      raise ValueError("Unsupported plan buffer")
    # Identical weights share one range of the file, so a buffer the kernels write needs its own copy.
    buffers.append(arena.view(size, start) if "init" in entry and index not in written else
                   Buffer(DEVICE, size, initial_value=blob[start:end] if "init" in entry else None).ensure_allocated())
  return buffers


def load(data: bytes) -> dict:
  from openpilot.starpilot.models.runtime_bridge.execution import allocate_inputs
  from tinygrad.codegen.compile import compile_linear
  from tinygrad.dtype import dtypes
  from tinygrad.engine.jit import _prepare_jit_inputs, _TinyJit
  from tinygrad.uop.ops import Ops, UOp

  (header, blob), extras = read_part(data)
  input_specs, output_specs = ({name: (tuple(shape), np.dtype(dtype).name, device) for name, (shape, dtype, device) in extras[key].items()}
                               for key in ("input_specs", "output_specs"))
  bound, variables, expected = _prepare_jit_inputs((), {**allocate_inputs(input_specs), "output_buffers": allocate_inputs(output_specs)})
  inputs = {spec["slot"]: spec for spec in header["inputs"]}
  if (header["returns"] != {"kind": "NoneType", "tensors": []} or variables or list(expected.arg) != header["input_names"] or
      not set(inputs) <= set(range(len(bound))) or
      any((bound[slot].device, bound[slot].max_numel(), bound[slot].dtype) != (spec["device"], spec["numel"], _dtype(spec["dtype"]))
          for slot, spec in inputs.items())):
    raise ValueError("Plan does not match its declared inputs and outputs")

  bases = [UOp.from_buffer(buffer, _dtype(entry["dtype"])) for buffer, entry in zip(_buffers(header, blob), header["buffers"], strict=True)]

  def argument(described):
    if "input" in described:
      spec = inputs[described["input"]]
      return UOp.param(described["input"], _dtype(spec["dtype"]), spec["numel"], spec["device"])
    base, dtype, offset, nbytes = bases[described["buffer"]], _dtype(described["dtype"]), described["offset"], described["nbytes"]
    if offset == 0 and nbytes == header["buffers"][described["buffer"]]["nbytes"] and dtype == base.dtype:
      return base
    return (base if base.dtype.itemsize == 1 else base.bitcast(dtypes.uint8)).shrink(((offset, offset + nbytes),)).bitcast(dtype)

  calls = []
  for call in header["calls"]:
    arguments = [argument(described) for described in call["args"]]
    if call["kind"] == "program" and call["target"]["device"] == DEVICE:
      calls.append(_program_uop(call, bytes(blob[slice(*call["lib"])])).call(*arguments))
    elif call["kind"] == "copy":
      calls.append(arguments[0].store_call(arguments[1]))
    else:
      raise ValueError("Unsupported plan call")

  _bound_waits()
  linear = compile_linear(UOp(Ops.LINEAR, src=tuple(calls)), beam=0)
  _require_bounded_waits(linear)
  run = _TinyJit(None, UOp.sink(linear, expected, UOp.sink(), UOp.sink(), arg=()))
  return {"run": run, "metadata": extras["metadata"], "input_specs": input_specs, "output_specs": output_specs}
