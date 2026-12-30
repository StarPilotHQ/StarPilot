from types import SimpleNamespace

import pytest

from opendbc.can import CANPacker
from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.honda.interface import CarInterface
from opendbc.car.honda.nidec_interceptor import NidecInterceptor, create_command, pedal_crc, qualified
from opendbc.car.honda.values import CAR, DBC, HondaFlags

IDENTITIES = (
  CAR.ACURA_ILX, CAR.HONDA_CRV, CAR.HONDA_CRV_EU, CAR.HONDA_CRV_SA,
  CAR.HONDA_FIT, CAR.HONDA_FREED, CAR.HONDA_HRV, CAR.HONDA_CLARITY,
  CAR.HONDA_ODYSSEY, CAR.HONDA_ODYSSEY_TWN, CAR.ACURA_RDX, CAR.HONDA_PILOT,
  CAR.HONDA_RIDGELINE, CAR.HONDA_CIVIC, CAR.HONDA_ACCORD_9G,
  CAR.ACURA_MDX_3G, CAR.ACURA_MDX_3G_MMR, CAR.ACURA_TLX_1G,
)


def factory(identity, *, bus=0, length=6, sensor=True):
  fp = gen_empty_fingerprint()
  if identity == CAR.HONDA_FIT:
    fp[0][0x191] = 8   # the CVT Fit: with no gearbox message it is the manual one (MANUAL_TRANS_CARS)
  if sensor:
    fp[bus][0x201] = length
  return CarInterface.get_params(identity, fp, [], False, False, False)


@pytest.mark.parametrize("identity", IDENTITIES)
def test_nidec_interceptor_factory_and_real_controller_construction(identity):
  cp = factory(identity)
  assert qualified(cp)
  assert not cp.pcmCruise and cp.openpilotLongitudinalControl
  assert cp.autoResumeSng and cp.minEnableSpeed == -1
  assert cp.safetyConfigs[-1].safetyParam == (36 if cp.flags & HondaFlags.NIDEC_ALT_SCM_MESSAGES else 32)
  ci = CarInterface(cp)
  assert isinstance(ci.CC.nidec_interceptor, NidecInterceptor)
  assert 0x201 in ci.can_parsers[Bus.pt].message_states
  assert CarInterface.get_pid_accel_limits(cp, 30, 30) == (-4.0, 1.6)


@pytest.mark.parametrize("identity", IDENTITIES)
@pytest.mark.parametrize("options", ({"sensor": False}, {"bus": 2}, {"length": 5}, {"length": 8}))
def test_absent_wrong_bus_or_length_does_not_change_stock_authority(identity, options):
  actual = factory(identity, **options)
  stock = factory(identity, sensor=False)
  assert actual.to_dict() == stock.to_dict()
  assert not actual.flags & HondaFlags.GAS_INTERCEPTOR
  assert not qualified(actual)


@pytest.mark.parametrize("identity", (CAR.HONDA_ACCORD, CAR.HONDA_CRV_5G, CAR.HONDA_CITY_7G, CAR.HONDA_ACCORD_11G))
def test_bosch_sensor_never_admits_nidec_interceptor(identity):
  cp = factory(identity)
  assert not cp.flags & HondaFlags.GAS_INTERCEPTOR
  assert not qualified(cp)


@pytest.mark.parametrize("identity", IDENTITIES)
def test_actual_command_codec_has_dual_track_encoding_and_disabled_zero(identity):
  packer = CANPacker(DBC[identity][Bus.pt])
  for counter in range(16):
    for demand in (0.0, 0.001, 0.001001, 0.002, 0.1, 0.5, 1.0):
      address, data, bus = create_command(packer, demand, counter)
      assert (address, bus, len(data)) == (0x200, 0, 6)
      assert data[5] == pedal_crc(data)
      assert data[4] & 15 == counter
      first, second = int.from_bytes(data[:2], "big"), int.from_bytes(data[2:4], "big")
      if demand <= 0.001:
        assert first == second == 0 and data[4] & 0x80 == 0
      else:
        assert data[4] & 0x80
        assert abs(second - 2 * first) <= 1
        assert 329 <= first <= 1332
        assert (first * 0.253984064 - 83.3) == pytest.approx(demand * 255, abs=0.13)


