"""Rows on the personality pages for the versions a driving model offers through its personality_inputs."""

from collections.abc import Callable
import json
import time

from openpilot.starpilot.models.personality_inputs import (
  MAX_PARAM_BYTES, PARAM, decode_overrides, edit_overrides, personality_inputs, read_overrides, saved_override, settings_model,
)
from openpilot.starpilot.saved_document import commit_exact
from openpilot.starpilot.ui.feature_settings_state import FeatureRow, SettingLevel

# The model id is part of the key so a restored toggle backup skips another model's choices.
PREFIX = "model_input:"
MODEL_REFRESH_SECONDS = 1.0


class ModelPersonalityFeature:
  def __init__(self, owner, *, clock: Callable[[], float] = time.monotonic):
    self.owner = owner
    self.clock = clock
    self._model: tuple[float, str | None] | None = None

  def _model_id(self, *, fresh: bool = False) -> str | None:
    now = self.clock()
    if fresh or self._model is None or not 0 <= now - self._model[0] < MODEL_REFRESH_SECONDS:
      try:
        model_id = settings_model()
      except (OSError, RuntimeError, TypeError, ValueError):
        model_id = None
      self._model = (now, model_id)
    return self._model[1]

  def rows(self, personality: str, allowed: bool, *, fresh: bool = False) -> tuple[FeatureRow, ...]:
    model_id = self._model_id(fresh=fresh)
    if model_id is None or not (entries := personality_inputs(model_id)):
      return ()
    raw, readable = read_overrides(self.owner.params)
    document = decode_overrides(raw)
    rows = [FeatureRow("", "Driving Model", "")]
    for entry in entries:
      default = f"Model default ({entry.default(personality).name})"
      override = saved_override(document, model_id, entry, personality)
      reason = "Model default lets the driving model pick for this personality." if readable else "Saved choice cannot be read."
      rows.append(FeatureRow(f"{PREFIX}{model_id}:{personality}:{entry.id}", entry.name, default if override is None else override.name, raw,
                             choices=(default, *(option.name for option in entry.options)),
                             available=allowed and readable and self.owner.authority("long"), capability=(model_id, personality, entry),
                             default_value=default, reason=reason, level=SettingLevel.ADVANCED))
    return tuple(rows)

  def apply(self, request) -> bool:
    if (not isinstance(request.capability, tuple) or len(request.capability) != 3 or request.dependencies or
        request.related_source is not None or request.display_unit or request.direction):
      return False
    model_id, personality, entry = request.capability

    def current() -> FeatureRow | None:
      return next((row for row in self.rows(personality, True, fresh=True) if row.key == request.key), None)

    def authorized() -> bool:
      row = current()
      return (row is not None and row.available and row.capability == request.capability and row.source == request.expected and
              request.value in row.choices and self.owner.vehicle_fingerprint() == request.vehicle_fingerprint)

    if not authorized():
      return False
    option = next((option for option in entry.options if option.name == request.value), None)
    edited = edit_overrides(decode_overrides(request.expected), model_id, entry, personality, option)
    raw = json.dumps(edited, sort_keys=True, separators=(",", ":")).encode()
    if len(raw) > MAX_PARAM_BYTES:
      return False
    result = commit_exact(self.owner.params, key=PARAM, max_bytes=MAX_PARAM_BYTES, raw=raw, expected=request.expected,
                          authorized=authorized, temp_prefix=".model-inputs-")
    return result.committed and result.verified
