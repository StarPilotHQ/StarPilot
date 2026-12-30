"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""

"""The pinned Sunny Chronos QCOM plan, with StarPilot's bounded submission guard."""
import bisect
import builtins
import dataclasses
import io
import itertools
import json
import math
import pickle
import struct
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
  from openpilot.starpilot.models.runtime_bridge.legacy_types import LegacyBufferFactory, LegacyJitModule, LegacyUOpFactory

MAGIC = b"SPTGPLN1"
METADATA_TYPES = ("slice", "tuple", "list", "dict", "set", "frozenset", "complex")
CHRONOS_FORMAT = "sunny_chronos_qcom_v1"
ROAD_CONTEXT_FORMAT = "sunny_road_context_qcom_v1"
PLAN_FORMAT = "sunny_plan_qcom_v1"
STANDARD_WARP_SHA256 = (
  "d776c72125156b5dd3eb59768409401e28c8a52a3a619cd3b9f02c10a156fda6",
  "580fadf61ded34b4b19f0ba1f5e4b61c0ea489ca34a0952ccf2878593e3f68c4",
  "a3f13ed12e087817a86afd48b2496c66c4f61a1925065b676b2945e81fabaacd",
  "44700f3533abb3e65232c8aca46b48384a59218545ed6bb505c5d4762204359b",
)
WARP_PART_SIZES = (3699072, 1851239, 7924864, 3964263)


@dataclasses.dataclass(frozen=True)
class ChronosRelease:
  sha256: str
  size: int
  part_sizes: tuple[int, ...]
  chunk_count: int = 3


# A release package is sunnypilot's compiled model plan, byte for byte, followed by the shared road and light warp parts.
CHRONOS_RELEASES = {
  "chronos": ChronosRelease("5d8d09419fe0aaffbf145243b76eab866fecb37718c37ce42894112629a668f0", 132877253,
                            (115437815, *WARP_PART_SIZES)),
  "chronos-1-1": ChronosRelease("654c5ee06fada6b972224b0a5a834dc9200686f1f71f90853417f2a89066a4d9", 132888517,
                                (115449079, *WARP_PART_SIZES)),
}


class _MetadataUnpickler(pickle.Unpickler):
  def find_class(self, module, name):
    if module == "builtins" and name in METADATA_TYPES:
      return getattr(builtins, name)
    raise pickle.UnpicklingError(f"{module}.{name} is not allowed in model metadata")


def road_context_release(row: dict) -> ChronosRelease:
  size = row["artifact_size"]
  model_size = size - sum(WARP_PART_SIZES)
  if not 0 < model_size <= 512 * 1024**2:
    raise ValueError("Invalid road-context plan size")
  return ChronosRelease(row["artifact_sha256"], size, (model_size, *WARP_PART_SIZES), row["artifact_chunk_count"])


def read_part(data):
  if data[:8] != MAGIC:
    raise ValueError("Invalid Chronos plan magic")
  end = 16 + struct.unpack_from("<Q", data, 8)[0]
  header = json.loads(data[16:end])
  blob = memoryview(data)[end + -end % 256:]
  part, = header["parts"]
  if part["key"] != "run":
    raise ValueError("Unexpected Chronos plan entry")
  metadata = _MetadataUnpickler(io.BytesIO(blob[slice(*header["extras"])])).load()
  return (part["header"], blob[slice(*part["blob"])]), metadata


def _dtype(text):
  from tinygrad.dtype import dtypes
  name = {"dtypes.bool":"bool", "dtypes.f16":"float16", "dtypes.f32":"float32",
          "dtypes.i32":"int32", "dtypes.i64":"int64", "dtypes.i8":"int8", "dtypes.u8":"uint8",
          "dtypes.uchar":"uint8", "dtypes.uint8":"uint8"}[text]
  return getattr(dtypes, name)


def _allocate_buffers(header, blob):
  from tinygrad.device import Buffer
  buffers = []
  for entry in header["buffers"]:
    dtype = _dtype(entry["dtype"])
    assert entry["nbytes"] % dtype.itemsize == 0
    data = bytes(blob[slice(*entry["init"])]) if "init" in entry else None
    buffers.append(cast("LegacyBufferFactory", Buffer)(entry["device"], entry["nbytes"] // dtype.itemsize, dtype,
                          initial_value=data).ensure_allocated())
  return buffers


def _fields(what, /, **values):  # a tinygrad dataclass built or replaced with the fields it has today: a dropped field is fine, a new required one is not
  known = {field.name for field in dataclasses.fields(what)}
  values = {name: value for name, value in values.items() if name in known}
  return what(**values) if isinstance(what, type) else dataclasses.replace(what, **values)


