"""Bosch Radar page rows for the host radar config (donor type, EPAS type, donor VIN, Read Radar VIN, ignore hardware fault),
and the donor VIN privacy rules. The VINs are synthetic: each contains I, O and Q, which no real VIN may contain."""
import json
import os

import pytest

from opendbc.car.tesla.tests.test_preap_stock import params as preap_params
from openpilot.common.params import Params
from openpilot.starpilot.car.tesla import radar_donor_vin_store as store
from openpilot.starpilot.car.tesla.pedal_calibration_log import record
from openpilot.starpilot.car.tesla.pedal_preferences import read_pedal_settings
from openpilot.starpilot.car.tesla.radar_settings import (DONOR_KEY, EPAS_KEY, IGNORE_HW_FAIL_KEY, READ_VIN_KEY, radar_word,
                                                         read_radar_settings)
from openpilot.starpilot.car.tesla.tests.test_preap_vehicle_setup import ask, device_cp, owner, rows
from openpilot.starpilot.ui import preap_radar_feature as feature_module
from openpilot.starpilot.ui.preap_radar_feature import DONOR_VIN, LIVE_RADAR, NOT_SET, READ_VIN, RADAR_PAGE, VIN_SET

DONOR = "TESTQQQ4OIQ000001"
SETUP = (LIVE_RADAR, DONOR_KEY, EPAS_KEY, DONOR_VIN, READ_VIN, IGNORE_HW_FAIL_KEY)


@pytest.fixture
def vin_path(tmp_path, monkeypatch):
  path = tmp_path / "private" / "tesla" / "radar_donor_vin"
  monkeypatch.setattr(store, "donor_vin_path", lambda: path)
  return path


@pytest.fixture
def radar_on(tmp_path, vin_path):
  saved = Params(str(tmp_path / "params"))
  feature = owner(saved, device_cp())
  assert ask(feature, "preap_radar:mode", "On")
  return saved, feature


def save_vin(feature, vin):
  row = rows(feature)[DONOR_VIN]
  return feature.preap_radar.save_donor_vin(vin, row.capability, row.vehicle_fingerprint)


def test_setup_rows_are_device_only_and_shown_only_while_the_radar_is_on(radar_on):
  saved, feature = radar_on
  shown = rows(feature)
  assert set(SETUP) <= set(shown) and set(SETUP) <= feature_module.DEVICE_ONLY
  page = [row.key for row in feature.preap_radar.page_rows(RADAR_PAGE)]
  assert page == list(feature_module.RADAR_KEYS)
  assert ask(feature, "preap_radar:mode", "Off")
  assert [row.key for row in feature.preap_radar.page_rows(RADAR_PAGE)] == ["preap_radar:mode"]


def test_donor_type_epas_and_ignore_rows_write_their_params(radar_on):
  saved, feature = radar_on
  assert rows(feature)[DONOR_KEY].choices == ("Model S pre-facelift", "Model S facelift", "Model X")
  assert ask(feature, DONOR_KEY, "Model X") and saved.get(DONOR_KEY) == 2
  assert rows(feature)[EPAS_KEY].value == "Bosch L538"
  assert ask(feature, EPAS_KEY, "VGR66") and saved.get(EPAS_KEY) == 3
  assert not ask(feature, EPAS_KEY, "Rack 9")
  assert ask(feature, IGNORE_HW_FAIL_KEY, "On") and saved.get_bool(IGNORE_HW_FAIL_KEY)
  settings = read_radar_settings(saved)
  # 18 = radar (2) | host radar config (16; bit 8 is upstream's no-pedal ACC).
  assert (settings.donor_type, settings.epas_type, settings.ignore_hw_fail, radar_word(settings)) == (2, 3, True, 18)


