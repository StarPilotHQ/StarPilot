"""Drive totals counted while driving, so deleted or unreadable recordings cannot erase a drive."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import tempfile

VERSION = 1
FILE_NAME = 'live-drives.json'
MAX_DRIVES = 2000
MAX_BYTES = 2_000_000
SAVE_SECONDS = 60
ROUTE_SETTLE_SECONDS = 5  # The previous route name is cleared as the drive starts.
MIN_METERS = 1.0
ROUTE = re.compile(r'[0-9a-zA-Z]{8}--[0-9a-zA-Z]{10}\Z')
AMOUNTS = ('distanceMeters', 'durationSeconds', 'engagedSeconds', 'aolSeconds')


def _valid(route, value) -> bool:
  if type(route) is not str or ROUTE.fullmatch(route) is None or not isinstance(value, dict):
    return False
  numbers = [value.get(key) for key in (*AMOUNTS, 'startTime', 'endTime')]
  if any(type(number) not in (int, float) or not 0 <= number <= 253402300799 for number in numbers):
    return False
  model = value.get('model')
  return bool(value['endTime'] >= value['startTime'] and value['engagedSeconds'] <= value['durationSeconds'] and
              value['aolSeconds'] <= value['durationSeconds'] and (model is None or type(model) is str and len(model) <= 120))


def read_live(path: Path) -> dict[str, dict]:
  drives = _read(path)
  for route, drive in _read(path.with_suffix('.pending')).items():
    if route not in drives or drive['durationSeconds'] > drives[route]['durationSeconds']:
      drives[route] = drive
  return drives


def _read(path: Path) -> dict[str, dict]:
  try:
    with Path(path).open('rb') as stream:
      raw = stream.read(MAX_BYTES + 1)
    data = json.loads(raw) if len(raw) <= MAX_BYTES else {}
    drives = data.get('drives') if isinstance(data, dict) and data.get('version') == VERSION else None
    return {route: value for route, value in drives.items() if _valid(route, value)} if isinstance(drives, dict) else {}
  except (OSError, ValueError, RecursionError):
    return {}


def write_live(path: Path, drives: dict[str, dict]) -> None:
  path = Path(path)
  kept = sorted(drives.items(), key=lambda item: item[1]['startTime'])[-MAX_DRIVES:]
  path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
  temporary = None
  try:
    with tempfile.NamedTemporaryFile('w', dir=path.parent, prefix='.live-drives-', delete=False) as stream:
      temporary = stream.name
      json.dump({'version': VERSION, 'drives': dict(kept)}, stream, separators=(',', ':'), allow_nan=False)
      stream.flush()
      os.fsync(stream.fileno())
    os.replace(temporary, path)
    temporary = None
  finally:
    if temporary is not None:
      os.unlink(temporary)


def merge(records: dict[str, dict], live: dict[str, dict]) -> dict[str, dict]:
  """Prefer a recording's full analysis unless the live count shows that part of the drive is missing."""
  merged = dict(records)
  for route, drive in live.items():
    record = records.get(route)
    analyzed = record is not None and (record.get('complete') is True or record.get('partial') is True)
    if drive['distanceMeters'] < MIN_METERS or analyzed and (record.get('distanceMeters') or 0) >= .98 * drive['distanceMeters']:
      continue
    duration = drive['durationSeconds']
    percent = {name + 'Percent': round(100 * drive[name + 'Seconds'] / duration, 1) if duration else 0. for name in ('engaged', 'aol')}
    merged[route] = {'routeId': route, 'segmentCount': (record or {}).get('segmentCount', 0), 'ignored': bool((record or {}).get('ignored')),
                     **{key: drive[key] for key in (*AMOUNTS, 'startTime', 'endTime')}, **percent,
                     'model': drive.get('model') or (record or {}).get('model'), 'distractedMoments': None, 'unresponsiveMoments': None,
                     'complete': True, 'partial': False, 'reason': None, 'analysisVersion': 0,
                     'sourceSignature': 'live-summary'}
  return merged


class LiveDriveRecorder:
  """Fed by the always-running usage counter. Holds one drive and saves it every minute and at the end."""

  def __init__(self, path: Path, route_reader):
    self.path, self.route_reader = Path(path), route_reader
    self.reset()

  def reset(self) -> None:
    self.route = None
    self.amounts = dict.fromkeys(AMOUNTS, 0.)
    self.base: dict = {}
    self.active = False
    self.started_at = self.saved_at = 0.
    self.model = None

  def update(self, *, started: bool, now: float, wall: float | None, elapsed: float, speed: float | None,
             enabled: bool, lateral: bool, model=None) -> None:
    if not started:
      if self.active:
        try:
          self.save(now, wall, finished=True)
        finally:
          self.reset()
      return
    if not self.active:
      self.reset()
      self.active = True
      self.started_at = self.saved_at = now
    self.amounts['durationSeconds'] += elapsed
    if speed is not None and math.isfinite(speed) and 0 <= speed <= 100:
      self.amounts['distanceMeters'] += speed * elapsed
    self.amounts['engagedSeconds'] += elapsed * enabled
    self.amounts['aolSeconds'] += elapsed * (lateral and not enabled)
    self.model = model or self.model
    if now - self.saved_at >= SAVE_SECONDS:
      self.save(now, wall)

  def save(self, now: float, wall: float | None, *, finished: bool = False) -> None:
    self.saved_at = now
    if self.route is None and now - self.started_at >= ROUTE_SETTLE_SECONDS:
      route = self.route_reader()
      route = route.decode('ascii', errors='ignore') if isinstance(route, bytes) else route
      if isinstance(route, str) and ROUTE.fullmatch(route):
        self.route = route
        self.base = read_live(self.path).get(route, {})  # Continue after a restart during the drive.
    if self.route is None or wall is None:
      return
    drive = {key: round(self.base.get(key, 0.) + value, 2) for key, value in self.amounts.items()}
    drive.update(startTime=round(self.base.get('startTime', wall - (now - self.started_at)), 1), endTime=round(wall, 1),
                 model=self.model or self.base.get('model'))
    if _valid(self.route, drive):
      pending = self.path.with_suffix('.pending')
      if finished:
        write_live(self.path, {**read_live(self.path), self.route: drive})
        pending.unlink(missing_ok=True)
      else:
        # Keep unfinished drives across power loss without rewriting the archive on the road.
        write_live(pending, {**_read(pending), self.route: drive})
