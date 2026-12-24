"""What the command line and Galaxy show about the feature."""
from __future__ import annotations

from typing import Any

from openpilot.starpilot.system.carplay_guidance import credentials
from openpilot.starpilot.system.carplay_guidance.diagnostics import REFRESH_S, read_json
from openpilot.starpilot.system.carplay_guidance.settings import Layout, enabled


def credential_state(layout: Layout) -> str:
  try:
    credentials.load(layout.credentials)
    return 'installed'
  except credentials.CredentialError as error:
    return str(error)


def status(layout: Layout, now: float) -> dict[str, Any]:
  live = read_json(layout.status)
  updated = live.pop('updated', None) if live else None
  running = type(updated) in (int, float) and 0 <= now - updated <= 3 * REFRESH_S and live.get('state') != 'stopped'
  return {'enabled': enabled(layout), 'credentials': credential_state(layout), 'running': running,
          'now': live if running else None, 'lastConnection': read_json(layout.record)}
