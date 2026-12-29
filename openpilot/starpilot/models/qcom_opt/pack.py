"""Convert a compiled artifact to the native runtime envelope."""
import sys

from examples.openpilot.helpers import allocate_inputs, benchmark, dump_pickle, load_artifact

if __name__ == '__main__':
  artifact = load_artifact(sys.argv[1])
  inputs = allocate_inputs(artifact['input_specs'])
  if 'output_specs' in artifact:
    inputs['output_buffers'] = allocate_inputs(artifact['output_specs'])
  # Weights and scratch buffers are only allocated by the first run.
  benchmark(artifact['run'], **inputs)
  dump_pickle(artifact, sys.argv[2])
