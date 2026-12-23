"""Car status for a home server, and a short-lived mailbox it shares with a paired phone.

Mailbox contents are sealed between the phone and the home server; the comma can neither read nor forge them.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
import threading
import time

from openpilot.starpilot.navigation.position import coordinates

SCHEMA_VERSION = 1
MAX_PHONES = 8
MAX_REQUESTS = 16
MAX_REQUESTS_PER_PHONE = 4
MAX_SEALED = 16 * 1024
MAX_REQUEST = 2048
MAX_PUBLISH = 160 * 1024
BOX_SECONDS = 900.
REQUEST_SECONDS = 60.
PREDICTION_FILE = 'predicted-destination.json'

ID = re.compile(r'[0-9a-f]{16}\Z')
SEALED = re.compile(r'[A-Za-z0-9+/]+={0,2}\Z')


def _sealed(value, limit):
  return type(value) is str and 0 < len(value) <= limit and SEALED.fullmatch(value) is not None


class HomeMailbox:
  """Memory only: nothing about the home survives a restart."""

  def __init__(self, clock=time.monotonic):
    self.clock = clock
    self.lock = threading.Lock()
    self.boxes: dict[str, tuple[float, str]] = {}
    self.requests: list[tuple[float, str, str]] = []
    self.sequence = 0

  def _expire(self, now):
    self.boxes = {phone: box for phone, box in self.boxes.items() if 0 <= now - box[0] < BOX_SECONDS}
    self.requests = [row for row in self.requests if 0 <= now - row[0] < REQUEST_SECONDS]

  def publish(self, payload):
    if type(payload) is not dict or set(payload) != {'phones'} or type(payload['phones']) is not dict:
      raise ValueError('Invalid home update')
    phones = payload['phones']
    if len(phones) > MAX_PHONES or not all(type(phone) is str and ID.fullmatch(phone) and _sealed(blob, MAX_SEALED)
                                           for phone, blob in phones.items()):
      raise ValueError('Invalid home update')
    with self.lock:
      now = self.clock()
      self.boxes = {phone: (now, blob) for phone, blob in phones.items()}
      self._expire(now)
    return {'ok': True, 'requests': self.pending()}

  def box(self, phone):
    if type(phone) is not str or ID.fullmatch(phone) is None:
      raise ValueError('Invalid phone')
    with self.lock:
      now = self.clock()
      self._expire(now)
      box = self.boxes.get(phone)
      return {'schemaVersion': SCHEMA_VERSION, 'home': bool(self.boxes),
              'sealed': box[1] if box else None, 'ageMs': round((now - box[0]) * 1000) if box else None}

  def request(self, payload):
    if (type(payload) is not dict or set(payload) != {'phone', 'sealed'} or type(payload['phone']) is not str or
        ID.fullmatch(payload['phone']) is None or not _sealed(payload['sealed'], MAX_REQUEST)):
      raise ValueError('Invalid home request')
    with self.lock:
      now = self.clock()
      self._expire(now)
      if payload['phone'] not in self.boxes:
        raise LookupError('Home is not connected')
      if (len(self.requests) >= MAX_REQUESTS or
          sum(row[1] == payload['phone'] for row in self.requests) >= MAX_REQUESTS_PER_PHONE):
        raise BlockingIOError('Too many home requests')
      self.requests.append((now, payload['phone'], payload['sealed']))
    return {'ok': True}

  def pending(self):
    with self.lock:
      self._expire(self.clock())
      return [{'phone': phone, 'sealed': sealed} for _, phone, sealed in self.requests]


def predicted_destination(root, wall=time.time):  # noqa: TID251 - expiry is shared between processes and restarts.
  """Optional guess left by another feature. Never a route and never an instruction."""
  try:
    raw = (Path(root) / PREDICTION_FILE).read_bytes()
    value = json.loads(raw) if len(raw) <= 2048 else None
    if not coordinates(value):
      return None
    confidence, expires = value.get('confidence'), value.get('expiresAt')
    if (type(confidence) not in (int, float) or not 0 <= confidence <= 1 or
        type(expires) not in (int, float) or not math.isfinite(expires) or not 0 < expires - wall() <= 86400):
      return None
    return {key: float(value[key]) for key in ('latitude', 'longitude', 'confidence')}
  except (OSError, ValueError, TypeError, AttributeError, UnicodeError):
    return None


def trip(navigation):
  destination = navigation.get('destination')
  if not coordinates(destination):
    return None
  instruction = navigation.get('instruction') if navigation.get('status') in ('guiding', 'arrived') else None

  def remaining(key):
    value = instruction.get(key) if isinstance(instruction, dict) else None
    return round(value) if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None

  return {'latitude': float(destination['latitude']), 'longitude': float(destination['longitude']),
          'arrived': navigation.get('status') == 'arrived',
          'remainingSeconds': remaining('remainingDurationSeconds'), 'remainingMeters': remaining('remainingDistanceMeters')}


def navigation_view(owner):
  snapshot = owner.snapshot()
  view = {key: snapshot[key] for key in ('destination', 'status', 'instruction', 'location')}
  # The saved position is kept even when this comma has no navigation key.
  return dict(view, location=view['location'] or owner.position_store.read())


def home_status(*, device, vehicle, navigation, prediction, system, drives, requests):
  """One small document, so a home server needs one request per poll. A missing part never hides the others."""
  location = navigation.get('location')
  vitals = system.get('vitals') or {}
  storage = system.get('storage') or {}
  last = drives.get('lastDrive')
  return {
    'schemaVersion': SCHEMA_VERSION, 'device': device,
    'state': vehicle.get('state'),
    'location': {'latitude': location['latitude'], 'longitude': location['longitude'],
                 'live': location.get('validForMs', 0) > 0, 'recordedAt': location.get('recordedAt')} if coordinates(location) else None,
    'trip': trip(navigation), 'prediction': prediction,
    'health': {'batteryVoltage': system.get('batteryVoltage'), 'cpuTempC': vitals.get('cpuTempC'), 'gpuTempC': vitals.get('gpuTempC'),
               'hotspotTempC': vitals.get('hotspotTempC'), 'freeGiB': storage.get('freeGiB'), 'totalGiB': storage.get('totalGiB')},
    'lastDrive': {key: last.get(key) for key in ('routeId', 'startTime', 'endTime', 'distanceMeters', 'durationSeconds', 'engagedSeconds',
                                                 'distractedMoments', 'takeovers', 'complete', 'partial')} if isinstance(last, dict) else None,
    'requests': requests,
  }
