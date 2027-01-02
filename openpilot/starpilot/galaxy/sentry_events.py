"""Bounded projection of local Sentry motion metadata."""

import json
import re
import time
from collections.abc import Callable
from typing import Protocol, cast

from openpilot.starpilot.sentry_mode.storage import OBSERVATIONS, BATTERY_FIELDS, EventStore, StorageUnavailable, valid_person_age, valid_tenths, valid_trigger


MAX_RESPONSE_BYTES = 256 * 1024
RECORDING_NS = 90_000_000_000  # Clips end 30 seconds after the event; the rest covers slow saves.
ID = re.compile(r"[0-9a-f]{32}\Z")


class SentryEventsUnavailable(Exception):
  pass


class EventSnapshotSource(Protocol):
  def snapshot(self) -> dict: ...


class EventDeletionSource(Protocol):
  def delete(self, event_id: str | None = None, *, permitted: Callable[[], bool]) -> dict: ...


class SentryEvents:
  def __init__(self, store: EventSnapshotSource | None = None, *, recording: Callable[[], dict] | None = None):
    self.store = store if store is not None else EventStore()
    self.recording = recording if recording is not None else dict

  def snapshot(self) -> dict:
    try:
      source = self.store.snapshot()
      if (type(source) is not dict or type(source.get("version")) is not int or source["version"] != 1 or
          type(source.get("incomplete")) is not bool or type(source.get("capacity")) is not int or source["capacity"] != 512 or
          type(source.get("events")) is not list or len(source["events"]) > 512):
        raise ValueError("Invalid motion inventory")
      recording = self.recording()
      now = time.time_ns()
      events = []
      for value in source["events"]:
        if (type(value) is not dict or type(value.get("eventId")) is not str or
            ID.fullmatch(value["eventId"]) is None or type(value.get("kind")) is not str or
            value["kind"] not in ("warning", "alarm", "selfie", "battery") or
            (value["kind"] == "battery" and not all(valid_tenths(value.get(k)) for k in BATTERY_FIELDS)) or
            type(value.get("wallTimeNs")) is not int or not 0 < value["wallTimeNs"] < 2**63):
          raise ValueError("Invalid motion event")
        media = getattr(self.store, "media", lambda _: {})(value["eventId"])
        waiting = [camera for camera in recording.get(value["eventId"], []) if camera not in media] \
          if 0 <= now - value["wallTimeNs"] <= RECORDING_NS else []
        events.append({"eventId": value["eventId"], "kind": value["kind"],
                       "systemTimeMs": value["wallTimeNs"] // 1_000_000,
                       **({"simulated": True} if value.get("simulated") else {}),
                       **({k: value[k] for k in BATTERY_FIELDS} if value["kind"] == "battery" else {}),
                       **({"trigger": value["trigger"]} if valid_trigger(value) else {}),
                       **({"personAgeMs": value["personAgeMs"]} if valid_person_age(value) else {}),
                       **({"clip": True, "media": media} if media else {}),
                       **({"recording": waiting} if waiting else {}),
                       **({"protected": True} if value.get("protected") else {}),
                       **{k: value[k] for k in OBSERVATIONS if k in value},
                       "images": cast(Callable[[str], list], self.store.images)(value["eventId"]) if hasattr(self.store, "images") else []})
      result = {"schemaVersion": 1, "source": "local", "scanIncomplete": source["incomplete"],
                "capacity": source["capacity"], "events": events,
                "storageBytes": source.get("storageBytes", 0), "storageIncomplete": source.get("storageIncomplete", False)}
      if len(json.dumps(result, separators=(",", ":")).encode()) > MAX_RESPONSE_BYTES:
        raise ValueError("Motion response exceeds limit")
      return result
    except (StorageUnavailable, OSError, ValueError, TypeError, OverflowError, RecursionError) as error:
      raise SentryEventsUnavailable from error

  def protect(self, payload, permitted):
    if type(payload) is not dict or set(payload) != {"eventId", "protected"}:
      raise ValueError("Invalid event")
    try:
      self.store.protect(payload["eventId"], payload["protected"], permitted=permitted)
      return {**self.snapshot(), "more": False}
    except (StorageUnavailable, OSError) as error:
      raise SentryEventsUnavailable from error

  def video(self, event_id, camera):
    try:
      return self.store.video(event_id, camera)
    except (OSError, StorageUnavailable, AttributeError) as error:
      raise SentryEventsUnavailable from error

  def clip(self, event_id, camera="wide"):
    try:
      return self.store.clip(event_id, camera)
    except (OSError, StorageUnavailable, AttributeError) as error:
      raise SentryEventsUnavailable from error

  def image(self, event_id, camera):
    try:
      return self.store.image(event_id, camera)
    except (OSError, StorageUnavailable, AttributeError) as error:
      raise SentryEventsUnavailable from error

  def delete(self, event_id=None, *, permitted=lambda: True):
    try:
      result = cast(EventDeletionSource, self.store).delete(event_id, permitted=permitted)
      return {**self.snapshot(), **result}
    except (StorageUnavailable, OSError, AttributeError) as error:
      raise SentryEventsUnavailable from error
