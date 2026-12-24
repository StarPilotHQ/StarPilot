"""Where the feature keeps its files, and whether it is on. Off unless the settings document says otherwise."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from openpilot.starpilot.system.carplay_guidance.diagnostics import read_json, write_json

STATUS_PATH = Path('/tmp/starpilot-carplay-guidance-status.json')


@dataclass(frozen=True)
class Layout:
  root: Path
  status: Path = STATUS_PATH

  @classmethod
  def default(cls) -> Layout:
    from openpilot.starpilot.storage import starpilot_storage_root
    return cls(starpilot_storage_root() / 'carplay_guidance')

  @property
  def settings(self) -> Path:
    return self.root / 'settings.json'

  @property
  def credentials(self) -> Path:
    return self.root / 'accessory'

  @property
  def identity(self) -> Path:
    return self.root / 'identity.json'

  @property
  def record(self) -> Path:
    return self.root / 'last_connection.json'


def enabled(layout: Layout | None = None) -> bool:
  """Cheap manager predicate; never raises."""
  try:
    value = read_json((layout or Layout.default()).settings)
  except (OSError, ValueError):
    return False
  return value is not None and value.get('enabled') is True


def set_enabled(value: bool, layout: Layout | None = None) -> None:
  write_json((layout or Layout.default()).settings, {'version': 1, 'enabled': bool(value)}, mode=0o600)
