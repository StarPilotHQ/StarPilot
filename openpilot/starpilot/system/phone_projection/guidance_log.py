"""A file per phone connection (CarPlay or Android Auto) recording what the phone sends about navigation, read after the drive."""
from __future__ import annotations

import json
import threading
import time
from collections import Counter
from pathlib import Path

from openpilot.starpilot.system.phone_projection.settings import ROOT

LOG_DIR = ROOT / "logs"
KEEP_FILES = 40
DISTANCE_EVERY_S = 15.0
RAW_LIMIT = 4000  # raw iAP2 frames kept per connection
RAW_HEX = 2048  # hex characters kept per parameter
IMAGE_LIMIT = 24  # distinct turn images kept per connection, so which app drew them can be seen afterwards
PNG = b"\x89PNG"


def nav_app(source: str) -> str:
  """The navigation app behind the iPhone's route-guidance source name."""
  name = source.lower()
  if "google" in name:
    return "googleMaps"
  if "waze" in name:
    return "waze"
  if name in ("maps", "apple maps") or "apple" in name:
    return "appleMaps"
  return "other" if name else ""


def _plain(value, depth: int = 0):
  if depth > 6:
    return str(value)[:200]
  if isinstance(value, dict):
    return {str(k): _plain(v, depth + 1) for k, v in list(value.items())[:40]}
  if isinstance(value, (list, tuple)):
    return [_plain(v, depth + 1) for v in value[:40]]
  if isinstance(value, bytes):
    return value[:64].hex()
  if isinstance(value, (str, int, float, bool)) or value is None:
    return value if not isinstance(value, str) else value[:300]
  return str(value)[:200]


def proto_tree(data: bytes, depth: int = 0):
  """A protobuf message as {field: [values]} for the log: text, nested messages and images (by size) where they read as such."""
  from openpilot.starpilot.system.starport.wire import parse_fields
  try:
    fields = parse_fields(data)
  except ValueError:
    return None
  out = {}
  for number, values in list(fields.items())[:40]:
    shown = []
    for value in values[:16]:
      if isinstance(value, int):
        shown.append(value)
      elif value.startswith(PNG):
        shown.append({"png": len(value)})
      elif value and len(value) <= 512 and _printable(value):
        shown.append(value.decode())
      elif value and depth < 6 and (nested := proto_tree(value, depth + 1)) is not None:
        shown.append(nested)
      else:
        shown.append({"hex": value.hex()[:RAW_HEX]})
    out[str(number)] = shown
  return out


def _printable(value: bytes) -> bool:
  try:
    text = value.decode()
  except UnicodeDecodeError:
    return False
  return text.isprintable()


def _images(value: bytes, depth: int = 0) -> list[bytes]:
  """PNGs anywhere inside a protobuf message."""
  from openpilot.starpilot.system.starport.wire import parse_fields
  if value.startswith(PNG):
    return [value]
  if depth > 6:
    return []
  try:
    fields = parse_fields(value)
  except ValueError:
    return []
  return [image for values in fields.values() for v in values if isinstance(v, bytes) for image in _images(v, depth + 1)]


class GuidanceLog:
  def __init__(self, phone: str = "", directory: Path = LOG_DIR, keep: int = KEEP_FILES, prefix: str = "carplay",
               guidance_messages: tuple[str, ...] = ("0x5201",), first_rx_event: str = "iap2_first_rx"):
    self.directory, self.keep, self.prefix = directory, keep, prefix
    self.guidance_messages, self.first_rx_event = guidance_messages, first_rx_event
    self.images: set[bytes] = set()
    self.lock = threading.Lock()
    self.path: Path | None = None
    self.started = time.monotonic()
    self.received: Counter[str] = Counter()
    self.apps: set[str] = set()
    self.published = 0
    self.steps = 0
    self.last_distance = 0.0
    self.raw_count = 0
    self.raw_last: dict[int, bytes] = {}
    self.closed = False
    self.event("session_start", phone=phone)

  def event(self, name: str, /, **fields) -> None:
    self._write(name, {k: _plain(v) for k, v in fields.items()})

  def _write(self, name: str, fields: dict) -> None:
    line = {"t": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "s": round(time.monotonic() - self.started, 2), "event": name, **fields}
    with self.lock:
      if self.closed:
        return
      try:
        if self.path is None:
          self.directory.mkdir(parents=True, exist_ok=True)
          self._prune()
          self.path = self.directory / f"{self.prefix}-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
        with open(self.path, "a") as f:
          f.write(json.dumps(line, separators=(",", ":")) + "\n")
      except OSError:
        pass

  def _prune(self) -> None:
    files = sorted(self.directory.glob(f"{self.prefix}-*.jsonl"))
    for old in files[:max(0, len(files) - self.keep + 1)]:
      old.unlink(missing_ok=True)
      for image in self.directory.glob(f"{old.stem}-*.png"):
        image.unlink(missing_ok=True)

  def rx(self, message_id: int) -> None:
    key = f"0x{message_id:04x}"
    self.received[key] += 1
    if self.received[key] == 1:
      self.event(self.first_rx_event, message=key)

  def raw(self, message_id: int, payload: bytes) -> None:
    """Every parameter of an iAP2 frame the phone sent, skipping repeats, to learn what an app such as Waze puts on the wire."""
    with self.lock:
      if self.raw_count >= RAW_LIMIT or self.raw_last.get(message_id) == payload:
        return
      self.raw_last[message_id] = payload
      self.raw_count += 1
    try:
      from openpilot.starpilot.system.carplay.iap2.wire import parse_params
      params = [[pid, value.hex()[:RAW_HEX]] for pid, value in parse_params(payload)]
    except Exception:
      params = None
    self._write("raw", {"message": f"0x{message_id:04x}", "bytes": len(payload), "params": params,
                        **({} if params is not None else {"payload": payload.hex()[:RAW_HEX]})})

  def proto(self, message_id: int, payload: bytes) -> None:
    """A protobuf message the phone sent (Android Auto navigation status), decoded, skipping repeats; turn images saved aside."""
    with self.lock:
      if self.raw_count >= RAW_LIMIT or self.raw_last.get(message_id) == payload:
        return
      self.raw_last[message_id] = payload
      self.raw_count += 1
    tree = proto_tree(payload)
    self._write("raw", {"message": f"0x{message_id:04x}", "bytes": len(payload),
                        **({"fields": tree} if tree is not None else {"payload": payload.hex()[:RAW_HEX]})})
    for image in _images(payload):
      self._image(message_id, image)

  def _image(self, message_id: int, image: bytes) -> None:
    with self.lock:
      if self.closed or self.path is None or image in self.images or len(self.images) >= IMAGE_LIMIT:
        return
      self.images.add(image)
      name = self.directory / f"{self.path.stem}-{len(self.images):02d}-0x{message_id:04x}.png"
    try:
      name.write_bytes(image)
    except OSError:
      return
    self.event("image", message=f"0x{message_id:04x}", file=name.name, bytes=len(image))

  def source(self, name: str) -> None:
    app = nav_app(name)
    if app and app not in self.apps:
      self.apps.add(app)
      self.event("nav_app", app=app, source=name)

  def distance_due(self) -> bool:
    now = time.monotonic()
    if now - self.last_distance >= DISTANCE_EVERY_S:
      self.last_distance = now
      return True
    return False

  def close(self, reason: str = "", **summary) -> None:
    self.event("session_end", reason=reason, received=dict(self.received), apps=sorted(self.apps), steps=self.steps,
               published=self.published, guidance=any(self.received.get(m) for m in self.guidance_messages), **summary)
    with self.lock:
      self.closed = True
