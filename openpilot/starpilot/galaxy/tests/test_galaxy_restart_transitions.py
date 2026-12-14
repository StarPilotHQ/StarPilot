"""Restart evidence, reverts and pending Alpha Longitudinal changes, independent of vehicle hardware."""
import json
from types import SimpleNamespace

import pytest

from openpilot.starpilot.galaxy.restart_needs import PendingRestarts, read_car_on


@pytest.fixture
def state(tmp_path):
  s = SimpleNamespace(boot="boot1", routes=5, on=True, path=tmp_path / "pending.json")
  s.tracker = PendingRestarts(None, s.path, boot_id=lambda: s.boot, routes=lambda _: s.routes, car_on=lambda _: s.on)
  return s


def test_missing_evidence_is_not_a_restart(state):
  state.boot = state.routes = None
  assert state.tracker.record("TeslaWakeOnCAN", "Wake", "Off", "On") == "comma"
  assert state.tracker.record("TeslaCoopSteering", "Co-op", "Off", "On") == "car"
  state.boot, state.routes = "boot1", 5
  assert len(state.tracker.status()["items"]) == 2
  state.routes += 1
  assert [item["kind"] for item in state.tracker.status()["items"]] == ["comma"]
  state.boot = "boot2"
  assert state.tracker.status()["items"] == []


def test_an_intermediate_failed_read_preserves_evidence(state):
  state.tracker.record("longdev:x", "Example", "1", "2")
  state.boot, state.routes = "", None
  state.tracker.record("longdev:x", "Example", "2", "3")
  state.boot, state.routes = "boot1", 6
  assert state.tracker.status()["items"] == []


def test_unknown_car_state_does_not_drop_a_change(state):
  state.on = None
  state.tracker.record("TeslaCoopSteering", "Co-op", "Off", "On")
  assert state.tracker.status()["carOn"] is None
  state.on = True
  assert len(state.tracker.status()["items"]) == 1
  state.on = False
  state.tracker.record("TeslaCoopSteering", "Co-op", "On", "Off")
  assert not state.tracker.status()["items"]


def test_secret_not_persisted_and_revert_still_works(state):
  a, b = "a" * 32, "b" * 32
  assert state.tracker.record("SecOCKey", "Security key", a, b) == "car"
  for secret in (a, b):
    assert secret not in state.path.read_text()
    assert secret not in str(state.tracker.status())
  # Old reminder files get scrubbed on the next read.
  data = json.loads(state.path.read_text())
  data["items"][0]["running"] = a
  state.path.write_text(json.dumps(data))
  assert state.tracker.status()["items"] and a not in state.path.read_text()
  assert state.tracker.record("SecOCKey", "Security key", b, a) is None
  assert not state.tracker.status()["items"]


@pytest.mark.parametrize(("raw", "expected"), [(b"0", True), (b"1", False), (None, None), (b"?", None)])
def test_unknown_offroad_flag(monkeypatch, raw, expected):
  monkeypatch.setattr("openpilot.starpilot.saved_source.read_saved", lambda *_: (raw, True))
  assert read_car_on(None) is expected


@pytest.mark.parametrize("car_on", (True, False, None))
@pytest.mark.parametrize("before,after", (("Off", "On"), ("On", "Off")))
def test_alpha_pending_until_reverted_or_restarted(state, car_on, before, after):
  state.on = car_on
  key = "AlphaLongitudinalEnabled"
  def change(old, new):
    return state.tracker.record(key, "Alpha Longitudinal", old, new)
  assert change(before, after) == "car"
  assert state.tracker.status()["items"] == [{"key": key, "label": "Alpha Longitudinal", "kind": "car"}]
  assert change(after, before) is None
  assert state.tracker.status()["items"] == []
  assert change(before, after) == "car"
  state.routes += 1
  assert state.tracker.status()["items"] == []
  assert change(after, before) == "car"
  state.boot = "boot2"
  assert state.tracker.status()["items"] == []
