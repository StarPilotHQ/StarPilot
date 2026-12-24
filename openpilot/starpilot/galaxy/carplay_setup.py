"""Galaxy's setup for CarPlay turn guidance. The accessory key and certificate are write-only: nothing here returns them."""
from __future__ import annotations

import base64
import binascii
from collections.abc import Callable
import threading
import time

from openpilot.starpilot.galaxy.hotspot import HotspotSettings
from openpilot.starpilot.system.carplay_guidance import credentials
from openpilot.starpilot.system.carplay_guidance.report import status
from openpilot.starpilot.system.carplay_guidance.settings import Layout, set_enabled


class SetupRejected(ValueError):
  """The message is safe to show."""


def _file(value: object) -> bytes:
  try:
    return base64.b64decode(value, validate=True) if type(value) is str else b''
  except (binascii.Error, ValueError):
    raise SetupRejected('The files could not be read. Choose them again') from None


class CarplaySetup:
  def __init__(self, layout: Layout | None = None, *, hotspot: Callable[[], dict] = lambda: HotspotSettings().snapshot(False),
               clock: Callable[[], float] = time.monotonic):
    self.layout, self.hotspot, self.clock = layout or Layout.default(), hotspot, clock
    self.lock = threading.Lock()

  def _hotspot(self) -> str:
    try:
      snapshot = self.hotspot()
      return 'on' if snapshot.get('active') is True else 'starting' if snapshot['config']['enabled'] else 'off'
    except (OSError, ValueError, KeyError):
      return 'off'

  def snapshot(self) -> dict:
    result = status(self.layout, self.clock())
    state = result.pop('credentials')
    present = any((self.layout.credentials / name).exists() for name in (credentials.KEY_FILE, credentials.CERTIFICATE_FILE))
    return {**result, 'hotspot': self._hotspot(), 'files': 'saved' if state == 'installed' else 'invalid' if present else 'missing',
            'filesError': state if present and state != 'installed' else ''}

  def action(self, payload: object) -> dict:
    fields = {'save': {'key', 'certificate'}, 'enable': {'enabled'}, 'remove': set()}
    action = payload.get('action') if type(payload) is dict else None
    if type(action) is not str or action not in fields or set(payload) != {'action'} | fields[action]:
      raise SetupRejected('Invalid CarPlay request')
    with self.lock:
      if action == 'save':
        try:
          credentials.save(self.layout.credentials, _file(payload['key']), _file(payload['certificate']))
        except credentials.CredentialError as error:
          raise SetupRejected(str(error)) from None
      elif action == 'enable':
        if type(payload['enabled']) is not bool:
          raise SetupRejected('Invalid CarPlay request')
        if payload['enabled'] and self.snapshot()['files'] != 'saved':
          raise SetupRejected('Add the key and certificate first')
        set_enabled(payload['enabled'], self.layout)
      else:
        set_enabled(False, self.layout)
        credentials.remove(self.layout.credentials)
      return self.snapshot()
