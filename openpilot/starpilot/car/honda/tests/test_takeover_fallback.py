"""Accord 11G alpha long: a failed radar takeover puts the next start on stock ACC and tells the driver."""
import threading
from types import SimpleNamespace
from typing import cast

import pytest

from opendbc.car import gen_empty_fingerprint
from opendbc.car.honda.interface import CarInterface
from opendbc.car.honda.values import CAR
from openpilot.starpilot.car.honda.takeover_fallback import (ALPHA_LONG_KEY, CONFIRM_S, SHOW_NS, FallbackNotice,
                                                             TakeoverFallback)

REASONS = ("relay_closed", "radar_active", "radar_returned", "brake_fault")


class FakeParams:
  def __init__(self, fail=0):
    self.values = {ALPHA_LONG_KEY: True}
    self.writes = 0
    self.fail = fail

  def put_bool(self, key, value, block=False):
    assert block
    self.writes += 1
    if self.writes <= self.fail:
      raise OSError("storage")
    self.values[key] = value

  def get_bool(self, key):
    return self.values[key]


def car_state(reason=""):
  return SimpleNamespace(canfd_radar=SimpleNamespace(takeover_failure=reason))


def next_start(params):
  """CarParams as card builds them at the next start, from the saved setting."""
  from openpilot.selfdrive.car.card import alpha_long_requested
  alpha = alpha_long_requested(params, is_release=False)
  return CarInterface.get_params(CAR.HONDA_ACCORD_11G, gen_empty_fingerprint(), [], alpha, False, False)


@pytest.mark.parametrize("reason", REASONS)
def test_next_start_is_stock_and_says_why_once(tmp_path, reason):
  params, note = FakeParams(), tmp_path / "sub" / "note.json"
  fallback = TakeoverFallback(params, note)
  assert next_start(params).openpilotLongitudinalControl
  fallback.update(car_state(reason), now=100.0)
  fallback.update(car_state(reason), now=100.0 + CONFIRM_S + 0.1)
  cp = next_start(params)
  assert not cp.openpilotLongitudinalControl and cp.pcmCruise

  notice = FallbackNotice(cp, note)
  assert notice.reason == reason
  assert notice.update(ready=False, now_ns=1) is None  # waits until openpilot has started
  alert = notice.update(ready=True, now_ns=10)
  assert (alert.alert_text_1, alert.alert_text_2) == ("Using Honda ACC", "Radar takeover failed last drive")
  assert notice.update(ready=True, now_ns=10 + SHOW_NS - 1) is not None
  assert notice.update(ready=True, now_ns=10 + SHOW_NS) is None
  assert notice.update(ready=True, now_ns=11 + SHOW_NS) is None
  assert FallbackNotice(cp, note).reason == ""  # the start after that stays quiet, and stays stock
  assert not next_start(params).openpilotLongitudinalControl


def test_no_failure_changes_nothing(tmp_path):
  params, note = FakeParams(), tmp_path / "note.json"
  fallback = TakeoverFallback(params, note)
  for cs in (car_state(), SimpleNamespace(), SimpleNamespace(canfd_radar=None)):
    for now in (0.0, 1000.0):
      fallback.update(cs, now=now)
  assert params.writes == 0 and not note.exists()
  assert FallbackNotice(next_start(params), note).update(ready=True, now_ns=1) is None


def test_radar_waking_as_the_car_is_switched_off_keeps_the_setting(tmp_path):
  params, note = FakeParams(), tmp_path / "note.json"
  fallback = TakeoverFallback(params, note)
  for step in range(int(CONFIRM_S * 10)):
    fallback.update(car_state("radar_returned"), now=50.0 + step * 0.1)
  assert params.writes == 0 and params.get_bool(ALPHA_LONG_KEY) and not note.exists()


def test_a_failed_save_is_retried_and_a_good_one_is_not_repeated(tmp_path):
  params = FakeParams(fail=2)
  fallback = TakeoverFallback(params, tmp_path / "note.json")
  for now in (0.0, 4.0, 4.1, 4.2, 4.3, 4.4):
    fallback.update(car_state("radar_active"), now=now)
  assert params.writes == 3 and not params.get_bool(ALPHA_LONG_KEY)


def test_unwritable_note_still_falls_back(tmp_path):
  (tmp_path / "file").write_text("")
  params = FakeParams()
  fallback = TakeoverFallback(params, tmp_path / "file" / "note.json")
  fallback.update(car_state("radar_active"), now=0.0)
  fallback.update(car_state("radar_active"), now=4.0)
  assert not params.get_bool(ALPHA_LONG_KEY)


def test_turning_alpha_long_back_on_drops_the_note(tmp_path):
  params, note = FakeParams(), tmp_path / "note.json"
  note.write_text('{"reason": "radar_active"}')
  assert FallbackNotice(next_start(params), note).update(ready=True, now_ns=1) is None
  assert not note.exists()


@pytest.mark.parametrize("text", ("", "[]", "{}", "not json"))
def test_damaged_note_still_tells_the_driver(tmp_path, text):
  params, note = FakeParams(), tmp_path / "note.json"
  params.values[ALPHA_LONG_KEY] = False
  note.write_text(text)
  assert FallbackNotice(next_start(params), note).update(ready=True, now_ns=1) is not None


def test_other_cars_never_touch_the_note(tmp_path):
  note = tmp_path / "note.json"
  note.write_text('{"reason": "radar_active"}')
  cp = CarInterface.get_params(CAR.HONDA_CIVIC_BOSCH, gen_empty_fingerprint(), [], False, False, False)
  assert FallbackNotice(cp, note).update(ready=True, now_ns=1) is None and note.exists()


@pytest.mark.parametrize("reason,alpha_stays_on", (("radar_active", False), ("", True)))
def test_card_settings_thread_runs_the_fallback(tmp_path, monkeypatch, reason, alpha_stays_on):
  from openpilot.selfdrive.car import card

  class Stop(Exception):
    pass

  class CardParams(FakeParams):
    def get_bool(self, key):
      if key == "ExperimentalMode":  # the thread's own first read: one pass is enough
        raise Stop
      return super().get_bool(key)

  monkeypatch.setenv("STARPILOT_HONDA_TAKEOVER_PATH", str(tmp_path / "note.json"))
  monkeypatch.setattr("openpilot.starpilot.car.honda.takeover_fallback.CONFIRM_S", 0.0)
  monkeypatch.setattr(card, "REPLAY", False)
  params = CardParams()
  owner = SimpleNamespace(params=params, CI=SimpleNamespace(CS=car_state(reason)))
  with pytest.raises(Stop):
    card.Car.params_thread(cast(card.Car, owner), threading.Event())
  assert params.get_bool(ALPHA_LONG_KEY) == alpha_stays_on
  assert (tmp_path / "note.json").exists() != alpha_stays_on
