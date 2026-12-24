"""Model inputs that follow the driving personality, as the manifest's personality_inputs list describes them."""

from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import re

import numpy as np

from openpilot.common.swaglog import cloudlog
from openpilot.starpilot.longitudinal.profile_document import active_personality_id
from openpilot.starpilot.models.catalog import CATALOG_PATH, _document_identity
from openpilot.starpilot.saved_source import read_saved

MANIFEST_KEY = "personality_inputs"
PARAM = "ModelPersonalityInputs"
MAX_PARAM_BYTES = 16384
MAX_ENTRIES = 8
MAX_OPTIONS = 8
MAX_VALUES = 64
MAX_MAGNITUDE = 1e6
MAX_NAME = 40
ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}\Z")
INPUT = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")
RESERVED_INPUTS = frozenset(("desire", "desire_pulse", "traffic_convention", "action_t", "prev_action", "lateral_control_params",
                             "speed_limit", "tfm", "big_tfm", "light_tfm", "prev_feat", "features_buffer", "img", "big_img"))
# The planner's own 100 ms expiry is two of its frames; one late frame would switch the model for a frame.
TRAFFIC_MAX_AGE_NS = 500_000_000


@dataclass(frozen=True)
class Option:
  id: str
  name: str
  value: tuple[float, ...]


@dataclass(frozen=True)
class PersonalityInput:
  id: str
  name: str
  input: str
  options: tuple[Option, ...]
  personalities: tuple[tuple[str, str], ...]

  def option(self, option_id: object) -> Option | None:
    return next((option for option in self.options if option.id == option_id), None)

  def default(self, personality: str) -> Option:
    option = self.option(dict(self.personalities)[personality])
    assert option is not None
    return option


def _match(pattern: re.Pattern, value: object) -> str:
  if not isinstance(value, str) or pattern.fullmatch(value) is None:
    raise ValueError("invalid identifier")
  return value


def _name(value: object) -> str:
  if not isinstance(value, str) or not value.strip() or len(value) > MAX_NAME or not value.isprintable():
    raise ValueError("invalid name")
  return value.strip()


def _value(raw: object) -> tuple[float, ...]:
  if (not isinstance(raw, list) or not 0 < len(raw) <= MAX_VALUES or
      any(type(number) not in (int, float) or not abs(number) <= MAX_MAGNITUDE for number in raw)):
    raise ValueError("invalid option value")
  return tuple(float(number) for number in raw)


def _entry(raw: dict) -> PersonalityInput:
  options = tuple(Option(_match(ID, option["id"]), _name(option["name"]), _value(option["value"])) for option in raw["options"])
  ids = {option.id for option in options}
  if (not 2 <= len(options) <= MAX_OPTIONS or len(ids) != len(options) or
      len({option.name for option in options}) != len(options) or len({len(option.value) for option in options}) != 1):
    raise ValueError("invalid options")
  mapping = raw["personalities"]
  personalities = {name: mapping[name] for name in ("aggressive", "standard", "relaxed")}
  personalities["traffic"] = mapping.get("traffic", personalities["aggressive"])
  if not ids.issuperset(personalities.values()):
    raise ValueError("unknown option")
  name = _match(INPUT, raw["input"])
  if name in RESERVED_INPUTS:
    raise ValueError("reserved input")
  return PersonalityInput(_match(ID, raw["id"]), _name(raw["name"]), name, options, tuple(personalities.items()))


def parse_personality_inputs(raw: object) -> tuple[PersonalityInput, ...]:
  """Keep each entry this version can read; a malformed one never affects the others."""
  entries: list[PersonalityInput] = []
  for item in raw[:MAX_ENTRIES] if isinstance(raw, list) else ():
    try:
      entry = _entry(item)
    except (AttributeError, KeyError, TypeError, ValueError):
      continue
    if all(entry.id != other.id and entry.input != other.input for other in entries):
      entries.append(entry)
  return tuple(entries)


@lru_cache(maxsize=4)
def _cached_inputs(root: Path, identities: tuple) -> dict[str, tuple[PersonalityInput, ...]]:
  from openpilot.starpilot.models.manager import catalog
  return {model_id: entries for model_id, row in catalog(root).items() if (entries := parse_personality_inputs(row.get(MANIFEST_KEY)))}


def personality_inputs(model_id: str, *, root: Path | None = None) -> tuple[PersonalityInput, ...]:
  from openpilot.starpilot.models.manager import ROOT
  root = ROOT if root is None else root
  try:
    models = _cached_inputs(root, (_document_identity(CATALOG_PATH), _document_identity(root / "catalog.json")))
  except (OSError, TypeError, ValueError):
    return ()
  return models.get(model_id, ())


def loaded_personality_inputs(model_id: str, arrays: dict[str, np.ndarray], *, root: Path | None = None) -> tuple[PersonalityInput, ...]:
  """The entries whose input the loaded model has, at the size their options give."""
  loaded = []
  for entry in personality_inputs(model_id, root=root):
    if entry.input in arrays and arrays[entry.input].size == len(entry.options[0].value):
      loaded.append(entry)
    else:
      cloudlog.error("model %s has no matching %s input for %s", model_id, entry.input, entry.id)
  return tuple(loaded)


