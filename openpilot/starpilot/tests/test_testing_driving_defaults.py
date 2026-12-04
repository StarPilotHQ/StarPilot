import json
from dataclasses import replace
from pathlib import Path

import pytest

from openpilot.common.params import Params
from openpilot.starpilot.conditional_mode.policy import ModeChoice
from openpilot.starpilot.conditional_mode.preferences import SavedPreferences, decode_preferences, encode_preferences
from openpilot.starpilot.longitudinal.encouragement import KEY as BOOST_KEY, NudgePreferences
from openpilot.starpilot.software.update_sources import GITHUB, GITLAB
from openpilot.starpilot.testing_driving_defaults import MARKER, enroll


@pytest.mark.parametrize("origin", [GITHUB, GITLAB])
@pytest.mark.parametrize("starting_mode", [None, ModeChoice.CEM, ModeChoice.STOCK])
def test_testing_defaults_preserve_conditions_and_apply_only_once(tmp_path, origin, starting_mode):
  params = Params(str(tmp_path))
  preferences = SavedPreferences()
  preferences = replace(preferences, cem=replace(preferences.cem, speed_mps=14.))
  if starting_mode is not None:
    old = replace(preferences, mode=starting_mode)
    params.put("ConditionalModeConfig", json.loads(encode_preferences(old)), block=True)
    params.put_bool("ExperimentalMode", False, block=True)
    params.put_bool(BOOST_KEY, False, block=True)
  assert params.get_default_value("ExperimentalMode") is True
  assert params.get_default_value(BOOST_KEY) is True
  assert enroll(params, origin, "testing") is None
  config = Path(params.get_param_path("ConditionalModeConfig"))
  saved = decode_preferences(config.read_bytes())
  assert saved.mode is ModeChoice.STOCK
  assert saved.cem == (preferences.cem if starting_mode is not None else SavedPreferences().cem)
  assert params.get_bool("ExperimentalMode") and params.get_bool(BOOST_KEY)
  assert NudgePreferences(params).sample(1_000_000_000)
  assert params.get_bool(MARKER)

  params.put("ConditionalModeConfig", json.loads(encode_preferences(replace(saved, mode=ModeChoice.CEM))), block=True)
  params.put_bool("ExperimentalMode", False, block=True)
  params.put_bool(BOOST_KEY, False, block=True)
  assert enroll(params, origin, "testing") is None
  assert decode_preferences(config.read_bytes()).mode is ModeChoice.CEM
  assert not params.get_bool("ExperimentalMode") and not params.get_bool(BOOST_KEY)


def test_external_fork_and_corrupt_preferences_are_preserved(tmp_path):
  params = Params(str(tmp_path))
  assert enroll(params, "https://github.com/other/StarPilot.git", "testing") is None
  assert enroll(params, GITHUB, "stable") is None
  assert params.get(MARKER) is None
  config = Path(params.get_param_path("ConditionalModeConfig"))
  config.write_bytes(b"{")
  assert enroll(params, GITHUB, "testing") == "Invalid driving preferences preserved"
  assert config.read_bytes() == b"{"
  assert params.get(MARKER) is None