@pytest.mark.parametrize("gas_factor,wind_factor", [(1.12133, 2.335), (3., 5.), (.7, .5)])
def test_odyssey_pedal_launch_does_not_learn_engine_lag(gas_factor, wind_factor):
  cp = factory(CAR.HONDA_ODYSSEY)
  owner = NidecInterceptor(cp)
  owner.set_factors(gas_factor, wind_factor)
  cc = structs.CarControl(longActive=True)
  cc.actuators.longControlState = "pid"
  cs = SimpleNamespace(out=SimpleNamespace(aEgo=.9, gasPressed=False, brakePressed=False, vEgo=2.3))
  assert CarInterface.get_pid_accel_limits(cp, 2.3, 30., faster_takeoffs=True) == (-4., 1.6)
  cc.actuators.accel = 1.6
  for _ in range(100):
    command = owner.update(cc, cs, 1.6 / 4.8, 0., .002)
    assert command == pytest.approx(.538 * (min(gas_factor, 1.) / 3 + .0015 * min(wind_factor, 1.)))
  assert (owner.bosch_gas_factor, owner.bosch_wind_factor) == (gas_factor, wind_factor)
  cs.out.aEgo = 2.55
  assert owner.update(cc, cs, 1.6 / 4.8, 0., .002) == pytest.approx(command / 2.)
  cs.out.aEgo = 4.35
  assert owner.update(cc, cs, 1.6 / 4.8, 0., .002) == 0.
  cs.out.aEgo = 0.
  cs.out.vEgo = 9.19
  assert owner.update(cc, cs, 0., .0794, .0332) == 0.
  cs.out.brakePressed = True
  assert owner.update(cc, cs, .3, 0., .0332) == 0.
  cs.out.brakePressed = False
  cs.out.gasPressed = True
  assert owner.update(cc, cs, .3, 0., .0332) == 0.
  cs.out.gasPressed = False
  cc.longActive = False
  assert owner.update(cc, cs, .3, 0., .002) == 0.


def test_odyssey_takeoff_scope():
  for car, sensor in ((CAR.HONDA_ODYSSEY, False), (CAR.HONDA_ODYSSEY_TWN, True), (CAR.HONDA_CIVIC, True)):
    assert CarInterface.get_pid_accel_limits(factory(car, sensor=sensor), 0., 30., faster_takeoffs=True)[1] == 3.5
  cp = factory(CAR.HONDA_ODYSSEY)
  assert CarInterface.get_pid_accel_limits(cp, 7.5, 30., faster_takeoffs=True)[1] == pytest.approx(2.55)
  assert CarInterface.get_pid_accel_limits(cp, 10., 30., faster_takeoffs=True)[1] == 3.5


def test_original_nidec_learning_and_inactive_zero():
  cp = factory(CAR.HONDA_CIVIC)
  owner = NidecInterceptor(cp)
  cc = structs.CarControl(longActive=True)
  cc.actuators.accel = 1.0
  cc.actuators.longControlState = "pid"
  cs = SimpleNamespace(out=SimpleNamespace(aEgo=0.5, gasPressed=False, brakePressed=False, vEgo=10.0))
  output = owner.update(cc, cs, 0.2, 0.0, 0.01)
  gas_factor = 1.0 + 0.5 / 150.0 * (0.2 * 4.8)
  wind_factor = 1.0 + 0.01 * 4.8 / 1000.0
  assert owner.bosch_gas_factor == pytest.approx(gas_factor)
  assert owner.bosch_wind_factor == pytest.approx(wind_factor)
  assert output == pytest.approx(0.2 * gas_factor + 0.01 * wind_factor * 0.75)
  cs.out.gasPressed = True
  owner.update(cc, cs, 0.2, 0.0, 0.01)
  assert owner.bosch_gas_factor == pytest.approx(gas_factor)
  cc.longActive = False
  assert owner.update(cc, cs, 0.0, 0.0, 0.01) == 0.0


