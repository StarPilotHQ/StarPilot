"""Bounded durable Sentry events and captured camera evidence."""

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import time
import uuid

from openpilot.starpilot.sentry_mode.mp4 import write_mp4
from openpilot.starpilot.storage import starpilot_storage_root
from openpilot.starpilot.stored_artifacts import DeletionLimit, remove_entry, usage


MAX_CLIP_BYTES = 48 << 20
MAX_EVENTS = 512
MAX_EVENT_BYTES = 512
ID = re.compile(r"[0-9a-f]{32}\Z")
FIELDS = {"version", "eventId", "sessionId", "kind", "monoTimeNs", "wallTimeNs"}
BATTERY_FIELDS = {"voltage", "cutoff"}
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


OBSERVATIONS = {"peakMg": 50000, "nearSeconds": 86400, "vehicleAgeMs": 10000, "approachAgeMs": 10000, "lingerSeconds": 120}


def valid_trigger(event: dict) -> bool:
  return event.get("kind") == "warning" and event.get("trigger") in ("approach", "linger", "impact", "vehicle", "obstruction")


def valid_person_age(event: dict) -> bool:
  age = event.get("personAgeMs")
  return event.get("kind") in ("warning", "alarm") and type(age) is int and 0 <= age <= 10_000


def valid_tenths(value: object) -> bool:
  return type(value) is int and 0 < value < 1000


def volts(tenths: int) -> str:
  return f"{tenths / 10:.1f} V"


class StorageUnavailable(Exception):
  """No event was published by this call; recording cannot continue."""


@dataclass(frozen=True)
class RecordReceipt:
  event_id: str
  # False means published but persistence across power loss was not confirmed.
  durable: bool


def _private(info: os.stat_result, *, directory: bool = False) -> bool:
  return (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1) and \
    info.st_uid == os.geteuid() and info.st_mode & 0o077 == 0


def _valid(value: object, event_id: str) -> bool:
  if type(value) is not dict:
    return False
  if any(type(key) is not str for key in value):
    return False
  fields = {key: item for key, item in value.items() if type(key) is str}
  battery = fields.get("kind") == "battery"
  base = FIELDS | BATTERY_FIELDS if battery else FIELDS
  for key, limit in OBSERVATIONS.items():
    if key in fields:
      observed = fields[key]
      if fields.get("kind") not in ("warning", "alarm") or type(observed) is not int or not 0 <= observed <= limit:
        return False
      base = base | {key}
  if "trigger" in fields:
    if not valid_trigger(fields):
      return False
    base = base | {"trigger"}
  if "muted" in fields:
    if fields.get("trigger") != "impact" or fields["muted"] is not True:
      return False
    base = base | {"muted"}
  if "personAgeMs" in fields:
    if not valid_person_age(fields):
      return False
    base = base | {"personAgeMs"}
  if set(fields) not in (base, base | {"simulated"}) or ("simulated" in fields and fields["simulated"] is not True) or ID.fullmatch(event_id) is None:
    return False
  if battery and not all(valid_tenths(fields[key]) for key in BATTERY_FIELDS):
    return False
  version = fields["version"]
  session_id = fields["sessionId"]
  mono_time = fields["monoTimeNs"]
  wall_time = fields["wallTimeNs"]
  return (type(version) is int and version == 1 and
          fields["eventId"] == event_id and
          type(session_id) is str and ID.fullmatch(session_id) is not None and
          fields["kind"] in ("warning", "alarm", "selfie", "battery") and
          type(mono_time) is int and 0 <= mono_time < 2**63 and
          type(wall_time) is int and 0 <= wall_time < 2**63)


def _unique(pairs: list[tuple[str, object]]) -> dict:
  result: dict = {}
  for key, value in pairs:
    if key in result:
      raise ValueError("duplicate event field")
    result[key] = value
  return result


class ClipLease:
  def __init__(self, fd, size):
    self.video_fd, self.size = fd, size
    self.source = self

  def current(self):
    return _private(os.fstat(self.video_fd))

  def close(self):
    os.close(self.video_fd)


