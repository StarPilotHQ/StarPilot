"""Pre-AP Model S setup on the device (2026-12-07): radar offset bound, the startup refusal reason, pedal presence, and
the Vehicle Settings rows that write the startup params. Device state that motivated it: VehicleSelection fixed to
TESLA_MODEL_S_PREAP (startup refused: fixed fingerprint source) and TeslaPreAPRadarConfig offset -5.671372443975481e+36."""
import gc
import json
from unittest.mock import patch

import pytest

from opendbc.car import car_helpers, gen_empty_fingerprint, structs
from opendbc.car.tesla.fingerprints import FINGERPRINTS
from opendbc.car.tesla.preap.aol import qualified
from opendbc.car.tesla.preap.pedal_contract import checksum
from opendbc.car.tesla.tests.test_preap_stock import params as preap_params
from opendbc.car.tesla.values import CAR
from openpilot.cereal import messaging
from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.selfdrive.car import card as card_module
from openpilot.starpilot.car.tesla import pedal_presence
from openpilot.starpilot.car.tesla.pedal_calibration_log import dashcam_reason
from openpilot.starpilot.car.tesla.pedal_preferences import check_calibration, read_pedal_settings
from openpilot.starpilot.car.tesla.preap_preferences import prepare_stock
from openpilot.starpilot.car.tesla.radar_settings import DOCUMENT_KEY, OFFSET_LIMIT, encode, read_radar_settings
from openpilot.starpilot.ui.feature_settings_owner import FeatureSettingsOwner
from openpilot.starpilot.ui.feature_settings_state import FeatureSettingsRequest
from openpilot.starpilot.ui import preap_radar_feature as feature_module

DEVICE_OFFSET = -5.671372443975481e+36  # read from the owner's device, 2026-12-07
DEVICE_DOCUMENT = json.dumps({"mode": "nosecone", "offset": DEVICE_OFFSET, "version": 1}, separators=(",", ":")).encode()
FIXED = {"platform": "TESLA_MODEL_S_PREAP", "version": 1}


class Saved:
  def __init__(self, path):
    self.path = path

  def get_param_path(self, name):
    return str(self.path / name)


# ---------------------------------------------------------------- radar offset bound
@pytest.mark.parametrize("offset,valid", ((0.0, True), (2.0, True), (-2.0, True), (1.95, True), (2.0001, False),
                                          (-2.05, False), (100.0, False), (DEVICE_OFFSET, False), (3.4e38, False)))
def test_document_offset_outside_two_metres_makes_the_radar_configuration_invalid(tmp_path, offset, valid):
  raw = json.dumps({"version": 1, "mode": "nosecone", "offset": offset}).encode()
  (tmp_path / DOCUMENT_KEY).write_bytes(raw)
  settings = read_radar_settings(Saved(tmp_path))
  assert settings.valid == valid
  if not valid:
    assert not settings.enabled and settings.offset == 0.0, "never clamped or guessed"


@pytest.mark.parametrize("raw,valid", ((b"2", True), (b"-2.0", True), (b"2.01", False), (b"-5.671372443975481e+36", False)))
def test_legacy_offset_outside_two_metres_is_invalid(tmp_path, raw, valid):
  (tmp_path / "NAPRadarEnabled").write_bytes(b"1")
  (tmp_path / "NAPRadarOffset").write_bytes(raw)
  assert read_radar_settings(Saved(tmp_path)).valid == valid


def test_encoder_refuses_an_offset_outside_the_bound():
  assert OFFSET_LIMIT == 2.0
  encode("front", 2.0)
  for offset in (2.0001, -2.0001, DEVICE_OFFSET):
    with pytest.raises(ValueError):
      encode("front", offset)


def test_device_radar_document_refuses_the_car_whatever_the_fingerprint(tmp_path):
  (tmp_path / DOCUMENT_KEY).write_bytes(DEVICE_DOCUMENT)
  radar, pedal = read_radar_settings(Saved(tmp_path)), read_pedal_settings(Saved(tmp_path))
  cp = preap_params()
  prepare_stock(cp, pedal.valid and radar.valid, radar, pedal)
  assert cp.dashcamOnly and cp.safetyConfigs[0].safetyModel == structs.CarParams.SafetyModel.noOutput


# ---------------------------------------------------------------- calibration check (pure, same as startup)
@pytest.mark.parametrize("done,bus,factor,zero,reason", (
  (b"1", b"2", b"1.0095", b"6.0956", ""), (b"1", None, b"0.973", b"6.062", ""), (b"1", b"0", b"0.973", b"6.062", ""),
  (b"0", b"2", b"0.973", b"6.062", "calib_not_done"), (None, b"2", b"0.973", b"6.062", "calib_not_done"),
  (b"1", b"1", b"0.973", b"6.062", "bad_can_bus"), (b"1", b"2", None, None, "default_calibration"),
  (b"1", b"2", b"0.5", b"6.062", "factor_out_of_range"), (b"1", b"2", b"nan", b"6.062", "factor_out_of_range"),
  (b"1", b"2", b"0.973", b"200", "zero_at_command_limit"), (b"1", b"2", b"1.0", b"0.0", "default_calibration"),
  (b"1", b"2", b"3.01", b"6.062", "factor_out_of_range"), (b"1", b"2", b"0.82", b"6.062", "factor_out_of_range")))
def test_check_calibration_matches_startup(tmp_path, done, bus, factor, zero, reason):
  calibration, why = check_calibration(done, bus, factor, zero)
  assert why == reason and (calibration is None) == bool(reason)
  for key, raw in (("NAPPedalEnabled", b"1"), ("NAPPedalCalibDone", done), ("NAPPedalCanBus", bus),
                   ("NAPPedalCalibFactor", factor), ("NAPPedalCalibZero", zero)):
    if raw is not None:
      (tmp_path / key).write_bytes(raw)
  startup = read_pedal_settings(Saved(tmp_path))
  assert startup.valid == (not reason) and startup.reason == reason and startup.calibration == calibration


# ---------------------------------------------------------------- refusal reason
def _dashcam(source=structs.CarParams.FingerprintSource.can):
  cp = preap_params()
  cp.fingerprintSource = source
  return cp


def test_dashcam_reason_names_fixed_selection_and_invalid_radar(tmp_path):
  pedal, radar = read_pedal_settings(Saved(tmp_path)), read_radar_settings(Saved(tmp_path))
  assert dashcam_reason(_dashcam(structs.CarParams.FingerprintSource.fixed), pedal, radar) == "fixed_vehicle_selection"
  assert dashcam_reason(_dashcam(), pedal, radar) == "not_admitted"
  (tmp_path / DOCUMENT_KEY).write_bytes(DEVICE_DOCUMENT)
  radar = read_radar_settings(Saved(tmp_path))
  assert dashcam_reason(_dashcam(structs.CarParams.FingerprintSource.fixed), pedal, radar) == "radar_settings_invalid"
  (tmp_path / "NAPPedalEnabled").write_bytes(b"1")
  pedal = read_pedal_settings(Saved(tmp_path))
  assert dashcam_reason(_dashcam(), pedal, radar) == "calib_not_done"


# ---------------------------------------------------------------- pedal presence
class Recorder:
  def __init__(self, fail=False):
    self.puts, self.fail = [], fail

  def put(self, key, value, block=False):
    if self.fail:
      raise OSError("disk")
    self.puts.append((key, value, block))


def frame(bus, payload=bytes((0x01, 0xc0, 0x00, 0xf0, 0x5c))):
  return (0x552, payload + bytes((checksum(0x552, payload),)), bus)


def test_logged_device_frame_has_a_valid_checksum():
  assert frame(2)[1].hex() == "01c000f05c64"  # captured on the owner's car, bus 2, 2026-12-07


@pytest.mark.parametrize("bus", (0, 2))
def test_presence_writes_once_per_start_without_blocking(bus):
  saved = Recorder()
  presence = pedal_presence.PedalPresence(saved)
  presence.observe([(0, [(0x118, b"\x00" * 8, 0)])])
  assert saved.puts == []
  presence.observe([(1, [(0x118, b"\x00" * 8, 0), frame(bus)])])
  presence.observe([(2, [frame(bus), frame(2 - bus)])] * 50)
  assert saved.puts == [(pedal_presence.SEEN_NOW, bus, False), (pedal_presence.SEEN_LAST, {"bus": bus, "version": 1}, False)]


@pytest.mark.parametrize("bad", (
  (0x552, bytes.fromhex("01c000f05c65"), 2),   # checksum
  (0x552, bytes.fromhex("01c000f05c"), 2),     # length
  (0x552, bytes.fromhex("01c000f05c64"), 1),   # radar bus
  (0x551, bytes.fromhex("01c000f05c64"), 2)))  # command, not feedback
def test_presence_ignores_anything_but_valid_feedback(bad):
  saved = Recorder()
  pedal_presence.PedalPresence(saved).observe([(0, [bad])])
  assert saved.puts == []


def test_presence_failure_never_raises_into_card():
  pedal_presence.PedalPresence(Recorder(fail=True)).observe([(0, [frame(2)])])
  pedal_presence.PedalPresence(Recorder()).observe(None)


def test_presence_is_only_installed_for_this_car():
  assert isinstance(pedal_presence.install(preap_params(), Recorder()), pedal_presence.PedalPresence)
  other = preap_params()
  other.carFingerprint = CAR.TESLA_MODEL_S_HW1
  assert pedal_presence.install(other, Recorder()) is None
  assert pedal_presence.install(None, Recorder()) is None


