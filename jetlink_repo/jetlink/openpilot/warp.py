"""
Copyright (c) 2026-, Zeph Leggett.

This file is part of jetlink and is licensed under the MIT License.
See the LICENSE file in the root directory for more details.

The comma-side warp: openpilot's own, where it lives, what loads it, how the
frame loop runs it (Warp), and the small model's reset for a fallback.

The warp stays on the comma (see model_state). openpilot's modeld runs it as
a JIT of its own, driving_warp_{w}x{h}_tinygrad, one per camera, and the link
runs the same file: both camera frames in as one (2, frame size) uint8
input_frame, their transforms as one (2, 3, 3) M_inv, and out the
(2, 6, 128, 256) uint8 frame the link sends. The fork's adapter says where it
is. Nothing compiles one at runtime: a device without one runs the small
model.

It comes in two formats, by the file's suffix, each written and read by its
own tinygrad: a pickled TinyJit (.pkl), and since openpilot of 2026-12
tinygrad's jit_save (.safetensors). Each has a class here (_Pickled, _Saved)
for what jetlink takes from the JIT's insides; the rest is one path.

load() is what stands between a bad file and the car.

tinygrad is the fork's, and only modeld has it: every import of it here is
inside the function that needs it.
"""
from __future__ import annotations

import ctypes
import json
import pickle
from functools import partial
from pathlib import Path

# what the warp's TinyJit was captured with: sorted(kwargs) of modeld's call
WARP_INPUT_NAMES = ['M_inv', 'input_frame']
# KGSL allocation flags (msm_kgsl.h) for memory the GPU's accesses snoop the
# CPU's caches on, mapped write-back: KGSL_MEMFLAGS_IOCOHERENT, which
# tinygrad's kgsl bindings lack, and KGSL_CACHEMODE_WRITEBACK (3 << 26). See
# Warp
COHERENT_WRITEBACK = (1 << 31) | (3 << 26)
# the newer format's suffix; any other is a pickle
SAVED_SUFFIX = '.safetensors'


def init_device(log) -> None:
  """Bring the GPU up now, on the caller's thread, and turn tinygrad's
  compile pool off for the process.

  tinygrad initialises the device on its first kernel run and spawns a libusb
  event thread doing it. A thread created after config_realtime_process(7, 54)
  inherits SCHED_FIFO 54 and the core-7 pin and preempts the frame loop,
  enough to drop ~5% of frames. Failure is not a reason to refuse the accelerator.
  """
  try:
    # modeld never needs the pool (engine/worker.py), and its PARALLEL idle
    # interpreters' handler threads would inherit FIFO 54 on core 7
    from tinygrad.helpers import PARALLEL
    PARALLEL.value = 0
  except Exception:
    log.exception("jetlink: could not turn tinygrad's compile pool off")
  try:
    from tinygrad.tensor import Tensor
    Tensor([0.0]).realize()
  except Exception:
    log.exception("jetlink: could not bring the gpu up before modeld goes realtime")