class EventStore:
  def __init__(self, root: Path | None = None):
    self.root = root if root is not None else starpilot_storage_root() / "sentry/events"
    self.session_id = uuid.uuid4().hex

  def _open_directory(self, *, create: bool = False) -> int:
    # Traverse from an already-open filesystem root. mkdir(parents=True) would
    # follow a replaced ancestor before the final O_NOFOLLOW check.
    if not self.root.is_absolute() or ".." in self.root.parts:
      raise StorageUnavailable("Event directory path is unavailable")
    fd = os.open("/", DIR_FLAGS)
    try:
      for component in self.root.parts[1:]:
        if create:
          try:
            os.mkdir(component, mode=0o700, dir_fd=fd)
          except FileExistsError:
            pass
        child = os.open(component, DIR_FLAGS, dir_fd=fd)
        os.close(fd)
        fd = child
      return fd
    except BaseException:
      os.close(fd)
      raise

  def _same_directory(self, fd: int) -> bool:
    try:
      current = self._open_directory()
      try:
        opened_info, current_info = os.fstat(fd), os.fstat(current)
        return (opened_info.st_dev, opened_info.st_ino) == (current_info.st_dev, current_info.st_ino)
      finally:
        os.close(current)
    except OSError:
      return False

  @contextmanager
  def _directory(self, *, create: bool = False):
    fd = self._open_directory(create=create)
    try:
      info = os.fstat(fd)
      if not _private(info, directory=True) or not self._same_directory(fd):
        raise StorageUnavailable("Event directory is unavailable")
      yield fd
    finally:
      os.close(fd)

  def signature(self) -> tuple[int, int, int] | None:
    """Event directory identity and mtime, which change on every publish or removal; None when unavailable."""
    try:
      with self._directory() as directory:
        info = os.fstat(directory)
        return info.st_dev, info.st_ino, info.st_mtime_ns
    except (OSError, StorageUnavailable):
      return None

  @staticmethod
  def _protected(directory, event_id):
    try:
      if not stat.S_ISDIR(os.stat(event_id, dir_fd=directory, follow_symlinks=False).st_mode):
        return False
      evidence = os.open(event_id, DIR_FLAGS, dir_fd=directory)
      try:
        os.stat(".protected", dir_fd=evidence, follow_symlinks=False)
        return True
      finally:
        os.close(evidence)
    except FileNotFoundError:
      return False
    except OSError:
      return True  # Never reclaim an unreadable directory.

  def protect(self, event_id, enabled, *, permitted):
    if type(enabled) is not bool or type(event_id) is not str or not ID.fullmatch(event_id):
      raise ValueError("Invalid protection request")
    with self._directory() as directory:
      lock = os.open(".lock", FILE_FLAGS, dir_fd=directory)
      try:
        if not _private(os.fstat(lock)):
          raise StorageUnavailable("Invalid lock")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not permitted():
          raise PermissionError("Session expired")
        if not _private(os.stat(event_id + ".json", dir_fd=directory, follow_symlinks=False)):
          raise StorageUnavailable("Invalid record")
        if self._protected(directory, event_id) == enabled:
          return
        if enabled:
          try:
            os.mkdir(event_id, 0o700, dir_fd=directory)
          except FileExistsError:
            pass
        evidence = os.open(event_id, DIR_FLAGS, dir_fd=directory)
        try:
          if not _private(os.fstat(evidence), directory=True):
            raise StorageUnavailable("Invalid evidence")
          if not permitted():
            raise PermissionError("Session expired")
          if enabled:
            os.close(os.open(".protected", os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=evidence))
          else:
            os.unlink(".protected", dir_fd=evidence)
          os.fsync(evidence)
          os.fsync(directory)
        finally:
          os.close(evidence)
      finally:
        os.close(lock)

  @staticmethod
  def _space(directory):
    stats = os.fstatvfs(directory)
    return stats.f_bavail * stats.f_frsize

  def _reclaim(self, directory, count, reserve, permitted):
    if count < MAX_EVENTS and self._space(directory) >= reserve:
      return
    candidates = []
    with os.scandir(directory) as entries:
      for i, entry in enumerate(entries):
        if i > MAX_EVENTS * 2:
          raise StorageUnavailable("Unexpected inventory size")
        key = entry.name.removesuffix(".json")
        if not ID.fullmatch(key) or entry.name != key + ".json" or self._protected(directory, key):
          continue
        try:
          fd = os.open(entry.name, FILE_FLAGS, dir_fd=directory)
          try:
            if not _private(os.fstat(fd)):
              continue
            data = json.loads(os.read(fd, MAX_EVENT_BYTES + 1), object_pairs_hook=_unique)
          finally:
            os.close(fd)
          if _valid(data, key) and data["kind"] in ("warning", "alarm"):
            candidates.append((data["wallTimeNs"], key))
        except (OSError, ValueError, RecursionError):
          continue
    # Reclaim only when the known files can meet the requested reserve. Unrelated disk
    # pressure must not wipe a collection without making room for a new clip.
    victims = []
    available = self._space(directory)
    for _, key in sorted(candidates):
      try:
        child = os.open(key, DIR_FLAGS, dir_fd=directory)
      except FileNotFoundError:
        if count - len(victims) >= MAX_EVENTS:
          victims.append(key)
      except OSError:
        continue
      else:
        try:
          if not _private(os.fstat(child), directory=True):
            continue
          size = 0
          with os.scandir(child) as entries:
            for item in entries:
              if item.name not in ("wide.mp4", "wide.h264", "cabin.mp4", "cabin.h264", "wide.jpg", "cabin.jpg", ".wide.tmp", ".cabin.tmp"):
                break
              info = item.stat(follow_symlinks=False)
              if not _private(info):
                break
              size += info.st_blocks * 512
            else:
              if size or count - len(victims) >= MAX_EVENTS:
                available += size
                victims.append(key)
        finally:
          os.close(child)
      if count - len(victims) < MAX_EVENTS and available >= reserve:
        break
    if available < reserve:
      if count >= MAX_EVENTS:
        raise StorageUnavailable("No space for a new event")
      return  # Preserve the new metadata even if saving video will be impossible.
    for key in victims:
      if not permitted() or not self._same_directory(directory):
        raise StorageUnavailable("No longer armed")
      if self._protected(directory, key):
        continue
      remove_entry(directory, key, [16])
      os.unlink(key + ".json", dir_fd=directory)
      count -= 1
      if count < MAX_EVENTS and self._space(directory) >= reserve:
        return
    if count >= MAX_EVENTS:
      raise StorageUnavailable("No unprotected motion events available")

  def record(self, kind: str, mono_time_ns: int, *, permitted: Callable[[], bool], images: dict | None = None, simulated: bool = False,
             details: dict | None = None, cameras: int = 0) -> RecordReceipt:
    event_id = uuid.uuid4().hex
    value = {"version": 1, "eventId": event_id, "sessionId": self.session_id, "kind": kind,
             "monoTimeNs": mono_time_ns, "wallTimeNs": time.time_ns(), **(details or {})}
    if simulated:
      value["simulated"] = True
    if not _valid(value, event_id):
      raise ValueError("Invalid Sentry event")
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    if len(raw) > MAX_EVENT_BYTES:
      raise ValueError("Sentry event exceeds its storage limit")
    if not permitted():
      raise StorageUnavailable("Sentry is no longer armed")
    published = False
    try:
      with self._directory(create=True) as directory:
        lock = os.open(".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory)
        try:
          if not _private(os.fstat(lock)):
            raise StorageUnavailable("Event lock is unavailable")
          fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
          # Unknown entries count against capacity but are never evicted automatically.
          count = 0
          with os.scandir(directory) as entries:
            for entry in entries:
              if ID.fullmatch(entry.name) and entry.is_dir(follow_symlinks=False):
                try:
                  metadata = os.stat(entry.name + ".json", dir_fd=directory, follow_symlinks=False)
                  if _private(metadata):
                    continue  # Evidence directory and published metadata are one event.
                except OSError:
                  pass  # Interrupted evidence still consumes capacity.
              if entry.name != ".lock":
                count += 1
                if count > MAX_EVENTS or (count == MAX_EVENTS and not cameras):
                  raise StorageUnavailable("Event storage is full")
          for camera, body in (images or {}).items():
            if (camera not in ("wide", "cabin") or not isinstance(body, bytes) or not 4 <= len(body) <= 1_000_000 or
                not body.startswith(b"\xff\xd8") or not body.endswith(b"\xff\xd9")):
              raise ValueError("Invalid event image")
          if cameras:
            self._reclaim(directory, count, (2 << 30) + cameras * (MAX_CLIP_BYTES + (1 << 20)), permitted)
          if images or cameras:
            os.mkdir(event_id, mode=0o700, dir_fd=directory)
            image_directory = os.open(event_id, DIR_FLAGS, dir_fd=directory)
            try:
              for camera, body in (images or {}).items():
                fd = os.open(camera + ".jpg", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=image_directory)
                with os.fdopen(fd, "wb") as output:
                  output.write(body)
                  output.flush()
                  os.fsync(output.fileno())
              os.fsync(image_directory)
            finally:
              os.close(image_directory)
          temporary = f".{event_id}.tmp"
          fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
          try:
            with os.fdopen(fd, "wb") as output:
              output.write(raw)
              output.flush()
              os.fsync(output.fileno())
            if not self._same_directory(directory) or not permitted():
              raise StorageUnavailable("Sentry authority or event directory changed")
            # An atomic no-replace publication: a coincident ID cannot overwrite
            # an existing event, including an unexpected symlink.
            os.link(temporary, event_id + ".json", src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
            published = True
          finally:
            os.unlink(temporary, dir_fd=directory)
          os.fsync(directory)
        finally:
          os.close(lock)
    except (OSError, StorageUnavailable) as error:
      if published:
        return RecordReceipt(event_id, durable=False)
      raise StorageUnavailable(str(error)) from error
    return RecordReceipt(event_id, durable=True)

  def delete(self, event_id=None, *, permitted=lambda: True):
    if event_id is not None and (type(event_id) is not str or ID.fullmatch(event_id) is None):
      raise ValueError('Invalid event selection')
    if not permitted():
      raise PermissionError('Galaxy session expired')
    more = False
    try:
      with self._directory() as directory:
        lock = os.open('.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory)
        try:
          if not _private(os.fstat(lock)):
            raise StorageUnavailable('Event lock is unavailable')
          fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
          if not permitted():
            raise PermissionError('Galaxy session expired')
          budget = [4096]
          if event_id is None:
            with os.scandir(directory) as entries:
              for entry in entries:
                key = entry.name.removesuffix('.json')
                if ID.fullmatch(key) and self._protected(directory, key):
                  continue
                if entry.name != '.lock':
                  try:
                    remove_entry(directory, entry.name, budget)
                  except DeletionLimit:
                    more = True
                    break
          else:
            if self._protected(directory, event_id):
              raise StorageUnavailable("Unprotect this event before deleting it")
            for name in (event_id, '.' + event_id + '.tmp', event_id + '.json'):
              remove_entry(directory, name, budget)
          if not self._same_directory(directory):
            raise StorageUnavailable('Event directory changed')
          os.fsync(directory)
        finally:
          os.close(lock)
    except FileNotFoundError:
      pass
    except (OSError, DeletionLimit) as error:
      raise StorageUnavailable('Event cleanup could not be completed') from error
    return {'more': more}

  def snapshot(self) -> dict:
    result: dict = {"version": 1, "events": [], "incomplete": False, "capacity": MAX_EVENTS, "storageBytes": 0, "storageIncomplete": False}
    try:
      with self._directory() as directory:
        with os.scandir(directory) as entries:
          count = 0
          for entry in entries:
            if entry.name == ".lock" or (ID.fullmatch(entry.name) and entry.is_dir(follow_symlinks=False)):
              continue
            count += 1
            if count > MAX_EVENTS:
              result["incomplete"] = True
              break
            event_id = entry.name.removesuffix(".json")
            if entry.name != event_id + ".json" or ID.fullmatch(event_id) is None:
              result["incomplete"] = True
              continue
            try:
              fd = os.open(entry.name, FILE_FLAGS, dir_fd=directory)
              try:
                if not _private(os.fstat(fd)):
                  raise ValueError("Invalid event file")
                raw = os.read(fd, MAX_EVENT_BYTES + 1)
              finally:
                os.close(fd)
              if len(raw) > MAX_EVENT_BYTES:
                raise ValueError("Event too large")
              value = json.loads(raw, object_pairs_hook=_unique)
              if not _valid(value, event_id):
                raise ValueError("Invalid event metadata")
              if self._protected(directory, event_id):
                value["protected"] = True
              if value.get('simulated') and not value.get("protected") and time.time_ns() - value['wallTimeNs'] > 600_000_000_000:
                remove_entry(directory, event_id, [16])
                os.unlink(entry.name, dir_fd=directory)
                continue
              result["events"].append(value)
            except (OSError, ValueError, TypeError, RecursionError):
              result["incomplete"] = True
        result["storageBytes"], result["storageIncomplete"] = usage(directory)
        if not self._same_directory(directory):
          raise StorageUnavailable("Event directory changed")
    except FileNotFoundError:
      return result
    except OSError as error:
      raise StorageUnavailable("Event storage unavailable") from error
    result["events"].sort(key=lambda event: (event["wallTimeNs"], event["eventId"]), reverse=True)
    return result

  def image(self, event_id: str, camera: str) -> bytes:
    if ID.fullmatch(event_id) is None or camera not in ("wide", "cabin"):
      raise StorageUnavailable("Unknown event image")
    body = self._media(event_id, camera + ".jpg", 1_000_000)
    if not 4 <= len(body) <= 1_000_000 or not body.startswith(b"\xff\xd8") or not body.endswith(b"\xff\xd9"):
      raise StorageUnavailable("Invalid image")
    return body

  def clip(self, event_id: str, camera="wide") -> bytes:
    if camera not in ("wide", "cabin") or not ID.fullmatch(event_id):
      raise StorageUnavailable("Unknown event")
    return self._media(event_id, camera + ".h264", MAX_CLIP_BYTES)

  def _media(self, event_id: str, name: str, limit: int) -> bytes:
    with self._directory() as directory:
      # Only published events can expose evidence.
      event_fd = os.open(event_id + ".json", FILE_FLAGS, dir_fd=directory)
      try:
        if not _private(os.fstat(event_fd)):
          raise StorageUnavailable("Invalid event")
      finally:
        os.close(event_fd)
      images = os.open(event_id, DIR_FLAGS, dir_fd=directory)
      try:
        if not _private(os.fstat(images), directory=True):
          raise StorageUnavailable("Invalid image directory")
        fd = os.open(name, FILE_FLAGS, dir_fd=images)
        try:
          if not _private(os.fstat(fd)):
            raise StorageUnavailable("Invalid image")
          if not 0 < os.fstat(fd).st_size <= limit:
            raise StorageUnavailable("Invalid evidence size")
          return os.read(fd, limit + 1)
        finally:
          os.close(fd)
      finally:
        os.close(images)

  def save_clip(self, event_id: str, packets: list[bytes], camera="wide", dimensions=(0, 0)) -> None:
    """Publish a silent MP4 without re-encoding. Retain raw evidence if remuxing fails."""
    if camera not in ("wide", "cabin") or not ID.fullmatch(event_id) or not 0 < sum(map(len, packets)) <= MAX_CLIP_BYTES:
      raise ValueError("Invalid video")
    with self._directory() as directory:
      evidence = os.open(event_id, DIR_FLAGS, dir_fd=directory)
      try:
        if not _private(os.fstat(evidence), directory=True) or self._space(evidence) < (2 << 30) + MAX_CLIP_BYTES:
          raise StorageUnavailable("Video storage unavailable")
        temp = "." + camera + ".tmp"
        fd = os.open(temp, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=evidence)
        with os.fdopen(fd, "w+b") as output:
          try:
            write_mp4(output, packets, *dimensions)
            name = camera + ".mp4"
          except ValueError:
            output.seek(0)
            output.truncate()
            output.writelines(packets)
            name = camera + ".h264"
          output.flush()
          os.fsync(fd)
        os.rename(temp, name, src_dir_fd=evidence, dst_dir_fd=evidence)
        os.fsync(evidence)
      finally:
        os.close(evidence)

  def video(self, event_id, camera):
    if not ID.fullmatch(event_id) or camera not in ("wide", "cabin"):
      raise StorageUnavailable("Invalid clip")
    with self._directory() as directory:
      if not _private(os.stat(event_id + ".json", dir_fd=directory, follow_symlinks=False)):
        raise StorageUnavailable("Unpublished clip")
      evidence = os.open(event_id, DIR_FLAGS, dir_fd=directory)
      try:
        if not _private(os.fstat(evidence), directory=True):
          raise StorageUnavailable("Invalid directory")
        fd = os.open(camera + ".mp4", FILE_FLAGS, dir_fd=evidence)
        info = os.fstat(fd)
        if not _private(info) or not 0 < info.st_size <= MAX_CLIP_BYTES + (1 << 20):
          os.close(fd)
          raise StorageUnavailable("Invalid clip")
        return ClipLease(fd, info.st_size)
      finally:
        os.close(evidence)

  def media(self, event_id):
    if not ID.fullmatch(event_id):
      return {}
    result = {}
    try:
      with self._directory() as directory:
        evidence = os.open(event_id, DIR_FLAGS, dir_fd=directory)
        try:
          if not _private(os.fstat(evidence), directory=True):
            return {}
          for camera in ("wide", "cabin"):
            for ext in ("mp4", "h264"):
              try:
                info = os.stat(camera + "." + ext, dir_fd=evidence, follow_symlinks=False)
                if _private(info) and 0 < info.st_size <= MAX_CLIP_BYTES + (1 << 20):
                  result[camera] = ext
                  break
              except OSError:
                pass
        finally:
          os.close(evidence)
    except (OSError, StorageUnavailable):
      pass
    return result

  def images(self, event_id: str) -> list[str]:
    if ID.fullmatch(event_id) is None:
      return []
    try:
      with self._directory() as directory:
        images = os.open(event_id, DIR_FLAGS, dir_fd=directory)
        try:
          if not _private(os.fstat(images), directory=True):
            return []
          result = []
          for camera in ("wide", "cabin"):
            try:
              info = os.stat(camera + ".jpg", dir_fd=images, follow_symlinks=False)
              if _private(info) and 4 <= info.st_size <= 1_000_000:
                result.append(camera)
            except OSError:
              pass
          return result
        finally:
          os.close(images)
    except (OSError, StorageUnavailable):
      return []
