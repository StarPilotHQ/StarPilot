"""
Copyright (c) 2026-, Zeph Leggett.

This file is part of jetlink and is licensed under the MIT License.
See the LICENSE file in the root directory for more details.

The comma's own download of the picked large model:
`python -m jetlink.openpilot.fetch --adapter MODULE`.

A provisioning run holds the link to the Jetson and the owner stops it the
moment a drive starts, so a model picked in the driveway used to wait for the
next park. A download needs no link, so it is a run of its own, the fetch run:
the owner starts it whenever the pick is neither built on the Jetson nor on
the comma, parked or driving, and stops it only while a provisioning run has
the model in hand parked (the Jetson downloading it itself, or the run
fetching it for an upload). It stops by itself once the model is built or
another is picked. With nothing picked, the default is fetched only once a
device has connected. Once the file is here, the next provisioning run
uploads it; onroad, a join that has no big model driving does.

The download (ParallelDownload) asks for the model in pieces over a few
connections at once, since one connection to a CDN rarely fills a car's or a
garage's bandwidth, and keeps which pieces are whole beside the file, so a
dropped network costs the pieces in flight. It uses whatever network the
comma routes over, which is Wi-Fi when there is one: each piece opens its own
connection, so a download begun on cellular moves to Wi-Fi a piece at a time
once it comes up. With no route out it waits; a network that fails is tried
again without end, sooner when the comma's route changes.

What it is doing goes in the fetch record (Keys.fetch) for the panels:
{state, pid, oid, name, got, total, speed, retry_s}. A downloading
record whose pid is gone is no record (status.read). The exit status tells the
owner what is left: see the EXIT_ names.
"""
from __future__ import annotations

import argparse
import hashlib
import itertools
import os
import signal
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from jetlink.comma import gadget, network
from jetlink.registry.index import NetworkError, Pointer, RegistryError, VerifyError

# the fetch record's states. The waiting ones stand without a live process: the
# run exits, and the owner starts another when the network changes
DOWNLOADING = 'downloading'
VERIFYING = 'verifying'
RETRYING = 'retrying'
OFFLINE = 'offline'
FAILED = 'failed'
WAITING_STATES = (OFFLINE, FAILED)

# the run's exit status, which the owner reads
EXIT_NOTHING = 0       # nothing to fetch: no pick, built on the Jetson, or here whole
EXIT_UNFINISHED = 1    # stopped, or failed some other way: try again after a backoff
EXIT_FETCHED = 2       # fetched now: a reason for a provisioning run once parked
EXIT_WAITING = 3       # no network: try again when it changes

# A piece is the unit a dropped connection costs; four connections fill what a
# comma's Wi-Fi or LTE gets from a CDN, where one rarely does
CONNECTIONS = 4
PIECE = 16 << 20
READ = 256 << 10
# a connection that delivers nothing for this long has stalled
READ_TIMEOUT = 20.0
# a worker gives its piece back after this many failures in a row, and stops
WORKER_TRIES = 3
# between attempts of a whole download: then the last, for as long as it takes
RETRY_DELAYS = (2.0, 5.0, 10.0, 20.0, 30.0, 60.0)
# the coordinator's tick: progress, the stop and the network are looked at this often
TICK = 0.5
SPEED_SMOOTH = 0.3


class Stopped(RegistryError):
  """The caller asked to stop."""


class NotAllowed(RegistryError):
  """The network cannot be used now: `reason` is OFFLINE."""

  def __init__(self, reason: str):
    super().__init__(reason)
    self.reason = reason


class NoRanges(NetworkError):
  """The server sends the whole object to a ranged request."""


def stop_error(why: str) -> RegistryError:
  """block()'s reason as the exception that carries it."""
  return Stopped(why) if why == 'stopped' else NotAllowed(why)


def forever(delays=RETRY_DELAYS):
  """RETRY_DELAYS, then the last of them without end."""
  return itertools.chain(delays, itertools.repeat(delays[-1]))


# -- the network policy ----------------------------------------------------------

def network_block() -> str | None:
  """OFFLINE while the comma has no route out, else None. Any route is used:
  the comma's own routing puts Wi-Fi ahead of cellular when both are up."""
  return OFFLINE if network.route_kind() == network.NONE else None


# -- one download ----------------------------------------------------------------

