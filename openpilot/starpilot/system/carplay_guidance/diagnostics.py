"""What happened on the way to guidance, without private content: stages, message ids, refused parameters, source app."""
from __future__ import annotations

from collections.abc import Callable
import json
import os
from pathlib import Path
import tempfile
import time
from typing import Any

MAX_STAGES = 80
MAX_IDS = 96
MAX_REFUSALS = 8
MAX_FILE = 64 * 1024
WRITE_SPACING_S = 1.0
REFRESH_S = 15.0            # an unchanged status is rewritten this often, so its age shows whether the process runs


def write_json(path: Path, value: dict[str, Any], mode: int = 0o644) -> None:
  path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
  fd, temporary = tempfile.mkstemp(prefix='.' + path.name, dir=path.parent)
  try:
    os.fchmod(fd, mode)
    with os.fdopen(fd, 'w') as stream:
      json.dump(value, stream)
    os.replace(temporary, path)
  finally:
    if os.path.exists(temporary):
      os.unlink(temporary)


def read_json(path: Path) -> dict[str, Any] | None:
  try:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
      raw = stream.read(MAX_FILE + 1)
    value = json.loads(raw) if len(raw) <= MAX_FILE else None
  except (OSError, ValueError):
    return None
  return value if isinstance(value, dict) else None


class Diagnostics:
  def __init__(self, status_path: Path, record_path: Path, clock: Callable[[], float] = time.monotonic,
               log: Callable[[str], None] = lambda text: None):
    self.status_path, self.record_path, self.clock, self.log = status_path, record_path, clock, log
    self.state, self.detail = 'starting', ''
    self.dirty = True
    self.written = -WRITE_SPACING_S
    self.begin()

  def begin(self) -> None:
    """Starts the record of a new connection attempt."""
    self.started = self.clock()
    self.stages: list[list[Any]] = []
    self.seen: dict[str, set[int]] = {}
    self.refusals: list[dict[str, Any]] = []
    self.source: tuple[str, bool | None] = ('', None)
    self.maneuvers: set[int] = set()
    self.counts: dict[str, int] = {}
    self.kept = True

  def set_state(self, state: str, detail: str = '') -> None:
    if (state, detail) != (self.state, self.detail):
      self.state, self.detail, self.dirty = state, detail, True
      self.log(f'{state}: {detail}' if detail else state)

  def stage(self, name: str) -> None:
    if len(self.stages) < MAX_STAGES:
      self.stages.append([round(self.clock() - self.started, 1), name])
      self.log(name)
    self.kept = False
    self.dirty = True

  def message(self, link: str, number: int) -> None:
    seen = self.seen.setdefault(link, set())
    if number not in seen and len(seen) < MAX_IDS:
      seen.add(number)
      self.dirty = True

  def refused(self, link: str, parameters: list[str], messages: list[int]) -> None:
    if len(self.refusals) < MAX_REFUSALS:
      self.refusals.append({'link': link, 'parameters': parameters[:64], 'messages': [f'{number:04X}' for number in messages[:64]]})
      self.log(f'{link}: refused parameters {", ".join(parameters[:64])}')
    self.dirty = True

  def observe(self, name: str, value: Any) -> None:
    if name == 'maneuver' and value not in self.maneuvers and len(self.maneuvers) < MAX_IDS:
      self.maneuvers.add(value)
      self.dirty = True
    elif name == 'source' and value != self.source:
      self.source, self.dirty = value, True

  def count(self, name: str, amount: int = 1) -> None:
    self.counts[name] = self.counts.get(name, 0) + amount

  def record(self) -> dict[str, Any]:
    app, supported = self.source
    return {'stages': self.stages, 'messages': {link: [f'{number:04X}' for number in sorted(seen)] for link, seen in self.seen.items()},
            'refused': self.refusals, 'sourceApp': app[:64], 'sourceSupportsGuidance': supported,
            'maneuverTypes': sorted(self.maneuvers), 'counts': self.counts}

  def write(self, extra: dict[str, Any] | None = None, *, force: bool = False) -> None:
    now = self.clock()
    if not force and now - self.written < (WRITE_SPACING_S if self.dirty else REFRESH_S):
      return
    self.dirty, self.written = False, now
    try:
      write_json(self.status_path, {'state': self.state, 'detail': self.detail, 'updated': now, **self.record(), **(extra or {})})
    except OSError:
      pass

  def keep(self) -> None:
    """Saves the record of the finished attempt so it survives a reboot."""
    if self.kept:
      return
    self.kept = True
    try:
      write_json(self.record_path, {'state': self.state, 'detail': self.detail, **self.record()}, mode=0o600)
    except OSError:
      pass
