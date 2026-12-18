"""Accord 11G (Bosch CAN FD) openpilot longitudinal: profile, startup and the deferred radar handover."""
import pytest

from opendbc.can import CANPacker, CANParser
from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.honda import canfd_longitudinal
from opendbc.car.honda.canfd_longitudinal import (CanfdBoschLongitudinal, CanfdRadarTracker, RADAR_COM_CONT_DISABLE,
                                                  RADAR_DIAG_ADDR, RADAR_EXT_DIAG_SESSION, qualified)
from opendbc.car.honda.interface import CarInterface
from opendbc.car.honda.values import CAR, DBC, CarControllerParams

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


def test_init_only_clears_dtcs(monkeypatch):
  cp = final_cp()
  calls = []
  monkeypatch.setattr("opendbc.car.honda.interface.clear_all_dtcs", lambda send, buses: calls.append(("all", tuple(buses))))
  monkeypatch.setattr("opendbc.car.honda.interface.clear_ecu_dtcs",
                      lambda recv, send, bus, addr: calls.append(("ecu", bus, addr)))
  monkeypatch.setattr("opendbc.car.honda.interface.disable_ecu", lambda *args, **kwargs: calls.append(("disable",)))
  CarInterface.init(cp, lambda *args, **kwargs: [], lambda msgs: None)
  assert calls == [("all", (0, 2)), ("ecu", 0, RADAR_DIAG_ADDR)]


class Car:
  """CarInterface fed with a stock-radar / camera / relay timeline."""

  def __init__(self):
    self.ci = CarInterface(final_cp())
    self.packer = CANPacker(DBC[CAR.HONDA_ACCORD_11G][Bus.pt])
    self.frame = 0
    self.stock_radar = True
    self.camera_steering = True
    self.counter = 0

  def step(self, enabled=False, accel=0.0, long_state=LongCtrlState.off):
    now = 1_000_000_000 + self.frame * 10_000_000
    msgs = []
    pk = self.packer.make_can_msg
    if self.camera_steering:
      msgs.append(pk("STEERING_CONTROL", 0, {"COUNTER": self.frame % 4}))
    if self.stock_radar and self.frame % 2 == 0:
      msgs.append(pk("ACC_CONTROL", 0, {"COUNTER": (self.frame // 2) % 4}))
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
    self.ci.update((now, msgs))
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
  assert not car.ci.CS.canfd_radar.relay_open

  # relay opens: the camera's STEERING_CONTROL disappears from the PT bus
  car.camera_steering = False
  for _ in range(40):
    sends = car.step()
    diag += [(car.frame - 1, dat, bus) for addr, dat, bus in sends if addr == RADAR_DIAG_ADDR]
    assert not any(addr in (0x1DF, 0x1EF) + LOOK_ALIKES for addr, _, _ in sends)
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
  assert accel == pytest.approx(canfd_longitudinal.ACCEL_MAX_TAKEOFF)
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
