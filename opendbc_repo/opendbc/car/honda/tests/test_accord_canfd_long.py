"""Accord 11G (Bosch CAN FD) openpilot longitudinal: profile, startup and the deferred radar handover."""
import math
import time

import numpy as np
import pytest

from opendbc.can import CANPacker, CANParser
from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.can_definitions import CanData
from opendbc.car.honda import lane_path
from opendbc.car.honda.canfd_longitudinal import (BRAKE_FAULT_WINDOW_FRAMES, CANFD_DTC_ADDRS, HANDOVER_TIMEOUT_FRAMES, RELAY_TIMEOUT_FRAMES, HandoverFault,
                                                  CanfdBoschLongitudinal, CanfdDashContent, CanfdRadarTracker,
                                                  RADAR_COM_CONT_DISABLE, RADAR_DIAG_ADDR, RADAR_EXT_DIAG_SESSION, get_wind_brake_mps2,
                                                  qualified)
from opendbc.car.honda.hud_objects import LAT_SCALE, HudObjectAuthor, ModelLead
from opendbc.car.honda.interface import CarInterface
from opendbc.car.honda.values import CAR, DBC, CarControllerParams, HondaFlags
from opendbc.car.read_dtcs import log_dtcs, parse_dtcs

LongCtrlState = structs.CarControl.Actuators.LongControlState

LOOK_ALIKES = (0x310, 0x6CD5558, 0x6CD5559, 0xF31AA52, 0xF31AA5C, 0x1A45AA4E)
TESTER_PRESENT = b'\x02\x3E\x80\x00\x00\x00\x00\x00'


def final_cp(alpha=True, release=False, alternate_brake=False):
  fingerprint = gen_empty_fingerprint()
  fingerprint[0][0x1A3] = 8
  if alternate_brake:
    fingerprint[0][0x1BE] = 3
  return CarInterface.get_params(CAR.HONDA_ACCORD_11G, fingerprint, [], alpha, release, False)


@pytest.mark.parametrize("alternate_brake", (False, True))
def test_long_profile_word_and_qualification(alternate_brake):
  cp = final_cp(alternate_brake=alternate_brake)
  assert cp.openpilotLongitudinalControl and not cp.pcmCruise
  assert cp.safetyConfigs[0].safetyParam == (83 if alternate_brake else 82)
  assert qualified(cp)
  for word in (16, 18, 80, 81, 114, 82 | 32, 82 | 4):
    cp.safetyConfigs[0].safetyParam = word
    assert not qualified(cp)


@pytest.mark.parametrize("alpha,release", ((False, False), (False, True), (True, True)))
def test_no_long_without_alpha_or_on_release(alpha, release):
  cp = final_cp(alpha, release)
  assert not cp.openpilotLongitudinalControl and cp.pcmCruise
  assert not qualified(cp)
  ci = CarInterface(cp)
  assert ci.CS.canfd_radar is None and ci.CC.canfd_radar is None


def test_other_canfd_hondas_stay_without_alpha_long():
  cp = CarInterface.get_params(CAR.HONDA_PILOT_4G, gen_empty_fingerprint(), [], True, False, False)
  assert not cp.alphaLongitudinalAvailable and not cp.openpilotLongitudinalControl


class DiagBus:
  """Answers UDS single frames per physical address, and records everything openpilot sends."""

  def __init__(self, answers):
    self.answers = answers
    self.sent = []
    self.pending = []

  def send(self, msgs):
    for msg in msgs:
      self.sent.append((msg.address, bytes(msg.dat), msg.src))
      if bytes(msg.dat[1:3]) == b'\x19\x02' and msg.address in self.answers:
        rx_addr = 0x18DAF100 | ((msg.address >> 8) & 0xFF)
        self.pending += [CanData(rx_addr, dat, msg.src) for dat in self.answers[msg.address]]

  def recv(self, wait_for_one=False):
    out, self.pending = self.pending, []
    return [out] if out else []


def test_init_reads_dtcs_and_never_clears_or_silences():
  # radar: one stored code, camera: none, brake module: no answer
  bus = DiagBus({RADAR_DIAG_ADDR: [b'\x07\x59\x02\xff\xc1\x29\x00\x2f'], 0x18DAB5F1: [b'\x03\x59\x02\xff' + b'\x00' * 4]})
  assert log_dtcs(bus.recv, bus.send, 0, CANFD_DTC_ADDRS, timeout=0.02) == {RADAR_DIAG_ADDR: [("U0129-00", 0x2F)], 0x18DAB5F1: []}

  bus.sent.clear()
  start = time.monotonic()
  CarInterface.init(final_cp(), bus.recv, bus.send)
  assert time.monotonic() - start < 1.5
  assert {(addr, src) for addr, _, src in bus.sent} == {(addr, 0) for addr in CANFD_DTC_ADDRS}
  # nothing but the read request: no session change, no 0x14 clear, no 0x28 communication control, no broadcast
  assert {dat for _, dat, _ in bus.sent} == {b'\x03\x19\x02\xff\x00\x00\x00\x00'}


def test_a_failed_dtc_read_never_stops_startup():
  def broken(*args, **kwargs):
    raise RuntimeError("no CAN")
  assert log_dtcs(broken, lambda msgs: None, 0, CANFD_DTC_ADDRS) == {}
  silent = DiagBus({})
  start = time.monotonic()
  CarInterface.init(final_cp(), silent.recv, silent.send)
  assert time.monotonic() - start < 1.5


def test_dtc_records():
  assert parse_dtcs(b'\xff') == []
  assert parse_dtcs(b'\xff\x51\x00\x11\x08\x92\x34\x56\x40') == [("C1100-11", 0x08), ("B1234-56", 0x40)]
  assert parse_dtcs(b'\xff\xc1\x00\x00\x2f\x00\x00\x00\x00\x00') == [("U0100-00", 0x2F)]  # zero padding


