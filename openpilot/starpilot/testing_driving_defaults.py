"""One-time parked startup enrollment for the testing release channel."""

from dataclasses import replace

from openpilot.starpilot.conditional_mode.actions import commit_mode
from openpilot.starpilot.conditional_mode.policy import ModeChoice
from openpilot.starpilot.conditional_mode.preferences import (
  PreferenceError, SavedPreferences, decode_preferences, encode_preferences,
)
from openpilot.starpilot.conditional_mode.runtime_settings import read_mode_sources
from openpilot.starpilot.longitudinal.encouragement import KEY as BOOST_KEY
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.software.update_sources import official_origin

MARKER = "TestingDrivingDefaultsApplied"


def enroll(params, origin: str, channel: str) -> str | None:
  if channel != "testing" or not official_origin(origin):
    return None
  marker, readable = read_saved(params, MARKER, 8)
  if not readable or marker not in (None, b"1"):
    return "Unreadable completion marker preserved"
  if marker == b"1":
    return None

  (document, readable), (baseline, baseline_readable), (safe, safe_readable) = read_mode_sources(params)
  units, units_readable = read_saved(params, "IsMetric", 8)
  if not readable or not baseline_readable or not safe_readable or not units_readable:
    return "Unreadable driving preferences preserved"
  try:
    preferences = SavedPreferences() if document is None else decode_preferences(document)
  except PreferenceError:
    return "Invalid driving preferences preserved"
  raw = encode_preferences(replace(preferences, mode=ModeChoice.STOCK))
  if document != raw or baseline != b"1":
    result = commit_mode(params, raw, b"1", expected=document, expected_baseline=baseline,
                         expected_units=units, expected_safe=safe, authorized=lambda: True)
    if not result.verified:
      return "Could not commit End to End preference"
  params.put_bool(BOOST_KEY, True, block=True)
  if read_saved(params, BOOST_KEY, 8) != (b"1", True):
    return "Could not verify Extra Boost preference"
  params.put_bool(MARKER, True, block=True)
  return None
