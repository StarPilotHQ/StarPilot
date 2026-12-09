"""Exercise real subprocess pipes, deadlines, sealed model and teardown on host."""
import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

from openpilot.starpilot.spot_monitor import dsp


@pytest.fixture
def runner(tmp_path, monkeypatch):
  path = tmp_path / 'dsp_runner'
  path.write_text('''#!/usr/bin/env python3
import os, sys, time, struct, fcntl
if sys.argv[1] == '--listener':
  if os.environ.get('LISTENER_EXIT'): sys.exit(13)
  time.sleep(60)
else:
  fd = int(sys.argv[1].rsplit('/', 1)[1])
  assert open(sys.argv[1], 'rb').read() == b'model'
  assert fcntl.fcntl(fd, getattr(fcntl, 'F_GET_SEALS', 1034)) & 8
  table = sys.stdin.buffer.read(3072)
  assert struct.unpack('<3f', table[:12]) == (TABLE0)
  print('147456 4 u8', flush=True)
  while True:
    raw = sys.stdin.buffer.read(147456)
    if not raw: break
    if len(raw) != 147456: raise RuntimeError('short batch')
    if raw[0] == 1: time.sleep(60)
    sys.stdout.buffer.write(struct.pack('<4f', 0, 3, 3, 0))
    sys.stdout.buffer.flush()
'''.replace('TABLE0', repr(tuple(float(v) for v in dsp.NORMALIZE[0, 0]))))
  path.chmod(0o755)
  monkeypatch.setattr(dsp, 'verify_runtime', lambda _: None)
  return tmp_path


def test_persistent_protocol_and_cleanup(runner):
  worker = dsp.DSPWorker(b'model', directory=runner)
  process, listener = worker.process, worker.listener
  assert process is not None and listener is not None
  children = (process, listener)
  try:
    for _ in range(2):
      np.testing.assert_array_equal(worker.infer(np.zeros((2, 128, 192, 3), np.uint8)), [[0, 3], [3, 0]])
  finally:
    worker.close()
  assert all(child.poll() is not None for child in children)
  worker.close()


def test_inference_timeout_and_cleanup(runner):
  worker = dsp.DSPWorker(b'model', directory=runner)
  process, listener = worker.process, worker.listener
  assert process is not None and listener is not None
  children = (process, listener)
  try:
    with pytest.raises(TimeoutError):
      worker.infer(np.ones((2, 128, 192, 3), np.uint8))
  finally:
    worker.close()
  assert all(child.poll() is not None for child in children)


def test_another_processs_listener_serves_the_dsp(runner, monkeypatch):
  # With the sign reader on the DSP the process manager runs the FastRPC listener, and V-ASM's own exits at once.
  monkeypatch.setenv('LISTENER_EXIT', '1')
  worker = dsp.DSPWorker(b'model', directory=runner)
  try:
    assert worker.listener is not None
    worker.listener.wait(timeout=5)
    np.testing.assert_array_equal(worker.infer(np.zeros((2, 128, 192, 3), np.uint8)), [[0, 3], [3, 0]])
  finally:
    worker.close()


def test_worker_exit_is_not_retried_as_cpu_inference(runner):
  worker = dsp.DSPWorker(b'model', directory=runner)
  try:
    process = worker.process
    assert process is not None
    process.kill()
    process.wait()
    with pytest.raises(RuntimeError, match='worker exited'):
      worker.infer(np.zeros((2, 128, 192, 3), np.uint8))
  finally:
    worker.close()


def test_bundled_runtime_and_source_hashes():
  dsp.verify_runtime()
  manifest = json.loads((dsp.ASSETS / 'runtime.json').read_text())
  source = Path(dsp.__file__).with_name('dsp_runner.cc')
  assert hashlib.sha256(source.read_bytes()).hexdigest() == manifest['source_sha256']


def test_a_float_batch_is_refused(runner):
  worker = dsp.DSPWorker(b'model', directory=runner)
  try:
    with pytest.raises(ValueError, match='NHWC'):
      worker.infer(np.zeros((2, 128, 192, 3), np.float32))
  finally:
    worker.close()


def test_the_table_matches_the_training_normalization():
  values = np.arange(256, dtype=np.float32)[:, None]
  np.testing.assert_array_equal(dsp.NORMALIZE[0], (values / 255 - dsp.MEAN) / dsp.STD)
