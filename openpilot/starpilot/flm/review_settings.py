"""Provisional review compatibility; never automatic tune qualification."""

import hashlib
import json
from dataclasses import replace

from openpilot.starpilot.flm.manual_coordinates import baseline_settings


def same_review_controller(previous, current, *, same_fingerprint):
  # The numeric revision includes the full CarParams digest. Where a verified
  # fingerprint matches across different CarParams, callers must separately
  # check the review settings hash, which includes the active steering basis.
  if same_fingerprint and previous.cp_sha256 != current.cp_sha256:
    previous = replace(previous, cp_sha256=current.cp_sha256, baseline_revision=current.baseline_revision)
  return replace(previous, persistent_source_epoch=current.persistent_source_epoch) == current


def review_configuration_issue(previous, origin_settings, current, settings):
  settings_match = origin_settings is not None and origin_settings == settings
  if origin_settings is not None and not settings_match:
    return 'review_steering_settings_changed'
  if previous is not None and not same_review_controller(previous, current, same_fingerprint=settings_match):
    return 'review_controller_changed'
  return None


def review_settings(cp, params):
  from openpilot.starpilot.flm.vehicle_identity import identity_keys
  from openpilot.starpilot.lateral.torque_settings import LEGACY_KEYS, MAX_DOCUMENT_BYTES
  from openpilot.starpilot.saved_source import read_saved

  try:
    settings = []
    for key in ('SteeringLearningPreferences', 'ForceAutoTuneOff', 'AutoSteeringLearningReset', 'LateralControllerSelection',
                'OpenpilotEnabledToggle', 'SafeMode', 'TurnAssist', 'SteeringDelayPreferences', *LEGACY_KEYS, *identity_keys(cp)):
      raw, okay = read_saved(params, key, MAX_DOCUMENT_BYTES)
      if not okay:
        return None
      settings.append((key, None if raw is None else hashlib.sha256(raw).hexdigest()))
    return hashlib.sha256(json.dumps((baseline_settings(cp, params), settings), separators=(',', ':')).encode()).hexdigest()
  except (AttributeError, KeyError, OSError, TypeError, ValueError):
    return None


def review_evidence_start(assessment):
  """Conservative first original wall timestamp across the recordings used in a review."""
  starts = []
  sources = assessment.get('evidence_sources', ())
  if not isinstance(sources, (list, tuple)):
    return 0
  for route in (assessment.get('route'), *sources):
    if not isinstance(route, dict):
      return 0
    first, last = route.get('original_start_ns'), route.get('original_end_ns')
    wall = route.get('last_intact_wall_ns', route.get('completed_wall_ns'))
    if any(type(value) is not int for value in (first, last, wall)) or not 0 < first < last or wall <= last - first:
      return 0
    starts.append(wall - (last - first))
  return min(starts)
