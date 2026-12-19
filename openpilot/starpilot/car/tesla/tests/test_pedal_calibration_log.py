"""The startup record of the pedal calibration (as read, as loaded, and the resulting mode) for the pre-AP Model S."""
import gc
import logging
from unittest.mock import patch

import pytest

from opendbc.car import car_helpers, gen_empty_fingerprint, structs
from opendbc.car.tesla.fingerprints import FINGERPRINTS
from opendbc.car.tesla.values import CAR
from openpilot.cereal import messaging
from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.car import card as card_module
from openpilot.starpilot.car.tesla import pedal_preferences
from openpilot.starpilot.car.tesla.pedal_calibration_log import EVENT, record
from openpilot.starpilot.car.tesla.pedal_preferences import read_pedal_settings
from openpilot.starpilot.car.tesla.tests.pedal_fixture import actual_pedal_startup


class Capture(logging.Handler):
  def __init__(self):
    super().__init__(logging.DEBUG)
    self.records = []

  def emit(self, record):
    if isinstance(record.msg, dict) and record.msg.get('event') == EVENT:
      self.records.append(record)


def captured():
  handler = Capture()
  cloudlog.addHandler(handler)
  return handler


def only_record(handler):
  assert len(handler.records) == 1, 'exactly one startup record'
  rec = handler.records[0]
  # ERROR level: logmessaged also publishes it on errorLogMessage, which loggerd keeps in the qlog.
  assert rec.levelno == logging.ERROR
  return rec.msg


def start_card(saved, radar_mode='front'):
  fingerprint = gen_empty_fingerprint()
  fingerprint[0] = dict(FINGERPRINTS[CAR.TESLA_MODEL_S_PREAP][0])
  observed = (CAR.TESLA_MODEL_S_PREAP, fingerprint, '0' * 17, [], structs.CarParams.FingerprintSource.can, True)
  params = Params()
  params.put_bool('OpenpilotEnabledToggle', True, block=True)
  for key, value in saved.items():
    params.put(key, value, block=True)
  params.put('TeslaPreAPRadarConfig', {'version': 1, 'mode': radar_mode, 'offset': .25}, block=True)
  with patch.object(car_helpers, 'fingerprint', return_value=observed), \
       patch.object(card_module, 'can_comm_callbacks', return_value=(lambda *args: [], lambda frames: None)), \
       patch.object(card_module.messaging, 'recv_one_retry', return_value=messaging.new_message('can', 1)):
    return card_module.Car()


@pytest.fixture
def env(monkeypatch):
  for name, value in (('SIMULATION', '1'), ('REPLAY', '1'), ('AOL_REPLAY_RUNTIME', '1')):
    monkeypatch.setenv(name, value)
  monkeypatch.delenv('FINGERPRINT', raising=False)


# saved strings as the device stores them -> (coast zero, coast raw). owner 0.973 / 6.062; device 1.0095 / 6.0956 (the
# calibration the harness inferred from BogPilot's behavior). The owner has not chosen yet: both are tested.
RECORDED = {'owner': ('0.973', '6.062', 5.0343, 549), 'device': ('1.0095', '6.0956', 5.1050, 550)}


@pytest.mark.parametrize('cal', RECORDED)
@pytest.mark.parametrize('bus', (0, 2))
def test_pedal_active_records_owner_calibration(bus, cal, monkeypatch, env):
  factor, zero, coast, coast_raw = RECORDED[cal]
  handler = captured()
  try:
    with actual_pedal_startup(bus, 'front', False, monkeypatch, calibration=cal) as (card, _, calibration, _):
      msg = only_record(handler)
      assert msg['mode'] == 'pedal_active' and msg['reason'] == ''
      assert msg['saved'] == {'NAPPedalEnabled': '1', 'NAPPedalCalibDone': '1', 'NAPPedalCanBus': str(bus),
                              'NAPPedalCalibFactor': factor, 'NAPPedalCalibZero': zero}
      assert msg['coast_zero'] == pytest.approx(float(zero) - 1 / float(factor), abs=1e-4) == pytest.approx(coast, abs=1e-4)
      assert msg['coast_zero_raw'] == coast_raw
      assert msg['loaded'] == {'factor': calibration.factor, 'zero': calibration.zero, 'bus': bus}
      assert msg['coast_zero'] == calibration.zero
      assert msg['pedal_enabled'] and msg['pedal_valid'] and msg['radar_valid']
      assert (msg['safety_model'], msg['safety_param']) == ('teslaPreap', 3) == \
        (str(card.CP.safetyConfigs[0].safetyModel), card.CP.safetyConfigs[0].safetyParam)
  finally:
    cloudlog.removeHandler(handler)


