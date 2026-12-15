"""Bounded external Linux button observations for a separate action owner."""

from collections import deque
from dataclasses import dataclass, field
import fcntl
import hashlib
from itertools import islice
import os
from pathlib import Path
import re
import stat
import struct
import time


DEV_ROOT = Path("/dev/input")
SYS_ROOT = Path("/sys/class/input")
EVENT_NAME = re.compile(r"event[0-9]+\Z")
MODALIAS = re.compile(r"input:b([0-9a-f]{4})v([0-9a-f]{4})p([0-9a-f]{4})e([0-9a-f]{4})", re.IGNORECASE)
EVENT = struct.Struct("@llHHi")
EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
SYN_DROPPED = 3
ABS_HAT0X, ABS_HAT3Y = 16, 23
HAT_EVENT_BASE = 0x10000
EXTERNAL_BUSES = frozenset((0x0003, 0x0005))
RESCAN_NS = 2_000_000_000
MAX_AGE_NS = 250_000_000
SIBLING_WINDOW_NS = 50_000_000
MAX_DEVICES = 16
MAX_CANDIDATES = 64
MAX_EVENTS_DEVICE = 64
MAX_EVENTS_POLL = 256
EVIOCSCLOCKID = 0x400445A0
KEY_STATE_BYTES = 64
EVIOCGKEY = 0x80004518 | (KEY_STATE_BYTES << 16)
ABS_INFO = struct.Struct("iiiiii")
HISTORY_EVENTS = 40
TYPING_KEYS = range(1, 89)


@dataclass(frozen=True)
class Press:
  device_id: str
  code: int
  timestamp_ns: int


@dataclass(frozen=True)
class _Identity:
  path: Path
  device_id: str
  name: str
  bus: int
  uniq: str = ""


@dataclass
class _Open:
  identity: _Identity
  fd: int
  armed_keys: set[int] = field(default_factory=set)
  pressed_keys: set[int] = field(default_factory=set)
  neutral_hats: set[int] = field(default_factory=set)
  hat_values: dict[int, int] = field(default_factory=dict)
  buffer: bytearray = field(default_factory=bytearray)


def _text(path: Path) -> str:
  try:
    return path.read_text(encoding="utf-8", errors="replace").strip()
  except OSError:
    return ""


def _bits(raw: str) -> set[int]:
  try:
    words = raw.split()
    if not words or any(not re.fullmatch(r"[0-9a-fA-F]{1,16}", word) for word in words):
      return set()
    width = struct.calcsize("L") * 8
    return {index * width + bit for index, word in enumerate(reversed(words))
            for bit in range(width) if int(word, 16) & (1 << bit)}
  except (TypeError, ValueError):
    return set()


def _button_capable(sysfs: Path) -> bool:
  capabilities = sysfs / "capabilities"
  keys = _bits(_text(capabilities / "key"))
  axes = _bits(_text(capabilities / "abs"))
  relative = _bits(_text(capabilities / "rel"))
  props = _bits(_text(sysfs / "properties"))
  if 1 in props or 2 in props or 3 in props or 0x14A in keys:
    return False
  if 0 in relative or 1 in relative or any(0x2F <= axis <= 0x3D for axis in axes):
    return False
  if any(0x110 <= code <= 0x117 for code in keys):
    return False
  return any(0 < code < 0x110 or 0x120 <= code <= 0x14F for code in keys) or \
    any(ABS_HAT0X <= axis <= ABS_HAT3Y for axis in axes)


def _inspect(path: Path) -> _Identity | None:
  if not EVENT_NAME.fullmatch(path.name):
    return None
  sysfs = SYS_ROOT / path.name / "device"
  match = MODALIAS.match(_text(sysfs / "modalias"))
  if match is None:
    return None
  bus, vendor, product, _version = (int(token, 16) for token in match.groups())
  if bus not in EXTERNAL_BUSES or not _button_capable(sysfs):
    return None
  name = _text(sysfs / "name") or "External input"
  uniq = _text(sysfs / "uniq")
  identity = f"{bus:04x}:{vendor:04x}:{product:04x}:{name.casefold()}:{uniq.casefold()}"
  return _Identity(path, hashlib.sha256(identity.encode()).hexdigest()[:20], name[:80], bus, uniq)


def allowed_identities(identities: list[_Identity]) -> dict[Path, _Identity]:
  """Refuse ambiguous identities, except interfaces of one Bluetooth device sharing its address."""
  groups: dict[str, list[_Identity]] = {}
  for identity in identities:
    groups.setdefault(identity.device_id, []).append(identity)
  return {identity.path: identity for group in groups.values()
          if len(group) == 1 or all(item.bus == 0x0005 and item.uniq for item in group)
          for identity in group}


