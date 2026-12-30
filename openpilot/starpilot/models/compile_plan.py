"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""

"""Compile a supercombo that keeps its own history on the bundled tinygrad, into sunnypilot's compiled plan format."""
import argparse
from contextlib import contextmanager
import dataclasses
import hashlib
import json
from pathlib import Path
import pickle
import runpy
import struct
import sys
from unittest import mock

from openpilot.starpilot.models.chronos_plan import MAGIC

ALIGNMENT = 256


class Blob:
  def __init__(self):
    self.chunks: list[bytes] = []
    self.locations: dict[bytes, list[int]] = {}
    self.size = 0

  def add(self, data: bytes) -> list[int]:
    key = hashlib.sha256(data).digest()
    if key not in self.locations:
      start = self.size + -self.size % ALIGNMENT
      self.chunks += [bytes(start - self.size), data]
      self.locations[key], self.size = [start, start + len(data)], start + len(data)
    return self.locations[key]


@contextmanager
def recorded_kernels():
  """The compiled kernels of each JIT capture, by the capture's linear, before tinygrad turns them into queue commands."""
  import tinygrad.codegen.compile as codegen
  import tinygrad.engine.jit as jit

  kernels, compile_linear, sched_batches = {}, jit.compile_linear, codegen.sched_batches

  def recording(*args, **kwargs):
    batches = []

    def keep(linear, profile):
      batches.append(linear)
      return sched_batches(linear, profile)

    with mock.patch.object(codegen, "sched_batches", keep):
      compiled = compile_linear(*args, **kwargs | {"cache": False})
    kernels[compiled] = batches
    return compiled

  with mock.patch.object(jit, "compile_linear", recording):
    yield kernels


def whole(dims) -> list[int]:
  if any(int(x) != x for x in dims):
    raise ValueError(f"Unsupported launch size: {dims}")
  return [int(x) for x in dims]


def serialize(run, kernels, blob: Blob) -> dict:
  from tinygrad.dtype import AddrSpace
  from tinygrad.renderer import TinyELF
  from tinygrad.uop.ops import Ops

  _, expected, held, returned = run.captured.src
  if returned.src:
    raise ValueError("Compile outputs into output_buffers")
  first_held = sum(u.op is Ops.EXTERN for u in expected.toposort())
  bases: dict = {}
  inputs: dict = {}

  def describe(uop) -> dict:
    if uop.op is Ops.PARAM:
      inputs.setdefault(uop.arg.slot, {"dtype": repr(uop.dtype), "numel": int(uop.max_numel()), "device": uop.device})
      return {"input": uop.arg.slot}
    root, offset = uop, 0
    while root.op in (Ops.AFTER, Ops.BITCAST, Ops.SHRINK):
      if root.op is Ops.SHRINK:
        offset += root.src[1].arg * root.src[0].dtype.itemsize
      root = root.src[0]
    if root.op is Ops.EXTERN:
      root = held.src[root.arg.slot - first_held]
    if root.op is Ops.ALLOC:
      base, storage = root, root.dtype
    elif root.op is Ops.BUFFER:
      base, storage = root.buffer.base, root.dtype
      offset += root.buffer.offset
    else:
      raise ValueError(f"Unsupported kernel argument: {root.op}")
    index = bases.setdefault(id(base), (len(bases), base, storage))[0]
    return {"buffer": index, "offset": offset, "nbytes": int(uop.max_numel()) * uop.dtype.itemsize, "dtype": repr(uop.dtype)}

  calls, read, written, read_first = [], set(), set(), set()
  for call in kernels.src:
    program, arguments = call.src[0], [describe(argument) for argument in call.src[1:]]
    if program.op is Ops.PROGRAM:
      if any(p.addrspace is AddrSpace.ALU for p in program.kernel_params):
        raise ValueError("Plans don't support kernels that take a variable")
      elf, info = TinyELF.from_program(program), program.arg
      global_size, local_size = info.launch_dims(call)
      slots = {slot: index for index, slot in enumerate(info.globals)}
      calls.append({"kind": "program", "name": elf.name, "lib": blob.add(bytes(elf.lib)), "target": dataclasses.asdict(elf.target),
                    "signature": [[p.arg.name, slots[p.arg.slot], repr(p.dtype), [int(x) for x in p._shape]] for p in program.kernel_params],
                    "global_size": whole(global_size), "local_size": whole(local_size),
                    "globals": list(info.globals), "outs": list(info.outs), "ins": list(info.ins), "args": arguments})
      outs, ins = info.outs, info.ins
    elif program.op is Ops.STORE:
      calls.append({"kind": "copy", "args": arguments})
      outs, ins = (0,), (1,)
    else:
      raise ValueError(f"Unsupported call: {program.op}")
    read |= (reads := {arguments[i]["buffer"] for i in ins if "buffer" in arguments[i]})
    read_first |= reads - written
    written |= {arguments[i]["buffer"] for i in outs if "buffer" in arguments[i]}

  buffers = []
  for index, base, dtype in bases.values():
    scratch = getattr(base, "op", None) is Ops.ALLOC
    if scratch and index in read_first:
      raise ValueError("A kernel reads scratch memory before anything writes it")
    buffers.append({"nbytes": int(base.max_numel()) * dtype.itemsize if scratch else base.nbytes, "device": base.device, "dtype": repr(dtype)} |
                   ({"init": blob.add(bytes(base.as_memoryview()))} if index in read and not scratch else {}))
  names = list(expected.arg)
  return {"input_names": names, "buffers": buffers, "calls": calls, "returns": {"kind": "NoneType", "tensors": []}, "check": None,
          "inputs": [{"slot": slot, "name": names[slot] if slot < len(names) else None} | inputs[slot] for slot in sorted(inputs)]}