def source_frames(cp, packer, tick, *, sensor=True, level=0, state=0):
  from opendbc.can import CANDefine
  from opendbc.can.dbc import DBC as CANDBC

  dbc = CANDBC(DBC[cp.carFingerprint][Bus.pt])
  gear_name = "GEARBOX_CVT" if cp.transmissionType == structs.CarParams.TransmissionType.cvt else "GEARBOX_AUTO"
  gears = CANDefine(DBC[cp.carFingerprint][Bus.pt]).dv[gear_name]["GEAR_SHIFTER"]
  drive = next(value for value, label in gears.items() if label == "D")
  pt_sources = {
    "ENGINE_DATA": {"XMISSION_SPEED": 30},
    "WHEEL_SPEEDS": {"WHEEL_SPEED_FL": 30, "WHEEL_SPEED_FR": 30, "WHEEL_SPEED_RL": 30, "WHEEL_SPEED_RR": 30},
    "SCM_BUTTONS": {"CRUISE_BUTTONS": 0, "CRUISE_SETTING": 0},
    "SCM_FEEDBACK": {},
    "CAR_SPEED": {},
    "SEATBELT_STATUS": {"SEATBELT_DRIVER_LATCHED": 1},
    "STEER_STATUS": {"STEER_STATUS": 0},
    "STEERING_SENSORS": {},
    "VSA_STATUS": {},
    "POWERTRAIN_DATA": {"ACC_STATUS": 0, "PEDAL_GAS": 0, "BRAKE_PRESSED": 0},
    "CRUISE": {},
    gear_name: {"GEAR_SHIFTER": drive},
    "HYBRID_BRAKE_ERROR" if cp.flags & HondaFlags.HYBRID else "STANDSTILL": {},
  }
  selected_scm = "SCM_BUTTONS" if cp.flags & HondaFlags.NIDEC_ALT_SCM_MESSAGES else "SCM_FEEDBACK"
  pt_sources[selected_scm]["MAIN_ON"] = 1
  if cp.flags & HondaFlags.HAS_ALL_DOOR_STATES:
    pt_sources["DOORS_STATUS"] = {}
  if sensor:
    pt_sources["GAS_SENSOR"] = {"INTERCEPTOR_GAS": level, "INTERCEPTOR_GAS2": level, "STATE": state,
                                "COUNTER_PEDAL": tick % 16}
  frames = []
  for bus, sources in ((0, pt_sources), (2, {"BRAKE_COMMAND": {}, "ACC_HUD": {}, "LKAS_HUD": {}})):
    for name, fields in sources.items():
      assert name in dbc.name_to_msg, name
      assert fields.keys() <= dbc.name_to_msg[name].sigs.keys(), (name, fields)
      frames.append(packer.make_can_msg(name, bus, fields))
  return frames


