"""NAPRadarUpsideDown: read once at startup with the other radar settings, fail-safe, frozen into the startup context."""
import hashlib
import os

import pytest

from opendbc.car import structs
from opendbc.car.tesla.preap.radar_profile import RadarStartupContext
from opendbc.car.tesla.radar_interface import RadarInterface
from opendbc.car.tesla.tests.test_preap_radar import radar_params
from openpilot.starpilot.car.tesla.radar_context import decode_context, encode_context, install_startup_context
from openpilot.starpilot.car.tesla.radar_settings import DOCUMENT_KEY, RadarSettings, encode, read_radar_settings


class Saved:
  def __init__(self, path):
    self.path = path

  def get_param_path(self, name):
    return str(self.path / name)


def legacy(tmp_path, upside_down, offset=b"0.25"):
  (tmp_path / "NAPRadarEnabled").write_bytes(b"1")
  (tmp_path / "NAPRadarOffset").write_bytes(offset)
  if upside_down is not None:
    (tmp_path / "NAPRadarUpsideDown").write_bytes(upside_down)
  return read_radar_settings(Saved(tmp_path))


def document(tmp_path, upside_down, mode="front"):
  (tmp_path / DOCUMENT_KEY).write_bytes(encode(mode, 0.25))
  if upside_down is not None:
    (tmp_path / "NAPRadarUpsideDown").write_bytes(upside_down)
  return read_radar_settings(Saved(tmp_path))


@pytest.mark.parametrize("reader", (legacy, document))
@pytest.mark.parametrize("raw,expected", ((None, False), (b"0", False), (b"1", True)))
def test_flag_is_read_with_the_other_radar_settings_and_recorded(tmp_path, reader, raw, expected):
  settings = reader(tmp_path, raw)
  assert settings.valid and settings.enabled and settings.offset == 0.25
  assert settings.upside_down is expected
  assert ("NAPRadarUpsideDown", raw) in settings.sources


@pytest.mark.parametrize("reader", (legacy, document))
@pytest.mark.parametrize("raw", (b"", b"2", b"true", b"1\n", b"yes", b"x" * 9))
def test_unreadable_flag_invalidates_the_radar_configuration(tmp_path, reader, raw):
  # Never guess an orientation: an unreadable flag is an invalid radar setting (dashcam-only, as for a bad offset).
  settings = reader(tmp_path, raw)
  assert not settings.valid and not settings.enabled and not settings.upside_down


@pytest.mark.parametrize("reader", (legacy, document))
def test_flag_that_cannot_be_opened_invalidates_the_radar_configuration(tmp_path, reader):
  os.mkdir(tmp_path / "NAPRadarUpsideDown")  # not a regular file: read_saved reports unreadable
  settings = reader(tmp_path, None)
  assert not settings.valid and not settings.upside_down


def test_disabled_radar_ignores_the_flag_like_the_offset(tmp_path):
  (tmp_path / "NAPRadarUpsideDown").write_bytes(b"garbage")
  settings = read_radar_settings(Saved(tmp_path))
  assert settings.valid and not settings.enabled and not settings.upside_down
  settings = document(tmp_path, None, mode="off")
  assert settings.valid and not settings.enabled and not settings.upside_down


def test_invalid_flag_makes_the_car_dashcam_only():
  from opendbc.car.tesla.tests.test_preap_stock import params
  from openpilot.starpilot.car.tesla.preap_preferences import prepare_stock
  cp = params()
  prepare_stock(cp, True, RadarSettings(False, False, 0.0, False))
  assert cp.dashcamOnly and cp.safetyConfigs[0].safetyModel == structs.CarParams.SafetyModel.noOutput


@pytest.mark.parametrize("upside_down", (False, True))
def test_flag_survives_the_startup_context_and_configures_the_decoder(upside_down):
  cp = radar_params()
  raw = cp.to_bytes()
  ri = RadarInterface(cp)
  frozen = install_startup_context(ri, cp, raw, RadarSettings(True, False, 0.25, True, (), upside_down))
  assert frozen.upside_down is upside_down and ri.preap.radar_upside_down is upside_down
  assert decode_context(cp, raw, encode_context(cp, raw, frozen)) == frozen


def test_context_without_the_field_decodes_as_upright():
  from openpilot.starpilot.car.tesla.radar_context import SCHEMA
  cp = radar_params()
  raw = cp.to_bytes()
  wire = SCHEMA.new_message(version=1, kind=4, safetyModel=39, safetyParam=2, carParamsSha256=hashlib.sha256(raw).digest(),
                            lateralOffset=0.25).to_bytes()
  assert decode_context(cp, raw, wire) == RadarStartupContext(1, 2, hashlib.sha256(raw).digest(), 0.25, False)


def test_non_bool_flag_in_settings_is_refused():
  cp = radar_params()
  with pytest.raises(ValueError):
    install_startup_context(RadarInterface(cp), cp, cp.to_bytes(), RadarSettings(True, False, 0.25, True, (), 1))  # ty: ignore[invalid-argument-type]


def test_other_cars_never_install_a_radar_context():
  from opendbc.car.tesla.values import CAR
  cp = radar_params()
  cp.carFingerprint = CAR.TESLA_MODEL_3
  assert install_startup_context(object(), cp, cp.to_bytes(), RadarSettings(True, False, 0.25, True, (), True)) is None


def test_startup_record_reports_orientation():
  from types import SimpleNamespace
  from opendbc.car.tesla.tests.test_preap_stock import params
  from openpilot.starpilot.car.tesla import pedal_calibration_log
  cp = params()

  class NoParams:
    def get_param_path(self, name):
      return "/nonexistent/" + name

  for flag in (False, True):
    radar = RadarSettings(True, False, 0.25, True, (), flag)
    fields = pedal_calibration_log.record(cp, SimpleNamespace(valid=True, enabled=False, reason=""), radar, None, NoParams())
    assert fields["radar_upside_down"] is flag
