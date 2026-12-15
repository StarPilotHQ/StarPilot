"""Host radar config settings, the bit-16 word rule, the private donor VIN file, the startup runtime and Read Radar VIN.

The VINs are synthetic: each contains I, O and Q, which no real VIN may contain.
"""
from dataclasses import replace
import hashlib
import os
import stat
from types import SimpleNamespace

import pytest

from openpilot.cereal import messaging

from opendbc.car import structs
from opendbc.car.can_definitions import CanData as CanFrame
from opendbc.car.tesla.preap.radar_donor import Link
from opendbc.car.tesla.preap.radar_donor_vin import RADAR_UDS_BUS, RADAR_UDS_RX, RADAR_UDS_TX
from opendbc.car.tesla.tests.test_preap_radar import radar_params
from openpilot.common.params import Params
from openpilot.starpilot.car.tesla import radar_donor_vin_store as store
from openpilot.starpilot.car.tesla import radar_donor_runtime as runtime
from openpilot.starpilot.car.tesla.radar_settings import (DOCUMENT_KEY, DONOR_KEY, EPAS_KEY, IGNORE_HW_FAIL_KEY, READ_VIN_KEY,
                                                         RadarSettings, encode, host_radar_config, radar_word, read_radar_settings)
from openpilot.starpilot.car.tesla.radar_vin_read import STATUS_KEY, RadarVinReadRunner

DONOR = "TESTQQQ4OIQ000001"
OTHER = "TESTQQQ1OIQ000002"


@pytest.fixture
def vin_path(tmp_path, monkeypatch):
  path = tmp_path / "private" / "tesla" / "radar_donor_vin"
  monkeypatch.setattr(store, "donor_vin_path", lambda: path)
  return path


class SyncParams(Params):
  """card writes without blocking; the tests read back at once."""
  def put(self, key, dat, block=True):
    super().put(key, dat, block=True)

  def put_bool(self, key, val, block=True):
    super().put_bool(key, val, block=True)


@pytest.fixture
def params(tmp_path, vin_path):
  params = SyncParams(str(tmp_path / "params"))
  with open(params.get_param_path(DOCUMENT_KEY), "wb") as f:
    f.write(encode("front", 0.0))
  return params


def put(params, key, raw):
  with open(params.get_param_path(key), "wb") as f:
    f.write(raw)


class TestSettingsAndWord:
  def test_defaults_keep_the_plain_words(self, params):
    settings = read_radar_settings(params)
    assert settings.valid and settings.enabled and not host_radar_config(settings)
    assert (settings.donor_type, settings.epas_type, settings.donor_vin, settings.ignore_hw_fail) == (0, 0, "", False)
    assert radar_word(settings) == 2
    put(params, DONOR_KEY, b"1")
    assert radar_word(read_radar_settings(params)) == 6

  @pytest.mark.parametrize("key,raw", [(DONOR_KEY, b"2"), (EPAS_KEY, b"1"), (EPAS_KEY, b"4"), (READ_VIN_KEY, b"1")])
  def test_only_what_the_plain_words_cannot_say_sets_bit_8(self, params, key, raw):
    put(params, key, raw)
    settings = read_radar_settings(params)
    assert settings.valid and host_radar_config(settings) and radar_word(settings) == 18

  def test_donor_vin_sets_bit_8(self, params):
    store.write_donor_vin(DONOR)
    settings = read_radar_settings(params)
    assert settings.valid and settings.donor_vin == DONOR and radar_word(settings) == 18

  def test_ignore_hw_fail_changes_no_word(self, params):
    put(params, IGNORE_HW_FAIL_KEY, b"1")
    settings = read_radar_settings(params)
    assert settings.ignore_hw_fail and radar_word(settings) == 2

  @pytest.mark.parametrize("key,raw", [(DONOR_KEY, b"3"), (EPAS_KEY, b"5"), (EPAS_KEY, b"-1"), (EPAS_KEY, b"01"),
                                       (READ_VIN_KEY, b"2"), (IGNORE_HW_FAIL_KEY, b"x")])
  def test_invalid_values_invalidate_the_radar(self, params, key, raw):
    put(params, key, raw)
    assert not read_radar_settings(params).valid

  def test_unusable_vin_file_invalidates_the_radar(self, params, vin_path):
    store.write_donor_vin(DONOR)
    os.chmod(vin_path, 0o644)
    assert not read_radar_settings(params).valid
    vin_path.write_bytes(DONOR.lower().encode())
    os.chmod(vin_path, 0o600)
    assert not read_radar_settings(params).valid

  def test_radar_off_reads_no_donor_setting(self, params):
    put(params, DOCUMENT_KEY, encode("off", 0.0))
    put(params, EPAS_KEY, b"9")
    settings = read_radar_settings(params)
    assert settings.valid and not settings.enabled

  def test_vin_stays_out_of_repr_and_sources(self, params):
    store.write_donor_vin(DONOR)
    settings = read_radar_settings(params)
    assert DONOR not in repr(settings)
    assert all(DONOR.encode() not in (value or b"") for _, value in settings.sources)