@pytest.mark.parametrize("identity", IDENTITIES)
def test_whole_parser_sensor_expiry_recovery_and_physical_threshold(identity):
  cp = factory(identity)
  ci = CarInterface(cp)
  packer = CANPacker(DBC[identity][Bus.pt])
  for tick in range(50):
    cs = ci.update([(1_000_000_000 + tick * 10_000_000, source_frames(cp, packer, tick))])
  assert cs.canValid and not cs.canTimeout and not cs.gasPressed
  tick = 50
  cs = ci.update([(1_000_000_000 + tick * 10_000_000, source_frames(cp, packer, tick, level=492))])
  assert not cs.gasPressed
  tick += 1
  cs = ci.update([(1_000_000_000 + tick * 10_000_000, source_frames(cp, packer, tick, level=493))])
  assert cs.gasPressed
  tick += 1
  cs = ci.update([(1_000_000_000 + tick * 10_000_000, source_frames(cp, packer, tick, state=1))])
  assert cs.gasPressed
  for tick in range(53, 105):
    cs = ci.update([(1_000_000_000 + tick * 10_000_000, source_frames(cp, packer, tick, sensor=False))])
  assert not cs.canValid
  for tick in range(105, 155):
    cs = ci.update([(1_000_000_000 + tick * 10_000_000, source_frames(cp, packer, tick))])
  assert cs.canValid and not cs.gasPressed
  command = structs.CarControl(longActive=True)
  command.actuators.accel = 1.0
  command.actuators.longControlState = "pid"
  for tick in range(155, 159):
    output, frames = ci.apply(command.as_reader(), 1_000_000_000 + tick * 10_000_000)
    pedal = [frame for frame in frames if frame[0] == 0x200]
    assert len(pedal) == (1 if (tick - 155) % 2 == 0 else 0)
    for frame in frames:
      if frame[0] == 0x30C:
        from opendbc.can import CANParser
        hud = CANParser(DBC[identity][Bus.pt], [("ACC_HUD", 10)], 0)
        hud.update([(2_600_000_000, [frame])])
        assert hud.vl["ACC_HUD"]["PCM_GAS"] == 0
        assert hud.vl["ACC_HUD"]["PCM_SPEED"] == 0
    for frame in pedal:
      assert frame[1][4] & 0x80 and frame[1][5] == pedal_crc(frame[1])
  command.longActive = False
  _, frames = ci.apply(command.as_reader(), 2_600_000_000)
  disabled = next(frame for frame in frames if frame[0] == 0x200)
  assert disabled[1][:4] == bytes(4) and disabled[1][4] & 0x80 == 0


@pytest.mark.parametrize("identity", (CAR.HONDA_CIVIC, CAR.ACURA_ILX))
def test_interceptor_actual_card_params_ipc_controls_startup(identity, monkeypatch):
  from opendbc.car.honda.tests.test_startup_profiles import exercise_final_cp_publication_and_disabled_startup
  from opendbc.car.honda.tests import test_startup_profiles as startup
  original_factory = startup.gen_empty_fingerprint

  def observed_fingerprint():
    fp = original_factory()
    fp[0][0x201] = 6
    return fp
  monkeypatch.setattr(startup, "gen_empty_fingerprint", observed_fingerprint)
  exercise_final_cp_publication_and_disabled_startup(identity, monkeypatch)


def test_odyssey_rolling_pedal_response():
  owner = NidecInterceptor(factory(CAR.HONDA_ODYSSEY))
  cc = structs.CarControl(longActive=True)
  cs = SimpleNamespace(out=SimpleNamespace(gasPressed=False, brakePressed=False))

  def pedal(speed, actual, gas):
    cs.out.vEgo, cs.out.aEgo = speed, actual
    cc.actuators.accel = gas * 4.8
    return owner.update(cc, cs, gas, 0., 0.)

  assert pedal(0., 0., .2) == pytest.approx(.08)
  assert pedal(1., .5, .25) == pytest.approx(.46 * .25 + .025)
  assert pedal(1., .9, .25) == pytest.approx(.46 * .25)
  assert pedal(1., .6, .1) == pytest.approx(.46 * .1)
  assert pedal(2., 1., .33) == pytest.approx(.52 * .33)
  assert pedal(3., 1., .33) == pytest.approx(.58 * .33 + .025)
  assert pedal(3., 1.4, .33) == pytest.approx(.58 * .33)
  assert pedal(3., 1., .2) == pytest.approx(.58 * .2)
  assert pedal(5., 1., .4) == pytest.approx(.7 * .4)
  assert pedal(8., 1.6, .4) == pytest.approx(.88 * (.4 - .45 * (.4 - .18)))
  assert pedal(10., 2., .4) == pytest.approx(.4 - .45 * (.4 - .18))
  assert pedal(10., .5, .15) == pytest.approx(.15)
  assert pedal(14., 1., .4) == pytest.approx(.4)
  for speed in (1., 2., 3.5, 5., 7., 8., 10., 12., 14.):
    commands = [pedal(speed, .5, i / 100.) for i in range(51)]
    assert commands == sorted(commands)
  cs.out.brakePressed = True
  assert pedal(1., 0., .25) == 0.
  cs.out.brakePressed = False
  cs.out.gasPressed = True
  assert pedal(1., 0., .25) == 0.


