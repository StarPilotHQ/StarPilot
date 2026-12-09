"""Bounded, persistent SNPE worker; DSP is the only permitted inference runtime."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import select
import subprocess
import tempfile
import time

import numpy as np


ASSETS = Path(__file__).resolve().parents[3] / 'starpilot/assets/vision_models/vasm'
MEAN = np.asarray((0.485, 0.456, 0.406), dtype=np.float32)
STD = np.asarray((0.229, 0.224, 0.225), dtype=np.float32)
# Per-channel uint8 -> normalized float32, built with the same float32 steps as
# (image.astype(float32) / 255 - MEAN) / STD, so a lookup gives identical bits. The runner receives this exact table
# once at start and expands each uint8 batch with it: a quarter of the bytes through the pipe, no float pass in Python.
NORMALIZE = ((np.arange(256, dtype=np.float32)[:, None] / 255 - MEAN) / STD).reshape(1, 256, 3)
HANDSHAKE = b'147456 4 u8\n'


def verify_runtime(directory: Path = ASSETS) -> None:
  manifest = json.loads((directory / 'runtime.json').read_text())
  for name, digest in manifest['files'].items():
    if Path(name).name != name:
      raise ValueError('Invalid DSP runtime manifest')
    path = directory / name
    if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
      raise ValueError(f'V-ASM DSP runtime changed: {name}')


class DSPWorker:
  def __init__(self, raw_model: bytes, *, directory: Path = ASSETS):
    self.process: subprocess.Popen[bytes] | None = None
    self.listener: subprocess.Popen[bytes] | None = None
    self.errors = tempfile.TemporaryFile()
    try:
      verify_runtime(directory)
      env = dict(os.environ, LD_LIBRARY_PATH=str(directory), ADSP_LIBRARY_PATH=f'{directory};/;/dsp/cdsp')
      runner = str(directory / 'dsp_runner')
      # Our own FastRPC listener, unless one already serves the DSP: with the sign reader on the DSP the process
      # manager runs one (vision_dsp_listener), and a second exits at once. The runner works with either, so only the
      # runner's handshake and replies decide whether the worker is up.
      self.listener = subprocess.Popen([runner, '--listener'], env=env, stdout=subprocess.DEVNULL, stderr=self.errors)
      # The C++ worker waits for DSP availability; no fixed initialization sleep.
      fd = os.memfd_create('vasm', os.MFD_ALLOW_SEALING)
      try:
        with os.fdopen(os.dup(fd), 'wb') as model:
          model.write(raw_model)
          # Linux UAPI values: standalone Python builds may omit these names.
        fcntl.fcntl(fd, getattr(fcntl, 'F_ADD_SEALS', 1033), 0x0f)
        self.process = subprocess.Popen([runner, f'/proc/self/fd/{fd}'], env=env, pass_fds=(fd,),
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.errors, bufsize=0)
        for fd_ in self._pipes():
          os.set_blocking(fd_, False)
        deadline = time.monotonic() + 8.0
        self._write(memoryview(np.ascontiguousarray(NORMALIZE, dtype='<f4')).cast('B'), deadline)
        header = bytearray()
        while len(header) < 64 and not header.endswith(b'\n'):
          header.extend(self._read(1, deadline))
        if header != HANDSHAKE:
          raise RuntimeError(f'Invalid VASM DSP handshake: {header!r}')
      finally:
        os.close(fd)
    except Exception:
      self.close()
      raise

  def _pipes(self) -> tuple[int, int]:
    process = self.process
    if process is None or process.stdin is None or process.stdout is None:
      raise RuntimeError('V-ASM DSP worker closed')
    return process.stdin.fileno(), process.stdout.fileno()

  def _wait(self, *, writing: bool, deadline: float) -> int:
    stdin, stdout = self._pipes()
    if self.process is None or self.process.poll() is not None:
      self.errors.seek(0)
      raise RuntimeError(f'V-ASM DSP worker exited: {self.errors.read(2048).decode(errors="replace")}')
    fd = stdin if writing else stdout
    remaining = deadline - time.monotonic()
    if remaining <= 0:
      raise TimeoutError('V-ASM DSP inference timed out')
    readable, writable, _ = select.select([] if writing else [fd], [fd] if writing else [], [], remaining)
    if not (writable if writing else readable):
      raise TimeoutError('V-ASM DSP inference timed out')
    return fd

  def _read(self, count: int, deadline: float) -> bytes:
    result = bytearray()
    while len(result) < count:
      chunk = os.read(self._wait(writing=False, deadline=deadline), count - len(result))
      if not chunk:
        self.errors.seek(0)
        detail = self.errors.read(2048).decode(errors='replace')
        raise RuntimeError(f'V-ASM DSP output closed: {detail}')
      result.extend(chunk)
    return bytes(result)

  def _write(self, pending: memoryview, deadline: float) -> None:
    while pending:
      written = os.write(self._wait(writing=True, deadline=deadline), pending)
      if not written:
        raise RuntimeError('V-ASM DSP input closed')
      pending = pending[written:]

  def infer(self, batch: np.ndarray) -> np.ndarray:
    """Logits (2, 2) for a batch of two letterboxed uint8 RGB images (NHWC); the runner normalizes them."""
    if batch.shape != (2, 128, 192, 3) or batch.dtype != np.uint8:
      raise ValueError('Invalid VASM NHWC input')
    deadline = time.monotonic() + 0.25
    self._write(memoryview(np.ascontiguousarray(batch)).cast('B'), deadline)
    result = np.frombuffer(self._read(16, deadline), dtype='<f4').reshape(2, 2).copy()
    if not np.isfinite(result).all():
      raise ValueError('Nonfinite VASM logits')
    return result

  def close(self) -> None:
    for process in (self.process, self.listener):
      if process is not None:
        if process.poll() is None:
          process.terminate()
          try:
            process.wait(timeout=1)
          except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        for stream in (process.stdin, process.stdout):
          if stream is not None:
            stream.close()
    self.process = self.listener = None
    self.errors.close()