@pytest.mark.parametrize("raw,bus", ((b'{"bus": 2, "version": 1}', 2), (b'{"bus":0,"version":1}', 0), (b'{"bus":1,"version":1}', None),
                                     (b'{"bus":2}', None), (b"junk", None), (None, None)))
def test_last_seen_decode(raw, bus):
  assert pedal_presence.decode_last(raw) == bus


# ---------------------------------------------------------------- real card startup with the device's saved state
@pytest.fixture
def env(monkeypatch):
  for name, value in (("SIMULATION", "1"), ("REPLAY", "1"), ("AOL_REPLAY_RUNTIME", "1")):
    monkeypatch.setenv(name, value)
  monkeypatch.delenv("FINGERPRINT", raising=False)


def start_card(saved):
  fingerprint = gen_empty_fingerprint()
  fingerprint[0] = dict(FINGERPRINTS[CAR.TESLA_MODEL_S_PREAP][0])
  observed = (CAR.TESLA_MODEL_S_PREAP, fingerprint, "0" * 17, [], structs.CarParams.FingerprintSource.can, True)
  params = Params()
  params.put_bool("OpenpilotEnabledToggle", True, block=True)
  for key, value in saved.items():
    if key == DOCUMENT_KEY and isinstance(value, bytes):
      with open(params.get_param_path(key), "wb") as f:
        f.write(value)
    else:
      params.put(key, value, block=True)
  with patch.object(car_helpers, "fingerprint", return_value=observed), \
       patch.object(card_module, "can_comm_callbacks", return_value=(lambda *args: [], lambda frames: None)), \
       patch.object(card_module.messaging, "recv_one_retry", return_value=messaging.new_message("can", 1)):
    return card_module.Car()


@pytest.mark.parametrize("saved,dashcam,source,param", (
  # car_helpers.get_car confirmed_preap (upstream c8405723c): a fixed TESLA_MODEL_S_PREAP selection that the CAN fingerprint
  # exactly confirms keeps source=can. The device today still stays dashcam-only: its radar offset is invalid.
  ({"VehicleSelection": FIXED, DOCUMENT_KEY: DEVICE_DOCUMENT}, True, "can", None),              # the device today
  ({"VehicleSelection": FIXED, DOCUMENT_KEY: {"version": 1, "mode": "nosecone", "offset": 0.0}}, True, "fixed", None),
  ({DOCUMENT_KEY: DEVICE_DOCUMENT}, True, "can", None),                                         # Auto, offset not repaired
  # Behind the nosecone with no donor type (the owner's car after 536e837): position 0, as BogPilot sends (param 2).
  ({DOCUMENT_KEY: {"version": 1, "mode": "nosecone", "offset": 0.0}}, False, "can", 2),         # Auto + repaired offset
  ({DOCUMENT_KEY: {"version": 1, "mode": "front", "offset": 0.0}}, False, "can", 2),
  ({DOCUMENT_KEY: {"version": 1, "mode": "nosecone", "offset": 0.0}, "TeslaPreAPRadarDonorType": 1}, False, "can", 6)),
  ids=("device_today", "fixed_selection_only", "garbage_offset_only", "repaired_nosecone", "repaired_front", "donor_facelift"))
def test_card_startup_from_the_device_state(env, saved, dashcam, source, param):
  card = None
  try:
    with OpenpilotPrefix():
      card = start_card(saved)
      cp = card.CP
      assert str(cp.fingerprintSource) == source
      assert cp.dashcamOnly == dashcam
      if dashcam:
        assert cp.safetyConfigs[0].safetyModel == structs.CarParams.SafetyModel.noOutput and not qualified(cp)
      else:
        assert (cp.safetyConfigs[0].safetyModel, cp.safetyConfigs[0].safetyParam) == \
          (structs.CarParams.SafetyModel.teslaPreap, param) and qualified(cp)
      assert isinstance(card.tesla_preap_pedal_presence, pedal_presence.PedalPresence), "observed in every mode"
  finally:
    del card
    gc.collect()


def test_card_feeds_can_to_the_presence_observer(env):
  card = None
  try:
    with OpenpilotPrefix():
      card = start_card({})
      seen = []
      card.tesla_preap_pedal_presence.observe = seen.append
      with patch.object(card_module.messaging, "drain_sock_raw", return_value=[]):
        try:
          card.state_update()
        except Exception:
          pass
      assert seen == [[]]
  finally:
    del card
    gc.collect()


# ---------------------------------------------------------------- Vehicle Settings rows
def owner(saved, cp, parked=True):
  return FeatureSettingsOwner(saved, lambda group: parked and group == "parked_preferences",
                              vehicle_fingerprint=lambda: cp.carFingerprint, vehicle_params=lambda: cp)


def rows(feature):
  return {row.key: row for row in feature.preap_radar.rows()}


def ask(feature, key, value):
  row = rows(feature)[key]
  return feature.apply(FeatureSettingsRequest(row.key, row.source, value, vehicle_fingerprint=row.vehicle_fingerprint,
                                              capability=row.capability, dependencies=row.dependencies))


def device_cp():
  cp = preap_params()
  prepare_stock(cp, False)
  cp.fingerprintSource = structs.CarParams.FingerprintSource.fixed
  cp.passive = True
  return cp


def pedal_cp():
  cp = preap_params()
  cp.safetyConfigs[0].safetyParam = 3
  cp.openpilotLongitudinalControl, cp.pcmCruise = True, False
  return cp


@pytest.mark.parametrize("make", (device_cp, pedal_cp, preap_params), ids=("dashcam_fixed", "pedal_profile", "stock"))
def test_section_is_shown_in_every_startup_mode(tmp_path, make):
  saved = Params(str(tmp_path))
  shown = rows(owner(saved, make()))
  # Upstream's Pedal-less Adaptive Cruise row follows the saved settings, not the startup mode: it is shown while the
  # Pedal Interceptor setting is off and valid (_no_pedal_acc_rows), which it is with nothing saved.
  assert {"preap:status", "preap_radar:mode", "preap_radar:offset", "NAPRadarUpsideDown", "TeslaPreAPRadarIgnoreHwFail",
          "NAPPedalEnabled", "NAPPedalCanBus", "preap_pedal:calibration", "preap_pedal:status", "preap_pedal:calibrate", "NAPAdaptiveAccel",
          "NAPNoPedalACCEnabled"} == set(shown)
  assert not shown["preap:status"].available and not shown["preap_pedal:status"].available
  with open(saved.get_param_path("NAPPedalEnabled"), "wb") as f:
    f.write(b"1")
  assert set(shown) - set(rows(owner(saved, make()))) == {"NAPNoPedalACCEnabled"}, "hidden with the Pedal Interceptor on"


def test_hub_offers_vehicle_settings_for_the_dashcam_device(tmp_path):
  feature = owner(Params(str(tmp_path)), device_cp())
  hub = feature.snapshot("hub", parked=True, system_long=False, lateral_context=False, metric=True)
  assert any(row.label == "Vehicle Settings" for row in hub.rows)


def test_other_cars_have_no_section(tmp_path):
  cp = preap_params()
  cp.carFingerprint = CAR.TESLA_MODEL_S_HW1
  assert owner(Params(str(tmp_path)), cp).preap_radar.rows() == []


def test_status_row_explains_the_fixed_selection(tmp_path):
  row = rows(owner(Params(str(tmp_path)), device_cp()))["preap:status"]
  assert row.value == "Dashcam only" and "Auto" in row.reason
  assert rows(owner(Params(str(tmp_path)), pedal_cp()))["preap:status"].value == "Pedal cruise"
  assert rows(owner(Params(str(tmp_path)), preap_params()))["preap:status"].value == "Steering, stock cruise"


def test_pedal_detection_is_part_of_the_one_status_row(tmp_path):
  saved = Params(str(tmp_path))
  feature = owner(saved, device_cp())
  feature.preap_radar.started = lambda: True
  status = lambda: rows(feature)["preap_pedal:status"]  # noqa: E731
  assert status().value == "Not detected · Not calibrated"
  saved.put(pedal_presence.SEEN_LAST, {"bus": 2, "version": 1}, block=True)
  assert status().value == "Not detected · Not calibrated" and status().reason == "Last seen on bus 2"
  saved.put(pedal_presence.SEEN_NOW, 2, block=True)
  assert status().value == "Detected on bus 2 · Needs calibration"
  feature.preap_radar.started = lambda: False   # heard earlier, but the car is off now: one rule, not detected
  assert status().value == "Not detected · Not calibrated"


def test_device_document_is_shown_invalid_and_repairs_to_off_zero(tmp_path):
  saved = Params(str(tmp_path))
  with open(saved.get_param_path(DOCUMENT_KEY), "wb") as f:
    f.write(DEVICE_DOCUMENT)
  feature = owner(saved, device_cp())
  row = rows(feature)["preap_radar:mode"]
  assert row.value == "Invalid saved configuration" and row.repair_value == "Off" and not row.choices
  assert not ask(feature, "preap_radar:mode", "On")
  assert ask(feature, "preap_radar:mode", "Off")
  settings = read_radar_settings(saved)
  assert settings.valid and not settings.enabled and settings.offset == 0.0
  assert ask(feature, "preap_radar:mode", "On")
  settings = read_radar_settings(saved)
  assert settings.valid and settings.enabled and settings.donor_type == 0 and settings.offset == 0.0