def _fresh(seconds: int, microseconds: int, now_ns: int) -> int | None:
  if seconds < 0 or not 0 <= microseconds < 1_000_000:
    return None
  stamp = seconds * 1_000_000_000 + microseconds * 1_000
  return stamp if 0 <= now_ns - stamp <= MAX_AGE_NS else None


def _hat_code(axis: int, value: int) -> int:
  return HAT_EVENT_BASE + (axis - ABS_HAT0X) * 2 + int(value > 0)


class InputReader:
  def __init__(self, *, observe_button=None):
    self._observe_button = observe_button
    self._opened: dict[Path, _Open] = {}
    self._next_scan_ns = 0
    self._closed = False
    self._last_press: dict[tuple[str, int], tuple[Path, int]] = {}
    self._refused: dict[str, str] = {}
    self._history: deque[dict] = deque(maxlen=HISTORY_EVENTS)

  def _note(self, path: Path, kind: str, code: int | None = None, value: int | None = None, outcome: str = "",
            age_ns: int | None = None) -> None:
    if self._observe_button is not None and code is not None and (
        (kind == "key" and value == 1) or (kind == "hat" and value in (-1, 1))):
      identity = self._opened[path].identity
      if identity.bus == 0x0005:
        button = code if kind == "key" else _hat_code(code, value)
        self._observe_button(identity.device_id, button, outcome, None if age_ns is None else age_ns // 1_000_000)
    if kind == "key" and code in TYPING_KEYS:
      code = None
    self._history.append({"event": path.name, "kind": kind, "code": code, "value": value, "outcome": outcome,
                          "ageMs": None if age_ns is None else age_ns // 1_000_000, "at": time.monotonic_ns() // 1_000_000})

  def _remove(self, path: Path, reason: str = "") -> None:
    opened = self._opened.pop(path, None)
    self._last_press = {key: last for key, last in self._last_press.items() if last[0] != path}
    if opened is not None:
      if reason:
        self._note(path, "closed", outcome=reason)
      try:
        os.close(opened.fd)
      except OSError:
        pass

  def _open(self, identity: _Identity) -> None:
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW
    try:
      fd = os.open(identity.path, flags)
      try:
        if not stat.S_ISCHR(os.fstat(fd).st_mode):
          self._refused[identity.path.name] = "not a device"
          return
        try:
          fcntl.ioctl(fd, EVIOCSCLOCKID, struct.pack("i", time.CLOCK_MONOTONIC))
        except OSError:
          self._refused[identity.path.name] = "monotonic clock unsupported"
          raise
        opened = _Open(identity, fd)
        try:
          state = fcntl.ioctl(fd, EVIOCGKEY, bytes(KEY_STATE_BYTES))
          if len(state) == KEY_STATE_BYTES:
            opened.armed_keys = {code for code in range(1, 0x150) if not state[code // 8] & (1 << (code % 8))}
        except OSError:
          pass
        for axis in range(ABS_HAT0X, ABS_HAT3Y + 1):
          try:
            state = fcntl.ioctl(fd, 0x80184540 + axis, bytes(ABS_INFO.size))
            if len(state) == ABS_INFO.size and ABS_INFO.unpack(state)[0] == 0:
              opened.neutral_hats.add(axis)
              opened.hat_values[axis] = 0
          except OSError:
            pass
        self._opened[identity.path] = opened
        self._note(identity.path, "opened", outcome=f"{len(opened.armed_keys)} keys armed")
        fd = -1
      finally:
        if fd >= 0:
          os.close(fd)
    except OSError as error:
      self._refused.setdefault(identity.path.name, f"open failed: {error.strerror or type(error).__name__}"[:60])
      return

  def _rescan(self, now_ns: int) -> None:
    self._next_scan_ns = now_ns + RESCAN_NS
    try:
      candidates = list(islice((path for path in DEV_ROOT.glob("event*") if EVENT_NAME.fullmatch(path.name)), MAX_CANDIDATES + 1))
      if len(candidates) > MAX_CANDIDATES:
        candidates = []
      else:
        candidates.sort()
    except OSError:
      candidates = []
    identities = [identity for path in candidates if (identity := _inspect(path)) is not None]
    allowed = allowed_identities(identities)
    self._refused = {identity.path.name: "duplicate identity" for identity in identities if identity.path not in allowed}
    for path, opened in list(self._opened.items()):
      if path not in allowed or opened.identity != allowed[path]:
        self._remove(path, "no longer eligible")
    for path, identity in allowed.items():
      if len(self._opened) >= MAX_DEVICES:
        self._refused[path.name] = "device limit"
        continue
      if path not in self._opened:
        self._open(identity)

  def _decode(self, opened: _Open, raw: bytes, now_ns: int) -> Press | None:
    seconds, microseconds, event_type, code, value = EVENT.unpack(raw)
    path = opened.identity.path
    if event_type == EV_SYN and code == SYN_DROPPED:
      self._remove(path, "kernel dropped events")
      return None
    tracked = event_type == EV_KEY or (event_type == EV_ABS and ABS_HAT0X <= code <= ABS_HAT3Y)
    kind = "key" if event_type == EV_KEY else "hat"
    stamp = _fresh(seconds, microseconds, now_ns)
    if stamp is None:
      if tracked:
        self._note(path, kind, code, value, "stale", now_ns - (seconds * 1_000_000_000 + microseconds * 1_000))
      return None
    if event_type == EV_KEY:
      if value == 0:
        opened.pressed_keys.discard(code)
        opened.armed_keys.add(code)
        self._note(path, kind, code, value, "release", now_ns - stamp)
      elif value == 1 and code in opened.armed_keys and code not in opened.pressed_keys:
        opened.pressed_keys.add(code)
        self._note(path, kind, code, value, "press", now_ns - stamp)
        return Press(opened.identity.device_id, code, stamp)
      elif value == 1:
        self._note(path, kind, code, value, "ignored: held since open" if code not in opened.armed_keys else "ignored: already down",
                   now_ns - stamp)
    elif event_type == EV_ABS and ABS_HAT0X <= code <= ABS_HAT3Y and value in (-1, 0, 1):
      if value == 0:
        opened.neutral_hats.add(code)
        opened.hat_values[code] = 0
      elif code in opened.neutral_hats and value != opened.hat_values.get(code):
        opened.hat_values[code] = value
        self._note(path, kind, code, value, "press", now_ns - stamp)
        return Press(opened.identity.device_id, _hat_code(code, value), stamp)
      else:
        self._note(path, kind, code, value, "ignored: not neutral", now_ns - stamp)
    return None

  def poll(self, now_ns: int) -> list[Press]:
    if self._closed:
      return []
    if type(now_ns) is not int or now_ns < 0:
      raise ValueError("Monotonic timestamp required")
    if now_ns >= self._next_scan_ns or now_ns + RESCAN_NS < self._next_scan_ns:
      self._rescan(now_ns)
    presses: list[Press] = []
    remaining = MAX_EVENTS_POLL
    for path, opened in list(self._opened.items()):
      if remaining == 0:
        self._remove(path, "poll event budget used")
        continue
      try:
        chunk = os.read(opened.fd, EVENT.size * (min(MAX_EVENTS_DEVICE, remaining) + 1))
      except BlockingIOError:
        continue
      except OSError:
        self._remove(path, "read failed")
        continue
      if not chunk:
        self._remove(path, "disconnected")
        continue
      opened.buffer.extend(chunk)
      count = len(opened.buffer) // EVENT.size
      if count > min(MAX_EVENTS_DEVICE, remaining) or len(opened.buffer) > EVENT.size * MAX_EVENTS_DEVICE:
        self._remove(path, "event burst over limit")
        continue
      device_presses: list[Press] = []
      for _ in range(count):
        raw = bytes(opened.buffer[:EVENT.size])
        del opened.buffer[:EVENT.size]
        remaining -= 1
        press = self._decode(opened, raw, now_ns)
        if press is not None:
          device_presses.append(press)
        if path not in self._opened:
          break
      if path in self._opened:
        presses.extend(press for press in device_presses if not self._sibling_echo(path, press))
    return presses

  def _sibling_echo(self, path: Path, press: Press) -> bool:
    key = (press.device_id, press.code)
    last = self._last_press.get(key)
    if last is not None and last[0] != path and abs(press.timestamp_ns - last[1]) <= SIBLING_WINDOW_NS:
      self._note(path, "key", press.code, 1, "merged: same press on sibling interface")
      return True
    self._last_press[key] = (path, press.timestamp_ns)
    return False

  def devices(self) -> list[dict]:
    listed = {}
    for _, item in sorted(self._opened.items()):
      listed.setdefault(item.identity.device_id, {"id": item.identity.device_id, "name": item.identity.name, "bus": item.identity.bus})
    return list(listed.values())

  def diagnostics(self) -> dict:
    return {"opened": [path.name for path in sorted(self._opened)], "refused": dict(sorted(self._refused.items())),
            "nowMs": time.monotonic_ns() // 1_000_000, "events": list(self._history)}

  def close(self) -> None:
    if self._closed:
      return
    self._closed = True
    for path in list(self._opened):
      self._remove(path)
    self._last_press.clear()
