import hashlib
from pathlib import Path

import pytest

from openpilot.common.params import Params
from openpilot.starpilot.longitudinal import wider_following as migration
from openpilot.starpilot.longitudinal.profile_runtime import read_settings
from openpilot.starpilot.software.update_sources import GITHUB


@pytest.fixture
def saved(tmp_path, monkeypatch):
  params = Params(str(tmp_path / "params"))
  params.put("DongleId", "test-device", block=True)
  monkeypatch.setattr(migration, "DEVICE_HASH", hashlib.sha256(b"test-device").hexdigest())
  params.put_bool("CustomPersonalities", True, block=True)
  for key, value in dict(migration.ORIGINAL, AggressiveFollow=0.5, AggressiveFollowHigh=0.5).items():
    params.put(key, value, block=True)
  return params


def test_enroll_once(saved, tmp_path):
  before = read_settings(saved)
  migration.enroll(saved, GITHUB, "Nate-testing", tmp_path)
  after = read_settings(saved)
  assert after.follow == {"aggressive": (0.5, 0.5), "standard": (1.9, 1.9), "relaxed": (2.6, 3.0)}
  assert after.jerk == before.jerk
  for key, value in migration.ORIGINAL.items():
    saved.put(key, value, block=True)
  migration.enroll(saved, GITHUB, "Nate-testing", tmp_path)
  assert read_settings(saved) == before


@pytest.mark.parametrize("case", ["origin", "branch", "device", "disabled", "edited", "invalid", "curve"])
def test_preserve_other_settings(saved, tmp_path, case):
  if case == "device":
    saved.put("DongleId", "another", block=True)
  if case == "disabled":
    saved.put_bool("CustomPersonalities", False, block=True)
  if case == "edited":
    saved.put("StandardFollow", 2.2, block=True)
  if case == "invalid":
    Path(saved.get_param_path("RelaxedFollow")).write_bytes(b"nan")
  if case == "curve":
    from openpilot.starpilot.longitudinal.profile_document import default_personality_profiles, profile_document
    saved.put("LongitudinalPersonalityProfiles", profile_document(default_personality_profiles(False), enabled=True), block=True)
  before = read_settings(saved)
  migration.enroll(saved, "https://example.org/fork" if case == "origin" else GITHUB,
                   "testing" if case == "branch" else "Nate-testing", tmp_path)
  assert read_settings(saved) == before
  assert not (tmp_path / "wider-following-v1").exists()


def test_resume_after_interruption(saved, tmp_path):
  saved.put("RelaxedFollow", 2.6, block=True)
  migration.enroll(saved, GITHUB, "Nate-testing", tmp_path)
  assert read_settings(saved).follow["standard"] == (1.45, 1.2)
  (tmp_path / "wider-following-v1.pending").touch()
  migration.enroll(saved, GITHUB, "Nate-testing", tmp_path)
  assert read_settings(saved).follow["standard"] == (1.9, 1.9)