def test_offset_row_is_bounded(tmp_path):
  saved = Params(str(tmp_path))
  feature = owner(saved, device_cp())
  assert ask(feature, "preap_radar:mode", "On")
  row = rows(feature)["preap_radar:offset"]
  assert (row.minimum, row.maximum, row.step) == (-2.0, 2.0, 0.05)
  for value in ("2.05", "-2.5", str(DEVICE_OFFSET), "3.4e38"):
    assert not ask(feature, "preap_radar:offset", value)
  assert ask(feature, "preap_radar:offset", "-0.5")
  assert read_radar_settings(saved).offset == -0.5


def test_pedal_cannot_be_turned_on_without_a_usable_calibration(tmp_path):
  saved = Params(str(tmp_path))
  feature = owner(saved, device_cp())
  row = rows(feature)["NAPPedalEnabled"]
  assert row.choices == ("Off",) and "calibrate" in row.value
  assert not ask(feature, "NAPPedalEnabled", "On")
  assert not saved.get_bool("NAPPedalEnabled")


def test_bus_upside_down_and_adaptive_rows_write_their_params(tmp_path):
  saved = Params(str(tmp_path))
  feature = owner(saved, device_cp())
  assert rows(feature)["NAPPedalCanBus"].value == "Bus 2"
  assert ask(feature, "NAPPedalCanBus", "Bus 0") and saved.get("NAPPedalCanBus") == 0
  assert ask(feature, "NAPRadarUpsideDown", "On") and saved.get_bool("NAPRadarUpsideDown")
  assert rows(feature)["NAPAdaptiveAccel"].value == "On"
  assert ask(feature, "NAPAdaptiveAccel", "Off") and not saved.get_bool("NAPAdaptiveAccel")
  assert not ask(feature, "NAPPedalCanBus", "Bus 1")


def test_not_parked_or_stale_or_other_car_requests_write_nothing(tmp_path):
  saved = Params(str(tmp_path))
  feature = owner(saved, device_cp())
  stale = rows(feature)["NAPRadarUpsideDown"]
  saved.put_bool("NAPRadarUpsideDown", True, block=True)
  assert not feature.apply(FeatureSettingsRequest(stale.key, stale.source, "Off", vehicle_fingerprint=stale.vehicle_fingerprint,
                                                  capability=stale.capability, dependencies=stale.dependencies))
  assert saved.get_bool("NAPRadarUpsideDown")
  onroad = owner(saved, device_cp(), parked=False)
  # Every settings write needs the parked authority. The Calibrate Pedal button is not a write: it runs with the car
  # on (the capture lives in card), and the guided screen and the capture both require Park and stopped.
  assert not any(row.available for row in onroad.preap_radar.rows() if row.key != "preap_pedal:calibrate")
  assert not ask(onroad, "NAPRadarUpsideDown", "Off")
  row = rows(feature)["NAPAdaptiveAccel"]
  assert not feature.apply(FeatureSettingsRequest(row.key, row.source, "Off", vehicle_fingerprint="OTHER",
                                                  capability=row.capability, dependencies=row.dependencies))
  assert not feature.apply(FeatureSettingsRequest(row.key, row.source, "Off", vehicle_fingerprint=row.vehicle_fingerprint,
                                                  capability=None, dependencies=row.dependencies))


# ---------------------------------------------------------------- review round 12: no typed calibration values
@pytest.mark.parametrize("key", ("NAPPedalCalibFactor", "NAPPedalCalibZero", "NAPPedalCalibDone"))
def test_calibration_values_have_no_writable_row(tmp_path, key):
  saved = Params(str(tmp_path))
  feature = owner(saved, device_cp())
  assert key not in rows(feature) and key not in feature_module.KEYS
  for value in ("100.0", "6.0956", "1", "On"):
    assert not feature.apply(FeatureSettingsRequest(key, None, value, vehicle_fingerprint=CAR.TESLA_MODEL_S_PREAP,
                                                    capability=feature_module.capability(device_cp())))
  assert saved.get(key) is None


def test_presence_stops_scanning_after_about_thirty_seconds_without_a_pedal():
  saved = Recorder()
  presence = pedal_presence.PedalPresence(saved)
  for _ in range(pedal_presence.SCAN_BATCHES):
    presence.observe([(0, [(0x118, b"\x00" * 8, 0)])])
  presence.observe([(0, [frame(2)])])
  assert saved.puts == [] and pedal_presence.SCAN_BATCHES == 3000
  late = pedal_presence.PedalPresence(saved)
  for _ in range(pedal_presence.SCAN_BATCHES - 1):
    late.observe([(0, [])])
  late.observe([(0, [frame(2)])])
  assert saved.puts[0] == (pedal_presence.SEEN_NOW, 2, False)


@pytest.mark.parametrize("offset,valid", ((2.0, True), (-2.0, True), (2.5, False), (-1e30, False)))
def test_radar_startup_context_carries_at_most_two_metres(offset, valid):
  import hashlib
  from opendbc.car.tesla.preap.radar_profile import RadarStartupContext, valid_context
  from opendbc.car.tesla.tests.test_preap_radar import radar_params
  cp = radar_params()
  raw = cp.to_bytes()
  context = RadarStartupContext(1, int(cp.safetyConfigs[0].safetyParam), hashlib.sha256(raw).digest(), offset)
  assert valid_context(cp, context, raw) == valid


def test_galaxy_shows_pedal_rows_read_only_and_refuses_them_on_confirm(tmp_path):
  from openpilot.starpilot.galaxy.settings import AuthorityContext, SettingsChanged, SettingsGateway, _Intent, _session_key
  saved = Params(str(tmp_path))
  cp = device_cp()

  class Context:
    def sample(self):
      return AuthorityContext(True, cp, b"preap-cp")

  gateway = SettingsGateway(saved, Context(), clock=lambda: 10.0)
  for name, page_labels in (("vehicle", ("Pedal Interceptor", "Calibrate Pedal")),
                            ("vehicle/pedal", ("Pedal CAN bus", "Saved calibration", "Adaptive acceleration")),
                            # radar hardware is device-only too (NAP write_policy.py); with the radar off and valid,
                            # its setup rows are hidden, so only the toggle is on its page
                            ("vehicle/radar", ("Bosch Radar",))):
    page = gateway.page(name, "session", b"generation")
    labels = {row["label"]: i for i, row in enumerate(page["rows"])}
    for label in page_labels:
      assert not page["rows"][labels[label]]["available"], (name, label)
      with pytest.raises(SettingsChanged):
        gateway.preview(page["view"], labels[label], 1, "session", b"generation")
  # A confirm that names a device-only key (however it was built) is refused before any owner is asked.
  ctx = Context().sample()
  row = next(r for r in gateway._state("vehicle", ctx).rows if r.key == "preap_pedal:calibrate")
  request = FeatureSettingsRequest(row.key, row.source, "On", confirmation=True,
                                   vehicle_fingerprint=row.vehicle_fingerprint, capability=row.capability, dependencies=row.dependencies)
  gateway.intents["forged"] = _Intent(_session_key("session"), b"generation", "vehicle", request, ctx.cp_raw, 99.0)
  with pytest.raises(SettingsChanged):
    gateway.confirm("forged", "session", b"generation")
  assert saved.get("TeslaPreAPPedalCalibArmed") is None


def test_radar_off_with_an_offset_outside_two_metres_is_invalid(tmp_path):
  (tmp_path / DOCUMENT_KEY).write_bytes(b'{"version":1,"mode":"off","offset":2.5}')
  assert not read_radar_settings(Saved(tmp_path)).valid
  (tmp_path / DOCUMENT_KEY).write_bytes(b'{"version":1,"mode":"off","offset":1.5}')
  assert read_radar_settings(Saved(tmp_path)).valid


def test_unusable_saved_calibration_repairs_to_not_set(tmp_path):
  saved = Params(str(tmp_path))
  for key, value in (("NAPPedalEnabled", True), ("NAPPedalCalibDone", True), ("NAPPedalCalibFactor", 5.0), ("NAPPedalCalibZero", 6.0)):
    saved.put(key, value, block=True)
  feature = owner(saved, device_cp())
  row = rows(feature)["preap_pedal:calibration"]
  assert row.value == "Saved calibration not usable" and row.repair_value == "Not set" and not row.choices
  assert rows(feature)["NAPPedalEnabled"].repair_value == "Off"
  assert ask(feature, "preap_pedal:calibration", "Not set")
  assert not saved.get_bool("NAPPedalEnabled") and not saved.get_bool("NAPPedalCalibDone")


def test_a_raising_observer_is_dropped_and_card_continues(env):
  card = None
  try:
    with OpenpilotPrefix():
      card = start_card({})

      class Broken:
        def observe(self, can_list):
          raise RuntimeError("boom")

      card.tesla_preap_pedal_presence = Broken()
      with patch.object(card_module.messaging, "drain_sock_raw", return_value=[]):
        try:
          card.state_update()
        except RuntimeError as e:
          assert str(e) != "boom", "the observer's error reached card"
        except Exception:
          pass
      assert card.tesla_preap_pedal_presence is None
  finally:
    del card
    gc.collect()


# ---------------------------------------------------------------- pedal calibration capture (BogPilot driver press)
from openpilot.starpilot.car.tesla import pedal_capture as capture_module
from opendbc.car.tesla.preap.pedal_contract import AGREE_OFFSET, AGREE_SLOPE, D, M1

REST_DBC = 6.0


def pedal_frame(dbc, bus=2, counter=0, state=0, good=True):
  one = int(round((dbc - D) / M1))
  two = int(round((one - (AGREE_SLOPE * one + AGREE_OFFSET)) / 2))
  payload = struct_pack(one, two, (state << 4) | (counter & 15))
  return (0x552, payload + bytes(((checksum(0x552, payload) + (0 if good else 1)) & 255,)), bus)