class Warps:
  """The warps this device's checkout has, where the fork's adapter says."""

  def __init__(self, op):
    self.op = op
    # nothing makes a warp at runtime and the checkout's are there before
    # manager, so the answer holds for the life of the process; the UI asks
    # at 5 Hz
    self._built: bool | None = None

  def geometry(self) -> tuple[int, int, int, int]:
    """(cam_w, cam_h, model_w, model_h) for this device: the warp modeld
    loads. If the link's model disagrees, load() raises and the drive is
    small-model."""
    return tuple(self.op.camera())

  def path(self, cam_w: int, cam_h: int, model_w: int, model_h: int) -> Path:
    return Path(self.op.warp_path(cam_w, cam_h, model_w, model_h))

  def is_cached(self, cam_w: int, cam_h: int, model_w: int, model_h: int) -> bool:
    """Is there a warp for this geometry? Presence only: one from an
    incompatible tinygrad raises in load()."""
    return self.path(cam_w, cam_h, model_w, model_h).is_file()

  def built(self) -> bool:
    """Is there a warp for this device's camera? Without one the link cannot
    run the large model, which the offroad alert says (status.NO_WARP)."""
    if self._built is None:
      self._built = self.is_cached(*self.geometry())
    return self._built

  def load(self, cam_w: int, cam_h: int, model_w: int, model_h: int) -> dict:
    """The warp as openpilot's own loader returns it: {'run': its TinyJit,
    'input_specs': {name: (shape, dtype, device)}}. Raises if it is not there
    or is not one the frame loop can run.

    modeld's big-model load is wrapped in the fallback to the small model, and a
    warp that cannot be trusted must not reach the car.
    """
    path = self.path(cam_w, cam_h, model_w, model_h)
    if not path.is_file():
      raise RuntimeError(f"no warp for {cam_w}x{cam_h} -> {model_w}x{model_h} at {path}")
    try:
      warp = (_read_saved if path.suffix == SAVED_SUFFIX else _read_pickled)(path)
    except Exception as e:
      # the other format's tinygrad, another version's file, or one cut short
      raise RuntimeError(f"{path.name} does not load with this tinygrad: {type(e).__name__}: {e}") from e
    if not isinstance(warp, dict) or not {'run', 'input_specs'} <= warp.keys():
      raise RuntimeError(f"{path.name} is not a driving warp: {type(warp).__name__}")

    # a JIT pickled before TinyJit captured loads fine and computes nothing; one
    # captured under other names raises JitError on the first frame of a drive
    if getattr(warp['run'], 'captured', None) is None:
      raise RuntimeError("the warp was saved before it captured; it computes nothing")
    capture = _capture(warp['run'])
    if capture.names != WARP_INPUT_NAMES:
      raise RuntimeError(f"the warp expects {capture.names}, the frame loop passes {WARP_INPUT_NAMES}")
    specs = warp['input_specs']
    frames, tfm = tuple(specs['input_frame'][0]), tuple(specs['M_inv'][0])
    if len(frames) != 2 or frames[0] != 2 or tfm != (2, 3, 3):
      raise RuntimeError(f"the warp takes frames {frames} and transforms {tfm}, not two of each")
    if capture.made != (2, 6, model_h // 2, model_w // 2):
      raise RuntimeError(f"the warp makes {capture.made}, not a {model_w}x{model_h} model's input")
    return warp


def _read_pickled(path: Path):
  with open(path, 'rb') as f:
    return pickle.load(f)


def _read_saved(path: Path) -> dict:
  """openpilot's load_artifact, which is in tinygrad's examples: the JIT, and
  what compile_warp.py wrote beside it as JSON."""
  from tinygrad.engine.jit import jit_load
  from tinygrad.nn.state import safe_load_metadata
  metadata = safe_load_metadata(path)[2].get('__metadata__', {})
  if not {'jit', 'input_specs'} <= metadata.keys():
    raise ValueError("no warp in it")
  specs = {name: (tuple(shape), dtype, device) for name, (shape, dtype, device) in json.loads(metadata['input_specs']).items()}
  return {'run': jit_load(path), 'input_specs': specs}


def _capture(jit) -> _Pickled | _Saved:
  """What the frame loop needs of a captured TinyJit's insides, by the shape
  the tinygrad in use gives them."""
  return (_Pickled if hasattr(jit.captured, 'ret') else _Saved)(jit)


class _Pickled:
  """A CapturedJit: it holds the tensor it returns, and replays when called."""

  def __init__(self, jit):
    self._jit = jit
    self.names = list(getattr(jit.captured, 'expected_names', []))
    self.made = tuple(getattr(jit.captured.ret, 'shape', ()))

  def output(self):
    """The buffer the warp writes, coherent (make_coherent) on a comma. For
    before the first call, which links the JIT to its address."""
    out = self._jit.captured.ret.uop.base.buffer
    if out.device.startswith('QCOM'):
      make_coherent(out)
    return out

  def replay(self, inputs):
    """The call for a frame, once the JIT has run: the capture over `inputs`,
    with none of TinyJit's checks."""
    return partial(self._jit.captured, inputs, {})


class _Saved:
  """A graph, SINK(the kernels, the inputs, the storage the JIT holds, what it
  returns): tinygrad's jit_save format, and any TinyJit since."""

  def __init__(self, jit):
    self._jit = jit
    _, inputs, held, ret = jit.captured.src
    self.names = list(inputs.arg)
    # a single tensor, or it is no warp: a sink of several has no shape
    self.made = tuple(ret.shape) if ret.op.name != 'SINK' else ()
    self._base = ret.base if self.made else None
    self._held = self._base is not None and any(self._base is b for b in held.src)

  def output(self):
    """As _Pickled's. jit_load reads all the JIT holds into one allocation and
    the output is a piece of it, which cannot move by itself: on a comma the
    graph gets a buffer of its own for it instead."""
    if not self._held:
      raise RuntimeError("the warp's output is not a buffer it holds")
    if not self._base.buffer.device.startswith('QCOM'):
      return self._base.buffer
    from tinygrad.device import Buffer
    old = self._base.buffer
    return self._write_to(Buffer(old.device, old.nbytes, opaque=coherent_memory(old.device, old.nbytes)))

  def _write_to(self, out):
    """Have the JIT write `out`: put it in the graph for the buffer it holds,
    as jit_load puts that one there. Before the first call."""
    from tinygrad.uop.ops import UOp
    new = UOp.from_buffer(out, self._base.dtype)
    self._jit.captured = self._jit.captured.substitute({self._base: new}, walk=True)
    _, _, held, ret = self._jit.captured.src
    # else the frames it warps land in the old buffer, and the link sends the same one forever
    if ret.base is not new or not any(b is new for b in held.src):
      raise RuntimeError("the warp's output could not be moved")
    return out

  def replay(self, inputs):
    """As _Pickled's: _TinyJit.run without what it does around the kernels, a
    check for inputs the JIT also holds (these are the frame loop's own) and a
    graph rewrite to hand back the same output tensor."""
    from tinygrad.engine.realize import run_linear
    linked, captured = self._jit._linked, self._jit.captured
    if linked is None:
      raise RuntimeError("the warp has not run: it is not linked")
    return partial(run_linear, linked, dict(captured.arg), (*inputs, *captured.src[2].src), jit=True)


class Warp:
  """The warp as modeld's frame loop runs it: start() with two camera buffers
  and their transforms, wait(), and `output` holds the warped frame, where the
  link sends it from.

  openpilot's warp takes both frames as one buffer, so start() copies the
  camera buffers in, as modeld does, and the transforms beside them. Two
  things the JIT alone does not do, measured on the comma:
  - Its output lives in GPU memory the CPU reads through its cache. tinygrad
    maps a QCOM buffer write-combined, which the CPU reads uncached: copying
    the 393 KB out takes 2.9 ms, the kernel's copy straight from that mapping
    7.3 ms. The Adreno 630 is IO-coherent, so KGSL memory flagged IOCOHERENT
    and write-back is right to read once the GPU is done: 0.22 ms for the
    kernel's copy, the GPU's own time unchanged. It moves before the first
    call, which links the JIT to its buffers' addresses.
  - TinyJit prepares and checks every call's inputs, a graph rewrite per
    input: 0.97 ms of a 1.93 ms call. Every frame's inputs are the same two
    buffers, which start() writes into, so they are checked once, by the
    warm-up's calls through TinyJit, and a frame replays the capture.
  Both numbers are the pickled format's; the saved one does the same two
  things, not yet measured on a comma.

  The warm-up, the link of the JIT and its first runs, is paid here rather
  than on modeld's frame loop.
  """

  def __init__(self, warp: dict, frame_size: int):
    import numpy as np
    from tinygrad.device import Device
    from tinygrad.tensor import Tensor
    jit, specs = warp['run'], warp['input_specs']
    (frames_shape, _, _), (tfm_shape, _, _) = specs['input_frame'], specs['M_inv']
    # what it reads of each camera buffer: modeld's frame_copy_size, short of
    # the buffer's end
    self._frame_size = frames_shape[1]
    if self._frame_size > frame_size:
      raise RuntimeError(f"the warp reads {self._frame_size} bytes a frame, past a {frame_size} byte camera buffer")
    capture = _capture(jit)
    out = capture.output()
    self._device = out.device
    # the two buffers every frame passes, written in place by start()
    self._tensors = {name: Tensor(np.zeros(shape, dtype=dtype), device=device).realize()
                     for name, (shape, dtype, device) in specs.items()}
    for _ in range(2):
      jit(**self._tensors)
    self.wait = Device[self._device].synchronize
    self.wait()
    self.output = out.as_memoryview(allow_zero_copy=True)
    self._frames = np.frombuffer(self._view('input_frame'), dtype=np.uint8).reshape(frames_shape)
    self._at = [self._frames[i].ctypes.data for i in range(2)]
    self._tfm = np.frombuffer(self._view('M_inv'), dtype=np.float32).reshape(tfm_shape)
    self._replay = capture.replay([self._tensors[name].uop.base for name in WARP_INPUT_NAMES])
    # this warp as tables the CPU runs, by transforms (gather_map)
    self._tables: dict[bytes, GatherMap] = {}

  def _view(self, name: str) -> memoryview:
    """The CPU's view of an input buffer, not a copy of it."""
    return self._tensors[name].uop.base.buffer.as_memoryview(allow_zero_copy=True)

  def start(self, frame: int, big_frame: int, tfm, big_tfm) -> None:
    """Warp the camera buffers at these addresses under their transforms.
    `output` is the frame once wait() returns, until the next start(). The
    GPU is idle here: every start() is waited for before the next."""
    ctypes.memmove(self._at[0], frame, self._frame_size)
    ctypes.memmove(self._at[1], big_frame, self._frame_size)
    self._tfm[0] = tfm
    self._tfm[1] = big_tfm
    self._replay()


  def start_rows(self, frame: int, big_frame: int, tfm, big_tfm, ranges) -> None:
    """start(), copying in only what the warp reads: `ranges` is, for each
    camera, the (offset, length) byte ranges of its buffer that hold the
    crop's rows. For a frame the ISP is still writing (ahead.AheadWarp): its
    other rows are not there yet, and are the last frame's meanwhile."""
    for at, source, spans in zip(self._at, (frame, big_frame), ranges, strict=True):
      for offset, length in spans:
        length = min(length, self._frame_size - offset)
        if length > 0:
          ctypes.memmove(at + offset, source + offset, length)
    self._tfm[0] = tfm
    self._tfm[1] = big_tfm
    self._replay()


  def gather_map(self, tfm, big_tfm) -> GatherMap:
    """This warp under these transforms (float32 arrays) as a table the CPU
    can run (GatherMap), to be learned a pass at a time. The same table each
    time for the same transforms, so what is learned outlives a hand-back
    and the join after it. Two are kept: the one in use, and the one being
    learned once calibration has moved."""
    key = tfm.tobytes() + big_tfm.tobytes()
    table = self._tables.get(key)
    if table is None:
      if len(self._tables) >= 2:
        self._tables.pop(next(iter(self._tables)))
      table = self._tables[key] = GatherMap(self, tfm, big_tfm)
    return table

  def run_on(self, frames, tfm, big_tfm):
    """The warp of `frames`, both cameras' bytes as one (2 x frame size)
    array, as a copy: for learning a GatherMap, never a driving frame."""
    import numpy as np
    self._frames.reshape(-1)[:] = frames
    self._tfm[0] = tfm
    self._tfm[1] = big_tfm
    self._replay()
    self.wait()
    return np.frombuffer(self.output, dtype=np.uint8).copy()

  @property
  def frame_size(self) -> int:
    return self._frame_size


class GatherMap:
  """A warp under one pair of transforms as a table: for every byte of its
  output, which byte of which camera's buffer it is. With it the CPU makes
  the warped frame by lookup, 0.4 ms a camera on a comma, with no GPU: a GPU
  busy with driver monitoring holds an early warp up for milliseconds.

  The table is learned from the warp's own JIT, not written beside it: the
  JIT warps three frames whose bytes are the three bytes of their own
  position, which reads back where every output byte comes from, then a
  frame of all 255s, which shows the bytes it fills from nothing, and last a
  random frame, which the table must reproduce exactly. A warp that blends
  pixels fails that check and is `refused`: it stays on the GPU. One pass a
  step(), each about a warp's work, so learning fits between frames.
  """
  PASSES = 5

  def __init__(self, warp, tfm, big_tfm):
    import numpy as np
    self._warp = warp
    self._tfm = (np.array(tfm, dtype=np.float32), np.array(big_tfm, dtype=np.float32))
    self._pass = 0
    self._bytes: list = []
    self.ready = False
    self.refused: str | None = None
    self._index: list = []
    self._filled: list = []

  @staticmethod
  def _patterns(warp):
    """The learning frames, made once a warp: position byte 0, 1 and 2, all
    255s, and noise."""
    import numpy as np
    made = getattr(warp, '_gather_patterns', None)
    if made is None:
      n = 2 * warp.frame_size
      at = np.arange(n, dtype=np.uint32)
      made = [(at >> shift).astype(np.uint8) for shift in (0, 8, 16)]
      made.append(np.full(n, 255, np.uint8))
      made.append(np.random.default_rng(0).integers(0, 256, n, dtype=np.uint8))
      warp._gather_patterns = made
    return made

  @classmethod
  def prepare(cls, warp) -> None:
    """Make the learning frames now: 16 MB of arrays, tens of ms to fill,
    which must not land on a driving frame. For the thread that builds the
    model state, before the frame loop has it."""
    cls._patterns(warp)

  def step(self) -> bool:
    """One learning pass on the GPU, about a warp's work: the only part
    that uses the warp. True once every pass is in and finish() can make
    the table (or there is nothing left to do)."""
    if self.ready or self.refused is not None or self._pass >= self.PASSES:
      return True
    patterns = self._patterns(self._warp)
    self._bytes.append(self._warp.run_on(patterns[self._pass], *self._tfm))
    self._pass += 1
    return self._pass >= self.PASSES

  def finish(self) -> None:
    """The table from the passes, or `refused`. A few ms of arithmetic that
    uses nothing of the warp: not for whoever holds it."""
    import numpy as np
    if self.ready or self.refused is not None or len(self._bytes) < self.PASSES:
      return
    patterns = self._patterns(self._warp)
    b0, b1, b2, ones, noise = self._bytes
    self._bytes = []
    size = self._warp.frame_size
    index = b0.astype(np.int64) | (b1.astype(np.int64) << 8) | (b2.astype(np.int64) << 16)
    filled = ones != 255                       # not a byte of the frame: what the warp writes where it has none
    index[filled] = 0
    expect = patterns[4][index]
    expect[filled] = ones[filled]
    if not np.array_equal(expect, noise):
      self.refused = 'the warp is not a lookup of single pixels'
      return
    half = len(index) // 2
    tables, fills = [], []
    for cam in range(2):
      part = index[cam * half:(cam + 1) * half] - cam * size
      mask = filled[cam * half:(cam + 1) * half]
      if ((part < 0) | (part >= size))[~mask].any():
        self.refused = "a camera's half of the output reads the other camera"
        return
      part[mask] = 0
      tables.append(part)
      fills.append((np.flatnonzero(mask), ones[cam * half:(cam + 1) * half][mask]) if mask.any() else None)
    self._index, self._filled = tables, fills
    self.ready = True

  def rows(self, stride: int, height: int) -> list[tuple[int, int]]:
    """For each camera, the first and one past the last Y row the table reads."""
    out = []
    for index in self._index:
      y = index[index < stride * height]
      out.append((int(y.min() // stride), int(y.max() // stride) + 1) if len(y) else (0, height))
    return out

  def take(self, frame, big_frame, out) -> None:
    """The warped frame into `out` (2 x half the output, uint8), from the
    two camera buffers as arrays."""
    import numpy as np
    for cam, source in enumerate((frame, big_frame)):
      np.take(source, self._index[cam], out=out[cam], mode='wrap')
      if self._filled[cam] is not None:
        where, values = self._filled[cam]
        out[cam][where] = values


def make_coherent(out) -> None:
  """Move a QCOM buffer to coherent_memory(), which the CPU reads through its
  cache once the GPU is done (see Warp).

  For an adapter's model_warp too. Move a buffer before the first call of
  the JIT that writes it: that call links its address into the JIT, which
  would keep writing the memory this frees."""
  if getattr(out, '_base', None) is not None:
    # a piece of a larger buffer, as jit_load's are: tinygrad would drop the
    # new memory and keep the old, without a word
    raise RuntimeError("a view of another buffer cannot be made coherent by itself")
  mem = coherent_memory(out.device, out.nbytes)
  out.deallocate()
  out.allocate(opaque=mem)


def coherent_memory(device: str, nbytes: int):
  """KGSL memory flagged IOCOHERENT and write-back, for a Buffer's `opaque`.
  Raises if the kernel keeps either flag back (the allocation's record holds
  its answer): write-back memory that is not coherent reads stale frames."""
  from tinygrad.device import Device
  dev = Device[device]
  # tinygrad moved KGSL allocation from QCOMDevice._gpu_alloc to its iface (2026-11)
  iface = getattr(dev, 'iface', None)
  alloc, free = (iface.alloc, iface.free) if iface is not None else (dev._gpu_alloc, dev._gpu_free)
  mem = alloc(nbytes, flags=COHERENT_WRITEBACK)
  if mem.meta[0].flags & COHERENT_WRITEBACK != COHERENT_WRITEBACK:
    free(mem)
    raise RuntimeError(f"the GPU driver kept back IO-coherent memory (flags {mem.meta[0].flags:#x})")
  return mem


def reset_queues(queues, arrays, prev_desire=None):
  """A small model's reset, captured now: `queues`, its tensors on the GPU,
  zeroed by one TinyJit, then `prev_desire` and each numpy array in `arrays`
  in place. Every buffer keeps its identity, which the model's own JIT is
  linked to, and the reset allocates and compiles nothing, so it may run on
  the frame thread. What an adapter's small_reset returns."""
  from tinygrad import Tensor, TinyJit
  queues, arrays = tuple(queues), tuple(arrays)

  @TinyJit
  def clear():
    Tensor.realize(*(q.assign(0) for q in queues))

  # TinyJit captures on its second call, and one with nothing to run raises
  # there. Its kernels compile here, after init_device() turned the compile
  # pool off
  if queues:
    for _ in range(3):
      clear()

  def reset():
    if queues:
      clear()
    if prev_desire is not None:
      prev_desire.fill(0)
    for array in arrays:
      array.fill(0)

  return reset


def reset_for_stock(state, prev_desire=None):
  """The reset of stock modeld's ModelState layout, captured now, as its warmup
  zeroes it: the recurrent state on the GPU (input_queues named by
  state_pairs) and the one packed host buffer (packed_input), and the desire
  edge. `state` is the ModelState, or a modeld_v2 native bundle's adapter,
  which keeps the same layout.

  Since openpilot 1.0 (commaai/openpilot#39534) each state trades buffers with
  its next_ output after every frame, so the one the next frame reads may be
  either: both are zeroed. Before it, the output is a view of the state."""
  outputs = getattr(state, 'outputs', {})
  queues = [q for name, next_name in state.state_pairs.items() for q in (state.input_queues[name], outputs.get(next_name))
            if q is not None]
  return reset_queues(queues, (state.packed_input,), prev_desire)


def prepare_reset(model):
  """Capture the small model's reset before driving, keeping its JIT's buffer identities.

  Its history is stale after the Jetson ran, so a fallback starts from the
  zero history modeld's warmup leaves it at. Nothing is allocated or compiled
  on the failure frame, so never through modeld_v2's reset_warmup_buffers(),
  which compiles on it. jetlink's own, for an adapter without small_reset
  (interface.ModelSide).

  The small model is whatever the fork's modeld runs, and each keeps its
  history its own way. Stock modeld's ModelState, and a modeld_v2 native
  bundle's adapter: the recurrent state on the GPU (state_pairs) and one
  packed host buffer (packed_input), as their warmup zeroes them. A modeld_v2
  legacy bundle's adapter: history queues on the GPU, and numpy inputs. Any
  other ModelState with input_queues (StarPilot's): every queue on the GPU,
  and its numpy inputs (numpy_inputs, or npy); its own _reset_state() makes
  new tensors, which its JIT is not linked to. The fork's tests pin those names.
  """
  adapter = getattr(model, 'adapter', None)
  keeper = model if adapter is None else adapter
  prev_desire = getattr(model, 'prev_desire', None)
  if adapter.is_native if adapter is not None else hasattr(model, 'state_pairs'):
    return reset_for_stock(keeper, prev_desire)
  queues = [q for q in keeper.input_queues.values() if q.device != 'NPY']
  arrays = (keeper.numpy_inputs if hasattr(keeper, 'numpy_inputs') else keeper.npy).values()
  return reset_queues(queues, arrays, prev_desire)
