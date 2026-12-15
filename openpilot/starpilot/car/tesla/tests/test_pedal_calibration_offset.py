"""Saved calibration -> frozen PedalCalibration: both references place 0 DI one unit below the saved onset point."""
import pytest

from openpilot.starpilot.car.tesla import pedal_preferences
from openpilot.starpilot.car.tesla.pedal_preferences import read_pedal_settings


def settings(monkeypatch, factor, zero):
  saved = {'NAPPedalEnabled': b'1', 'NAPPedalCalibDone': b'1', 'NAPPedalCanBus': b'2',
           'NAPPedalCalibFactor': factor, 'NAPPedalCalibZero': zero, 'LongitudinalPersonality': b'1'}
  monkeypatch.setattr(pedal_preferences, 'read_saved', lambda params, name, size: (saved.get(name), True))
  return read_pedal_settings(None)


@pytest.mark.parametrize('factor,zero', [(b'1.25', b'24.5'), (b'0.9', b'30.0'), (b'2.0', b'1.0')])
def test_zero_is_onset_minus_one_di(monkeypatch, factor, zero):
  result = settings(monkeypatch, factor, zero)
  assert result.valid and result.enabled
  cal = result.calibration
  assert cal.zero == pytest.approx(float(zero) - 1.0 / float(factor), abs=1e-5)
  assert cal.di(float(zero)) == pytest.approx(1.0, abs=1e-4), 'the saved point reads as 1 DI, as in NAP and BogPilot'
  assert cal.physical(0.) == pytest.approx(cal.zero)


def test_default_calibration_values_are_not_trusted(monkeypatch):
  result = settings(monkeypatch, b'1.0', b'0.0')
  assert result.enabled and not result.valid


@pytest.mark.parametrize('factor,zero', [(b'0.8', b'30.0'), (b'3.1', b'1.0'), (b'-1.0', b'100.0'), (b'nan', b'1.0'), (b'0', b'1.0'),
                                         (b'1.0', b'120.0')])
def test_implausible_calibration_is_refused(monkeypatch, factor, zero):
  # BogPilot: factor 0.82-3.0, and a resting pedal below the command cap.
  result = settings(monkeypatch, factor, zero)
  assert result.enabled and not result.valid


def test_saved_onset_at_the_command_limit_is_refused(monkeypatch):
  # raw 2450 is 101.6 physical units: the saved onset itself must be below it (BogPilot), not only the coast point.
  assert settings(monkeypatch, b'1.0', b'101.0').valid
  assert not settings(monkeypatch, b'1.0', b'101.7').valid
  assert not settings(monkeypatch, b'1.0', b'102.3').valid


# (saved factor, saved zero, coast zero, coast raw, rest min bound, rest median range). owner: harness session,
# models/pedal_calib.json (factor, zero_gp). device: the calibration the device most likely stored, inferred by the
# harness from BogPilot's behavior (models/pedal_calib_device.json). Both to be confirmed against /data/params_bogpilot.
SAVED = {'owner': (b'0.973', b'6.062', 5.0343, 549, -6.2, (-4.7, -4.4)),
         'device': (b'1.0095', b'6.0956', 5.1050, 550, -6.5, (-4.95, -4.65))}


@pytest.mark.parametrize('name', SAVED)
def test_owner_calibration_coast_zero_and_logged_rest_pedal(monkeypatch, name):
  import json
  import os
  from opendbc.car.tesla.preap.pedal_contract import D, M1
  factor, zero, coast, coast_raw, rest_min, (med_lo, med_hi) = SAVED[name]
  result = settings(monkeypatch, factor, zero)
  assert result.valid and result.enabled
  cal = result.calibration
  assert cal.zero == pytest.approx(float(zero) - 1.0 / float(factor), abs=1e-4) == pytest.approx(coast, abs=1e-4)   # BogPilot calib.py
  assert round((cal.zero - D) / M1) == coast_raw                                   # coast point, raw channel 1
  path = os.path.join(os.path.dirname(pedal_preferences.__file__), '..', '..', '..', '..', 'opendbc_repo', 'opendbc',
                      'safety', 'tests', 'tesla_preap_pedal_rest_frames.json')
  rest = [cal.di(one * M1 + D) for one, _ in json.load(open(os.path.normpath(path)))]
  # Logged resting pedal (1,790 frames): well below the panda's 2 DI gas threshold, and above -6.5 DI, where the car's
  # first enabled frame would start clamped at the panda's -5 DI floor (owner -6.08, device -6.38; the clamp path itself is
  # covered in the panda tests, including the device range end where a few logged frames read under -6.5 DI).
  assert max(rest) < 2.0 and rest_min < min(rest) and med_lo < sorted(rest)[len(rest) // 2] < med_hi
