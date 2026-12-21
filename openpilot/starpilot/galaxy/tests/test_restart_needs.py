"""Restart reminders: which saved changes wait for the car or the comma to restart, and what clears them."""
import pytest

from openpilot.starpilot.galaxy.restart_needs import CAR, COMMA, PendingRestarts, need, same_value, tracked, with_cloud_restart


class Rig:
  def __init__(self, tmp_path):
    self.boot, self.route_count, self.car_on = 'boot-1', 5, True
    self.path = tmp_path / 'restart_needs.json'
    self.restarts = PendingRestarts(None, self.path, boot_id=lambda: self.boot, routes=lambda _: self.route_count,
                                    car_on=lambda _: self.car_on, clock=lambda: 100.)

  def record(self, key, before, after, label='A setting'):
    return self.restarts.record(key, label, before, after)

  def waiting(self):
    return [(item['key'], item['kind']) for item in self.restarts.status()['items']]


@pytest.fixture
def rig(tmp_path):
  return Rig(tmp_path)


def test_a_car_setting_changed_while_the_car_is_on_waits_for_the_next_drive(rig):
  assert rig.record('TeslaCoopSteering', 'Off', 'On', 'Tesla Co-op Steering') == CAR
  assert rig.waiting() == [('TeslaCoopSteering', CAR)]
  status = rig.restarts.status()
  assert status['carOn'] is True and status['items'][0]['label'] == 'Tesla Co-op Steering'
  rig.route_count = 6  # the car was turned off and on
  assert rig.waiting() == [] and not rig.path.exists()


def test_a_car_setting_changed_with_the_car_off_waits_for_nothing(rig):
  rig.car_on = False
  assert rig.record('TeslaCoopSteering', 'Off', 'On') is None
  assert rig.waiting() == [] and not rig.path.exists(), 'the next start picks it up'


def test_saving_the_value_the_drive_started_with_clears_the_reminder(rig):
  assert rig.record('TeslaCoopSteering', 'Off', 'On') == CAR
  assert rig.record('TeslaCoopSteering', 'On', 'Off') is None
  assert rig.waiting() == []


def test_a_switch_that_needs_a_restart_only_to_turn_on(rig):
  assert rig.record('AlwaysOnLateral', 'On', 'Off') is None, 'turning it off applies at once'
  assert rig.waiting() == [], 'remembered quietly, never shown'
  assert rig.record('AlwaysOnLateral', 'Off', 'On') is None, 'back to how this drive started'
  assert rig.waiting() == []
  rig.route_count = 6
  rig.car_on = True
  assert rig.record('AlwaysOnLateral', 'Off', 'On') == CAR
  assert rig.waiting() == [('AlwaysOnLateral', CAR)]


def test_a_comma_setting_waits_for_the_comma_to_restart(rig):
  rig.car_on = False
  assert rig.record('IgnoreIgnitionLine', 'Off', 'On', 'Use CAN Ignition Only') == COMMA
  assert rig.waiting() == [('IgnoreIgnitionLine', COMMA)]
  rig.route_count = 6
  assert rig.waiting() == [('IgnoreIgnitionLine', COMMA)], 'a drive does not restart the comma'
  rig.boot = 'boot-2'
  assert rig.waiting() == []


def test_the_three_finger_tap_waits_only_when_always_on_lateral_is_involved(rig):
  key = 'tesla_input:screen_three_finger_tap'
  assert rig.record(key, 'Bookmark', 'Unassigned') is None
  assert rig.record(key, 'Unassigned', 'Always On Lateral on/off') == CAR
  assert rig.waiting() == [(key, CAR)]


def test_settings_that_apply_at_once_are_not_tracked(rig):
  assert not tracked('SomethingThatAppliesLive') and rig.record('SomethingThatAppliesLive', 'Off', 'On') is None
  assert tracked('model:small') and tracked('wheel:distance') and need('TeslaWakeOnCAN') == COMMA
  assert rig.waiting() == []


def test_numbers_match_however_they_are_written_and_actions_never_do():
  assert same_value('0.50', '0.5') and same_value('On', 'On') and not same_value('On', 'Off')
  assert not same_value('Reset', 'Reset') and not same_value('confirm', 'confirm')


def test_an_unreadable_file_is_treated_as_empty(rig):
  rig.path.write_text('not json', encoding='utf-8')
  assert rig.waiting() == []
  assert rig.record('TeslaCoopSteering', 'Off', 'On') == CAR
  assert rig.waiting() == [('TeslaCoopSteering', CAR)]


def test_host_preview_hides_and_does_not_change_persisted_reminders(rig, monkeypatch):
  rig.record('IgnoreIgnitionLine', 'Off', 'On')
  existing = rig.path.read_bytes()
  for key, value in {'SP_HOST_RUNTIME': '1', 'SP_HOST_PARKED': '1',
                     'OPENPILOT_PREFIX': 'host-test', 'SP_HOST_PREFIX': 'host-test'}.items():
    monkeypatch.setenv(key, value)
  assert rig.restarts.status() == {'items': [], 'carOn': None}
  assert rig.record('AlphaLongitudinalEnabled', 'Off', 'On') is None
  assert with_cloud_restart(rig.restarts.status(), lambda: {'restartRequired': True})['items'] == []
  assert rig.path.read_bytes() == existing
  monkeypatch.delenv('SP_HOST_PARKED')
  assert rig.waiting() == [('IgnoreIgnitionLine', COMMA)]