def _program_uop(call: dict, lib: bytes):
  from tinygrad.helpers import Target
  from tinygrad.uop.ops import KernelInfo, Ops, ProgramInfo, UOp
  parameters = []
  for name, compact_slot, dtype, shape in call["signature"]:
    parameter = UOp.param(call["globals"][compact_slot], _dtype(dtype), math.prod(shape))
    image = (shape[0], shape[1]) if len(shape) == 3 and shape[2] == 4 else None
    parameters.append(parameter.replace(arg=_fields(parameter.arg, name=name, image=image)))
  info = _fields(ProgramInfo, global_size=tuple(call["global_size"]), local_size=tuple(call["local_size"]), params=tuple(parameters),
                 globals=tuple(call["globals"]), outs=tuple(call["outs"]), ins=tuple(call["ins"]), target=_fields(Target, **call["target"]))
  return UOp(Ops.PROGRAM, src=(UOp(Ops.SINK, arg=KernelInfo(name=call["name"])), UOp(Ops.LINEAR, src=tuple(parameters)),
                               UOp(Ops.SOURCE, arg=""), UOp(Ops.BINARY, arg=lib)), arg=info)


class ChronosPlan:
  def __init__(self, header, blob):
    import tinygrad.engine.jit as jit
    from tinygrad.device import Buffer
    from tinygrad.dtype import dtypes
    from tinygrad.uop.ops import Ops, UOp

    if header["returns"] != {"kind": "NoneType", "tensors": []}:
      raise ValueError("Unexpected Chronos fused result")
    inputs = {spec["slot"]: spec for spec in header["inputs"]}
    buffers = _allocate_buffers(header, blob)
    factory = cast("LegacyUOpFactory", UOp)
    bases = [factory.from_buffer(buffer) for buffer in buffers]

    def argument(described: dict):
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
      if call["kind"] == "program":
        calls.append(_program_uop(call, bytes(blob[slice(*call["lib"])])).call(*arguments))
      else:
        calls.append(arguments[1].param_like(1).copy_to_device(arguments[0].device).call(*arguments))
    # allocate gpu buffers
    allocate = cast("LegacyBufferFactory", Buffer)
    stand_ins = {slot: factory.from_buffer(allocate(spec["device"], spec["numel"], _dtype(spec["dtype"])).ensure_allocated())
                 for slot, spec in inputs.items()}
    input_uops = [stand_ins[slot] for slot in range(len(stand_ins))]
    legacy_jit = cast("LegacyJitModule", jit)
    linear = legacy_jit.compile_linear(UOp(Ops.LINEAR, src=tuple(calls)), beam=0, cache=False, input_uops=input_uops)

    captured = legacy_jit.CapturedJit(None, linear, header["input_names"], [])
    self.captured = captured
    self.buffers = buffers
    from openpilot.starpilot.models.runtime_bridge import runtime
    from openpilot.starpilot.models.runtime_bridge.capture import protect_capture
    protect_capture(self, runtime._guard(False))


  def run(self, inputs, outputs):
    uops = [tensor.uop for _, tensor in sorted(inputs.items())]
    uops.extend(tensor.uop for tensor in outputs.values())
    self.captured(uops, {})