@pytest.mark.parametrize("pedal", [False, True])
@pytest.mark.parametrize("identity", [CAR.HONDA_CLARITY, CAR.HONDA_CIVIC])
def test_hybrid_brake_layout_and_pedal_exclusion(identity, pedal):
  fp = gen_empty_fingerprint()
  fp[0].update({0x184: 8, 0x1A3: 8})
  if pedal:
    fp[0][0x201] = 6
  cp = CarInterface.get_params(identity, fp, [], False, False, False)
  hybrid = identity == CAR.HONDA_CLARITY
  assert cp.safetyConfigs[0].safetyParam == (64 * hybrid + 32 * pedal)
  ci = CarInterface(cp)
  packer = CANPacker(DBC[identity][Bus.pt])
  for tick in range(50):
    ci.update([(1_000_000_000 + tick * 10_000_000, source_frames(cp, packer, tick, sensor=pedal))])
  command = structs.CarControl(longActive=True)
  if pedal:
    owner = ci.CC.nidec_interceptor
    owner.set_factors(1.28, 2.64)
    if hybrid:
      assert owner.update(command, ci.CS, 0., .08, .09, brake_applied=True) == 0.
  for tick in range(140):
    command.actuators.accel = -.4 if tick < 10 else -4.
    command.longActive = tick < 136
    output, frames = ci.apply(command.as_reader(), 1_500_000_000 + tick * 10_000_000)
    for addr, data, bus in frames:
      if addr == 0x1FA:
        assert bus == 0
        raw = int(output.brake * 256)
        assert int.from_bytes(data[:2], "big") >> 6 == (0 if hybrid else raw)
        assert int.from_bytes(data[6:], "big") >> 6 == (raw if hybrid else 0)
        assert bool(data[1] & 8) == (hybrid and raw > 0)
        assert bool(data[2] & 1) == bool(data[4] & 128) == (raw > 0)
        if hybrid:
          assert not data[1] & 1
        if tick == 130:
          assert 160 < raw <= 255
        if not command.longActive:
          assert raw == 0
      if addr == 0x200 and hybrid:
        assert data[:4] == bytes(4) and not data[4] & 128


def test_odyssey_pedal_after_breakaway():
  from opendbc.car.honda.carcontroller import compute_gb_honda_nidec

  owner = NidecInterceptor(factory(CAR.HONDA_ODYSSEY))
  cc = structs.CarControl(longActive=True)
  cc.actuators.longControlState = "pid"
  cs = SimpleNamespace(out=SimpleNamespace(gasPressed=False, brakePressed=False))

  def assist(speed, actual, request, brake_applied=False):
    cs.out.vEgo, cs.out.aEgo = speed, actual
    cc.actuators.accel = request
    gas, brake = compute_gb_honda_nidec(request, speed)
    command = owner.update(cc, cs, gas, brake, 0., brake_applied=brake_applied)
    return (command - gas * (.4 + .06 * speed)) / gas

  assert assist(0., 0., 1.6) == pytest.approx(0.)
  assert assist(.25, .35, 1.35) == pytest.approx(.15 * .25)
  assert assist(.55, .45, 1.3) == pytest.approx(.15)
  gas, _ = compute_gb_honda_nidec(1.35, .55)
  assert assist(.55, .45, 1.35) * gas == pytest.approx(.025)
  assert assist(.55, .45, 1.35, brake_applied=True) == pytest.approx(.15 * .55)
  assert assist(.55, .45, .9) == pytest.approx(.15 * .55)
  assert assist(.55, .95, 1.35) == pytest.approx(0.)
  assert assist(1., .45, 1.2) == pytest.approx(.15)
  cc.actuators.longControlState = "starting"
  assert assist(.55, .45, 1.35) == pytest.approx(.15 * .55)