def settings_model(*, root: Path | None = None) -> str | None:
  """The model that is running, or the one the next start will load. None while Model Lab replaces it with a pair."""
  from openpilot.selfdrive.modeld.helpers import chestnut_present
  from openpilot.starpilot.models.laboratory import configuration
  from openpilot.starpilot.models.manager import ROOT, requested_runtime_id
  from openpilot.starpilot.models.receipt import process_start_ticks, read_pair_receipt, read_receipt
  root = ROOT if root is None else root
  load = read_receipt()
  if load is not None and process_start_ticks(load.pid) == load.process_start_ticks:
    return load.model_id
  pair = read_pair_receipt()
  if pair is not None and process_start_ticks(pair.pid) == pair.process_start_ticks:
    return None
  chestnut = chestnut_present()
  return None if chestnut and configuration(root)["enabled"] else requested_runtime_id(chestnut, root=root)


def decode_overrides(raw: bytes | None) -> dict:
  """The saved {model: {entry: {personality: option}}} document."""
  try:
    document = json.loads(raw) if raw else {}
  except (ValueError, RecursionError):
    document = {}
  return document if isinstance(document, dict) else {}


def read_overrides(params) -> tuple[bytes | None, bool]:
  return read_saved(params, PARAM, MAX_PARAM_BYTES)


def saved_override(document: object, model_id: str, entry: PersonalityInput, personality: str) -> Option | None:
  for key in (model_id, entry.id, personality):
    document = document.get(key) if isinstance(document, dict) else None
  return entry.option(document)


def edit_overrides(document: dict, model_id: str, entry: PersonalityInput, personality: str, option: Option | None) -> dict:
  model = document.get(model_id)
  model = dict(model) if isinstance(model, dict) else {}
  choices = model.get(entry.id)
  choices = dict(choices) if isinstance(choices, dict) else {}
  choices.pop(personality, None)
  if option is not None:
    choices[personality] = option.id
  model.pop(entry.id, None)
  if choices:
    model[entry.id] = choices
  edited = {key: value for key, value in document.items() if key != model_id}
  if model:
    edited[model_id] = model
  return edited


def driving_personality(sm, now_ns: int) -> str | None:
  if not sm.seen["selfdriveState"]:
    return None
  traffic = sm["slcState"].trafficMode
  active = bool(traffic.version == 1 and traffic.effective and 0 <= now_ns - traffic.observedMonoTime <= TRAFFIC_MAX_AGE_NS)
  return active_personality_id(active, sm["selfdriveState"].personality)


class LivePersonalityInputs:
  """modeld's view of the saved overrides, re-read once a second, and the record of what the model was given."""
  REFRESH_NS = 1_000_000_000
  REPEAT_NS = 5_000_000_000

  def __init__(self, params):
    self.params = params
    self.overrides: dict = {}
    self.next_read_ns = 0
    self.selection: dict | None = None
    self.published: dict | None = None
    self.published_ns = 0

  def _refresh(self, now_ns: int) -> None:
    if now_ns < self.next_read_ns:
      return
    self.next_read_ns = now_ns + self.REFRESH_NS
    raw, readable = read_overrides(self.params)
    if read_saved(self.params, "SafeMode", 8) not in ((None, True), (b"0", True)):
      self.overrides = {}
    elif readable:  # A read that overlaps a save is unreadable once; keep the last choices until the next one.
      self.overrides = decode_overrides(raw)

  def select(self, model, sm, now_ns: int) -> dict[str, np.ndarray]:
    self.selection = None
    entries = getattr(model, "personality_inputs", ())
    personality = driving_personality(sm, now_ns) if entries else None
    if personality is None:
      return {}
    self._refresh(now_ns)
    values, options = {}, {}
    for entry in entries:
      override = saved_override(self.overrides, model.model_id, entry, personality)
      option = override or entry.default(personality)
      values[entry.input] = np.array(option.value, dtype=np.float32).reshape(model.npy[entry.input].shape)
      options[entry.id] = {"option": option.id, "source": "model" if override is None else "override"}
    self.selection = {"modelId": model.model_id, "personality": personality, "options": options}
    return values

  def publish(self, publisher, now_ns: int) -> bool:
    if self.selection is None or self.selection == self.published and now_ns - self.published_ns < self.REPEAT_NS:
      return False
    self.published, self.published_ns = self.selection, now_ns
    try:
      from openpilot.cereal import messaging
      message = messaging.new_message(None, valid=True, logMonoTime=now_ns)
      message.logMessage = json.dumps({"msg": {"event": "modeld.personality_inputs", "version": 1, **self.selection}}, separators=(",", ":"))
      publisher.send("modelIdentity", message)
      return True
    except Exception:
      cloudlog.exception("personality inputs event not published")
      return False
