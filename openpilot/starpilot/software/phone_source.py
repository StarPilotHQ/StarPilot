"""Short-lived lease that lets the updater fetch through a proxy running on the user's phone."""

from __future__ import annotations

import ipaddress
import math
import os
from pathlib import Path
import re
import threading
import time

from openpilot.starpilot.galaxy.hotspot import ADDRESS, NETWORK, atomic_json, bounded_json

LEASE_SECONDS = 15
LEASE_PATH = Path('/dev/shm/starpilot-update-phone.json')
PROTOCOL = 1


def _fresh(value, now):
  updated = value.get('updated')
  return type(updated) in (int, float) and math.isfinite(updated) and 0 <= now - updated < LEASE_SECONDS


def validate(value):
  if type(value) is not dict:
    raise ValueError('Invalid phone update source')
  try:
    peer = ipaddress.ip_address(value['peer'])
    subnet = ipaddress.ip_network(NETWORK)
    if peer not in subnet or peer in (subnet.network_address, subnet.broadcast_address, ipaddress.ip_address(ADDRESS)):
      raise ValueError('The phone must be on the comma hotspot')
    if type(value['port']) is not int or not 1024 <= value['port'] <= 65535:
      raise ValueError('Invalid proxy port')
    if type(value['protocol']) is not int or value['protocol'] != PROTOCOL:
      raise ValueError('Update the companion app')
    for key in ('user', 'pass'):
      if type(value[key]) is not str or not re.fullmatch(r'[A-Za-z0-9_-]{16,128}', value[key]):
        raise ValueError('Invalid proxy credentials')
  except (KeyError, TypeError) as error:
    raise ValueError('Invalid phone update source') from error
  return {key: value[key] for key in ('peer', 'port', 'protocol', 'user', 'pass')}


class PhoneUpdateSource:
  def __init__(self, path=LEASE_PATH, clock=time.monotonic):
    self.path, self.clock = Path(path), clock
    self.lock = threading.Lock()

  def lease(self):
    try:
      value = bounded_json(self.path)
      return validate(value) if _fresh(value, self.clock()) else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
      return None

  def heartbeat(self, payload, peer, *, parked):
    if type(payload) is not dict or set(payload) - {'port', 'protocol', 'user', 'pass', 'release'}:
      raise ValueError('Invalid phone update source')
    if payload.get('release') is True:
      previous = self.lease()
      if previous is None or previous['peer'] == peer:
        self.release()
      return {'ok': True, 'active': False}
    if not parked:
      previous = self.lease()
      if previous is None or previous['peer'] == peer:
        self.release()
      raise PermissionError('Phone updates need the vehicle parked and offroad')
    lease = validate({key: value for key, value in payload.items() if key != 'release'} | {'peer': peer})
    with self.lock:
      previous = self.lease()
      if previous and previous['peer'] != peer:
        raise FileExistsError('Another phone is supplying updates')
      atomic_json(self.path, {**lease, 'updated': self.clock()})
    return {'ok': True, 'active': True, 'protocol': PROTOCOL, 'leaseSeconds': LEASE_SECONDS}

  def release(self):
    with self.lock:
      try:
        self.path.unlink()
      except FileNotFoundError:
        pass

  def environment(self):
    lease = self.lease()
    if lease is None:
      return {}
    url = f"http://{lease['user']}:{lease['pass']}@{lease['peer']}:{lease['port']}"
    return {'https_proxy': url, 'HTTPS_PROXY': url, 'http_proxy': url, 'HTTP_PROXY': url}


def proxy_environment(path=LEASE_PATH, clock=time.monotonic):
  if not os.path.lexists(path):
    return {}
  return PhoneUpdateSource(path, clock).environment()
