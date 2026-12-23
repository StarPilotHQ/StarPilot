"""Phone projection settings: one JSON file plus an enable flag the manager can check with a single stat."""
from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, replace
from pathlib import Path

ROOT = Path("/data/starpilot/phone_projection")
SIDES = ("left", "right")
AUDIO_ROUTES = ("phone", "music")  # phone: the phone keeps its own Bluetooth audio; music: the comma's music output
ADDRESS = re.compile(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}")
MAX_CAR_ONLY = 16


@dataclass(frozen=True)
class Settings:
  enabled: bool = False
  side: str = "right"
  audio: str = "phone"
  iphone: str = ""    # preferred iPhone Bluetooth address; empty picks any paired iPhone
  android: str = ""   # preferred Android phone; empty accepts any paired phone
  car_only: tuple[str, ...] = ()  # phones the comma leaves alone while the car is off

  onroad_disconnect: bool = False
  preferred_kind: str = ""

  def accepts_android(self, address: str) -> bool:
    return not self.preferred_kind or (self.preferred_kind == "android" and address == self.android)

  def projection_allowed(self, started: bool) -> bool:
    return self.enabled and (started or not self.onroad_disconnect)

  def hotspot_override(self, params) -> bool | None:
    if self.enabled and self.onroad_disconnect:
      return params.get("IsOffroad") is False
    return None


def onroad_hotspot(params) -> bool:
  return load().hotspot_override(params) is True


def _address(value) -> str:
  text = value.strip().upper() if isinstance(value, str) else ""
  return text if ADDRESS.fullmatch(text) else ""


parse_address = _address


def validate(values: dict) -> Settings:
  side = values.get("side", "right")
  audio = values.get("audio", "phone")
  car_only = values.get("car_only")
  car_only = sorted({a for a in map(_address, car_only) if a})[:MAX_CAR_ONLY] if isinstance(car_only, (list, tuple)) else []
  iphone, android = _address(values.get("iphone")), _address(values.get("android"))
  preferred = values.get("preferred_kind")
  if "preferred_kind" not in values and bool(iphone) != bool(android):
    preferred = "iphone" if iphone else "android"
  if not ((preferred == "iphone" and iphone) or (preferred == "android" and android)):
    preferred = ""
  return Settings(enabled=bool(values.get("enabled", False)), side=side if side in SIDES else "right",
                  audio=audio if audio in AUDIO_ROUTES else "phone", iphone=iphone if preferred == "iphone" else "",
                  preferred_kind=preferred, android=android if preferred == "android" else "",
                  car_only=tuple(car_only), onroad_disconnect=values.get("onroad_disconnect") is True)


def load(root: Path = ROOT) -> Settings:
  try:
    values = json.loads((root / "settings.json").read_text())
  except (OSError, ValueError):
    values = {}
  settings = validate(values if isinstance(values, dict) else {})
  return replace(settings, enabled=enabled(root))


def save(settings: Settings, root: Path = ROOT) -> Settings:
  settings = validate(asdict(settings))
  root.mkdir(mode=0o755, parents=True, exist_ok=True)
  tmp = root / "settings.json.tmp"
  tmp.write_text(json.dumps(asdict(settings), indent=2))
  os.replace(tmp, root / "settings.json")
  flag = root / "enabled"
  if settings.enabled:
    flag.touch()
  elif flag.exists():
    flag.unlink()
  return settings


def update(root: Path = ROOT, **changes) -> Settings:
  return save(replace(load(root), **changes), root)


def _pause_file(root: Path) -> Path:
  # In /dev/shm so a reboot starts a new session.
  return Path("/dev/shm/starpilot-phone-screen-paused") if root == ROOT else root / "session-paused"


def session_paused(root: Path = ROOT) -> bool:
  return _pause_file(root).exists()


def set_session_paused(paused: bool, root: Path = ROOT) -> bool:
  path = _pause_file(root)
  if paused:
    path.touch()
  else:
    path.unlink(missing_ok=True)
  return True


def enabled(root: Path = ROOT) -> bool:
  return (root / "enabled").exists()
