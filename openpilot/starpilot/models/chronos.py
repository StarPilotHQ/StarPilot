"""
Chronos camera and state wiring adapted from sunnypilot's MIT-licensed
NativeTinygradAdapter and light_frame by James Vecellio-Grant and contributors.
"""
import base64
import hashlib
import io
import math
import mmap
import os
from pathlib import Path
from typing import TYPE_CHECKING, cast

import numpy as np
from tinygrad import Tensor
from tinygrad.device import Buffer
from tinygrad.uop.ops import UOp

from openpilot.common.transformations.camera import get_view_frame_from_calib_frame, view_frame_from_device_frame
from openpilot.common.transformations.orientation import rot_from_euler
from openpilot.starpilot.models.chronos_plan import (
  ChronosPlan, ChronosRelease, STANDARD_WARP_SHA256, _MetadataUnpickler, frame_part, host_shapes, pack_layout, read_part,
)
from openpilot.starpilot.models.parser import Parser
from openpilot.starpilot.models.road_context import ROAD_CONTEXT_WIDTH
from openpilot.starpilot.models.runner import CatalogModelState, REQUIRED_OUTPUTS
from openpilot.system.camerad.cameras.nv12_info import get_nv12_info


if TYPE_CHECKING:
  from openpilot.starpilot.models.runtime_bridge.legacy_types import LegacyBuffer, LegacyBufferFactory, LegacyUOpFactory


SEND_RAW_PRED = os.getenv("SEND_RAW_PRED")
LIGHT_INTRINSICS = np.array([[1000., 0., 256.], [0., 1000., 200.], [0., 0., 1.]])
CALIB_FROM_LIGHT = np.linalg.inv((LIGHT_INTRINSICS @ get_view_frame_from_calib_frame(0, 0, 0, 0))[:, :3])
WARP_PART = {(1344, 760): 1, (1928, 1208): 3}


def light_warp_matrix(calibration, intrinsics):
  return (intrinsics @ view_frame_from_device_frame @ rot_from_euler(calibration) @ CALIB_FROM_LIGHT).astype(np.float32)