def struct_pack(one, two, flags):
  import struct
  return struct.pack('>HHB', one, two, flags)


def di_frame(percent, counter=0):
  data = bytearray(8)
  data[6] = 255 if percent is None else min(250, int(round(percent / 0.4)))
  data[1] = (counter & 7) << 5
  return (0x108, bytes(data), 0)


class Car:
  """Feeds a PedalCapture one CAN batch per card cycle, the way card does."""
  def __init__(self, saved, bus=2):
    self.saved, self.bus, self.n = saved, bus, 0
    self.capture = capture_module.PedalCapture(saved)

  def step(self, dbc, di_percent, parked=True, frames=None):
    batch = frames if frames is not None else [pedal_frame(dbc, self.bus, self.n), di_frame(di_percent, self.n)]
    self.n += 1
    self.capture.update([(self.n, batch)], parked)

  def arm(self):
    self.saved.put_bool(capture_module.ARMED, True, block=True)
    for _ in range(capture_module.ARM_POLL_BATCHES):
      self.step(REST_DBC, 0.0)
    assert self.capture.armed

  def rest(self, n=capture_module.COAST_FRAMES + 5):
    for i in range(n):
      self.step(REST_DBC + (0.05 if i % 2 else 0.0), 0.0)

  def press(self, top=1.0, onset_at=6.9, release=True):
    """A good press (press_path): slowly to just past the onset, then to REST + 105 * top and held. DI_pedalPos follows
    from onset_at (1 % per DBC unit)."""
    for dbc, di in press_path(top, onset_at):
      self.step(dbc, di)
    if release:
      for _ in range(capture_module.PRESS_RELEASE_FRAMES + 2):
        self.step(REST_DBC, 0.0)

  def approach(self, onset_at=6.9):
    """Slowly from rest to 1 unit past the onset (the car registers throttle on the way). Returns the last reading."""
    dbc = REST_DBC
    while dbc < onset_at + 1.0:
      dbc += SLOW
      self.step(dbc, max(0.0, dbc - onset_at))
    return dbc


SLOW = 0.02   # DBC units per card cycle: 2 units/s


def press_path(top=1.0, onset_at=6.9):
  path, dbc, end = [], REST_DBC, REST_DBC + 105.0 * top
  while dbc < min(onset_at + 1.0, end):
    dbc += SLOW
    path.append(dbc)
  start = dbc
  path += [start + (end - start) * i / 100 for i in range(1, 101)] + [end] * 30
  return [(d, max(0.0, min(100.0, d - onset_at))) for d in path]


def status(saved):
  return saved.get(capture_module.STATUS) or {}


def test_a_full_driver_press_saves_a_calibration_startup_accepts(tmp_path):
  saved = Params(str(tmp_path))
  car = Car(saved)
  car.arm()
  car.rest()
  assert status(saved)["stage"] == "coast_ok"
  car.press()
  assert status(saved)["stage"] == "saved" and not saved.get_bool(capture_module.ARMED) and not car.capture.armed
  factor, zero = saved.get("NAPPedalCalibFactor"), saved.get("NAPPedalCalibZero")
  # Expected, as BogPilot computes it (full = the reading at the first frame with DI >= PRESS_DI_FULL), except the zero: the port
  # lowers BogPilot's reading at the first frame with DI >= 0.4 % to the reading one pedal frame earlier.
  readings = [(capture_module.pedal_reading(pedal_frame(d)[1]), capture_module.di_gas(di_frame(g)[1])) for d, g in press_path()]
  at = next(i for i, (r, g) in enumerate(readings) if g >= capture_module.PRESS_DI_ONSET)
  onset = min(readings[at][0], readings[at - 1][0])
  full = next(r for r, g in readings if g >= capture_module.PRESS_DI_FULL)
  assert zero == pytest.approx(onset, abs=1e-5) and factor == pytest.approx(100.0 / (full - onset), rel=1e-6), (factor, zero)
  calibration, reason = check_calibration(b"1", b"2", repr(factor).encode(), repr(zero).encode())
  assert calibration is not None and reason == ""
  saved.put_bool("NAPPedalEnabled", True, block=True)
  settings = read_pedal_settings(saved)
  assert settings.valid and settings.calibration.bus == 2


def test_capture_never_enables_the_pedal(tmp_path):
  saved = Params(str(tmp_path))
  car = Car(saved)
  car.arm()
  car.rest()
  car.press()
  assert status(saved)["stage"] == "saved" and saved.get("NAPPedalEnabled") is None


def test_write_order_and_read_back(tmp_path):
  saved = Params(str(tmp_path))
  writes = []
  real_put = saved.put

  def put(key, dat, block=False):
    if key.startswith("NAPPedal"):
      writes.append((key, dat, block))
    return real_put(key, dat, block)

  saved.put = put
  car = Car(saved)
  car.arm()
  car.rest()
  car.press()
  assert [(k, b) for k, _, b in writes] == [("NAPPedalCalibDone", True), ("NAPPedalCalibFactor", True),
                                            ("NAPPedalCalibZero", True), ("NAPPedalCalibDone", True)]
  assert writes[0][1] is False and writes[-1][1] is True


@pytest.mark.parametrize("fail_at", (1, 2, 3, 4))
def test_an_interrupted_save_never_leaves_a_mixed_calibration_marked_done(tmp_path, fail_at):
  saved = Params(str(tmp_path))
  for key, value in (("NAPPedalCalibDone", True), ("NAPPedalCalibFactor", 1.0095), ("NAPPedalCalibZero", 6.0956)):
    saved.put(key, value, block=True)
  real_put, count = saved.put, [0]

  def put(key, dat, block=False):
    if key.startswith("NAPPedalCalib"):
      count[0] += 1
      if count[0] == fail_at:
        raise OSError("power lost")
    return real_put(key, dat, block)

  saved.put = put
  car = Car(saved)
  car.arm()
  car.rest()
  car.press(release=False)
  real_put("NAPPedalEnabled", True, True)
  settings = read_pedal_settings(saved)
  # Whichever write fails, Done is cleared (the retry after a failed first write succeeds here), the failure is shown,
  # and the capture disarms: never a mixed calibration marked done.
  assert not settings.valid and settings.reason == "calib_not_done"
  assert status(saved)["message"] == capture_module.NOT_SAVED and not car.capture.armed


def test_if_every_write_fails_the_previous_complete_calibration_stands(tmp_path):
  saved = Params(str(tmp_path))
  for key, value in (("NAPPedalCalibDone", True), ("NAPPedalCalibFactor", 1.0095), ("NAPPedalCalibZero", 6.0956)):
    saved.put(key, value, block=True)
  real_put = saved.put

  def put(key, dat, block=False):
    if key.startswith("NAPPedalCalib"):
      raise OSError("read-only")
    return real_put(key, dat, block)

  saved.put = put
  car = Car(saved)
  car.arm()
  car.rest()
  with pytest.raises(OSError):   # card drops the capture on this
    car.press(release=False)
  real_put("NAPPedalEnabled", True, True)
  settings = read_pedal_settings(saved)
  assert settings.valid and (saved.get("NAPPedalCalibFactor"), saved.get("NAPPedalCalibZero")) == (1.0095, 6.0956)


def test_leaving_park_fails_and_writes_nothing(tmp_path):
  saved = Params(str(tmp_path))
  car = Car(saved)
  car.arm()
  car.rest()
  car.step(REST_DBC, 0.0, parked=False)
  assert status(saved) == {"version": 1, "stage": "failed", "message": capture_module.NOT_PARKED}
  assert not car.capture.armed and not saved.get_bool(capture_module.ARMED)
  car.press()
  assert saved.get("NAPPedalCalibDone") is None and saved.get("NAPPedalCalibFactor") is None


def test_nothing_happens_unless_armed(tmp_path):
  saved = Params(str(tmp_path))
  car = Car(saved)
  car.rest()
  car.press()
  assert saved.get("NAPPedalCalibDone") is None and saved.get(capture_module.STATUS) is None


def test_card_start_clears_a_stale_arm(tmp_path):
  saved = Params(str(tmp_path))
  saved.put_bool(capture_module.ARMED, True, block=True)
  capture_module.PedalCapture(saved)
  assert not Params(str(tmp_path)).get_bool(capture_module.ARMED)


def test_a_pedal_on_the_other_bus_or_with_bad_frames_is_lost(tmp_path):
  saved = Params(str(tmp_path))
  car = Car(saved)
  car.arm()
  for i in range(capture_module.PEDAL_STALE_BATCHES + 2):
    car.step(None, None, frames=[pedal_frame(REST_DBC, 0, i), pedal_frame(REST_DBC, 2, i, good=False), di_frame(0.0, car.n)])
  assert status(saved)["message"] == capture_module.PEDAL_LOST and saved.get("NAPPedalCalibDone") is None


def test_saved_bus_0_is_listened_to(tmp_path):
  saved = Params(str(tmp_path))
  saved.put("NAPPedalCanBus", 0, block=True)
  car = Car(saved, bus=0)
  car.arm()
  car.rest()
  car.press()
  assert status(saved)["stage"] == "saved"


def test_a_twitch_is_ignored_and_the_next_press_is_measured(tmp_path):
  saved = Params(str(tmp_path))
  car = Car(saved)
  car.arm()
  car.rest()
  car.press(top=0.03)  # DI peaks below 5 %
  assert status(saved)["stage"] == "coast_ok"
  car.press()
  assert status(saved)["stage"] == "saved"