def test_donor_vin_is_saved_outside_params_and_never_shown(radar_on, vin_path, tmp_path):
  saved, feature = radar_on
  assert rows(feature)[DONOR_VIN].value == NOT_SET
  assert not save_vin(feature, DONOR.lower()) and not save_vin(feature, DONOR[:16]) and not vin_path.exists()
  assert save_vin(feature, DONOR)
  assert rows(feature)[DONOR_VIN].value == VIN_SET
  assert read_radar_settings(saved).donor_vin == DONOR
  # Nowhere in Params, and nowhere in any row.
  for name in os.listdir(tmp_path / "params" / "d"):
    assert DONOR.encode() not in (tmp_path / "params" / "d" / name).read_bytes(), name
  for row in feature.preap_radar.rows():
    assert DONOR not in repr(row)
  assert save_vin(feature, "") and not vin_path.exists()
  assert rows(feature)[DONOR_VIN].value == NOT_SET


def test_vin_actions_need_the_parked_authority_and_this_car(radar_on, vin_path):
  saved, feature = radar_on
  row = rows(feature)[DONOR_VIN]
  moving = owner(saved, device_cp(), parked=False)
  assert not moving.preap_radar.save_donor_vin(DONOR, row.capability, row.vehicle_fingerprint)
  assert not feature.preap_radar.save_donor_vin(DONOR, row.capability, "OTHER_CAR")
  assert not feature.preap_radar.request_vin_read(None, row.vehicle_fingerprint)
  assert not vin_path.exists() and not saved.get_bool(READ_VIN_KEY)


def test_read_request_and_status(radar_on):
  saved, feature = radar_on
  row = rows(feature)[READ_VIN]
  assert row.value == "" and row.actions == ((feature_module.READ_BUTTON, True),)
  saved.put("TeslaPreAPRadarVinReadStatus", "failed", block=True)
  assert rows(feature)[READ_VIN].value == "Read failed"
  assert feature.preap_radar.request_vin_read(row.capability, row.vehicle_fingerprint)
  assert saved.get_bool(READ_VIN_KEY) and saved.get("TeslaPreAPRadarVinReadStatus") is None
  # This start's word has no bit 16: the read waits for the next start, which then has it.
  assert rows(feature)[READ_VIN].value == "Waiting for the next car start"
  assert radar_word(read_radar_settings(saved)) == 18
  cp = device_cp()
  cp.safetyConfigs[0].safetyParam = 18
  assert {r.key: r for r in owner(saved, cp).preap_radar.rows()}[READ_VIN].value == "Requested"
  saved.put("TeslaPreAPRadarVinReadStatus", "reading", block=True)
  assert {r.key: r for r in owner(saved, cp).preap_radar.rows()}[READ_VIN].value == "Reading"
  saved.put("TeslaPreAPRadarVinReadStatus", "wait_park", block=True)
  assert {r.key: r for r in owner(saved, cp).preap_radar.rows()}[READ_VIN].value == "Shift to Park to read"


def test_repairing_off_resets_invalid_donor_settings(radar_on, vin_path):
  saved, feature = radar_on
  with open(saved.get_param_path(EPAS_KEY), "wb") as f:
    f.write(b"7")
  vin_path.parent.mkdir(parents=True, exist_ok=True)
  vin_path.write_bytes(b"not a vin")
  row = rows(feature)["preap_radar:mode"]
  assert row.value == "Invalid saved configuration" and row.repair_value == "Off"
  assert ask(feature, "preap_radar:mode", "Off")
  assert saved.get(EPAS_KEY) == 0 and not vin_path.exists()
  assert ask(feature, "preap_radar:mode", "On") and read_radar_settings(saved).valid


def test_startup_record_says_whether_a_vin_is_set_never_which(radar_on):
  saved, feature = radar_on
  assert save_vin(feature, DONOR)
  fields = record(preap_params(), read_pedal_settings(saved), read_radar_settings(saved), None, saved)
  assert fields["radar_donor_vin_set"] is True
  assert DONOR not in json.dumps(fields, default=str)