@pytest.mark.parametrize("factor", (.5, 1., 3.874, 5.))
def test_odyssey_coast_pedal_is_continuous(factor):
  owner = NidecInterceptor(factory(CAR.HONDA_ODYSSEY))
  owner.set_factors(3., factor)
  cc = structs.CarControl(longActive=True)
  cs = SimpleNamespace(out=SimpleNamespace(vEgo=33., aEgo=0., gasPressed=False, brakePressed=False))
  wind = .14
  commands = [owner.update(cc, cs, 0., i / 1000., wind) for i in range(151)]
  assert commands[0] == pytest.approx(wind * factor * .75)
  assert commands[140:] == pytest.approx([0.] * 11)
  assert all(0. <= a - b <= .00376 for a, b in zip(commands[:-1], commands[1:], strict=True))
  assert owner.update(cc, cs, 0., .13, wind, brake_applied=True) == 0.
  assert owner.update(cc, cs, .05, 0., wind) == pytest.approx(.15 + wind * factor * .75)


def test_ridgeline_wind_recovers_during_powered_coast():
  owner = NidecInterceptor(factory(CAR.HONDA_RIDGELINE))
  owner.set_factors(.808, 4.919)
  cc = structs.CarControl(longActive=True)
  cc.actuators.longControlState = "pid"
  cs = SimpleNamespace(out=SimpleNamespace(vEgo=31., aEgo=0., gasPressed=False, brakePressed=False))
  wind = .132
  assert owner.update(cc, cs, 0., 0., wind) == pytest.approx(.37125)
  cc.actuators.accel = -.36
  for _ in range(50):
    assert owner.update(cc, cs, 0., .075, wind) > 0.
  learned = owner.bosch_wind_factor
  assert learned == pytest.approx(3.75 / (1. + wind * 4.8 / 5000.) ** 50)
  assert owner.bosch_gas_factor == .808
  cs.out.aEgo = -.6
  owner.update(cc, cs, 0., .075, wind)
  cs.out.aEgo = 0.
  assert owner.update(cc, cs, 0., wind, wind) == pytest.approx(0.)
  assert owner.update(cc, cs, 0., .14, wind) == 0.
  assert owner.update(cc, cs, 0., .075, wind, brake_applied=True) == 0.
  for field in ("brakePressed", "gasPressed"):
    setattr(cs.out, field, True)
    assert owner.update(cc, cs, .1, 0., wind) == 0.
    setattr(cs.out, field, False)
  cc.longActive = False
  assert owner.update(cc, cs, .1, 0., wind) == 0.
  assert owner.bosch_wind_factor == learned


def test_ridgeline_wind_reset_climbs_within_vehicle_limit():
  owner = NidecInterceptor(factory(CAR.HONDA_RIDGELINE))
  cc = structs.CarControl(longActive=True)
  cc.actuators.longControlState = "pid"
  cc.actuators.accel = .24
  cs = SimpleNamespace(out=SimpleNamespace(vEgo=16., aEgo=0., gasPressed=False, brakePressed=False))
  owner.update(cc, cs, .05, 0., .064)
  assert owner.bosch_wind_factor > 1.
  assert owner.bosch_gas_factor > 1.
  owner.set_factors(1., 3.75)
  owner.update(cc, cs, .05, 0., .064)
  assert owner.bosch_wind_factor == 3.75
  owner.set_factors(1., 5.1)
  assert owner.bosch_wind_factor == 1.
  civic = NidecInterceptor(factory(CAR.HONDA_CIVIC))
  civic.set_factors(1., 4.919)
  assert civic.bosch_wind_factor == 4.919