class ChronosModelState(CatalogModelState):
  chestnut = False
  behavior_version = "v16"
  queue_device = warp_device = "QCOM"
  camera_warp_descriptor = last_warp = None

  def __init__(self, cam_w: int, cam_h: int, path: Path, release: ChronosRelease, *, road_context: bool = False):
    part_index = WARP_PART[(cam_w, cam_h)]
    offsets = np.cumsum((0, *release.part_sizes))
    with path.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as payload:
      if len(payload) != release.size or hashlib.sha256(payload).hexdigest() != release.sha256:
        raise ValueError("Chronos package does not match the qualified release")
      model, extras = read_part(payload[:offsets[1]])
      if road_context:
        if extras["metadata"]["metadata"].get("view") not in (None, "standard"):
          raise ValueError("Unsupported road-context camera view")
        for i, digest in enumerate(STANDARD_WARP_SHA256, start=1):
          if hashlib.sha256(payload[offsets[i]:offsets[i+1]]).hexdigest() != digest:
            raise ValueError("Road-context camera warp digest mismatch")
      input_specs = extras["input_specs"]
      output_specs = extras["output_specs"]
      self.has_road_context = road_context
      if road_context != ("speed_limit" in input_specs) or (
          road_context and input_specs["speed_limit"] != ((1, ROAD_CONTEXT_WIDTH), "<f4", "QCOM")):
        raise ValueError("Unexpected road context input contract")
      road, _ = read_part(payload[offsets[part_index]:offsets[part_index+1]])
      light, _ = read_part(payload[offsets[part_index+1]:offsets[part_index+2]])
      self.plan = ChronosPlan(*frame_part(model, road, light, extras))
    self.state_pairs = {name: f"next_{name}" for name in input_specs if f"next_{name}" in output_specs}
    shapes = host_shapes({name: shape for name, (shape, _, _) in input_specs.items()}, self.state_pairs)
    offsets, size = pack_layout(shapes, 0)
    packed = np.zeros(size, dtype=np.uint8)
    self.host = Tensor(packed, device="NPY")
    self.npy = {name: np.ndarray(shape, dtype=np.float32, buffer=packed, offset=offsets[name])
                for name, shape in ({"tfm": (2, 3, 3)} | shapes).items()}
    self.state = {name: Tensor(np.zeros(input_specs[name][0], dtype=input_specs[name][1]), device="QCOM").realize()
                  for name in self.state_pairs}
    self.outputs = {"outputs": Tensor(np.zeros(output_specs["outputs"][0], np.float32), device="QCOM").realize()}
    for name, next_name in self.state_pairs.items():
      tensor = self.state[name]
      view = cast("LegacyBuffer", tensor._buffer()).view(math.prod(input_specs[name][0]), tensor.dtype, 0).ensure_allocated()
      self.outputs[next_name] = Tensor(cast("LegacyUOpFactory", UOp).from_buffer(view)).reshape(tensor.shape)
    # Preserve the input-slot order in the source plan.
    self.outputs = {name: self.outputs[name] for name in output_specs}
    metadata = extras["metadata"]["metadata"]
    self.output_slices = _MetadataUnpickler(io.BytesIO(base64.b64decode(metadata["output_slices"]))).load()
    if not REQUIRED_OUTPUTS <= self.output_slices.keys() or self.output_slices["action"] != slice(2062, 2066):
      raise ValueError("Chronos is missing its qualified driving outputs")
    self.parser = Parser()
    stride, y_height, uv_height, _ = get_nv12_info(cam_w, cam_h)
    self.frame_buf_size = stride * (y_height + uv_height)
    if any(spec["numel"] != self.frame_buf_size for spec in road[0]["inputs"] if spec["name"] in ("frame", "big_frame")):
      raise ValueError("Chronos camera buffer does not match its compiled warp")
    self._camera_blob_cache: dict[int, Tensor] = {}
    self.prev_desire = np.zeros_like(self.npy["desire"])
    self.turn_frames = 0
    self.turn_repulse = self.state["state_desire_q"].shape[0] - 2
    self.light_transform = np.zeros((3, 3), dtype=np.float32)

  def move_warp_output(self, coherent_warp) -> None:
    raise ValueError("Chronos has no shareable standalone camera warp")

  def _camera(self, frame):
    ptr = np.frombuffer(frame.data, dtype=np.uint8).ctypes.data
    if ptr not in self._camera_blob_cache:
      self._camera_blob_cache[ptr] = Tensor.from_blob(ptr, (self.frame_buf_size,), dtype="uint8", device="QCOM")
    return self._camera_blob_cache[ptr]

  def _infer(self, road, wide):
    self.plan.run({"host": self.host, "frame": road, "big_frame": wide, **self.state}, self.outputs)
    raw = self.outputs["outputs"].numpy()
    if not np.isfinite(raw).all():
      raise ValueError("Chronos output not finite")
    parsed = self.parser.parse_outputs({key: raw[:, section].copy() for key, section in self.output_slices.items()})
    if parsed and not np.isfinite(np.concatenate(tuple(parsed.values()), axis=None)).all():
      raise ValueError("Chronos parsed output not finite")
    # The parser works on copies. Preserve the original device output across frame reuse
    # only when the modelV2 publisher is configured to include raw predictions.
    if SEND_RAW_PRED:
      parsed["raw_pred"] = raw.flatten()
    return parsed

  def warmup(self) -> None:
    frame = Tensor(np.zeros(self.frame_buf_size, dtype=np.uint8), device="QCOM").realize()
    self.npy["tfm"][:] = np.eye(3, dtype=np.float32)
    self.npy["light_tfm"][0] = self.npy["tfm"][0]
    self._infer(frame, frame)
    for tensor in self.state.values():
      buffer = cast("LegacyBuffer", tensor._buffer())
      zeros = cast("LegacyBufferFactory", Buffer)("NPY", buffer.nbytes // tensor.dtype.itemsize, tensor.dtype, initial_value=bytes(buffer.nbytes))
      buffer.copy_from(zeros)

  def run(self, bufs, transforms, inputs, after_enqueue=None, *, shared_warp=None, timing=None):
    if shared_warp is not None:
      raise ValueError("Chronos uses its own fused road, wide and light warps")
    desire = inputs["desire_pulse"].copy()
    desire[0] = 0
    if desire[1] or desire[2]:
      self.turn_frames += 1
      if self.turn_frames % self.turn_repulse == 0:
        desire[1:3] = 0
    else:
      self.turn_frames = 0
    self.npy["desire"][:] = np.where(desire - self.prev_desire > .99, desire, 0)
    self.prev_desire[:] = desire
    self.npy["tfm"][0] = transforms["img"]
    self.npy["tfm"][1] = transforms["big_img"]
    self.npy["light_tfm"][0] = self.light_transform
    for name in ("action_t", "traffic_convention"):
      self.npy[name][:] = inputs[name]
    if self.has_road_context:
      self.npy["speed_limit"][:] = inputs["speed_limit"]
    output = self._infer(self._camera(bufs["img"]), self._camera(bufs["big_img"]))
    if after_enqueue is not None:
      after_enqueue()
    return output