def test_letting_go_before_full_throttle_fails(tmp_path):
  saved = Params(str(tmp_path))
  car = Car(saved)
  car.arm()
  car.rest()
  car.press(top=0.5)
  assert status(saved)["message"] == capture_module.PRESS_NOT_FULL and saved.get("NAPPedalCalibDone") is None


def test_a_pedal_whose_scale_is_out_of_range_is_refused(tmp_path):
  saved = Params(str(tmp_path))
  car = Car(saved)
  car.arm()
  car.rest()
  # The car reads full throttle after only 20 DBC units of pedal travel: factor 5, outside 0.82 to 3.0.
  dbc = car.approach()
  for _ in range(1, 60):
    dbc += 0.5
    car.step(dbc, max(0.0, min(100.0, (dbc - 6.9) * 5)))
  assert status(saved)["stage"] == "failed" and "out of range" in status(saved)["message"]
  assert saved.get("NAPPedalCalibDone") is None


def test_a_moving_resting_pedal_never_reaches_step_two(tmp_path):
  saved = Params(str(tmp_path))
  car = Car(saved)
  car.arm()
  for i in range(capture_module.COAST_FRAMES * 2):
    car.step(REST_DBC + (12.0 if i % 2 else 0.0), 0.0)  # peak to peak above COAST_P2P_MAX
  assert status(saved)["stage"] == "coast"


def test_the_whole_capture_times_out(tmp_path):
  saved = Params(str(tmp_path))
  car = Car(saved)
  car.arm()
  for _ in range(capture_module.TIMEOUT_BATCHES + 2):
    car.step(REST_DBC, 0.0)
  assert status(saved)["message"] == capture_module.TIMED_OUT and saved.get("NAPPedalCalibDone") is None


def test_cancel_keeps_the_saved_calibration(tmp_path):
  saved = Params(str(tmp_path))
  for key, value in (("NAPPedalCalibDone", True), ("NAPPedalCalibFactor", 1.0095), ("NAPPedalCalibZero", 6.0956)):
    saved.put(key, value, block=True)
  car = Car(saved)
  car.arm()
  car.rest(50)
  saved.put_bool(capture_module.ARMED, False, block=True)
  car.rest(capture_module.ARM_POLL_BATCHES)
  assert status(saved)["message"] == capture_module.CANCELLED and not car.capture.armed
  assert (saved.get("NAPPedalCalibFactor"), saved.get("NAPPedalCalibZero"), saved.get_bool("NAPPedalCalibDone")) == (1.0095, 6.0956, True)


def test_onset_below_the_resting_reading_is_a_wiring_fault(tmp_path):
  saved = Params(str(tmp_path))
  car = Car(saved)
  car.arm()
  car.rest()
  for _ in range(30):
    car.step(REST_DBC - 1.0, 1.0)  # the car reports throttle while the pedal reads below rest
  for i in range(1, 120):
    car.step(REST_DBC + i, 100.0)
  assert status(saved)["message"] == capture_module.ONSET_BELOW_REST and saved.get("NAPPedalCalibDone") is None


def test_capture_is_only_installed_for_this_car():
  assert isinstance(capture_module.install(preap_params(), Recorder()), capture_module.PedalCapture)
  cp = preap_params()
  cp.carFingerprint = CAR.TESLA_MODEL_S_HW1
  assert capture_module.install(cp, Recorder()) is None
  assert capture_module.install(None, Recorder()) is None


def test_pedal_rows_are_bogpilots_status_and_calibrate_button(tmp_path):
  saved = Params(str(tmp_path))
  feature = owner(saved, device_cp())
  shown = rows(feature)
  status_row, button = shown["preap_pedal:status"], shown["preap_pedal:calibrate"]
  assert status_row.label == "Comma Pedal" and status_row.value == "Not detected · Not calibrated" and not status_row.choices
  assert button.label == "Calibrate Pedal" and button.actions == (("CALIBRATE", True),) and button.available
  # The button is never a settings write: the owner refuses any request for it.
  request = FeatureSettingsRequest(button.key, button.source, "CALIBRATE", vehicle_fingerprint=button.vehicle_fingerprint,
                                   capability=button.capability, dependencies=button.dependencies)
  assert not feature.apply(request) and saved.get("TeslaPreAPPedalCalibArmed") is None
  # Status follows the car: on and heard -> needs calibration; armed -> calibrating.
  feature.preap_radar.started = lambda: True
  saved.put("TeslaPreAPPedalSeenNow", 2, block=True)
  assert rows(feature)["preap_pedal:status"].value == "Detected on bus 2 · Needs calibration"
  saved.put_bool(capture_module.ARMED, True, block=True)
  assert rows(feature)["preap_pedal:status"].value == "Calibrating"


def test_every_writable_pre_ap_row_can_be_tapped_on_the_device_screen(tmp_path):
  """The 2026-12-07 device test: a measure row had no control on screen (its value was not one of its choices).
  Drive each row through the screen's own tap path (feature_settings_state.row_change / value_editor_state)."""
  from openpilot.starpilot.ui.feature_settings_state import FeatureSettingsState, row_change, value_editor_state
  saved = Params(str(tmp_path))
  for key, value in (("NAPPedalCalibDone", True), ("NAPPedalCalibFactor", 1.0095), ("NAPPedalCalibZero", 6.0956)):
    saved.put(key, value, block=True)
  feature = owner(saved, device_cp())
  assert ask(feature, "preap_radar:mode", "On")   # the donor type row shows only while the radar is on
  writable = [row for row in feature.preap_radar.rows() if row.key in feature_module.KEYS]
  assert {row.key for row in writable} == set(feature_module.KEYS)
  for row in writable:
    if row.step:
      continue   # the offset row: +/- buttons, covered by the bounded-offset test
    request = row_change(row, 1)
    if request is None:   # a multi-choice row opens an editor with one button per choice
      state = value_editor_state(FeatureSettingsState("vehicle", "Vehicle", "", rows=(row,)), row.key)
      assert state.editor and len(state.rows[0].presets) >= 2, row.key
    else:
      assert request.value in row.choices or request.value == row.repair_value, row.key
  calibrate = rows(feature)["preap_pedal:calibrate"]
  assert calibrate.available and calibrate.actions == (("CALIBRATE", True),)   # drawn as a button, tapped as an action


def test_calibration_row_shows_a_measured_value_and_only_clears_it(tmp_path):
  saved = Params(str(tmp_path))
  feature = owner(saved, device_cp())
  row = rows(feature)["preap_pedal:calibration"]
  assert row.value == "Not set" and row.choices == ()
  for value in ("1.0095 / 6.0956 (BogPilot drives)", "100.0", "Factor 1.0000 / zero 100.0000"):
    assert not ask(feature, "preap_pedal:calibration", value)
  for key, value in (("NAPPedalCalibDone", True), ("NAPPedalCalibFactor", 1.0095), ("NAPPedalCalibZero", 6.0956)):
    saved.put(key, value, block=True)
  row = rows(feature)["preap_pedal:calibration"]
  assert row.value == "Factor 1.0095 / zero 6.0956" and row.choices == (row.value, "Not set")
  assert ask(feature, "preap_pedal:calibration", row.value) and saved.get_bool("NAPPedalCalibDone"), "re-select writes nothing"
  assert ask(feature, "NAPPedalEnabled", "On")
  assert ask(feature, "preap_pedal:calibration", "Not set")
  assert not saved.get_bool("NAPPedalEnabled") and not saved.get_bool("NAPPedalCalibDone")
  assert not hasattr(feature_module, "PRESETS")


def test_card_installs_the_capture_and_drops_a_raising_one(env):
  card = None
  try:
    with OpenpilotPrefix():
      card = start_card({})
      assert isinstance(card.tesla_preap_pedal_capture, capture_module.PedalCapture)

      class Broken:
        def update(self, can_list, parked):
          raise RuntimeError("boom")

      card.tesla_preap_pedal_capture = Broken()
      with patch.object(card_module.messaging, "drain_sock_raw", return_value=[]):
        try:
          card.state_update()
        except RuntimeError as e:
          assert str(e) != "boom", "the capture's error reached card"
        except Exception:
          pass
      assert card.tesla_preap_pedal_capture is None
  finally:
    del card
    gc.collect()


# ---------------------------------------------------------------- review round 12, pass 3
def test_di_torque1_is_decoded_as_the_pre_ap_dbc_defines_it():
  from opendbc.can import CANPacker
  from opendbc.car.tesla.values import DBC
  from opendbc.car import Bus
  packer = CANPacker(DBC[CAR.TESLA_MODEL_S_PREAP][Bus.party])
  for percent, counter in ((0.0, 0), (0.4, 3), (42.0, 5), (99.6, 7), (100.0, 1)):
    address, data, bus = packer.make_can_msg("DI_torque1", 0, {"DI_pedalPos": percent, "DI_torque1Counter": counter})
    assert (address, bus) == (capture_module.DI_TORQUE1, capture_module.DI_BUS) == (264, 0)
    gas, got_counter = capture_module.di_frame(data)
    assert gas == pytest.approx(percent / 100.0) and got_counter == counter
  _, sna, _ = packer.make_can_msg("DI_torque1", 0, {"DI_pedalPos": 102.0})
  assert capture_module.di_frame(sna) is None


def test_a_frame_at_0x106_is_never_read_as_throttle(tmp_path):
  saved = Params(str(tmp_path))
  car = Car(saved)
  car.arm()
  for _ in range(capture_module.COAST_FRAMES * 2):
    car.step(None, None, frames=[pedal_frame(REST_DBC, 2, car.n), (0x106, bytes(8), 0)])
  assert status(saved)["stage"] == "coast", "no DI_torque1 (0x108): no step"


