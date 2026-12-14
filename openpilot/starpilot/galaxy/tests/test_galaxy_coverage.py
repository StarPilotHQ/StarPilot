"""Alpha locks, restart requirements and retained settings."""
from types import SimpleNamespace

import pytest

from openpilot.starpilot.galaxy.restart_needs import CAR, PendingRestarts, cooling_matches, need, with_cloud_restart
from openpilot.starpilot.longitudinal import alpha_switch


def test_startup_settings():
  assert need("ToyotaDashDistanceSync", "Off", "On") == CAR
  assert need("TeslaParkOffroad", "Off", "On") is None
  assert need("TeslaSpeedSync", "Off", "On") is None


@pytest.mark.parametrize("car_on", (False, True))
def test_cooling_waits_for_actual_reload_even_if_route_changed(tmp_path, car_on):
  state = SimpleNamespace(on=car_on, match=False, route=10)
  tracker = PendingRestarts(None, tmp_path / "pending", boot_id=lambda: "one", routes=lambda _: state.route,
                            car_on=lambda _: state.on, cooling=lambda _: state.match)
  tracker.record("AggressiveCoolingEnabled", "Cooling", "Off", "On")
  tracker.record("TeslaCoopSteering", "Steering", "Off", "On")
  state.route += 1
  state.on = True
  assert [item["label"] for item in tracker.status()["items"]] == ["Cooling"]
  state.match = None
  assert tracker.status()["items"]
  state.match = True
  assert tracker.status()["items"] == []


def test_cooling_uses_loaded_value_and_handles_missing_status(monkeypatch):
  saved = {"AggressiveCoolingEnabled": b"1"}
  monkeypatch.setattr("openpilot.starpilot.saved_source.read_saved", lambda _, key, limit: (saved.get(key), True))
  assert cooling_matches(None) is None
  saved["AggressiveCoolingActive"] = b"0"
  assert cooling_matches(None) is False
  saved["AggressiveCoolingEnabled"] = None
  assert cooling_matches(None) is True


def test_cloud_tracks_provider_and_preserves_other_reminders():
  pending = {"items": [{"key": "TeslaWakeOnCAN", "kind": "comma", "label": "Wake"}], "carOn": False}
  result = with_cloud_restart(pending, lambda: {"restartRequired": True, "selected": "example"})
  assert [i["key"] for i in result["items"]] == ["TeslaWakeOnCAN", "cloud:provider"]
  assert result["items"][-1]["kind"] == "comma" and "selected" not in str(result)
  assert with_cloud_restart(pending, lambda: {"restartRequired": False}) == pending
  assert len(pending["items"]) == 1

  def failed():
    raise OSError

  assert with_cloud_restart(pending, failed) == pending


@pytest.mark.parametrize("brand,release,offered,dependent,locked", [
  ("ford", b"1", True, True, True), ("ford", b"1", False, True, False), ("tesla", b"1", True, True, False),
  ("hyundai", b"0", True, True, True), ("honda", b"0", True, False, False), ("honda", b"0", False, True, False),
])
def test_only_switch_dependent_platforms(monkeypatch, brand, release, offered, dependent, locked):
  cp = SimpleNamespace(brand=brand, carFingerprint="example", alphaLongitudinalAvailable=True)
  monkeypatch.setattr(alpha_switch, "read_saved", lambda _, key, limit: (release if key == "IsReleaseBranch" else b"0", True))
  monkeypatch.setattr(alpha_switch, "_switch_dependent", lambda _: dependent)
  assert alpha_switch.alpha_long_switch_off(None, cp, switch_offered=offered) is locked
  cp.passive = True
  assert not alpha_switch.alpha_long_switch_off(None, cp, switch_offered=offered)