def write_plan(path, run, kernels, extras: dict) -> None:
  blob = Blob()
  part = serialize(run, kernels, blob)
  location = blob.add(pickle.dumps(extras, protocol=4))
  header = json.dumps({"parts": [{"key": "run", "blob": [0, blob.size], "header": part}], "extras": location}).encode()
  with open(path, "wb") as out:
    out.write(MAGIC + struct.pack("<Q", len(header)) + header + bytes(-(len(MAGIC) + 8 + len(header)) % ALIGNMENT))
    out.writelines(blob.chunks)


def check_starts(path: Path, version: str) -> None:
  """Start the finished file as modeld does, so a model it can't run fails here and not in every car."""
  from openpilot.starpilot.models.manager import RuntimeSelection
  from openpilot.starpilot.models.runtime_bridge import baked

  selection = RuntimeSelection("", path, version, small_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
  for camera in ((1928, 1208), (1344, 760)):
    baked.small(*camera, selection)
    print(f"Starts with a {camera[0]}x{camera[1]} camera")


def main() -> None:
  from openpilot.starpilot.models.runtime_bridge import native, plan

  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("--supercombo-onnx", type=Path, required=True)
  parser.add_argument("--output", type=Path, required=True)
  parser.add_argument("--behavior-version", required=True)
  parser.add_argument("--cache", type=Path, required=True)
  args = parser.parse_args()
  native.activate("driving", args.cache)
  from examples.openpilot import helpers

  with recorded_kernels() as kernels:
    def save(path, run, *, metadata, input_specs, output_specs):
      if "new_img" not in input_specs or not any(f"next_{name}" in output_specs for name in input_specs):
        raise ValueError("Native builds need a supercombo that takes new_img and returns its own next state")
      recorded, = kernels[run.captured.src[0]]
      write_plan(path, run, recorded, {"metadata": metadata, "input_specs": input_specs, "output_specs": output_specs})

    # compile_onnx.py compiles and benchmarks the model, then checks that the saved copy gives exactly the same outputs.
    helpers.save_artifact, helpers.load_artifact = save, lambda path: plan.load(Path(path).read_bytes())
    script = Path(helpers.__file__).with_name("compile_onnx.py")
    sys.argv = [str(script), str(args.supercombo_onnx), str(args.output)]
    runpy.run_path(str(script), run_name="__main__")
  check_starts(args.output, args.behavior_version)


if __name__ == "__main__":
  main()