class TestVinStore:
  def test_round_trip_and_private_modes(self, vin_path):
    assert store.read_donor_vin() == ("", True)
    store.write_donor_vin(DONOR)
    assert store.read_donor_vin() == (DONOR, True)
    assert stat.S_IMODE(os.stat(vin_path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(vin_path.parent).st_mode) == 0o700
    store.write_donor_vin(OTHER)
    assert store.read_donor_vin() == (OTHER, True)
    assert not vin_path.with_name(vin_path.name + ".tmp").exists()
    store.write_donor_vin("")
    assert store.read_donor_vin() == ("", True) and not vin_path.exists()

  @pytest.mark.parametrize("vin", [DONOR.lower(), DONOR[:16], DONOR + "1", "TESTQQQ4-OIQ00000", None, 17])
  def test_refuses_anything_but_a_vin(self, vin_path, vin):
    with pytest.raises(ValueError):
      store.write_donor_vin(vin)
    assert not vin_path.exists()

  def test_refuses_links_and_other_files(self, vin_path, tmp_path):
    vin_path.parent.mkdir(parents=True)
    target = tmp_path / "elsewhere"
    target.write_bytes(DONOR.encode())
    os.chmod(target, 0o600)
    vin_path.symlink_to(target)
    assert store.read_donor_vin() == ("", False)
    vin_path.unlink()
    vin_path.mkdir()
    assert store.read_donor_vin() == ("", False)


def card_for(params, word):
  cp = radar_params()
  cp.safetyConfigs[0].safetyParam = word
  sm = FakeSM()
  parked = SimpleNamespace(out=SimpleNamespace(gearShifter=structs.CarState.GearShifter.park))
  return SimpleNamespace(CP=cp, CI=SimpleNamespace(CS=parked), sm=sm, params=params), sm


class FakeSM(dict):
  def __init__(self):
    super().__init__()
    self.seen = {"pandaStates": True}
    self.valid = {"pandaStates": True}
    self.alive = {"pandaStates": True}
    self.logMonoTime = {"pandaStates": 1}
    self._engaged = False
    self.panda(18)

  def panda(self, param, uptime=10, controls_allowed=False, stamp=None):
    # Real capnp readers, as card's SubMaster returns them (enum fields are not ints).
    msg = messaging.new_message('pandaStates', 1)
    state = msg.pandaStates[0]
    state.safetyModel, state.safetyParam, state.uptime = 'teslaPreap', param, uptime
    state.heartbeatLost, state.controlsAllowed = False, controls_allowed
    self["pandaStates"] = msg.as_reader().pandaStates
    cc = messaging.new_message('carControl')
    cc.carControl.enabled, cc.carControl.latActive, cc.carControl.longActive = self._engaged, self._engaged, False
    self["carControl"] = cc.as_reader().carControl
    self.logMonoTime["pandaStates"] = stamp if stamp is not None else self.logMonoTime["pandaStates"] + 1


def settings_with(**changes):
  return replace(RadarSettings(True, False, 0.0, True), **changes)


class TestRuntime:
  @pytest.mark.parametrize("word,settings,installed", [
    (18, settings_with(donor_type=2), True),
    (18, settings_with(epas_type=3), True),
    (18, settings_with(donor_vin=DONOR), True),
    (2, settings_with(), False),
    (6, settings_with(donor_type=1), False),
    (18, settings_with(), False),                       # the word does not match the settings
    (2, settings_with(donor_type=2), False),
    (18, settings_with(donor_type=2, valid=False), False),
    (18, settings_with(donor_type=2, enabled=False), False),
  ])
  def test_installs_only_for_a_matching_bit_8_start(self, params, word, settings, installed):
    card, _ = card_for(params, word)
    assert (runtime.install(card, settings) is not None) == installed
    assert (card.CI.preap_radar_runtime is not None) == installed

  @pytest.mark.parametrize("gear,panda_word,alive", [("drive", 18, True), ("reverse", 18, True), ("park", 2, True), ("park", 19, True),
                                                    ("park", 18, False)])
  def test_read_waits_until_parked_with_the_expected_panda(self, params, gear, panda_word, alive):
    card, sm = card_for(params, 18)
    runtime.install(card, settings_with(donor_type=2))
    card.CI.CS.out.gearShifter = getattr(structs.CarState.GearShifter, gear)
    params.put_bool(READ_VIN_KEY, True)
    sm.alive["pandaStates"] = alive
    for _ in range(30):
      sm.panda(panda_word)
      assert not [f for f in runtime.extend(card.CI, []) if f[0] == RADAR_UDS_TX]
    assert params.get(STATUS_KEY) == "wait_park" and params.get_bool(READ_VIN_KEY)
    card.CI.CS.out.gearShifter = structs.CarState.GearShifter.park
    sm.alive["pandaStates"] = True
    sent = []
    for _ in range(30):
      sm.panda(18)
      sent += [f for f in runtime.extend(card.CI, []) if f[0] == RADAR_UDS_TX]
    assert sent and params.get(STATUS_KEY) == "reading"

  def test_streams_records_then_stops_when_the_gateway_opens(self, params):
    settings = settings_with(donor_type=2, donor_vin=DONOR)
    card, sm = card_for(params, 18)
    runtime.install(card, settings)
    sent = []
    for _ in range(40):
      sm.panda(18)
      runtime.observe(card.CI, [])
      sent += [f for f in runtime.extend(card.CI, []) if f[0] == 0x560]
    assert [f[1][0] for f in sent] == [0, 1, 2, 0]
    assert sent[0][1][2] == 1 | (2 << 1)
    runtime.observe(card.CI, [(0, [(0x2A9, bytes(8), 129)])])
    runtime.extend(card.CI, [])
    assert card.CI.preap_radar_runtime.stream.state == Link.OPEN
    assert all(runtime.extend(card.CI, ["keep"]) == ["keep"] for _ in range(20))

  def test_never_streams_while_engaged(self, params):
    settings = settings_with(epas_type=1)
    card, sm = card_for(params, 18)
    runtime.install(card, settings)
    sm._engaged = True
    sm.panda(18)
    assert all(runtime.extend(card.CI, []) == [] for _ in range(50))
    sm._engaged = False
    sm.panda(18, controls_allowed=True)
    assert all(runtime.extend(card.CI, []) == [] for _ in range(50))

  def test_an_internal_error_ends_the_runtime_without_raising(self, params):
    settings = settings_with(epas_type=1)
    card, sm = card_for(params, 18)
    runtime.install(card, settings)
    del sm["carControl"]
    assert runtime.extend(card.CI, ["keep"]) == ["keep"]
    assert card.CI.preap_radar_runtime is None
    assert params.get(STATUS_KEY) == "error"


def reply(sent, vin):
  """What the radar answers to one of our frames (None: no answer)."""
  dat = sent.dat
  if dat[0] == 0x30:  # flow control: the rest of F190
    rest = (b"\x62\xf1\x90" + vin.encode())[6:]
    return [(RADAR_UDS_RX, bytes([0x20 | (i + 1)]) + rest[i * 7:i * 7 + 7].ljust(7, b"\x00"), RADAR_UDS_BUS)
            for i in range((len(rest) + 6) // 7)]
  if dat[1] == 0x22:
    payload = b"\x62\xf1\x90" + vin.encode()
    return [(RADAR_UDS_RX, bytes([0x10, len(payload)]) + payload[:6], RADAR_UDS_BUS)]
  answer = {0x3E: b"\x7e\x00", 0x10: bytes([0x50, dat[2]])}.get(dat[1]) if not dat[2] & 0x80 else None
  return [(RADAR_UDS_RX, (bytes([len(answer)]) + answer).ljust(8, b"\x00"), RADAR_UDS_BUS)] if answer else []


def drive(runner, vin=DONOR, answer=True, engaged_at=None, now=0.0, steps=400, unready_at=None, ready_from=0):
  sent, incoming = [], []
  for step in range(steps):
    ready = step >= ready_from and (unready_at is None or step < unready_at)
    out = runner.update(incoming, now, engaged_at is not None and step >= engaged_at, ready)
    sent += out
    incoming = [frame for f in out for frame in reply(f, vin)] if answer else []
    now += 0.01
    if runner.reader is None and step > 0:
      break
  return sent


class TestReadVin:
  def runner(self, params):
    stored = []
    return RadarVinReadRunner(params, stored.append), stored

  def test_does_nothing_without_a_request(self, params):
    runner, stored = self.runner(params)
    assert drive(runner, steps=50) == [] and not stored and params.get(STATUS_KEY) is None

  def test_reads_stores_and_clears_the_request(self, params):
    runner, stored = self.runner(params)
    params.put_bool(READ_VIN_KEY, True)
    sent = drive(runner)
    assert stored == [DONOR]
    assert any(f.dat[:4] == b"\x03\x22\xf1\x90" for f in sent)
    assert all(f.address == RADAR_UDS_TX and f.src == RADAR_UDS_BUS for f in sent)
    assert params.get(STATUS_KEY) == "saved" and not params.get_bool(READ_VIN_KEY)
    # One read per request: nothing more is sent afterwards.
    assert drive(runner, steps=50) == [] and stored == [DONOR]

  def test_refused_while_engaged(self, params):
    runner, stored = self.runner(params)
    params.put_bool(READ_VIN_KEY, True)
    assert drive(runner, engaged_at=0, steps=20) == []
    assert params.get(STATUS_KEY) == "engaged" and not params.get_bool(READ_VIN_KEY) and not stored

  def test_engaging_stops_the_read_at_once(self, params):
    runner, stored = self.runner(params)
    params.put_bool(READ_VIN_KEY, True)
    sent = drive(runner, engaged_at=3, steps=50)
    assert len(sent) <= 3 and runner.reader is None and not stored
    assert params.get(STATUS_KEY) == "stopped" and not params.get_bool(READ_VIN_KEY)

  def test_waits_for_park_and_the_panda_then_reads(self, params):
    runner, stored = self.runner(params)
    params.put_bool(READ_VIN_KEY, True)
    for step in range(30):
      assert runner.update([], step * 0.01, False, False) == []
    assert runner.reader is None and not stored
    assert params.get(STATUS_KEY) == "wait_park" and params.get_bool(READ_VIN_KEY)
    drive(runner)
    assert stored == [DONOR] and params.get(STATUS_KEY) == "saved"

  def test_engaging_while_waiting_for_park_cancels_the_request(self, params):
    runner, stored = self.runner(params)
    params.put_bool(READ_VIN_KEY, True)
    assert runner.update([], 0.0, False, False) == []
    assert params.get(STATUS_KEY) == "wait_park"
    for step in range(1, 20):
      assert runner.update([], step * 0.01, True, False) == []
    assert params.get(STATUS_KEY) == "engaged" and not params.get_bool(READ_VIN_KEY) and not stored

  def test_leaving_park_stops_the_read_at_once(self, params):
    runner, stored = self.runner(params)
    params.put_bool(READ_VIN_KEY, True)
    sent = drive(runner, unready_at=3, steps=50)
    assert len(sent) <= 3 and runner.reader is None and not stored
    assert params.get(STATUS_KEY) == "stopped" and not params.get_bool(READ_VIN_KEY)

  def test_a_silent_radar_times_out(self, params):
    runner, stored = self.runner(params)
    params.put_bool(READ_VIN_KEY, True)
    runner.update([], 0.0, False, True)
    for step in range(1, 40):
      runner.update([], float(step), False, True)
    assert params.get(STATUS_KEY) == "timeout" and not stored and not params.get_bool(READ_VIN_KEY)

  def test_backstop_ends_any_read(self, params, monkeypatch):
    runner, stored = self.runner(params)
    params.put_bool(READ_VIN_KEY, True)
    runner.update([], 0.0, False, True)
    assert runner.reader is not None
    def reject_unexpected_update(*_):
      raise AssertionError("updated past the backstop")

    monkeypatch.setattr(runner.reader, "update", reject_unexpected_update)
    assert runner.update([], 31.0, False, True) == []
    assert params.get(STATUS_KEY) == "timeout" and runner.reader is None and not stored

  def test_a_short_vin_fails_without_storing(self, params):
    runner, stored = self.runner(params)
    params.put_bool(READ_VIN_KEY, True)
    drive(runner, vin=DONOR[:12])
    assert params.get(STATUS_KEY) == "failed" and not stored

  def test_a_store_error_ends_with_the_error_status(self, params):
    def broken(_vin):
      raise OSError("disk")
    runner = RadarVinReadRunner(params, broken)
    params.put_bool(READ_VIN_KEY, True)
    with pytest.raises(OSError):
      drive(runner)
    runner.fail_safe()
    assert params.get(STATUS_KEY) == "error" and runner.reader is None

  def test_status_never_holds_the_vin(self, params):
    runner, _ = self.runner(params)
    params.put_bool(READ_VIN_KEY, True)
    seen = set()
    for step in range(400):
      runner.update([], step * 0.01, False, True)
      seen.add(params.get(STATUS_KEY))
    assert seen <= {None, "reading", "timeout"}


def test_startup_context_carries_ignore_hw_fail(params):
  from openpilot.starpilot.car.tesla.radar_context import install_startup_context
  from opendbc.car.tesla.radar_interface import RadarInterface
  for word, settings in ((2, settings_with(ignore_hw_fail=True)), (18, settings_with(donor_type=2, ignore_hw_fail=True))):
    cp = radar_params()
    cp.safetyConfigs[0].safetyParam = word
    raw = cp.to_bytes()
    with structs.CarParams.from_bytes(raw) as published:
      ri = RadarInterface(published)
      context = install_startup_context(ri, published, raw, settings)
    assert context.ignore_hw_fail and context.safety_param == word and ri.preap.ignore_hw_fail
    assert context.car_params_sha256 == hashlib.sha256(raw).digest()


def test_no_log_line_carries_the_vin(params, vin_path):
  import logging
  from openpilot.common.swaglog import cloudlog
  records = []

  class Capture(logging.Handler):
    def emit(self, record):
      records.append(record.getMessage())

  handler = Capture(level=logging.DEBUG)
  cloudlog.addHandler(handler)
  try:
    store.write_donor_vin(DONOR)
    settings = read_radar_settings(params)
    card, sm = card_for(params, 18)
    runtime.install(card, settings)
    params.put_bool(READ_VIN_KEY, True)
    incoming = []
    for _ in range(300):
      sm.panda(18)
      runtime.observe(card.CI, [(0, incoming)])
      out = runtime.extend(card.CI, [])
      incoming = [frame for f in out if f[0] == RADAR_UDS_TX for frame in reply(CanFrame(*f), DONOR)]
    assert params.get(STATUS_KEY) == "saved"
    del sm["carControl"]
    runtime.extend(card.CI, [])     # an internal error: logged by type only
    runtime.install(SimpleNamespace(CP=None, CI=SimpleNamespace(), sm=sm, params=params), settings)
  finally:
    cloudlog.removeHandler(handler)
  assert records, "the error paths above do log"
  assert not any(DONOR in text or DONOR[:10] in text for text in records)
  for name in os.listdir(params.get_param_path("")):
    assert DONOR.encode() not in open(params.get_param_path(name), "rb").read(), name
