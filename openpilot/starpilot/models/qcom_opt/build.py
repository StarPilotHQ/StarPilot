"""Compile a small model for the native QCOM runtime with comma's Adreno optimizer and StarPilot's bounded wait."""
import argparse
import ctypes
import os
from pathlib import Path
import runpy
import sys
import tempfile

FLAGS = {'DEV': 'QCOM', 'IMAGE': '1', 'FLOAT16': '1', 'NOLOCALS': '1', 'JIT_BATCH_SIZE': '0',
         'OPENPILOT_HACKS': '1', 'OPENPILOT_QCOM_OPT': '1'}
GUARD = 'starpilot_bounded_wait'


def bound_waits(library: Path) -> None:
  from tinygrad.codegen import hcq2
  from tinygrad.dtype import dtypes
  from tinygrad.runtime.support.c import DLL
  from tinygrad.uop.ops import UOp

  DLL._loaded_['starpilot_wait'] = ctypes.CDLL(str(library))

  @hcq2.uopfunc
  def fence(slot, tl):
    return UOp.native(GUARD, dtype=dtypes.u64).call(tl.index(0), slot.index(0).load()).sink()

  hcq2.hcq_fence = fence


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('onnx', type=Path)
  parser.add_argument('output', type=Path)
  parser.add_argument('--tinygrad', type=Path, required=True)
  parser.add_argument('--guard', type=Path, required=True)
  args = parser.parse_args()

  here = str(Path(__file__).resolve().parent)
  if os.environ.get('OPENPILOT_QCOM_OPT') != '1' or here not in sys.path:
    path = os.pathsep.join((str(args.tinygrad.resolve()), here))
    os.execve(sys.executable, [sys.executable, *sys.argv], {**os.environ, **FLAGS, 'PYTHONPATH': path})

  bound_waits(args.guard.resolve())
  from examples.openpilot.helpers import allocate_inputs, benchmark, dump_pickle, load_artifact

  with tempfile.TemporaryDirectory(dir=args.output.resolve().parent) as folder:
    compiled = Path(folder) / 'model.safetensors'
    sys.argv = ['compile_onnx.py', str(args.onnx), str(compiled), '--benchmark-runs', '5']
    runpy.run_path(str(args.tinygrad / 'examples/openpilot/compile_onnx.py'), run_name='__main__')
    artifact = load_artifact(compiled)
    # Weights and scratch buffers are only allocated by the first run.
    benchmark(artifact['run'], output_buffers=allocate_inputs(artifact['output_specs']), **allocate_inputs(artifact['input_specs']))
    dump_pickle(artifact, args.output)
  if GUARD.encode() not in args.output.read_bytes():
    raise RuntimeError('Built graph does not use the bounded wait')


if __name__ == '__main__':
  main()
