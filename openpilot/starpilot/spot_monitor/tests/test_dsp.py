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
import sys, time, struct, fcntl
if sys.argv[1] == '--listener':
  time.sleep(60)
else:
  fd = int(sys.argv[1].rsplit('/', 1)[1])
  assert open(sys.argv[1], 'rb').read() == b'model'
  assert fcntl.fcntl(fd, getattr(fcntl, 'F_GET_SEALS', 1034)) & 8
  print('147456 4', flush=True)
  while True:
    raw = sys.stdin.buffer.read(589824)
    if not raw: break
    if len(raw) != 589824: raise RuntimeError('short batch')
    if raw[:4] == struct.pack('<f', 1): time.sleep(60)
    sys.stdout.buffer.write(struct.pack('<4f', 0, 3, 3, 0))
    sys.stdout.buffer.flush()
''')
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
      np.testing.assert_array_equal(worker.infer(np.zeros((2, 128, 192, 3), np.float32)), [[0, 3], [3, 0]])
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
      worker.infer(np.ones((2, 128, 192, 3), np.float32))
  finally:
    worker.close()
  assert all(child.poll() is not None for child in children)


def test_worker_exit_is_not_retried_as_cpu_inference(runner):
  worker = dsp.DSPWorker(b'model', directory=runner)
  try:
    process = worker.process
    assert process is not None
    process.kill()
    process.wait()
    with pytest.raises(RuntimeError, match='worker exited'):
      worker.infer(np.zeros((2, 128, 192, 3), np.float32))
  finally:
    worker.close()


def test_bundled_runtime_and_source_hashes():
  dsp.verify_runtime()
  manifest = json.loads((dsp.ASSETS / 'runtime.json').read_text())
  source = Path(dsp.__file__).with_name('dsp_runner.cc')
  assert hashlib.sha256(source.read_bytes()).hexdigest() == manifest['source_sha256']