@pytest.mark.parametrize("counters", ((0, 0, 0, 0), (0, 3, 6, 9), (0, 1, 1, 2)), ids=("stalled", "jumping", "repeat"))
def test_a_pedal_counter_the_panda_would_fault_is_a_lost_pedal(tmp_path, counters):
  saved = Params(str(tmp_path))
  car = Car(saved)
  car.arm()
  car.rest()
  for i in range(capture_module.PEDAL_STALE_BATCHES * 3):
    c = counters[i % len(counters)] + 12 * (i // len(counters)) if counters != (0, 0, 0, 0) else 0
    car.step(None, None, frames=[pedal_frame(REST_DBC + 50, 2, c), di_frame(50.0, car.n)])
  assert status(saved)["message"] == capture_module.PEDAL_LOST and saved.get("NAPPedalCalibDone") is None


def test_a_pedal_counter_advancing_by_two_is_accepted(tmp_path):
  saved = Params(str(tmp_path))
  car = Car(saved)
  car.arm()
  for i in range(capture_module.COAST_FRAMES + 5):
    car.step(None, None, frames=[pedal_frame(REST_DBC, 2, 2 * i), di_frame(0.0, car.n)])
  assert status(saved)["stage"] == "coast_ok"


def test_a_stalled_or_sna_di_takes_no_step(tmp_path):
  saved = Params(str(tmp_path))
  car = Car(saved)
  car.arm()
  for _ in range(capture_module.COAST_FRAMES * 2):
    car.step(None, None, frames=[pedal_frame(REST_DBC, 2, car.n), di_frame(0.0, 4)])
  assert status(saved)["stage"] == "coast"
  for _ in range(capture_module.COAST_FRAMES * 2):
    car.step(None, None, frames=[pedal_frame(REST_DBC, 2, car.n), di_frame(None, car.n)])
  assert status(saved)["stage"] == "coast"


@pytest.mark.parametrize("payload", (
  bytes((0x01, 0xc0, 0x00, 0xf0, 0x1c)),   # STATE 1
  bytes((0x01, 0xc0, 0x00, 0xf0, 0x4c)),   # STATE 4
  bytes((0x01, 0xc0, 0x00, 0x60, 0x0c)),   # channels disagree
  bytes((0x00, 0x10, 0x00, 0x08, 0x0c)),   # below the minimums
  bytes((0xff, 0xff, 0x7f, 0xff, 0x0c)),   # 65535
), ids=("state1", "state4", "disagree", "minimum", "max"))
def test_pedal_frames_the_panda_refuses_are_not_readings(payload):
  assert capture_module.pedal_reading(payload + bytes((checksum(0x552, payload),))) is None
  good = bytes((0x01, 0xc0, 0x00, 0xf0, 0x5c))
  assert capture_module.pedal_reading(good + bytes((checksum(0x552, good),))) is not None


def test_a_read_back_mismatch_clears_done(tmp_path):
  saved = Params(str(tmp_path))
  real_get = saved.get
  saved.get = lambda key, *a, **k: 0.5 if key == "NAPPedalCalibFactor" else real_get(key, *a, **k)
  car = Car(saved)
  car.arm()
  car.rest()
  car.press()
  assert status(saved)["message"] == capture_module.NOT_SAVED and not Params(str(tmp_path)).get_bool("NAPPedalCalibDone")
  assert not car.capture.armed and not saved.get_bool(capture_module.ARMED)


def test_a_failed_write_is_reported_and_disarms(tmp_path):
  saved = Params(str(tmp_path))
  real_put = saved.put

  def put(key, dat, block=False):
    if key == "NAPPedalCalibZero":
      raise OSError("disk")
    return real_put(key, dat, block)

  saved.put = put
  car = Car(saved)
  car.arm()
  car.rest()
  car.press()
  assert status(saved)["message"] == capture_module.NOT_SAVED and not saved.get_bool("NAPPedalCalibDone")
  assert not car.capture.armed and not saved.get_bool(capture_module.ARMED)


def test_an_onset_inside_the_rest_noise_is_clamped_to_the_noise_floor():
  rest = capture_module.rest_stats([6.0, 6.2] * 100)
  zero, factor, _ = capture_module.compute(rest, 6.1, 106.0)
  assert zero == pytest.approx(6.2 + capture_module.NOISE_FLOOR_MARGIN) and factor == pytest.approx(100.0 / (106.0 - zero))
  assert capture_module.compute(rest, 5.9, 106.0)[0] is None


def test_known_bad_small_span_is_rejected():
  rest = capture_module.rest_stats([0.76] * 200)
  zero, factor, reason = capture_module.compute(rest, 0.762, 6.451)  # BogPilot's known-bad Ready (span 5.69)
  assert zero is None and "barely moved" in reason


def test_a_press_that_never_reaches_full_throttle_fails_after_the_window(tmp_path):
  saved = Params(str(tmp_path))
  car = Car(saved)
  car.arm()
  car.rest()
  car.approach()
  for _ in range(capture_module.PRESS_WINDOW_FRAMES + 2):
    car.step(REST_DBC + 50, 50.0)
  assert status(saved)["message"] == capture_module.PRESS_NOT_FULL and saved.get("NAPPedalCalibDone") is None


def test_rest_drift_restart_and_a_short_dip_inside_a_press(tmp_path):
  assert not capture_module.coast_steady([6.0] * 100 + [7.5] * 100)   # drifting halves
  saved = Params(str(tmp_path))
  car = Car(saved)
  car.arm()
  car.rest(150)
  car.step(REST_DBC + 1, 1.0)   # throttle during step 1 restarts the rest window
  car.rest(150)
  assert status(saved)["stage"] == "coast"
  car.rest(60)
  assert status(saved)["stage"] == "coast_ok"
  base = car.approach()
  for i in range(1, 50):
    car.step(base + i, max(0.0, base + i - 6.9))
  for _ in range(capture_module.PRESS_RELEASE_FRAMES - 2):
    car.step(REST_DBC, 0.0)   # a dip shorter than the release window does not end the press
  for i in range(50, 115):
    car.step(base + i, max(0.0, min(100.0, base + i - 6.9)))
  assert status(saved)["stage"] == "saved"


@pytest.mark.parametrize("how", ("cancel", "leave_park"))
def test_stopping_in_the_middle_of_a_press_writes_nothing(tmp_path, how):
  saved = Params(str(tmp_path))
  car = Car(saved)
  car.arm()
  car.rest()
  base = car.approach()
  for i in range(1, 40):
    car.step(base + i, max(0.0, base + i - 6.9))
  if how == "cancel":
    saved.put_bool(capture_module.ARMED, False, block=True)
    for i in range(40, 40 + capture_module.ARM_POLL_BATCHES):
      car.step(base + i, max(0.0, base + i - 6.9))
  else:
    car.step(base + 42, 35.0, parked=False)
  for i in range(40, 115):
    car.step(base + i, max(0.0, min(100.0, base + i - 6.9)))
  assert status(saved)["stage"] in ("", "failed") and saved.get("NAPPedalCalibDone") is None


def test_parked_means_park_and_stopped():
  P = structs.CarState.GearShifter
  for gear, v, expected in ((P.park, 0.0, True), (P.park, 0.09, True), (P.park, -0.09, True), (P.park, 0.1, False),
                            (P.park, float("nan"), False), (P.neutral, 0.0, False), (P.drive, 0.0, False), (P.reverse, 0.0, False)):
    cs = structs.CarState(gearShifter=gear, vEgo=v)
    assert capture_module.parked(cs) is expected, (gear, v)


@pytest.mark.parametrize("bus", (1, 3, -1))
def test_an_invalid_saved_bus_fails_at_once(tmp_path, bus):
  saved = Params(str(tmp_path))
  saved.put("NAPPedalCanBus", bus, block=True)
  car = Car(saved)
  saved.put_bool(capture_module.ARMED, True, block=True)
  for _ in range(capture_module.ARM_POLL_BATCHES):
    car.step(REST_DBC, 0.0)
  assert status(saved)["message"] == capture_module.BAD_BUS and not car.capture.armed
  car.rest()
  car.press()
  assert saved.get("NAPPedalCalibDone") is None


# ---------------------------------------------------------------- 2026-12-08: fast presses on the owner's car
def logged_stomp():
  """The owner's second dry-run press (route 00000003, t = 48.0 s), 20 ms pedal frames with the DI frames between:
  the pedal went from rest to 97 in 0.2 s and the capture saved zero 8.43 for an onset between 2.7 and 4.4."""
  pedal = [-0.1, 0.7, 1.1, -0.2, 0.8, 0.5, 1.5, 1.6, 1.5, 2.7, 8.4, 14.9, 21.6, 30.6, 39.3, 49.4, 61.2, 71.0, 81.7, 92.1, 97.0,
           98.0, 98.9, 99.5, 98.5, 100.1, 99.8, 99.2, 100.1]
  di = [0.0] * 20 + [0.4, 0.8, 1.2, 2.0, 2.8, 4.0, 5.2, 6.8, 8.4, 10.0, 12.0, 14.0, 16.4, 19.2, 21.6, 24.8, 27.6, 30.8, 34.0, 37.2,
                     40.4, 43.6, 46.4, 49.6, 52.4, 55.2, 57.6, 60.0, 62.0, 64.4, 66.0, 68.0, 69.6, 71.6, 72.8, 74.4, 75.6, 76.8, 78.0]
  return pedal, di


def test_a_silently_failed_first_clear_writes_no_values(tmp_path):
  saved = Params(str(tmp_path))
  for key, value in (("NAPPedalCalibDone", True), ("NAPPedalCalibFactor", 1.0095), ("NAPPedalCalibZero", 6.0956)):
    saved.put(key, value, block=True)
  real_put = saved.put
  saved.put = lambda key, dat, block=False: None if key.startswith("NAPPedalCalib") else real_put(key, dat, block)
  car = Car(saved)
  car.arm()
  car.rest()
  car.press()
  assert status(saved)["message"] == capture_module.NOT_SAVED
  assert (saved.get("NAPPedalCalibFactor"), saved.get("NAPPedalCalibZero"), saved.get_bool("NAPPedalCalibDone")) == (1.0095, 6.0956, True)


@pytest.mark.parametrize("raw", (b"2\n", b"02", b"1", b"x"))
def test_the_capture_reads_the_bus_exactly_as_startup(tmp_path, raw):
  saved = Params(str(tmp_path))
  with open(saved.get_param_path("NAPPedalCanBus"), "wb") as f:
    f.write(raw)
  car = Car(saved)
  saved.put_bool(capture_module.ARMED, True, block=True)
  for _ in range(capture_module.ARM_POLL_BATCHES):
    car.step(REST_DBC, 0.0)
  assert status(saved)["message"] == capture_module.BAD_BUS



def test_donor_type_row_like_bogpilot(tmp_path):
  from openpilot.starpilot.car.tesla.radar_settings import DONOR_KEY
  saved = Params(str(tmp_path))
  feature = owner(saved, device_cp())
  assert DONOR_KEY not in rows(feature)          # shown only while the radar is on
  assert ask(feature, "preap_radar:mode", "On")
  row = rows(feature)[DONOR_KEY]
  assert row.value == "Model S pre-facelift" and row.choices == ("Model S pre-facelift", "Model S facelift", "Model X")
  assert row.available and not ask(feature, DONOR_KEY, "Model 3")
  assert ask(feature, DONOR_KEY, "Model S facelift")
  assert read_radar_settings(saved).donor_type == 1 and saved.get(DONOR_KEY) == 1
  assert ask(feature, DONOR_KEY, "Model S pre-facelift")
  assert read_radar_settings(saved).donor_type == 0


# ---------------------------------------------------------------- review pass 5 follow-ups
def test_a_single_reading_below_rest_at_the_onset_is_still_a_wiring_fault(tmp_path):
  """Review N3: the zero is capped at the onset reading, so BogPilot's below-rest check still sees one sample."""
  saved = Params(str(tmp_path))
  car = Car(saved)
  car.arm()
  car.rest()
  for _ in range(10):
    car.step(REST_DBC + 0.5, 0.0)   # the reading before the onset frame is above rest
  car.step(REST_DBC - 0.3, 1.0)     # BogPilot's check is on the onset frame's own reading: below rest is a wiring fault
  for _ in range(22):
    car.step(REST_DBC, 1.0)
  for i in range(1, 120):
    car.step(REST_DBC + i, 100.0)
  assert status(saved)["message"] == capture_module.ONSET_BELOW_REST and saved.get("NAPPedalCalibDone") is None


def test_a_repeated_failure_is_published_again(tmp_path):
  """Review N6: the screen removes the old status before arming; the same failure must be written again."""
  saved = Params(str(tmp_path))
  with open(saved.get_param_path("NAPPedalCanBus"), "wb") as f:
    f.write(b"x")
  car = Car(saved)
  for _ in range(2):
    saved.remove(capture_module.STATUS)
    saved.put_bool(capture_module.ARMED, True, block=True)
    for _ in range(capture_module.ARM_POLL_BATCHES):
      car.step(REST_DBC, 0.0)
    assert status(saved)["message"] == capture_module.BAD_BUS


def test_a_failed_clear_after_a_failed_save_says_so(tmp_path):
  """Review U3: the values were not saved and Done could not be cleared either."""
  saved = Params(str(tmp_path))
  car = Car(saved)
  car.arm()
  car.rest()
  real_put = saved.put
  def put(key, dat, block=False):
    if key == "NAPPedalCalibZero":
      return None   # the save silently fails
    if key == "NAPPedalCalibDone" and dat is False and saved.get_bool("NAPPedalCalibDone"):
      return None   # and so does the clear
    return real_put(key, dat, block)
  saved.put = put
  car.press()
  # Review pass 5b N4: Done is never set over a value that did not save, so nothing is left to clear.
  assert status(saved)["message"] == capture_module.NOT_SAVED and not saved.get_bool("NAPPedalCalibDone")


def test_an_unreadable_donor_type_is_repaired_by_turning_the_radar_off(tmp_path):
  """Review N5."""
  from openpilot.starpilot.car.tesla.radar_settings import DONOR_KEY
  saved = Params(str(tmp_path))
  feature = owner(saved, device_cp())
  assert ask(feature, "preap_radar:mode", "On")
  with open(saved.get_param_path(DONOR_KEY), "wb") as f:
    f.write(b"3")
  assert not read_radar_settings(saved).valid
  assert rows(feature)["preap_radar:mode"].repair_value == "Off"
  assert ask(feature, "preap_radar:mode", "Off")
  assert ask(feature, "preap_radar:mode", "On")
  settings = read_radar_settings(saved)
  assert settings.valid and settings.enabled and settings.donor_type == 0





# ---------------------------------------------------------------- 2026-12-08: any press speed, lag-allowed zero
def test_the_logged_quick_press_saves_a_zero_below_bogpilots(tmp_path):
  """The owner's quick press (route 00000003, t = 48.0 s): BogPilot's reading at the onset frame was 8.43, while gentle
  presses on this car register at 2.3-3.4. The port saves the reading one pedal frame earlier (2.69, floored at rest)."""
  saved = Params(str(tmp_path))
  car = Car(saved)
  car.arm()
  for i in range(capture_module.COAST_FRAMES + 5):
    car.step(0.5 + (0.6 if i % 3 else 0.0), 0.0)   # the logged rest band
  assert status(saved)["stage"] == "coast_ok"
  pedal = [-0.1, 0.7, 1.1, -0.2, 0.8, 0.5, 1.5, 1.6, 1.5, 2.7, 8.4, 14.9, 21.6, 30.6, 39.3, 49.4, 61.2, 71.0, 81.7, 92.1,
           97.0, 98.0, 98.9, 99.5, 98.5, 100.1, 99.8, 99.2, 100.1]
  di = [0.0] * 21 + [0.4, 0.8, 1.2, 2.0, 2.8, 4.0, 5.2, 6.8, 8.4, 10.0, 12.0, 14.0, 16.4, 19.2, 21.6, 24.8, 27.6, 30.8, 34.0,
                     37.2, 40.4, 43.6, 46.4, 49.6, 52.4, 55.2, 57.6, 60.0, 62.0, 64.4, 66.0, 68.0, 69.6, 71.6, 72.8, 74.4]
  pedal_n = 0
  for i, d in enumerate(di + [100.0] * 80):
    frames = [di_frame(d, car.n)]
    if i % 2 == 0:   # 100 Hz DI, 50 Hz pedal, as logged
      pedal_n += 1
      frames.append(pedal_frame(pedal[min(i // 2, len(pedal) - 1)] if i < len(di) else 103.0, 2, pedal_n))
    car.step(None, None, frames=frames)
  assert status(saved)["stage"] == "saved", status(saved)
  zero = saved.get("NAPPedalCalibZero")
  assert zero <= 2.7 + 1e-3 and zero < 8.43   # never above BogPilot's 8.43; the earlier frame's reading here


@pytest.mark.parametrize("seconds_to_floor", (0.2, 0.5, 1.0, 3.0))
def test_any_press_speed_is_accepted_and_the_zero_is_never_above_bogpilots(tmp_path, seconds_to_floor):
  saved = Params(str(tmp_path))
  car = Car(saved)
  car.arm()
  car.rest()
  steps = int(seconds_to_floor * 100)
  readings = []
  for i in range(1, steps + 1):
    dbc = REST_DBC + 105.0 * i / steps
    car.step(dbc, max(0.0, min(100.0, dbc - 6.9)))
    readings.append((dbc, max(0.0, min(100.0, dbc - 6.9))))
  for _ in range(30):
    car.step(REST_DBC + 105.0, 100.0)
  assert status(saved)["stage"] == "saved", status(saved)
  bogpilot = next(capture_module.pedal_reading(pedal_frame(d)[1]) for d, g in readings
                  if capture_module.di_gas(di_frame(g)[1]) >= capture_module.PRESS_DI_ONSET)
  assert saved.get("NAPPedalCalibZero") <= bogpilot + 1e-6


def test_the_zero_is_never_lowered_below_the_rest_floor():
  rest = capture_module.rest_stats([1.0, 1.2] * 100)
  floor = rest["p99"] + capture_module.NOISE_FLOOR_MARGIN
  zero, factor, reason = capture_module.compute(rest, 4.0, 104.0, before=0.3)
  assert reason == "" and zero == floor and factor == pytest.approx(100.0 / (104.0 - floor))
  assert capture_module.compute(rest, 4.0, 104.0, before=3.0)[0] == 3.0
  assert capture_module.compute(rest, 4.0, 104.0, before=6.0)[0] == 4.0   # never raised
  assert capture_module.compute(rest, 4.0, 104.0)[0] == 4.0               # BogPilot's zero without a reading before


def test_a_floor_press_that_peaks_below_99_6_percent_saves(tmp_path):
  """Route 00000006: held at the floor (pedal ~103), DI peaked at 96.0 %: saved."""
  saved = Params(str(tmp_path))
  car = Car(saved)
  car.arm()
  car.rest()
  for i in range(1, 101):
    dbc = REST_DBC + 97.0 * i / 100
    car.step(dbc, min(96.0, max(0.0, dbc - 6.9)))
  for _ in range(60):
    car.step(REST_DBC + 97.0, 96.0)
  assert status(saved)["stage"] == "saved", status(saved)
  zero, factor = saved.get("NAPPedalCalibZero"), saved.get("NAPPedalCalibFactor")
  # full = the reading at the first DI >= 95 % frame (101.9 here, 1 % per unit from 6.9), as BogPilot reads it at 99.6 %
  full = next(capture_module.pedal_reading(pedal_frame(REST_DBC + 97.0 * i / 100)[1]) for i in range(1, 101)
              if capture_module.di_gas(di_frame(min(96.0, REST_DBC + 97.0 * i / 100 - 6.9))[1]) >= capture_module.PRESS_DI_FULL)
  assert factor == pytest.approx(100.0 / (full - zero), rel=1e-5)


def test_a_lower_full_reading_gives_a_larger_factor():
  rest = capture_module.rest_stats([1.0, 1.2] * 100)
  assert capture_module.compute(rest, 3.0, 100.0)[1] > capture_module.compute(rest, 3.0, 104.0)[1]


def test_a_bad_pedal_frame_drops_the_earlier_reading_and_falls_back_to_bogpilots_zero(tmp_path):
  """Review 6 U1: after a bad 0x552 frame there is no earlier reading; the onset frame's own reading is used."""
  saved = Params(str(tmp_path))
  car = Car(saved)
  car.arm()
  car.rest()
  car.step(None, None, frames=[pedal_frame(REST_DBC, good=False), di_frame(0.0, car.n)])   # clears the earlier reading
  car.step(REST_DBC + 1.0, 0.0)                                                           # re-seeds the counter only
  car.step(REST_DBC + 1.5, 0.4)                                                           # onset: no earlier reading
  assert car.capture.onset == car.capture.onset_before
  for i in range(1, 110):
    car.step(REST_DBC + 1.5 + i, min(100.0, 0.4 + i))
  assert status(saved)["stage"] == "saved"



# ---------------------------------------------------------------- 2026-12-08: one pedal status, NAP-style sub-pages
def page(feature, name):
  return feature.snapshot(name, parked=True, system_long=False, lateral_context=False, metric=True)


def test_main_page_has_one_pedal_status_and_one_pedal_interceptor_row(tmp_path):
  feature = owner(Params(str(tmp_path)), device_cp())
  main = [row for row in page(feature, "vehicle").rows if row.key in feature_module.KEYS | {
    "preap:status", "preap_pedal:status", "preap_pedal:calibrate"} or row.page in feature_module.PAGES]
  assert [(row.key, row.label) for row in main] == [
    ("preap:status", "Pre-AP status"), ("preap_pedal:status", "Comma Pedal"), ("NAPPedalEnabled", "Pedal Interceptor"),
    ("preap_pedal:calibrate", "Calibrate Pedal"), ("NAPNoPedalACCEnabled", "Pedal-less Adaptive Cruise"),  # pedal off: shown
    ("", "Pedal setup"), ("", "Bosch Radar")]
  every = [row for name in feature_module.PAGES for row in page(feature, name).rows]
  assert sum(row.label == "Pedal Interceptor" for row in every) == 1
  assert sum(row.key == "preap_pedal:status" for row in every) == 1
  assert not any(row.label in ("Pedal interceptor", "Last startup", "Pedal calibration") for row in every)
  links = {row.label: row for row in main if row.page}
  assert links["Pedal setup"].page == "vehicle/pedal" and links["Pedal setup"].value == "Bus 2"
  assert links["Bosch Radar"].page == "vehicle/radar" and links["Bosch Radar"].value == "Off"


def test_sub_pages_list_their_rows_and_return_to_vehicle_settings(tmp_path):
  from openpilot.starpilot.ui.feature_settings_state import feature_parent_page, feature_parent_title
  feature = owner(Params(str(tmp_path)), device_cp())
  pedal = page(feature, "vehicle/pedal")
  assert pedal.title == "Pedal setup"
  assert [row.label for row in pedal.rows] == ["Pedal CAN bus", "Adaptive acceleration", "Saved calibration"]
  radar = page(feature, "vehicle/radar")
  assert radar.title == "Bosch Radar" and [row.label for row in radar.rows] == ["Bosch Radar"]   # radar off: setup hidden
  for name in ("vehicle/pedal", "vehicle/radar"):
    assert feature_parent_page(name) == "vehicle" and feature_parent_title(name) == "Vehicle Settings"
  assert ask(feature, "preap_radar:mode", "On")
  assert [row.label for row in page(feature, "vehicle/radar").rows] == [
    "Bosch Radar", "Live Radar", "Radar Donor Type", "Radar Donor EPAS Type", "Radar Donor VIN", "Read Radar VIN",
    "Radar lateral offset",
    "Radar mounted upside down", "Ignore Radar Hardware Fault"]


def test_an_invalid_radar_setup_value_stays_visible_for_repair_while_the_radar_is_off(tmp_path):
  saved = Params(str(tmp_path))
  with open(saved.get_param_path("NAPRadarUpsideDown"), "wb") as f:
    f.write(b"7")
  feature = owner(saved, device_cp())
  labels = [row.label for row in page(feature, "vehicle/radar").rows]
  assert "Radar mounted upside down" in labels and "Radar Donor Type" not in labels
  assert ask(feature, "NAPRadarUpsideDown", "Off")


def test_every_former_write_still_works_from_its_new_page(tmp_path):
  saved = Params(str(tmp_path))
  for key, value in (("NAPPedalCalibDone", True), ("NAPPedalCalibFactor", 1.0095), ("NAPPedalCalibZero", 6.0956)):
    saved.put(key, value, block=True)
  feature = owner(saved, device_cp())

  def tap(name, key, value):
    row = next(row for row in page(feature, name).rows if row.key == key)
    return feature.apply(FeatureSettingsRequest(row.key, row.source, value, confirmation=True, vehicle_fingerprint=row.vehicle_fingerprint,
                                                capability=row.capability, dependencies=row.dependencies))

  assert tap("vehicle", "NAPPedalEnabled", "On") and saved.get_bool("NAPPedalEnabled")
  assert tap("vehicle/pedal", "NAPPedalCanBus", "Bus 0") and saved.get("NAPPedalCanBus") == 0
  assert tap("vehicle/pedal", "NAPAdaptiveAccel", "Off") and not saved.get_bool("NAPAdaptiveAccel")
  assert tap("vehicle/radar", "preap_radar:mode", "On") and read_radar_settings(saved).enabled
  assert tap("vehicle/radar", "TeslaPreAPRadarDonorType", "Model S facelift") and read_radar_settings(saved).donor_type == 1
  assert tap("vehicle/radar", "preap_radar:offset", "0.25") and read_radar_settings(saved).offset == 0.25
  assert tap("vehicle/radar", "NAPRadarUpsideDown", "On") and saved.get_bool("NAPRadarUpsideDown")
  assert tap("vehicle/pedal", "preap_pedal:calibration", "Not set")
  assert not saved.get_bool("NAPPedalCalibDone") and not saved.get_bool("NAPPedalEnabled")


@pytest.mark.parametrize("state, value, reason", (
  ("armed", "Calibrating", "The guided calibration is running."),
  ("detected_calibrated", "Detected on bus 2 · Calibrated", "Factor 1.0095 / zero 6.0956"),
  ("detected_out_of_range", "Detected on bus 2 · Recalibrate: scale out of range", None),
  ("detected_failed", "Detected on bus 2 · Needs calibration (last try failed)", None),
  ("detected", "Detected on bus 2 · Needs calibration", None),
  ("off_calibrated", "Not detected · Calibrated", "Factor 1.0095 / zero 6.0956 · Last seen on bus 2"),
  ("off_out_of_range", "Not detected · Recalibrate: scale out of range", "Last seen on bus 2"),
  ("off", "Not detected · Not calibrated", "Last seen on bus 2"),
))
def test_merged_pedal_status_strings(tmp_path, state, value, reason):
  saved = Params(str(tmp_path))
  saved.put(pedal_presence.SEEN_LAST, {"bus": 2, "version": 1}, block=True)
  if "calibrated" in state:
    for key, v in (("NAPPedalCalibDone", True), ("NAPPedalCalibFactor", 1.0095), ("NAPPedalCalibZero", 6.0956)):
      saved.put(key, v, block=True)
  if "out_of_range" in state:
    for key, v in (("NAPPedalCalibDone", True), ("NAPPedalCalibFactor", 5.0), ("NAPPedalCalibZero", 6.0)):
      saved.put(key, v, block=True)
  if state == "detected_failed":
    saved.put(capture_module.STATUS, {"version": 1, "stage": "failed", "message": "x"}, block=True)
  if state == "armed":
    saved.put_bool(capture_module.ARMED, True, block=True)
  feature = owner(saved, device_cp())
  detected = state.startswith("detected")
  feature.preap_radar.started = lambda: detected
  if detected:
    saved.put(pedal_presence.SEEN_NOW, 2, block=True)
  row = rows(feature)["preap_pedal:status"]
  assert row.value == value
  if reason is not None:
    assert row.reason == reason