class ParallelDownload:
  """One attempt at a model's bytes: its pieces over CONNECTIONS connections,
  into `dest`.fetch, with `dest`.fetch.json saying which pieces are whole. The
  whole file is hashed at the end and only then takes `dest`'s name.

  `report(state, got, total, speed)` hears of it at each TICK; `block()`
  returns a reason to stop (Stopped's, or a NotAllowed reason) or None."""

  def __init__(self, url: str, pointer: Pointer, dest: Path, *, report=None, block=None,
               connections: int = CONNECTIONS, piece: int = PIECE, opener=None):
    self.url = url
    self.pointer = pointer
    self.dest = Path(dest)
    self.data = self.dest.with_name(self.dest.name + '.fetch')
    self.state_path = self.state_file(self.dest)
    self.report = report or (lambda *_: None)
    self.block = block or (lambda: None)
    self.connections = max(1, connections)
    self.piece = piece
    self.opener = opener or urllib.request.urlopen
    self.lock = threading.Lock()
    self.done: set[int] = set()
    self.got = 0                 # bytes in whole pieces and the pieces in flight
    self.abort: str | None = None
    self.error: Exception | None = None
    self.speed = 0.0

  # -- the pieces on disk -----------------------------------------------------

  @staticmethod
  def state_file(dest: Path) -> Path:
    return dest.with_name(dest.name + '.fetch.json')

  @classmethod
  def saved_bytes(cls, dest: Path, size: int) -> int:
    """About how much of `dest` earlier attempts left whole, by their record:
    for a record written while nothing downloads."""
    state = gadget.read_record(cls.state_file(dest)) or {}
    done = state.get('done') if isinstance(state.get('done'), list) else []
    return min(size, len(done) * int(state.get('piece') or PIECE))

  @property
  def count(self) -> int:
    return max(1, -(-self.pointer.size // self.piece))

  def span(self, index: int) -> tuple[int, int]:
    """A piece's first and last byte."""
    start = index * self.piece
    return start, min(self.pointer.size, start + self.piece) - 1

  def _load(self) -> None:
    """The pieces an earlier attempt left whole, or none. A .part from a
    sequential download (lfs.lfs_download) is a prefix: its whole pieces count."""
    import json
    size = self.pointer.size
    try:
      state = json.loads(self.state_path.read_text())
      if state.get('oid') == self.pointer.oid and state.get('piece') == self.piece and self.data.stat().st_size == size:
        self.done = {i for i in state.get('done', []) if isinstance(i, int) and 0 <= i < self.count}
        return
    except (OSError, ValueError, AttributeError):
      pass
    self.done = set()
    part = self.dest.with_name(self.dest.name + '.part')
    have = 0
    if part.exists() and not self.data.exists():
      have = part.stat().st_size
      if have <= size:
        part.replace(self.data)
        self.done = {i for i in range(self.count) if self.span(i)[1] < have}
      else:
        part.unlink(missing_ok=True)
    with open(self.data, 'ab') as f:
      f.truncate(size)
    self._save(self.done)

  def _save(self, done) -> None:
    gadget.write_record(self.state_path, {'oid': self.pointer.oid, 'piece': self.piece, 'done': sorted(done)})

  def done_bytes(self) -> int:
    return sum(self.span(i)[1] - self.span(i)[0] + 1 for i in self.done)

  # -- the connections --------------------------------------------------------

  def _fetch_piece(self, fd: int, index: int) -> None:
    start, end = self.span(index)
    request = urllib.request.Request(self.url, headers={'Range': f'bytes={start}-{end}'})
    written = 0
    try:
      with self.opener(request, timeout=READ_TIMEOUT) as response:
        if getattr(response, 'status', 206) != 206:
          raise NoRanges(f"{self.pointer.oid[:16]}: the server sent {response.status} to a ranged request")
        offset = start
        while offset <= end:
          if self.abort is not None:
            raise Stopped(self.abort)
          chunk = response.read(min(READ, end - offset + 1))
          if not chunk:
            raise NetworkError(f"{self.pointer.oid[:16]}: piece {index} ended at {offset - start} of {end - start + 1} bytes")
          os.pwrite(fd, chunk, offset)
          offset += len(chunk)
          written += len(chunk)
          with self.lock:
            self.got += len(chunk)
    except BaseException:
      with self.lock:
        self.got -= written
      raise
    with self.lock:
      self.done.add(index)

  def _worker(self, fd: int, queue: list[int]) -> None:
    failures = 0
    while self.abort is None:
      with self.lock:
        if not queue:
          return
        index = queue.pop(0)
      try:
        self._fetch_piece(fd, index)
        failures = 0
      except Stopped:
        with self.lock:
          queue.insert(0, index)
        return
      except Exception as e:
        with self.lock:
          queue.insert(0, index)
          self.error = e
        if isinstance(e, NoRanges) or (isinstance(e, urllib.error.HTTPError) and e.code in (401, 403, 404, 410)):
          # the address expired, or never took ranges: the attempt is over for every worker
          self.abort = self.abort or 'failed'
          return
        failures += 1
        if failures >= WORKER_TRIES:
          return
        time.sleep(min(1.0 * failures, 3.0))

  # -- the attempt ------------------------------------------------------------

  def run(self) -> Path:
    import shutil
    from jetlink.registry.lfs import FREE_SLACK
    self.dest.parent.mkdir(parents=True, exist_ok=True)
    self._load()
    remaining = self.pointer.size - self.done_bytes()
    free = shutil.disk_usage(self.dest.parent).free
    if free < remaining + FREE_SLACK:
      raise RegistryError(f"need {remaining >> 20} MB more for the model, {free >> 20} MB free")
    self.got = self.done_bytes()
    queue = [i for i in range(self.count) if i not in self.done]
    fd = os.open(self.data, os.O_WRONLY)
    try:
      workers = [threading.Thread(target=self._worker, args=(fd, queue), daemon=True,
                                  name=f'jetlink-fetch-{n}') for n in range(min(self.connections, len(queue)))]
      for w in workers:
        w.start()
      self._watch(workers)
    finally:
      os.close(fd)
      with self.lock:
        done = set(self.done)
      if done:
        try:
          self._save(done)
        except OSError:
          pass
    if self.abort is not None and self.abort != 'failed':
      raise stop_error(self.abort)
    if len(self.done) < self.count:
      error = self.error
      if isinstance(error, NoRanges):
        raise error
      raise NetworkError(f"could not download {self.pointer.oid[:16]}: {error}") from error
    return self._verify()

  def _watch(self, workers: list[threading.Thread]) -> None:
    """The main thread's part: progress, the stop and the network, each TICK,
    and the pieces' record as they finish."""
    last = (time.monotonic(), self.got)
    saved = len(self.done)
    while any(w.is_alive() for w in workers):
      time.sleep(TICK)
      now = time.monotonic()
      with self.lock:
        got, done = self.got, set(self.done) if len(self.done) != saved else None
      if now > last[0]:
        rate = max(0.0, (got - last[1]) / (now - last[0]))
        self.speed = rate if self.speed == 0.0 else self.speed + SPEED_SMOOTH * (rate - self.speed)
        last = (now, got)
      if done is not None:
        self._save(done)
        saved = len(done)
      self.report(DOWNLOADING, got, self.pointer.size, self.speed)
      if self.abort is None and (why := self.block()) is not None:
        self.abort = why

  def _verify(self) -> Path:
    """Hash the whole file; only the model it names takes `dest`'s name."""
    digest = hashlib.sha256()
    buf = bytearray(4 << 20)
    view = memoryview(buf)
    hashed, size = 0, self.pointer.size
    ticked = 0.0
    with open(self.data, 'rb') as f:
      while n := f.readinto(buf):
        digest.update(view[:n])
        hashed += n
        if (now := time.monotonic()) - ticked >= TICK:
          ticked = now
          self.report(VERIFYING, hashed, size, 0.0)
          if (why := self.block()) == 'stopped':
            raise Stopped(why)
    if hashed != size or digest.hexdigest() != self.pointer.oid:
      self.data.unlink(missing_ok=True)
      self.state_path.unlink(missing_ok=True)
      raise VerifyError(f"downloaded bytes hash to {digest.hexdigest()[:16]}, expected {self.pointer.oid[:16]}")
    self.data.replace(self.dest)
    self.state_path.unlink(missing_ok=True)
    return self.dest


def resolve_url(href: str, opener=None, timeout: float = READ_TIMEOUT) -> str:
  """Where `href` ends up after its redirects (a bucket's resolve URL hands
  out a signed CDN address), asked with the first byte: the pieces go there
  directly. Raises NoRanges for a server that ignores the range."""
  opener = opener or urllib.request.urlopen
  try:
    with opener(urllib.request.Request(href, headers={'Range': 'bytes=0-0'}), timeout=timeout) as response:
      if getattr(response, 'status', 206) != 206:
        raise NoRanges(f"{href[:60]}: no partial content")
      response.read(1)
      return response.geturl() if hasattr(response, 'geturl') else href
  except NoRanges:
    raise
  except Exception as e:
    raise NetworkError(f"could not reach {href[:60]}: {e}") from e


# -- the fetch run ---------------------------------------------------------------

class FetchRun:
  def __init__(self, parts):
    self.parts = parts
    self.log = parts.log
    self.stop = False
    self.model: dict | None = None
    self._written: tuple | None = None   # the state and whole percent last written

  def request_stop(self, *_) -> None:
    self.stop = True

  def wanted(self) -> dict | None:
    """The model the comma should fetch, or None: the pick, or the default a
    device that has connected runs without one, named by the index, not built
    on the Jetson and not here whole."""
    parts = self.parts
    if parts.settings.mode() == 'off' or parts.chestnut_fitted():
      return None
    if not parts.models.picked() and not gadget.read_record(gadget.SERVER):
      # nobody asked for a model and there is no device to run one: 0.8 to
      # 1.8 GB for nothing, or for the wrong one if a model is picked on it.
      # Its first hello starts another run (Owner.note_server)
      return None
    model = parts.models.selected_model()
    if not model or not model.get('oid') or not model.get('size'):
      return None
    if parts.spec.engine_ready_for(model['oid']) or parts.models.has_file(model):
      return None
    return model

  def superseded(self) -> bool:
    """Has this download become pointless: the model built on the Jetson, which
    may have fetched it itself, or another one picked? Then this run stops, and
    the owner's next one starts on what is wanted now."""
    model, wanted = self.model, self.wanted()
    return model is not None and (wanted is None or wanted['oid'] != model['oid'])

  def block(self) -> str | None:
    if self.stop or self.superseded():
      return 'stopped'
    return network_block()

  # -- the record ---------------------------------------------------------------

  def note(self, state: str, got: int = 0, total: int = 0, speed: float = 0.0, *, force: bool = False, **extra) -> None:
    """The fetch record, when the state or the whole percent moves, or forced.
    Never raises."""
    key = self.parts.op.keys.fetch
    if not key:
      return
    model = self.model or {}
    total = int(total or model.get('size') or 0)
    written = (state, got * 100 // total if total else 0)
    if not force and written == self._written:
      return
    self._written = written
    record = {'state': state, 'pid': os.getpid(), 'oid': model.get('oid'), 'name': model.get('name'),
              'got': int(got), 'total': total, 'speed': round(speed), **extra}
    try:
      self.parts.op.put(key, record, block=force)
    except Exception:
      self.log.exception("jetlink: could not write the fetch record")

  def clear(self) -> None:
    if key := self.parts.op.keys.fetch:
      try:
        self.parts.op.remove(key)
      except Exception:
        self.log.exception("jetlink: could not clear %s", key)

  def retrying(self, error, delay: float) -> None:
    got = self._partial_bytes()
    self.note(RETRYING, got, 0, 0.0, force=True, retry_s=round(delay), error=str(error)[:120])

  def _partial_bytes(self) -> int:
    model = self.model or {}
    if not model.get('oid'):
      return 0
    return ParallelDownload.saved_bytes(self.parts.models.model_path(model), int(model.get('size') or 0))

  # -- one run ------------------------------------------------------------------

  def run(self) -> int:
    model = self.model = self.wanted()
    if model is None:
      self.clear()
      return EXIT_NOTHING
    if (why := network_block()) is not None:
      self.log.warning("jetlink: %s waits for %s", model.get('name'), why)
      self.note(why, self._partial_bytes(), force=True)
      return EXIT_WAITING
    self.log.warning("jetlink: the comma downloads %s (%d MB)", model.get('name'), int(model['size']) >> 20)
    self.note(DOWNLOADING, self._partial_bytes(), force=True)
    try:
      self.parts.models.fetch_shipped_model(retrying=self.retrying, transfer=self.note, block=self.block, delays=forever())
    except NotAllowed as e:
      self.note(e.reason, self._partial_bytes(), force=True)
      return EXIT_WAITING
    except Stopped:
      self.log.warning("jetlink: download stopped, the next run carries on from where it got to")
      return EXIT_UNFINISHED
    except Exception as e:
      self.log.exception("jetlink: could not fetch the large model")
      self.note(FAILED, self._partial_bytes(), force=True, error=str(e)[:120])
      return EXIT_UNFINISHED
    self.log.warning("jetlink: %s is on the comma", model.get('name'))
    self.clear()
    return EXIT_FETCHED


def main(argv: list[str] | None = None) -> None:
  """One fetch run over the fork's adapter, as the owner starts it; the exit
  status is one of the EXIT_ names."""
  from jetlink.openpilot.interface import load_adapter
  from jetlink.openpilot.parts import for_this_process
  p = argparse.ArgumentParser(prog='python -m jetlink.openpilot.fetch', description=main.__doc__)
  p.add_argument('--adapter', required=True, help="the fork's adapter module")
  args = p.parse_args(argv)
  try:
    # it runs through drives: below modeld and the UI for the CPU the hash costs
    os.nice(10)
  except OSError:
    pass
  run = FetchRun(for_this_process(load_adapter(args.adapter)))
  signal.signal(signal.SIGTERM, run.request_stop)
  signal.signal(signal.SIGINT, run.request_stop)
  raise SystemExit(run.run())


if __name__ == "__main__":
  main()