class Car:
  """CarInterface fed with a stock-radar / camera / relay timeline."""

  def __init__(self, cp=None):
    self.ci = CarInterface(cp if cp is not None else final_cp())
    self.brake_fault = False
    self.packer = CANPacker(DBC[CAR.HONDA_ACCORD_11G][Bus.pt])
    self.frame = 0
    self.stock_radar = True
    self.camera_steering = True
    self.counter = 0
    self.out = None

  def step(self, enabled=False, accel=0.0, long_state=LongCtrlState.off):
    now = 1_000_000_000 + self.frame * 10_000_000
    msgs = []
    pk = self.packer.make_can_msg
    msgs.append(pk("SCM_FEEDBACK", 0, {"MAIN_ON": 1}))
    if self.camera_steering:
      msgs.append(pk("STEERING_CONTROL", 0, {"COUNTER": self.frame % 4}))
    if self.stock_radar and self.frame % 2 == 0:
      msgs.append(pk("ACC_CONTROL", 0, {"COUNTER": (self.frame // 2) % 4}))
    if self.frame % 2 == 0:
      msgs.append(pk("HYBRID_BRAKE_ERROR", 0, {"BRAKE_ERROR_1": int(self.brake_fault)}))
      msgs.append(pk("STANDSTILL", 0, {"BRAKE_ERROR_1": int(self.brake_fault)}))
      msgs.append(pk("BRAKE_MODULE", 0, {"CRUISE_FAULT": int(self.brake_fault)}))
    # the radar's tick references keep running while its data messages are disabled
    if self.frame % 20 == 0:
      self.counter = (self.counter + 1) % 4
      msgs.append(pk("RADAR_REFERENCE", 0, {"COUNTER": self.counter}))
    if self.frame % 100 == 0:
      msgs.append(pk("RADAR_SUPP_TICK_REFERENCE", 1, {}))
    if self.frame % 10 == 0:
      msgs.append(pk("RADAR_HUD_TICK_REFERENCE", 1, {}))
    if self.frame % 2 == 0:
      msgs.append(pk("RADAR_50HZ_TICK_REFERENCE", 1, {}))
    self.out = self.ci.update((now, msgs))
    control = structs.CarControl(enabled=enabled, longActive=enabled)
    control.actuators.accel = accel
    control.actuators.longControlState = long_state
    _, sends = self.ci.apply(control.as_reader(), now)
    self.frame += 1
    return sends


def test_radar_handover_sequence():
  car = Car()
  diag = []
  for _ in range(40):
    # relay closed: nothing silences the radar, and nothing competes with it
    sends = car.step()
    assert not any(addr in (0x1DF, 0x1EF, RADAR_DIAG_ADDR) + LOOK_ALIKES for addr, _, _ in sends)
    # cruise main is on, but nothing would act on openpilot's longitudinal commands yet
    assert not car.out.cruiseState.available and not car.out.accFaulted
  assert not car.ci.CS.canfd_radar.relay_open

  # relay opens: the camera's STEERING_CONTROL disappears from the PT bus
  car.camera_steering = False
  for _ in range(40):
    sends = car.step()
    diag += [(car.frame - 1, dat, bus) for addr, dat, bus in sends if addr == RADAR_DIAG_ADDR]
    assert not any(addr in (0x1DF, 0x1EF) + LOOK_ALIKES for addr, _, _ in sends)
    assert not car.out.cruiseState.available and not car.out.accFaulted
  assert car.ci.CS.canfd_radar.relay_open and car.ci.CS.canfd_radar.stock_acc_alive
  assert [dat for _, dat, _ in diag] == [RADAR_EXT_DIAG_SESSION, RADAR_COM_CONT_DISABLE]
  assert all(bus == 0 for _, _, bus in diag)
  assert diag[1][0] - diag[0][0] == 5

  # the radar goes silent: within 4 frames openpilot takes over ACC_CONTROL and the radar's other messages
  car.stock_radar = False
  silent_frame = car.frame
  seen = {}
  pt_parser = CANParser(DBC[CAR.HONDA_ACCORD_11G][Bus.pt], [("RADAR_HUD_CANFD", 0), ("LANE_PATH", 0), ("HUD_OBJECTS", 0),
                                                           ("RADAR_LEAD", 0), ("RADAR_LEAD2", 0),
                                                           ("BOSCH_SUPPLEMENTAL_CANFD", 0)], 0)
  cam_parser = CANParser(DBC[CAR.HONDA_ACCORD_11G][Bus.pt], [("RADAR_HUD_CANFD", 0), ("LANE_PATH", 0), ("HUD_OBJECTS", 0)], 2)
  for _ in range(250):
    now = 1_000_000_000 + car.frame * 10_000_000
    sends = car.step(enabled=True, accel=0.5, long_state=LongCtrlState.pid)
    for addr, dat, bus in sends:
      seen.setdefault((addr, bus), []).append(car.frame - 1)
      if addr == RADAR_DIAG_ADDR:
        assert dat == TESTER_PRESENT and bus == 0
    pt_parser.update((now, [s for s in sends if s[2] == 0]))
    cam_parser.update((now, [s for s in sends if s[2] == 2]))

  assert not car.ci.CS.canfd_radar.stock_acc_alive
  assert car.ci.CS.canfd_radar.handover_complete and not car.ci.CS.canfd_radar.handover_fault
  assert car.out.cruiseState.available and not car.out.accFaulted
  assert min(seen[(0x1DF, 0)]) - silent_frame <= 5
  assert (0x1DF, 2) not in seen
  # every look-alike reaches both the brake module and the camera, packed with valid counters and checksums
  for addr in LOOK_ALIKES:
    assert seen[(addr, 0)] == seen[(addr, 2)], hex(addr)
  for name in ("RADAR_HUD_CANFD", "LANE_PATH", "HUD_OBJECTS", "RADAR_LEAD", "RADAR_LEAD2", "BOSCH_SUPPLEMENTAL_CANFD"):
    assert len(pt_parser.vl_all[name]) > 0 or pt_parser.ts_nanos[name], name
  assert pt_parser.can_valid
  assert cam_parser.can_valid
  # 10 Hz HUD, 50 Hz lane path
  hud = seen[(0x310, 0)]
  assert all(b - a == 10 for a, b in zip(hud, hud[1:], strict=False))
  lane = seen[(0x6CD5558, 0)]
  assert all(b - a == 2 for a, b in zip(lane, lane[1:], strict=False))
  # ACC_HUD on the HUD tick only
  assert seen[(0x30C, 0)] == hud
  # tester present keeps the radar quiet
  tp = seen[(RADAR_DIAG_ADDR, 0)]
  assert all(b - a == 10 for a, b in zip(tp, tp[1:], strict=False))


def test_tracker_without_camera_falls_back_to_relay_open_after_5s():
  tracker = CanfdRadarTracker()

  class Parser:
    def __init__(self, names):
      self.vl = {name: {"COUNTER": 0} for name in names}
      self.vl_all = {name: {"COUNTER": [], "IGNORE": []} for name in names}

  cp = Parser(("RADAR_REFERENCE", "ACC_CONTROL", "STEERING_CONTROL"))
  cp_radar = Parser(("RADAR_SUPP_TICK_REFERENCE", "RADAR_HUD_TICK_REFERENCE", "RADAR_50HZ_TICK_REFERENCE"))
  for _ in range(499):
    tracker.update(cp, cp_radar)
    assert not tracker.relay_open
  tracker.update(cp, cp_radar)
  assert tracker.relay_open


class _CS:
  def __init__(self, v_ego, a_ego=0.0, gas_pressed=False):
    self.out = structs.CarState(vEgo=v_ego, aEgo=a_ego, gasPressed=gas_pressed)


def _cc(accel, state=LongCtrlState.pid, long_active=True):
  cc = structs.CarControl(longActive=long_active)
  cc.actuators.accel = accel
  cc.actuators.longControlState = state
  return cc


def test_longitudinal_never_gasses_on_negative_target_near_stop():
  cp = final_cp()
  lon = CanfdBoschLongitudinal(cp, CarControllerParams(cp))
  lon.observe_orientation([0.0, -0.1, 0.0])  # downhill pitch inflates the hill offset
  lon.gas_alpha = 0.4
  for _ in range(20):
    accel, gas, force, braking = lon.update(_cc(-0.05), _CS(1.0), -0.05)
    assert braking and force < 0.0 and gas == 0.0
    assert accel <= -0.05


def test_longitudinal_gas_ramp_and_limits():
  cp = final_cp()
  params = CarControllerParams(cp)
  lon = CanfdBoschLongitudinal(cp, params)
  gases = [lon.update(_cc(2.0), _CS(10.0), 2.0)[1] for _ in range(5)]
  assert gases[0] <= 60.0
  assert all(b - a <= 60.0 for a, b in zip(gases, gases[1:], strict=False))
  accel = lon.update(_cc(10.0), _CS(10.0), 10.0)[0]
  assert accel == pytest.approx(params.BOSCH_ACCEL_MAX)
  accel = lon.update(_cc(-10.0), _CS(10.0), -10.0)[0]
  assert accel == pytest.approx(params.BOSCH_ACCEL_MIN)


def test_longitudinal_learned_factors_round_trip():
  cp = final_cp()
  lon = CanfdBoschLongitudinal(cp, CarControllerParams(cp))
  lon.set_factors(1.5, 0.7)
  assert (lon.bosch_gas_factor, lon.bosch_wind_factor) == (1.5, 0.7)
  lon.set_factors(float("nan"), 9.0)
  assert (lon.bosch_gas_factor, lon.bosch_wind_factor) == (1.0, 1.0)


def test_longitudinal_requires_the_admitted_profile():
  cp = final_cp(alpha=False)
  with pytest.raises(ValueError):
    CanfdBoschLongitudinal(cp, CarControllerParams(cp))


def test_gas_alpha_restore_rejects_values_the_learner_cannot_produce():
  cp = final_cp()
  lon = CanfdBoschLongitudinal(cp, CarControllerParams(cp))
  lon.set_gas_alpha(0.27)
  assert lon.gas_alpha == 0.27
  for bad in (float("nan"), float("inf"), -0.01, 0.41):
    lon.set_gas_alpha(bad)
    assert lon.gas_alpha == 0.0


class _SavedParams:
  DEFAULTS = {"HondaGasFactorParams": 1.0, "HondaWindFactorParams": 1.0}

  def __init__(self, **values):
    self.values = dict(values)
    self.writes = []

  def get(self, key, return_default=False):
    if key not in self.DEFAULTS:
      raise KeyError(key)  # like the device's prebuilt params library: only upstream's keys exist
    return self.values.get(key, self.DEFAULTS[key] if return_default else None)

  def put(self, key, value):
    if key not in self.DEFAULTS:
      raise KeyError(key)
    self.writes.append((key, value))
    self.values[key] = value


def _saved_alpha(path, value, car="HONDA_ACCORD_11G"):
  import json
  path.write_text(json.dumps({"version": 1, "car": car, "gas_alpha": value}))


def test_gas_alpha_is_loaded_and_saved_with_the_factors(tmp_path):
  import json
  from openpilot.starpilot.car.honda.longitudinal import BoschLearningParams
  cp = final_cp()
  lon = CanfdBoschLongitudinal(cp, CarControllerParams(cp))
  path = tmp_path / "gas_alpha.json"
  _saved_alpha(path, 0.27, str(cp.carFingerprint))
  saved = _SavedParams(HondaGasFactorParams=1.25, HondaWindFactorParams=0.85)
  learning = BoschLearningParams(saved, lon, path)
  assert (lon.bosch_gas_factor, lon.bosch_wind_factor, lon.gas_alpha) == (1.25, 0.85, 0.27)

  # unchanged values are never rewritten, and nothing is written between minutes
  learning.persist(6000)
  lon.gas_alpha = 0.3
  learning.persist(5999)
  assert saved.writes == []
  learning.persist(12000)
  learning.writer.join(5)
  assert saved.writes == [("HondaGasFactorParams", 1.25), ("HondaWindFactorParams", 0.85)]
  assert learning.saved == (1.25, 0.85, 0.3)
  assert json.loads(path.read_text()) == {"version": 1, "car": str(cp.carFingerprint), "gas_alpha": 0.3}


def test_gas_alpha_starts_from_zero_without_a_valid_saved_value(tmp_path):
  from openpilot.starpilot.car.honda.longitudinal import BoschLearningParams
  cp = final_cp()
  path = tmp_path / "gas_alpha.json"
  for content in (None, "broken", '{"version": 1, "car": "HONDA_ACCORD_11G", "gas_alpha": 2.0}',
                  '{"version": 1, "car": "HONDA_CIVIC", "gas_alpha": 0.2}', '{"version": 2, "car": "HONDA_ACCORD_11G", "gas_alpha": 0.2}'):
    if content is None:
      path.unlink(missing_ok=True)
    else:
      path.write_text(content)
    lon = CanfdBoschLongitudinal(cp, CarControllerParams(cp))
    BoschLearningParams(_SavedParams(), lon, path)
    assert lon.gas_alpha == 0.0


def test_learning_never_stops_the_car_process(tmp_path):
  # Device crash, 2026-12-23: the prebuilt params library didn't know the old HondaGasAlphaParams key and card died
  # at startup. Unknown keys and failed saves must only be logged.
  from openpilot.starpilot.car.honda.longitudinal import BoschLearningParams

  class _Broken(_SavedParams):
    def get(self, key, return_default=False):
      raise RuntimeError("unknown key")

    def put(self, key, value):
      raise RuntimeError("unknown key")

  cp = final_cp()
  lon = CanfdBoschLongitudinal(cp, CarControllerParams(cp))
  blocked = tmp_path / "file"
  blocked.write_text("")
  learning = BoschLearningParams(_Broken(), lon, blocked / "gas_alpha.json")  # parent is a file: never writable
  assert (lon.bosch_gas_factor, lon.bosch_wind_factor, lon.gas_alpha) == (1.0, 1.0, 0.0)
  lon.gas_alpha = 0.2
  learning.persist(6000)
  assert learning.saved[2] == 0.0  # retried next minute


def test_slow_storage_never_holds_up_the_control_loop(tmp_path, monkeypatch):
  # Highway drive, 2026-12-25: saving the gas offset inside the control loop held card up for 48 ms.
  import threading
  import time
  from openpilot.starpilot.car.honda import longitudinal
  cp = final_cp()
  lon = CanfdBoschLongitudinal(cp, CarControllerParams(cp))
  learning = longitudinal.BoschLearningParams(_SavedParams(), lon, tmp_path / "gas_alpha.json")
  release, writes = threading.Event(), []

  def slow(path, car, gas_alpha):
    writes.append(gas_alpha)
    assert release.wait(5)

  monkeypatch.setattr(longitudinal, "_write_gas_alpha", slow)
  lon.gas_alpha = 0.2
  start = time.monotonic()
  learning.persist(6000)
  lon.gas_alpha = 0.3
  learning.persist(12000)  # the first save is still stuck: no second one, and still no waiting
  assert time.monotonic() - start < 1.0
  assert learning.saved[2] == 0.0
  release.set()
  learning.writer.join(5)
  assert writes == [0.2] and learning.saved[2] == 0.2
  learning.persist(18000)
  learning.writer.join(5)
  assert writes == [0.2, 0.3] and learning.saved[2] == 0.3


def test_failed_gas_alpha_save_is_retried(tmp_path):
  from openpilot.starpilot.car.honda.longitudinal import BoschLearningParams
  cp = final_cp()
  lon = CanfdBoschLongitudinal(cp, CarControllerParams(cp))
  blocked = tmp_path / "file"
  blocked.write_text("")
  learning = BoschLearningParams(_SavedParams(), lon, blocked / "gas_alpha.json")
  lon.gas_alpha = 0.2
  learning.persist(6000)
  learning.writer.join(5)
  assert learning.saved[2] == 0.0
  blocked.unlink()
  learning.persist(12000)
  learning.writer.join(5)
  assert learning.saved[2] == 0.2


def test_learning_uses_only_upstream_params_keys():
  # Keys compiled into the prebuilt params library come from upstream's params_keys.h; this branch adds none.
  import pathlib
  import re
  from openpilot.starpilot.car.honda import longitudinal
  source = pathlib.Path(longitudinal.__file__).read_text()
  keys = set(re.findall(r'"(Honda[A-Za-z]+)"', source))
  assert keys == {"HondaGasFactorParams", "HondaWindFactorParams"}


def test_classic_bosch_never_touches_the_gas_alpha_file(tmp_path):
  from openpilot.starpilot.car.honda.longitudinal import BoschLearningParams
  from opendbc.car.honda.bosch_longitudinal import BoschLongitudinal
  cp = CarInterface.get_params(CAR.HONDA_ACCORD, gen_empty_fingerprint(), [], True, False, False)
  owner = BoschLongitudinal(cp, CarControllerParams(cp))
  path = tmp_path / "gas_alpha.json"
  saved = _SavedParams()
  learning = BoschLearningParams(saved, owner, path)
  owner.set_factors(1.1, 0.9)
  learning.persist(6000)
  assert saved.writes == [("HondaGasFactorParams", 1.1), ("HondaWindFactorParams", 0.9)]
  assert not path.exists()


def test_actual_configure_restores_gas_alpha(tmp_path, monkeypatch):
  from openpilot.common.params import Params
  from openpilot.common.prefix import OpenpilotPrefix
  from openpilot.starpilot.controller_extensions import configure_controller

  path = tmp_path / "gas_alpha.json"
  monkeypatch.setenv("STARPILOT_HONDA_GAS_ALPHA_PATH", str(path))
  cp = final_cp()
  _saved_alpha(path, 0.27, str(cp.carFingerprint))
  with OpenpilotPrefix():
    ci = CarInterface(cp)
    configure_controller(ci, Params())
    learning = ci.CC.bosch_learning_params
    assert learning.owner is ci.CC.bosch_longitudinal
    assert learning.owner.gas_alpha == 0.27


def _open_relay(car):
  for _ in range(20):
    car.step()
  car.camera_steering = False


def test_handover_fails_when_the_radar_keeps_transmitting():
  car = Car()
  _open_relay(car)
  attempts = 0
  for _ in range(HANDOVER_TIMEOUT_FRAMES + 50):
    sends = car.step()
    attempts += sum(1 for addr, dat, _ in sends if addr == RADAR_DIAG_ADDR and dat == RADAR_EXT_DIAG_SESSION)
    assert not any(addr in (0x1DF, 0x1EF) + LOOK_ALIKES for addr, _, _ in sends)
    assert not car.out.cruiseState.available
  tracker = car.ci.CS.canfd_radar
  assert tracker.handover_fault == HandoverFault.RADAR_ACTIVE and not tracker.handover_complete
  assert car.out.accFaulted
  assert attempts == HANDOVER_TIMEOUT_FRAMES // 50
  # the radar is left to the car: no more disable requests or tester present
  for _ in range(100):
    sends = car.step()
    assert not any(addr == RADAR_DIAG_ADDR for addr, _, _ in sends)
    assert car.out.accFaulted


def test_handover_lost_when_the_radar_returns():
  car = Car()
  _open_relay(car)
  for _ in range(40):
    car.step()
  car.stock_radar = False
  for _ in range(100):
    car.step(enabled=True, accel=0.5, long_state=LongCtrlState.pid)
  assert car.ci.CS.canfd_radar.handover_complete and car.out.cruiseState.available and not car.out.accFaulted

  # the radar transmits again while engaged: openpilot stops authoring ACC_CONTROL and faults
  car.stock_radar = True
  sends = car.step(enabled=True, accel=0.5, long_state=LongCtrlState.pid)
  tracker = car.ci.CS.canfd_radar
  assert tracker.handover_fault == HandoverFault.RADAR_RETURNED
  assert car.out.accFaulted and not car.out.cruiseState.available
  assert not any(addr in (0x1DF,) + LOOK_ALIKES for addr, _, _ in sends)

  # latched for the drive, even once the radar goes quiet again; the radar is left to the car
  car.stock_radar = False
  for _ in range(200):
    sends = car.step()
    assert car.out.accFaulted and not car.out.cruiseState.available
    assert not any(addr == RADAR_DIAG_ADDR for addr, _, _ in sends)


def test_relay_that_never_opens_is_a_fault_and_the_radar_is_never_touched():
  car = Car()
  for frame in range(RELAY_TIMEOUT_FRAMES + 50):
    sends = car.step()
    assert not any(addr in (0x1DF, RADAR_DIAG_ADDR) + LOOK_ALIKES for addr, _, _ in sends)
    assert not car.out.cruiseState.available
    # the old 5 s fallback assumed an open relay even with the camera still on the PT bus
    assert not car.ci.CS.canfd_radar.relay_open
    assert car.out.accFaulted == (frame + 1 >= RELAY_TIMEOUT_FRAMES)
  assert car.ci.CS.canfd_radar.handover_fault == HandoverFault.RELAY_CLOSED


def test_radar_already_silent_completes_once_the_relay_opens():
  # e.g. openpilot restarted while the radar was still disabled from before
  car = Car()
  car.stock_radar = False
  for _ in range(20):
    car.step()
    assert not car.out.cruiseState.available
  car.camera_steering = False
  for _ in range(10):
    car.step()
  assert car.ci.CS.canfd_radar.handover_complete
  assert car.out.cruiseState.available and not car.out.accFaulted


def hybrid_cp():
  cp = final_cp()
  cp.flags |= int(HondaFlags.HYBRID)
  return cp


CARS = pytest.mark.parametrize("make_cp", (final_cp, hybrid_cp, lambda: final_cp(alternate_brake=True)), ids=("gas", "hybrid", "alt_brake"))


def _take_over(car):
  _open_relay(car)
  for _ in range(20):
    car.step()
  car.stock_radar = False
  for _ in range(10):
    car.step()
  assert car.ci.CS.canfd_radar.handover_complete


@CARS
def test_brake_fault_at_startup_is_reported_from_the_first_frames(make_cp):
  # e.g. a code left over from earlier: never hidden, and never put down to this takeover
  car = Car(make_cp())
  car.brake_fault = True
  for _ in range(3):  # the parser follows a message from the frame after it is first read
    car.step()
  assert car.out.accFaulted
  _open_relay(car)
  assert car.out.accFaulted
  for _ in range(20):
    car.step()
  car.stock_radar = False
  for _ in range(1500):  # past the 10 s it used to be hidden for
    car.step()
    assert car.out.accFaulted
  tracker = car.ci.CS.canfd_radar
  assert tracker.handover_complete and not tracker.takeover_failure
  # the car takes its own fault back: so does openpilot
  car.brake_fault = False
  for _ in range(5):
    car.step()
  assert not car.out.accFaulted and car.out.cruiseState.available


@CARS
def test_brake_fault_from_the_takeover_is_latched_as_a_failed_takeover(make_cp):
  car = Car(make_cp())
  _take_over(car)
  assert not car.out.accFaulted
  car.brake_fault = True
  for _ in range(3):
    car.step()
  tracker = car.ci.CS.canfd_radar
  assert car.out.accFaulted and tracker.takeover_failure == HandoverFault.BRAKE_FAULT
  car.brake_fault = False
  sent = set()
  for _ in range(200):
    sent |= {addr for addr, _, _ in car.step()}
    assert car.out.accFaulted
  # the radar stays quiet and its messages keep coming, so the panda keeps passing the camera's
  assert 0x1DF in sent and RADAR_DIAG_ADDR in sent and tracker.handover_complete


def test_later_brake_fault_is_the_cars_own():
  car = Car(hybrid_cp())
  _take_over(car)
  for _ in range(BRAKE_FAULT_WINDOW_FRAMES + 5):
    car.step()
  car.brake_fault = True
  for _ in range(3):
    car.step()
  assert car.out.accFaulted and not car.ci.CS.canfd_radar.takeover_failure


@pytest.mark.parametrize("alt_brake", (False, True))
def test_always_on_lateral_on_the_long_profile_follows_the_stock_11g_rules(alt_brake):
  # Real CarInterface/CarState with word 114/115 (82/83 + AOL_BOSCH_LONG) against the real panda safety code
  from opendbc.safety.tests.libsafety import libsafety_py
  from openpilot.starpilot.aol.tests.honda_can import HondaCan
  from openpilot.starpilot.car.honda.aol import policy_for

  fingerprint = gen_empty_fingerprint()
  fingerprint[0][0x1A3] = 8
  if alt_brake:
    fingerprint[0][0x1BE] = 3
  cp = CarInterface.get_params(CAR.HONDA_ACCORD_11G, fingerprint, [], True, False, False)
  assert cp.safetyConfigs[0].safetyParam == 82 | int(alt_brake)
  cp.safetyConfigs[0].safetyParam |= policy_for(cp).safety_param_addition
  cp.alternativeExperience = 32
  word = cp.safetyConfigs[0].safetyParam
  assert word == 114 | int(alt_brake)
  ci = CarInterface(cp)
  assert ci.CC.canfd_long and ci.CS.canfd_radar is not None

  safety = libsafety_py.libsafety
  codec = HondaCan(ci)
  # from tick 10 the radar has handed over: no stock ACC_CONTROL, and the camera's steering is behind the open relay
  handed_over = ((Bus.pt, "ACC_CONTROL"), (Bus.pt, "STEERING_CONTROL"))
  safety.init_tests()
  safety.set_alternative_experience(32)
  assert safety.set_safety_hooks(structs.CarParams.SafetyModel.hondaBosch, word) == 0
  safety.set_aol_test_heartbeat(True)

  def observe(tick, **values):
    now = 1_000_000 + tick * 10_000
    safety.set_timer(now)
    frames = codec.frames(omit=handed_over if tick >= 10 else (), **values)
    for address, payload, bus in frames:
      assert safety.safety_rx_hook(libsafety_py.make_CANPacket(address, bus, payload))
    safety.aol_set_host_request(3)
    return ci.update([(now * 1000, frames)])

  try:
    for tick in range(40):
      observed = observe(tick)
      # no engagement before the handover
      assert observed.cruiseState.available == ci.CS.canfd_radar.handover_complete
    assert ci.CS.canfd_radar.handover_complete and observed.cruiseState.available
    assert safety.aol_get_permission_mask() == 0
    # openpilot long engages on the falling edge of Set: both axes
    observe(40, cruise_button=3)
    observe(41)
    assert safety.get_controls_allowed() and safety.aol_get_permission_mask() == 3
    # the brake ends longitudinal only; Always On Lateral keeps steering
    observed = observe(42, brake=True)
    assert observed.brakePressed and not safety.get_controls_allowed()
    assert safety.aol_get_permission_mask() == 1
    # a temporary EPS fault pauses steering, which comes back by itself
    observe(43, eps=6)
    assert safety.aol_get_permission_mask() == 0
    observe(44)
    assert safety.aol_get_permission_mask() == 1
    # reverse pauses it, drive brings it back
    reverse = [value for value, name in ci.CS.shifter_values.items() if name == 'R']
    observed = observe(45, gear=reverse[0])
    assert observed.gearShifter == structs.CarState.GearShifter.reverse and safety.aol_get_permission_mask() == 0
    observe(46)
    assert safety.aol_get_permission_mask() == 1
    # re-engage long, then Cancel: longitudinal ends, steering stays
    observe(47, cruise_button=3)
    observe(48)
    assert safety.aol_get_permission_mask() == 3
    observe(49, cruise_button=2)
    assert not safety.get_controls_allowed() and safety.aol_get_permission_mask() == 1
    # cruise main off ends everything, and a permanent EPS fault needs a new gesture
    observe(50, main=False)
    assert safety.aol_get_permission_mask() == 0
    observe(51)
    observe(52, eps=7)
    observe(53)
    assert safety.aol_get_permission_mask() == 0
    # the long profile's own messages stay limited by controls_allowed
    packer = CANPacker(DBC[CAR.HONDA_ACCORD_11G][Bus.pt])
    gas = packer.make_can_msg("ACC_CONTROL", 0, {"GAS_COMMAND": 500, "ACCEL_COMMAND": 0})
    assert not safety.safety_tx_hook(libsafety_py.make_CANPacket(gas[0], 0, gas[1]))
  finally:
    safety.set_alternative_experience(0)
    safety.init_tests()


@pytest.mark.parametrize("word", (82, 83, 114, 115))
def test_long_profile_never_sends_stock_aeb_bits(word):
  from opendbc.safety.tests.libsafety import libsafety_py

  safety = libsafety_py.libsafety
  packer = CANPacker(DBC[CAR.HONDA_ACCORD_11G][Bus.pt])
  address, payload, bus = packer.make_can_msg("ACC_CONTROL", 0, {"GAS_COMMAND": -30000, "ACCEL_COMMAND": 0})
  safety.init_tests()
  # 114/115 are the Always On Lateral words, which need its alternative experience
  safety.set_alternative_experience(word & 32)
  try:
    assert safety.set_safety_hooks(structs.CarParams.SafetyModel.hondaBosch, word) == 0
    for controls_allowed in (False, True):
      safety.set_controls_allowed(controls_allowed)
      # AEB_STATUS, AEB_PREPARE, then the 4-bit field that ends in AEB_BRAKING
      for bit in (33, 43, 44, 45, 46, 47):
        data = bytearray(payload)
        data[bit // 8] |= 1 << (bit % 8)
        assert not safety.safety_tx_hook(libsafety_py.make_CANPacket(address, bus, bytes(data))), (controls_allowed, bit)
      assert safety.safety_tx_hook(libsafety_py.make_CANPacket(address, bus, payload)), controls_allowed
  finally:
    safety.set_alternative_experience(0)
    safety.init_tests()


DASH_SIGNALS = (("LANE_PATH", 0), ("HUD_OBJECTS", 0), ("RADAR_LEAD", 0))


class FixedDash:
  def __init__(self, content):
    self.content = content
    self.calls = 0

  def update(self, car_state, car_control, now_nanos):
    self.calls += 1
    return self.content


def run_handed_over(car, frames, bus=0):
  """Hand the radar over, then decode every LANE_PATH / HUD_OBJECTS / RADAR_LEAD the car sends on `bus`."""
  car.camera_steering = False
  for _ in range(20):
    car.step()
  car.stock_radar = False
  parser = CANParser(DBC[CAR.HONDA_ACCORD_11G][Bus.pt], list(DASH_SIGNALS), bus)
  lane, hud, lead = [], [], []
  for _ in range(frames):
    now = 1_000_000_000 + car.frame * 10_000_000
    sends = car.step(enabled=True, accel=0.0, long_state=LongCtrlState.pid)
    ours = [s for s in sends if s[2] == bus]
    names = {addr for addr, _, _ in ours}
    parser.update((now, ours))
    if 0x6CD5558 in names:
      v = parser.vl["LANE_PATH"]
      lane.append((int(v["MUX"]), tuple(int(v[f"PATH_OFFSET_{i}"]) for i in range(1, 5))))
    if 0x6CD5559 in names:
      v = parser.vl["HUD_OBJECTS"]
      hud.append({k: v[k] for k in ("MUX", "OBJECT_ID", "IS_LEAD_CAR", "CAR_TYPE", "ROTATION", "LONG_DIST", "LAT_DIST")})
    if 0xF31AA5C in names:
      v = parser.vl["RADAR_LEAD"]
      lead.append({k: int(v[k]) for k in ("LANE_PATH_LENGTH", "LEFT_LANE", "RIGHT_LANE")})
    assert (0x6CD5558 in names) == (0x6CD5559 in names)
  assert parser.can_valid
  return lane, hud, lead


def sweep(lane):
  """Rebuild the 40-point path from one full mux cycle (last frame of each mux wins)."""
  offsets = [None] * lane_path.NUM_PTS
  for mux, values in lane[-len(lane_path.MUX_CYCLE):]:
    base = ((mux - 1) % 16) * lane_path.OFFSETS_PER_INDEX
    offsets[base:base + 4] = values
  return offsets


IDLE_HUD = {"OBJECT_ID": 0, "IS_LEAD_CAR": 0, "CAR_TYPE": -1, "ROTATION": -128}


def test_without_dash_content_the_look_alikes_stay_the_stock_idle_radar():
  # no dash source (or one with nothing to show): exactly what the stock radar sends with nothing detected
  for dash in (None, FixedDash(None)):
    car = Car()
    car.ci.CC.canfd_radar.dash = dash
    lane, hud, lead = run_handed_over(car, 200)
    assert sweep(lane) == lane_path.CANFD_IDLE_OFFSETS == [0] * 6 + [2047] * 34
    assert all(h["MUX"] == m for h, (m, _) in zip(hud, lane, strict=True))
    for h in hud:
      assert {k: h[k] for k in IDLE_HUD} == IDLE_HUD
      assert h["LONG_DIST"] == pytest.approx(196.9, abs=0.21) and h["LAT_DIST"] == pytest.approx(204.7, abs=0.1)
    assert lead and all(item == {"LANE_PATH_LENGTH": 6, "LEFT_LANE": 0, "RIGHT_LANE": 0} for item in lead)
    if dash is not None:
      assert dash.calls == len(lane)  # asked once per 50 Hz radar tick


@pytest.mark.parametrize("bus", (0, 2))
def test_dash_content_rides_the_radar_look_alikes(bus):
  v_ego = 20.0
  dash_lane = lane_path.DashLane(lane_path.encode_lane_path_poly([0.5, 0.0, 1e-4, 0.0], canfd=True), 1.0, True, False,
                                 v_ego=v_ego)
  content = CanfdDashContent(lane=dash_lane, lead=ModelLead(True, 40.0, 0.3, 0.0))  # a steady lead
  car = Car()
  car.ci.CC.canfd_radar.dash = FixedDash(content)
  lane, hud, lead = run_handed_over(car, 200, bus)

  # the path in the stock CAN FD form: a speed-scaled valid prefix, then the terminator
  n_valid = min(23, round(6.74 + 0.862 * v_ego))  # clamped to the stock maximum
  expected = lane_path.canfd_lane_offsets(dash_lane)
  assert sweep(lane) == expected
  assert all(o != 2047 for o in expected[:n_valid]) and expected[n_valid:] == [2047] * (40 - n_valid)
  assert expected[0] == round(-lane_path.GAIN_CANFD[0] * 0.5)
  # RADAR_LEAD mirrors it: the valid-point count the dash cross-checks, and only the confident line
  assert lead and lead[-1] == {"LANE_PATH_LENGTH": n_valid, "LEFT_LANE": 3, "RIGHT_LANE": 0}

  # lane and objects always share the mux; the lead sits in slot 0 of every bank, the other slots stay empty
  assert all(h["MUX"] == m for h, (m, _) in zip(hud, lane, strict=True))
  slot0 = [h for h in hud if (h["MUX"] - 1) % 16 == 0]
  assert slot0 and all(h["IS_LEAD_CAR"] == 1 and h["OBJECT_ID"] != 0 and h["CAR_TYPE"] == 7 for h in slot0)
  assert len({h["OBJECT_ID"] for h in slot0}) == 1
  assert slot0[-1]["LONG_DIST"] == pytest.approx(40.0, abs=0.21)
  # the lateral is scaled for the CAN FD lane gain at the lead's distance
  assert slot0[-1]["LAT_DIST"] == pytest.approx(LAT_SCALE * lane_path.curve_boost(40.0) * 0.3, abs=0.1)
  assert all({k: h[k] for k in IDLE_HUD} == IDLE_HUD for h in hud if (h["MUX"] - 1) % 16 != 0)


def test_canfd_lead_handoff_gets_a_new_object_id():
  packer = CANPacker(DBC[CAR.HONDA_ACCORD_11G][Bus.pt])
  for canfd, ids in ((True, [1, 2, 3]), (False, [1, 1, 1])):
    author = HudObjectAuthor()
    seen = []
    t = 0.0
    for d in (40.0, 15.0, 60.0):  # each jump is a different car (2 s apart, past the re-id refractory period)
      for _ in range(100):
        author.create(packer, 0, ModelLead(True, d, 0.0, 0.0), None, 1, t, canfd=canfd)
        t += 0.02
      seen.append(author._lead_id)
    # CAN FD advances to a fresh id per car, as the stock radar does; the radarless cluster keeps its lowest-free id
    assert seen == ids, canfd


def test_canfd_lane_length_follows_speed_and_is_clamped():
  for v_ego, n in ((0.0, 7), (10.0, 15), (19.0, 23), (40.0, 23)):
    lane = lane_path.DashLane([0] * lane_path.NUM_PTS, 1.0, True, True, v_ego=v_ego)
    assert lane_path.canfd_lane_length(lane) == n
    assert lane_path.canfd_lane_offsets(lane) == [0] * n + [2047] * (40 - n)
  blank = lane_path.DashLane([2047] * lane_path.NUM_PTS, 0.0, False, False, v_ego=30.0)
  assert lane_path.canfd_lane_length(blank) == 6 and lane_path.canfd_lane_offsets(blank) == lane_path.CANFD_IDLE_OFFSETS
  # the radarless encoding is unchanged
  assert lane_path.encode_lane_path_poly([0.5, 0, 0, 0])[0] == round(-lane_path.GAIN[0] * 0.5)


# ---- final stop ---------------------------------------------------------------------------------------------------

def test_stopping_output_follows_only_a_clearly_stronger_planner_target():
  from opendbc.car.honda.canfd_longitudinal import STOP_FOLLOW_MARGIN, stopping_output
  # stronger by more than the margin, moving, not braking: one speed-dependent step toward the target
  assert stopping_output(-0.5, -2.5, True, 8.0, False) == pytest.approx(-0.5 - np.interp(8.0, [1, 3, 6, 10], [.02, .03, .05, .07]))
  assert stopping_output(-0.5, -2.5, True, 2.0, False) == pytest.approx(-0.525)
  # never past the target
  assert stopping_output(-0.5, -0.8, True, 30.0, False) == pytest.approx(-0.57)
  assert stopping_output(-0.77, -0.8, True, 30.0, False) == -0.77  # within the margin: the stop ramp decides
  assert stopping_output(-2.45, -2.5, True, 30.0, False) == -2.45
  # everything else leaves StarPilot's stop ramp alone
  for args in ((-0.5, -0.5 - STOP_FOLLOW_MARGIN, True, 8.0, False),  # not beyond the margin
               (-0.5, -2.5, False, 8.0, False),                      # not stopping
               (-0.5, -2.5, True, 8.0, True),                        # the driver is braking
               (-0.5, -2.5, True, 1.0, False),                       # the last metre
               (-0.5, float("nan"), True, 8.0, False), (-0.5, -2.5, True, float("nan"), False),
               (-0.5, 1.0, True, 8.0, False)):                       # weaker target
    assert stopping_output(*args) == -0.5, args


def test_final_stop_comfort_ramp_stays_for_starpilots_own_stop_ramp():
  cp = final_cp()
  lon = CanfdBoschLongitudinal(cp, CarControllerParams(cp))
  lon.update(_cc(-0.5), _CS(5.0, -0.5), -0.5)
  request, applied = -0.5, []
  for _ in range(100):  # StarPilot's 0.3 m/s^2/s stop ramp: 0.006 per 50 Hz tick
    request -= 0.006
    applied.append(lon.update(_cc(request, LongCtrlState.stopping), _CS(5.0, -0.5), request)[0])
  # the car deepens at the comfort rate of 0.1 m/s^2/s, slower than the request
  assert all(a - b == pytest.approx(0.002) for a, b in zip(applied, applied[1:], strict=False))
  assert applied[-1] == pytest.approx(-0.5 - 0.2, abs=0.003) and request == pytest.approx(-1.1)


def test_final_stop_follows_a_stronger_request_without_the_comfort_ramp():
  # StarPilot's stopping output (100 Hz) against a planner target of -2.5 at 8 m/s, fed to the controller at 50 Hz
  from opendbc.car.honda.canfd_longitudinal import stopping_output
  cp = final_cp()
  lon = CanfdBoschLongitudinal(cp, CarControllerParams(cp))
  lon.update(_cc(-0.5), _CS(8.0, -0.5), -0.5)
  output, followed = -0.5, 0
  for tick in range(150):
    for _ in range(2):
      ramp = output - 0.003 if output > cp.stopAccel else output  # StarPilot's own 0.3 m/s^2/s stop ramp
      following = stopping_output(ramp, -2.5, True, 8.0, False)
      followed += following < ramp
      output = following
    accel = lon.update(_cc(output, LongCtrlState.stopping), _CS(8.0, -0.5), output)[0]
    if tick < 15:  # while following, the car brakes as hard as StarPilot asks
      assert accel == pytest.approx(output)
  assert followed > 0
  # StarPilot follows to within its margin of the target, then its own ramp takes over: the car never lags that
  # by more than the comfort ramp allows over the remaining time, and it never brakes harder than asked
  assert -2.5 + 0.25 - 1e-6 >= accel >= output
  assert accel - output < 0.25


def test_final_stop_comfort_ramp_catches_up_when_a_stronger_request_arrives_late():
  # the comfort ramp lagged StarPilot's ramp for 2 s, then the planner needs more: the car jumps to the request
  cp = final_cp()
  lon = CanfdBoschLongitudinal(cp, CarControllerParams(cp))
  lon.update(_cc(-0.3), _CS(6.0, -0.3), -0.3)
  request = -0.3
  for _ in range(100):
    request -= 0.006
    accel = lon.update(_cc(request, LongCtrlState.stopping), _CS(6.0, -0.3), request)[0]
  assert accel - request == pytest.approx(0.4, abs=0.01)
  request -= 0.1
  assert lon.update(_cc(request, LongCtrlState.stopping), _CS(6.0, -0.5), request)[0] == pytest.approx(request)


# ---- invalid inputs -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("field", ("v_ego", "a_ego", "accel"))
@pytest.mark.parametrize("bad", (float("nan"), float("inf"), float("-inf")))
def test_invalid_inputs_never_gas_and_keep_requested_braking(field, bad):
  cp = final_cp()
  lon = CanfdBoschLongitudinal(cp, CarControllerParams(cp))
  for _ in range(50):  # build up gas, learning and the low-speed brake helper
    lon.update(_cc(1.0), _CS(10.0, 0.2), 1.0)
  for _ in range(20):
    lon.update(_cc(-0.5), _CS(2.0, 0.3), -0.5)
  assert lon.brake_pid.i < 0.0
  factors = (lon.bosch_gas_factor, lon.bosch_wind_factor, lon.gas_alpha)
  for requested in (1.0, -1.5):
    values = {"v_ego": 10.0, "a_ego": 0.0, "accel": requested}
    values[field] = bad
    accel, gas, force, braking = lon.update(_cc(values["accel"]), _CS(values["v_ego"], values["a_ego"]), values["accel"])
    assert gas == 0.0 and lon.brake_pid.i == 0.0
    assert all(math.isfinite(x) for x in (accel, force))
    if field != "accel" and requested < 0.0:
      assert accel == pytest.approx(requested) and braking  # braking asked for is still applied
    else:
      assert accel == 0.0 and not braking
    assert (lon.bosch_gas_factor, lon.bosch_wind_factor, lon.gas_alpha) == factors  # nothing learned
  # back to valid inputs: normal control, gas ramps up from 0 again
  accel, gas, _, _ = lon.update(_cc(1.0), _CS(10.0, 0.0), 1.0)
  assert accel == pytest.approx(1.0) and 0.0 < gas <= 60.0


# ---- gas and brake ------------------------------------------------------------------------------------------------

def test_gas_and_brake_are_never_requested_together():
  # the packed ACC_CONTROL over a random sweep of requests, speeds, measured accel, grades, learned offsets and states
  rng = np.random.default_rng(11)
  car = Car()
  car.camera_steering = False
  for _ in range(20):
    car.step()
  car.stock_radar = False
  lon = car.ci.CC.bosch_longitudinal
  parser = CANParser(DBC[CAR.HONDA_ACCORD_11G][Bus.pt], [("ACC_CONTROL", 0)], 0)
  states = (LongCtrlState.pid, LongCtrlState.stopping, LongCtrlState.starting, LongCtrlState.off)
  checked = gas_seen = brake_seen = 0
  for _ in range(3000):
    lon.observe_orientation([0.0, float(rng.uniform(-0.12, 0.12)), 0.0])
    lon.gas_alpha = float(rng.uniform(0.0, 0.4))
    enabled = bool(rng.random() < 0.9)
    now = 1_000_000_000 + car.frame * 10_000_000
    sends = car.step(enabled=enabled, accel=float(rng.uniform(-4.0, 3.0)), long_state=states[rng.integers(4)])
    acc = [s for s in sends if s[0] == 0x1DF and s[2] == 0]
    if not acc:
      continue
    parser.update((now, acc))
    v = parser.vl["ACC_CONTROL"]
    gas_on, brake_on = v["GAS_COMMAND"] > 0, v["BRAKE_REQUEST"] == 1
    assert not (gas_on and brake_on)
    assert v["ACCEL_COMMAND"] <= 2.0 + 1e-6
    checked += 1
    gas_seen += gas_on
    brake_seen += brake_on
  assert checked > 1000 and gas_seen > 100 and brake_seen > 100


def test_brake_request_has_the_classic_bosch_hysteresis():
  # at cruise, the force rising and falling through the band: on only below -0.12, off only above -0.02
  cp = final_cp()
  lon = CanfdBoschLongitudinal(cp, CarControllerParams(cp))
  lon.observe_orientation([0.0, 0.0, 0.0])
  v = 20.0
  wind = get_wind_brake_mps2(v)

  def braking_for(force):
    return lon.update(_cc(force - wind), _CS(v, force - wind), force - wind)[3]

  assert not braking_for(-0.05)   # inside the band from off: stays off
  assert not braking_for(-0.11)
  assert braking_for(-0.15)       # below -0.12: on
  assert braking_for(-0.05)       # inside the band from on: stays on
  assert braking_for(-0.03)
  assert not braking_for(0.0)     # above -0.02: off
  assert not braking_for(-0.1)


def test_brake_request_stays_on_while_stopping_and_near_a_stop():
  cp = final_cp()
  lon = CanfdBoschLongitudinal(cp, CarControllerParams(cp))
  lon.observe_orientation([0.0, 0.0, 0.0])
  # a gentle decel near a stop is never left to coasting
  assert lon.update(_cc(-0.03), _CS(2.0), -0.03)[3]
  lon = CanfdBoschLongitudinal(cp, CarControllerParams(cp))
  assert lon.update(_cc(0.0, state=LongCtrlState.stopping), _CS(0.0), 0.0)[3]
  # never while openpilot isn't controlling speed
  lon = CanfdBoschLongitudinal(cp, CarControllerParams(cp))
  assert not lon.update(_cc(-2.0, long_active=False), _CS(20.0), -2.0)[3]


@pytest.mark.parametrize("faster_takeoffs", (False, True))
def test_pid_accel_limit_stays_at_the_11g_cap(faster_takeoffs):
  # Faster Takeoffs raises classic Bosch to 3.5 m/s^2; the 11G controller and panda cap at 2.0, so the PID must too
  cp = final_cp()
  lo, hi = CarInterface.get_pid_accel_limits(cp, 5.0, 30.0, faster_takeoffs=faster_takeoffs)
  assert hi == pytest.approx(2.0) and lo == pytest.approx(-3.5)


# GEARBOX_AUTO recorded on an 11G hybrid in drive: no regen, then stages 3 to 6 selected with the paddle
RECORDED_REGEN_FRAMES = {0: "0101102004000001", 3: "0131102004000608", 4: "0141102004000634", 5: "0151102004000633", 6: "0161102004000632"}


def paddle_car(*, hybrid=True, alpha=True):
  fingerprint = gen_empty_fingerprint()
  fingerprint[0][0x1A3] = 8
  if hybrid:
    fingerprint[0][0x184] = 8
  return CarInterface(CarInterface.get_params(CAR.HONDA_ACCORD_11G, fingerprint, [], alpha, False, False))


def paddle_reports(ci, stages):
  """regenBraking for each 10 ms frame, with the gearbox message at its real 50 Hz."""
  packer = CANPacker(DBC[CAR.HONDA_ACCORD_11G][Bus.pt])
  reports = []
  for frame, stage in enumerate(stages):
    values = {"GEAR_SHIFTER": 4, "REGEN_STAGE_SELECTION": stage, "COUNTER": (frame // 2) % 4}
    msgs = [packer.make_can_msg("GEARBOX_AUTO", 0, values)] if frame % 2 == 0 else []
    reports.append(ci.update([(1_000_000_000 + frame * 10_000_000, msgs)]).regenBraking)
  return reports


@pytest.mark.parametrize("stage", RECORDED_REGEN_FRAMES)
def test_recorded_paddle_stage_is_decoded(stage):
  ci = paddle_car()
  recorded = bytes.fromhex(RECORDED_REGEN_FRAMES[stage])
  # the parser needs the message before it to check the counter
  before = CANPacker(DBC[CAR.HONDA_ACCORD_11G][Bus.pt]).make_can_msg("GEARBOX_AUTO", 0, {"COUNTER": ((recorded[7] >> 4) - 1) % 4})
  ci.update([(1_000_000_000, [before])])
  out = ci.update([(1_020_000_000, [(0x1A3, recorded, 0)])])
  assert ci.can_parsers[Bus.pt].vl["GEARBOX_AUTO"]["REGEN_STAGE_SELECTION"] == stage
  assert out.gearShifter == structs.CarState.GearShifter.drive and out.regenBraking == (stage > 0)


def test_paddle_pull_is_reported_once_and_not_while_the_stage_stays_selected():
  # as recorded: pulled to 3, pulled again to 4, and cleared by the PCM well after the next Set
  reports = paddle_reports(paddle_car(), [0] * 20 + [3] * 200 + [4] * 200 + [0] * 50)
  assert not any(reports[:20])
  assert all(reports[20:30]) and not any(reports[30:220])
  assert all(reports[220:230]) and not any(reports[230:])


def test_every_step_up_is_a_new_pull_and_a_step_down_is_not():
  reports = paddle_reports(paddle_car(), [0] * 20 + [3] * 20 + [4] * 20 + [5] * 20 + [6] * 20 + [5] * 20 + [4] * 20 + [0] * 20 + [3] * 20)
  starts = [i for i in range(1, len(reports)) if reports[i] and not reports[i - 1]]
  assert starts == [20, 40, 60, 80, 160]


@pytest.mark.parametrize("hybrid,alpha", ((False, True), (True, False), (False, False)))
def test_paddle_is_only_read_on_the_hybrid_with_openpilot_longitudinal(hybrid, alpha):
  # stock ACC already cancels itself on a pull
  assert not any(paddle_reports(paddle_car(hybrid=hybrid, alpha=alpha), [0] * 20 + [3] * 50 + [4] * 50))