@pytest.mark.parametrize('saved', ({}, {'NAPPedalEnabled': False}), ids=('nothing_set', 'disabled'))
def test_stock_cruise_records_mode_and_what_was_read(saved, env):
  handler = captured()
  card = None
  try:
    with OpenpilotPrefix():
      card = start_card(saved)
      assert not card.CP.dashcamOnly and not card.CP.openpilotLongitudinalControl
      msg = only_record(handler)
      assert msg['mode'] == 'stock_cruise' and msg['reason'] == ''
      assert msg['saved']['NAPPedalEnabled'] == ('0' if saved else None)
      assert all(msg['saved'][k] is None for k in ('NAPPedalCalibDone', 'NAPPedalCanBus', 'NAPPedalCalibFactor',
                                                   'NAPPedalCalibZero'))
      assert msg['loaded'] is None and msg['coast_zero'] is None and msg['coast_zero_raw'] is None
      assert not msg['pedal_enabled'] and msg['pedal_valid']
      assert (msg['safety_model'], msg['safety_param']) == ('teslaPreap', 2)
  finally:
    cloudlog.removeHandler(handler)
    del card
    gc.collect()


DASHCAM = {
  'calib_not_done': ({'NAPPedalEnabled': True, 'NAPPedalCalibDone': False, 'NAPPedalCalibFactor': 0.973,
                      'NAPPedalCalibZero': 6.062}, pytest.approx(5.0343, abs=1e-4)),
  'default_calibration': ({'NAPPedalEnabled': True, 'NAPPedalCalibDone': True, 'NAPPedalCalibFactor': 1.0,
                           'NAPPedalCalibZero': 0.0}, pytest.approx(-1.0)),
  'factor_out_of_range': ({'NAPPedalEnabled': True, 'NAPPedalCalibDone': True, 'NAPPedalCalibFactor': 0.5,
                           'NAPPedalCalibZero': 6.062}, pytest.approx(4.062, abs=1e-4)),
  'bad_can_bus': ({'NAPPedalEnabled': True, 'NAPPedalCalibDone': True, 'NAPPedalCanBus': 1, 'NAPPedalCalibFactor': 0.973,
                   'NAPPedalCalibZero': 6.062}, pytest.approx(5.0343, abs=1e-4)),
}


@pytest.mark.parametrize('reason', DASHCAM)
def test_dashcam_refusal_records_the_reason(reason, env):
  saved, coast = DASHCAM[reason]
  handler = captured()
  card = None
  try:
    with OpenpilotPrefix():
      card = start_card(saved)
      assert card.CP.dashcamOnly
      assert card.CP.safetyConfigs[0].safetyModel == structs.CarParams.SafetyModel.noOutput
      msg = only_record(handler)
      assert (msg['mode'], msg['reason']) == ('dashcam_only', reason)
      assert msg['saved']['NAPPedalEnabled'] == '1'
      assert msg['saved']['NAPPedalCalibFactor'] == str(saved['NAPPedalCalibFactor'])
      assert msg['saved']['NAPPedalCalibZero'] == str(saved['NAPPedalCalibZero'])
      assert msg['coast_zero'] == coast, 'derived from the saved values for diagnosis, never loaded'
      assert msg['loaded'] is None and msg['pedal_enabled'] and not msg['pedal_valid']
      assert (msg['safety_model'], msg['safety_param']) == ('noOutput', 0)
  finally:
    cloudlog.removeHandler(handler)
    del card
    gc.collect()