def pack_layout(shapes: dict[str, tuple], frame_size: int) -> tuple[dict[str, int], int]:
  offsets, offset = {}, 0
  for name, shape in ({"tfm": (2, 3, 3)} | shapes).items():
    offsets[name], offset = offset, offset + -(-math.prod(shape) * 4 // 128) * 128
  return offsets | {"frames": offset}, offset + 2 * frame_size

EXTRA_WARPS = {"light_img": "light_tfm"}
SPLIT_FRAMES = ("big_frame", "frame")

def host_shapes(input_shapes: dict[str, tuple], states) -> dict[str, tuple]:
  shapes = {name: shape for name, shape in input_shapes.items() if name not in states and name != "new_img" and name not in EXTRA_WARPS}
  return shapes | {tfm: (1, 3, 3) for img, tfm in EXTRA_WARPS.items() if img in input_shapes}


class _Blobs:  # the model's and the warp's blobs as one address space, for a part whose ranges span both files
  def __init__(self, *blobs):
    self.blobs, self.starts = blobs, list(itertools.accumulate([0] + [len(blob) for blob in blobs[:-1]]))

  def __getitem__(self, span: slice):
    index = bisect.bisect_right(self.starts, span.start) - 1
    return self.blobs[index][span.start - self.starts[index]:span.stop - self.starts[index]]


def frame_part(model_part, warp_part, light_part, extras):
  model, model_blob = model_part
  warp, warp_blob = warp_part
  light, light_blob = light_part
  states = sorted(name for name in extras["input_specs"] if f"next_{name}" in extras["output_specs"])
  host = host_shapes({name: shape for name, (shape, _, _) in extras["input_specs"].items()}, states)
  extra = [("light_img", "light_tfm", light, light_blob)]
  offsets, packed = pack_layout(host, 0)
  shift = len(model_blob)
  buf_base, blob_base = [len(model["buffers"]) + len(warp["buffers"])], [len(model_blob) + len(warp_blob)]
  for _, _, part, blob in extra:
    buf_base.append(buf_base[-1] + len(part["buffers"]))
    blob_base.append(blob_base[-1] + len(blob))
  upload, u8 = buf_base[-1], repr(_dtype("dtypes.uint8"))
  extra_at = {img: (part, buf_base[i], blob_base[i], tfm) for i, (img, tfm, part, _) in enumerate(extra)}

  def view(name: str, nbytes: int, dtype: str) -> dict:
    return {"buffer": upload, "offset": offsets[name], "nbytes": nbytes, "dtype": dtype}
  outputs = sorted(s["slot"] for s in model["inputs"] if s["name"] is None)
  frame_specs = {s["name"]: s for _, _, part, _ in [(None, None, warp, None), *extra] for s in part["inputs"] if s["name"] in SPLIT_FRAMES}
  names = sorted(["host", *states, *frame_specs])
  slots = {s["slot"]: names.index(s["name"]) for s in model["inputs"] if s["name"] in states} | \
          {slot: len(names) + i for i, slot in enumerate(outputs)}
  def warped(part: dict, base: int) -> dict:
    returned = part["returns"]["tensors"][0]
    return {k: v for k, v in returned.items() if k != "shape"} | {"buffer": returned["buffer"] + base}
  model_inputs = {s["slot"]: {"input": slots[s["slot"]]} if s["slot"] in slots else
                  warped(warp, len(model["buffers"])) if s["name"] == "new_img" else
                  warped(extra_at[s["name"]][0], extra_at[s["name"]][1]) if s["name"] in extra_at else
                  view(s["name"], s["numel"] * _dtype(s["dtype"]).itemsize, s["dtype"]) for s in model["inputs"]}
  def warp_inputs(part: dict, tfm: str) -> dict:
    return {s["slot"]: {"input": names.index(s["name"])} if s["name"] in frame_specs else
            view(tfm, s["numel"] * _dtype(s["dtype"]).itemsize, s["dtype"]) for s in part["inputs"]}

  def remap(calls: list, inputs: dict, buffers: int, lib: int) -> list:
    return [call | ({"lib": [call["lib"][0] + lib, call["lib"][1] + lib]} if "lib" in call else {}) |
            {"args": [dict(inputs[a["input"]]) if "input" in a else a | {"buffer": a["buffer"] + buffers} for a in call["args"]]} for call in calls]
  header = {"input_names": names, "returns": {"kind": "NoneType", "tensors": []}, "check": None,
            "inputs": [{"slot": names.index("host"), "name": "host", "dtype": u8, "numel": packed, "device": "NPY"}] +
                      [s | {"slot": slots[s["slot"]]} for s in model["inputs"] if s["slot"] in slots] +
                      [s | {"slot": names.index(name)} for name, s in frame_specs.items()],
            "buffers": model["buffers"] + [b | ({"init": [b["init"][0] + d, b["init"][1] + d]} if "init" in b else {})
                                           for part, d in ((warp, shift), *((p, bb) for p, _, bb, _ in extra_at.values())) for b in part["buffers"]] +
                       [{"nbytes": packed, "device": model["inputs"][0]["device"], "dtype": u8}],
            "calls": [{"kind": "copy", "args": [{"buffer": upload, "offset": 0, "nbytes": packed, "dtype": u8}, {"input": names.index("host")}]}] +
                     remap(warp["calls"], warp_inputs(warp, "tfm"), len(model["buffers"]), shift) +
                     [c for p, b0, bb, tfm in extra_at.values() for c in remap(p["calls"], warp_inputs(p, tfm), b0, bb)] +
                     remap(model["calls"], model_inputs, 0, 0)}
  return header, _Blobs(model_blob, warp_blob, light_blob)