def test_other_cars_get_no_record_and_no_reads():
  class NoParams:
    def get_param_path(self, key):
      raise AssertionError('must not read params for another car')
  for brand, fingerprint in (('toyota', 'TOYOTA_RAV4'), ('tesla', str(CAR.TESLA_MODEL_S_HW1)
                                                          if hasattr(CAR, 'TESLA_MODEL_S_HW1') else 'TESLA_MODEL_3')):
    cp = structs.CarParams(brand=brand, carFingerprint=fingerprint)
    assert record(cp, None, None, None, NoParams()) is None


def saved_settings(monkeypatch, saved):
  monkeypatch.setattr(pedal_preferences, 'read_saved', lambda params, name, size: saved.get(name, (None, True)))
  return read_pedal_settings(None)


OK = {'NAPPedalEnabled': (b'1', True), 'NAPPedalCalibDone': (b'1', True), 'NAPPedalCanBus': (b'2', True),
      'NAPPedalCalibFactor': (b'0.973', True), 'NAPPedalCalibZero': (b'6.062', True)}


@pytest.mark.parametrize('change,reason,enabled', [
  ({'NAPPedalEnabled': (b'x', True)}, 'enabled_unreadable', False),
  ({'NAPPedalCalibDone': (b'', False)}, 'unreadable_or_changing', True),
  ({'NAPPedalCalibDone': (b'0', True)}, 'calib_not_done', True),
  ({'NAPPedalCanBus': (b'1', True)}, 'bad_can_bus', True),
  ({'NAPPedalCalibFactor': (b'1.0', True), 'NAPPedalCalibZero': (b'0.0', True)}, 'default_calibration', True),
  ({'NAPPedalCalibFactor': (b'3.5', True)}, 'factor_out_of_range', True),
  ({'NAPPedalCalibFactor': (b'nan', True)}, 'factor_out_of_range', True),
  ({'NAPPedalCalibZero': (b'inf', True)}, 'calibration_invalid', True),
  ({'NAPPedalCalibFactor': (b'1.0', True), 'NAPPedalCalibZero': (b'101.7', True)}, 'zero_at_command_limit', True),
  ({'NAPPedalCalibZero': (b'abc', True)}, 'unparsable_or_read_error', True),
])
def test_every_refusal_has_its_reason_and_the_same_outcome(monkeypatch, change, reason, enabled):
  result = saved_settings(monkeypatch, {**OK, **change})
  assert (result.enabled, result.valid, result.calibration, result.reason) == (enabled, False, None, reason)
  # The reason never takes part in comparisons: the outcome equals the plain refusal.
  assert result == pedal_preferences.PedalSettings(enabled=enabled, valid=False)


def test_accepted_settings_have_no_reason(monkeypatch):
  result = saved_settings(monkeypatch, OK)
  assert result.valid and result.enabled and result.reason == ''


def test_a_failing_record_never_stops_startup(monkeypatch, env):
  from openpilot.starpilot.car.tesla import pedal_calibration_log

  def broken(*args):
    raise RuntimeError('record failed')
  monkeypatch.setattr(pedal_calibration_log, 'record', broken)
  pedal_calibration_log.log_startup(None, None, None, None, None)     # swallowed
  handler = captured()
  card = None
  try:
    with OpenpilotPrefix():
      card = start_card({'NAPPedalEnabled': True, 'NAPPedalCalibDone': False})
      assert card.CP.dashcamOnly and not handler.records
  finally:
    cloudlog.removeHandler(handler)
    del card
    gc.collect()


def test_a_failing_log_call_never_stops_card_startup(monkeypatch, env):
  from openpilot.starpilot.car.tesla import pedal_calibration_log

  def broken(*args):
    raise RuntimeError('log failed')
  monkeypatch.setattr(pedal_calibration_log, 'log_startup', broken)    # card.py's own guard
  card = None
  try:
    with OpenpilotPrefix():
      card = start_card({'NAPPedalEnabled': True, 'NAPPedalCalibDone': False})
      assert card.CP.dashcamOnly
  finally:
    del card
    gc.collect()
