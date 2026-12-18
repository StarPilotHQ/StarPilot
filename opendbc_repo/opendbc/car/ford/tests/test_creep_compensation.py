from types import SimpleNamespace
import unittest

from opendbc.can import CANParser
from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.ford.carcontroller import CarController, FORD_10SPEED_ICE_CARS, apply_creep_compensation
from opendbc.car.ford.carstate import CarState
from opendbc.car.ford.interface import CarInterface
from opendbc.car.ford.values import CAR, DBC


class TestCreepCompensation(unittest.TestCase):
  def test_evs_only_compensate_while_holding_a_stop(self):
    evs = (CAR.FORD_MUSTANG_MACH_E_MK1, CAR.FORD_F_150_LIGHTNING_MK1)
    for ev_car in evs:
      for standstill, stopping in ((False, False), (True, False), (False, True)):
        for accel in (-1., -.1, 0., .1, .2, 1.):
          for speed in (0., .5, 1., 2., 3., 10.):
            self.assertEqual(apply_creep_compensation(accel, speed, ev_car,
                                                     standstill=standstill, stopping=stopping), accel)
    for candidate in CAR:
      for standstill, stopping in ((False, False), (True, False), (False, True), (True, True)):
        if candidate in evs and not (standstill and stopping):
          continue
        if candidate in FORD_10SPEED_ICE_CARS:
          if stopping and standstill:
            self.assertAlmostEqual(apply_creep_compensation(0., .5, candidate,
                                                           standstill=True, stopping=True), -.6)
            self.assertAlmostEqual(apply_creep_compensation(.1, 2., candidate,
                                                           standstill=True, stopping=True), -.2)
            self.assertAlmostEqual(apply_creep_compensation(.2, 3., candidate,
                                                           standstill=True, stopping=True), .2)
          else:
            self.assertAlmostEqual(apply_creep_compensation(0., .5, candidate,
                                                           standstill=standstill, stopping=stopping), -.2)
            self.assertAlmostEqual(apply_creep_compensation(.1, 2., candidate,
                                                           standstill=standstill, stopping=stopping), .1)
            self.assertAlmostEqual(apply_creep_compensation(.2, 3., candidate,
                                                           standstill=standstill, stopping=stopping), .2)
          continue
        self.assertAlmostEqual(apply_creep_compensation(0., .5, candidate,
                                                       standstill=standstill, stopping=stopping), -.6)
        self.assertAlmostEqual(apply_creep_compensation(.1, 2., candidate,
                                                       standstill=standstill, stopping=stopping), -.05)
        self.assertAlmostEqual(apply_creep_compensation(.2, 3., candidate,
                                                       standstill=standstill, stopping=stopping), .2)

  def test_controller_brake_hold_release_and_inactive_commands(self):
    for candidate in (CAR.FORD_MUSTANG_MACH_E_MK1, CAR.FORD_F_150_MK14):
      fingerprint = gen_empty_fingerprint()
      fingerprint[0][0x5A] = 8
      fingerprint[2].update({0x3D6: 8, 0x186: 8})
      cp = CarInterface.get_params(candidate, fingerprint, [], True, False, False)
      self.assertTrue(cp.openpilotLongitudinalControl)
      state = CarState(cp)
      state.update(state.get_can_parsers(cp))
      controller = CarController(DBC[candidate], cp)
      controller.accel = -.6
      parser = CANParser(DBC[candidate][Bus.pt], [('ACCDATA', 50)], controller.CAN.main)
      command = structs.CarControl()
      command.longActive = True
      output = structs.CarState()
      for index, (standstill, stopping, active, target, expected, brake_request) in enumerate((
        (True, True, True, 0., -.6, True),
        (False, False, True, 0., 0. if candidate == CAR.FORD_MUSTANG_MACH_E_MK1 else -.2, False if candidate == CAR.FORD_MUSTANG_MACH_E_MK1 else True),
        (True, False, True, 0., 0. if candidate == CAR.FORD_MUSTANG_MACH_E_MK1 else -.27, False if candidate == CAR.FORD_MUSTANG_MACH_E_MK1 else True),
        (False, False, True, .4, .4, False),
        (True, True, False, 0., 0., False),
      )):
        controller.frame = 2 * index
        command.longActive = active
        command.actuators.accel = target
        command.actuators.longControlState = 'stopping' if stopping else 'pid'
        output.standstill = standstill
        output.vEgo = output.vEgoRaw = 0. if standstill else .5
        state.out = output.as_reader()
        applied, messages = controller.update(command.as_reader(), state, (index + 1) * 20_000_000)
        acc = [message for message in messages if message[0] == 0x186]
        self.assertEqual(len(acc), 1)
        self.assertEqual(acc[0][2], controller.CAN.main)
        parser.update([((index + 1) * 20_000_000, acc)])
        decoded = parser.vl['ACCDATA']
        self.assertAlmostEqual(decoded['AccBrkTot_A_Rq'], expected, delta=.0039)
        self.assertAlmostEqual(applied.accel, expected, places=5)
        self.assertEqual(decoded['Cmbb_B_Enbl'], int(active))
        self.assertEqual(decoded['AccStopStat_B_Rq'], int(stopping and (standstill or output.vEgo < 0.3)))
        self.assertEqual(decoded['AccBrkDecel_B_Rq'], int(brake_request))

  def test_mach_e_releases_light_braking_only_with_clear_road_evidence(self):
    candidate = CAR.FORD_MUSTANG_MACH_E_MK1
    fingerprint = gen_empty_fingerprint()
    fingerprint[0][0x5A] = 8
    fingerprint[2].update({0x3D6: 8, 0x186: 8})
    cp = CarInterface.get_params(candidate, fingerprint, [], True, False, False)
    state = CarState(cp)
    state.update(state.get_can_parsers(cp))
    controller = CarController(DBC[candidate], cp)
    parser = CANParser(DBC[candidate][Bus.pt], [('ACCDATA', 50)], controller.CAN.main)

    for case in ('clear', 'closing', 'braking', 'stop', 'standstill', 'stock_fcw', 'stock_aeb', 'force_decel', 'driver_brake', 'invalid_can'):
      with self.subTest(case=case):
        controller.frame = 0
        controller.brake_request = True
        controller.brake_release_inputs = SimpleNamespace(clear_road=lambda *_, case=case: case != 'closing')
        command = structs.CarControl(longActive=True, orientationNED=[0., 0., 0.], driverMonitoringEscalation=case == 'force_decel')
        command.actuators.accel = -.1 if case == 'braking' else .12
        command.actuators.longControlState = 'stopping' if case == 'stop' else 'pid'
        state.out = structs.CarState(canValid=case != 'invalid_can', vEgo=12., vEgoRaw=12.,
                                    standstill=case == 'standstill', brakePressed=case == 'driver_brake',
                                    stockFcw=case == 'stock_fcw', stockAeb=case == 'stock_aeb').as_reader()
        _, messages = controller.update(command.as_reader(), state, 20_000_000)
        parser.update([(20_000_000, [msg for msg in messages if msg[0] == 0x186])])
        decoded = parser.vl['ACCDATA']
        self.assertEqual(decoded['AccBrkPrchg_B_Rq'], int(case != 'clear'))
        self.assertEqual(decoded['AccBrkDecel_B_Rq'], int(case != 'clear'))

  def test_ev_uses_full_motor_regen_band_before_hydraulic_brakes(self):
    for candidate in (CAR.FORD_F_150_LIGHTNING_MK1, CAR.FORD_MUSTANG_MACH_E_MK1):
      fingerprint = gen_empty_fingerprint()
      fingerprint[0][0x5A] = 8
      fingerprint[2].update({0x3D6: 8, 0x186: 8})
      cp = CarInterface.get_params(candidate, fingerprint, [], True, False, False)
      state = CarState(cp)
      state.update(state.get_can_parsers(cp))
      controller = CarController(DBC[candidate], cp)
      parser = CANParser(DBC[candidate][Bus.pt], [('ACCDATA', 50)], controller.CAN.main)

      # Pure motor regen at -0.35 m/s^2: no hydraulic precharge or friction brake
      controller.frame = 0
      controller.accel = -0.35
      command = structs.CarControl(longActive=True, orientationNED=[0., 0., 0.])
      command.actuators.accel = -0.35
      command.actuators.longControlState = 'pid'
      state.out = structs.CarState(canValid=True, vEgo=15., vEgoRaw=15.).as_reader()
      _, messages = controller.update(command.as_reader(), state, 20_000_000)
      parser.update([(20_000_000, [msg for msg in messages if msg[0] == 0x186])])
      self.assertEqual(parser.vl['ACCDATA']['AccBrkPrchg_B_Rq'], 0)
      self.assertEqual(parser.vl['ACCDATA']['AccBrkDecel_B_Rq'], 0)

      # Stronger braking (-0.60 m/s^2) blends hydraulic precharge and brake decel
      controller.frame = 2
      controller.accel = -0.60
      command.actuators.accel = -0.60
      _, messages = controller.update(command.as_reader(), state, 40_000_000)
      parser.update([(40_000_000, [msg for msg in messages if msg[0] == 0x186])])
      self.assertEqual(parser.vl['ACCDATA']['AccBrkPrchg_B_Rq'], 1)
      self.assertEqual(parser.vl['ACCDATA']['AccBrkDecel_B_Rq'], 1)

  def test_ford_ice_preserves_opt_in_takeoff_accel_and_wired_guards(self):
    from opendbc.can import CANPacker
    candidate = CAR.FORD_F_150_MK14
    fingerprint = gen_empty_fingerprint()
    fingerprint[0][0x5A] = 8
    fingerprint[2].update({0x3D6: 8, 0x186: 8})
    cp = CarInterface.get_params(candidate, fingerprint, [], True, False, False)
    state = CarState(cp)
    parsers = state.get_can_parsers(cp)
    state.update(parsers)  # register lazy CANParser messages (matches card startup)
    packer = CANPacker(DBC[candidate][Bus.pt])
    # Feed real CAN frames for EngVehicleSpThrottle (RPM=3600) and Lane_Assist_Data3_FD1 (LatCtlLim_D_Stat=2)
    eng_msg = packer.make_can_msg("EngVehicleSpThrottle", 0, {"EngAout_N_Actl": 3600.0, "ApedPos_Pc_ActlArb": 0.0})
    lka3_msg = packer.make_can_msg("Lane_Assist_Data3_FD1", 0, {"LatCtlLim_D_Stat": 2, "LatCtlSte_D_Stat": 2})
    parsers[Bus.pt].update([(20_000_000, [eng_msg, lka3_msg])])
    state.update(parsers)
    self.assertAlmostEqual(state.engine_rpm, 3600.0, delta=4.0)
    self.assertEqual(state.lat_ctl_lim_stat, 2)

    controller = CarController(DBC[candidate], cp)
    parser = CANParser(DBC[candidate][Bus.pt], [('ACCDATA', 50)], controller.CAN.main)
    # Above 6 m/s with normal RPM and no EPS limit: opt-in takeoff request (3.0 m/s^2) is preserved (not clipped to 2.0)
    state.engine_rpm = 1800.0
    state.lat_ctl_lim_stat = 0
    command = structs.CarControl(longActive=True, latActive=True, orientationNED=[0., 0., 0.])
    command.actuators.accel = 3.0
    command.actuators.curvature = 0.0
    command.actuators.longControlState = 'pid'
    state.out = structs.CarState(canValid=True, vEgo=10., vEgoRaw=10.).as_reader()
    controller.frame = 0
    _, messages = controller.update(command.as_reader(), state, 20_000_000)
    parser.update([(20_000_000, [msg for msg in messages if msg[0] == 0x186])])
    self.assertGreater(parser.vl['ACCDATA']['AccPrpl_A_Rq'], 2.5)

    # With EPS LimitReached (lat_ctl_lim_stat == 2) in a curve, coast guard drops propulsion to INACTIVE_GAS (-5.0)
    state.lat_ctl_lim_stat = 2
    command.actuators.accel = 1.2
    command.actuators.curvature = 0.005
    controller.frame = 2
    _, messages = controller.update(command.as_reader(), state, 40_000_000)
    parser.update([(40_000_000, [msg for msg in messages if msg[0] == 0x186])])
    self.assertLess(parser.vl['ACCDATA']['AccPrpl_A_Rq'], -4.0)

    # Standstill breakaway activates when wired radar reports clear road, and bails out with close stopped lead
    state.lat_ctl_lim_stat = 0
    controller.eps_turn_coast_guard.reset()
    controller.ford_radar_inputs = SimpleNamespace(update=lambda: None, radar_valid=True, lead_one=None, lead_two=None)
    command.actuators.accel = 0.5
    command.actuators.curvature = 0.0
    state.out = structs.CarState(canValid=True, vEgo=0., vEgoRaw=0., standstill=True).as_reader()
    controller.frame = 4
    _, messages = controller.update(command.as_reader(), state, 60_000_000)
    parser.update([(60_000_000, [msg for msg in messages if msg[0] == 0x186])])
    self.assertGreater(parser.vl['ACCDATA']['AccPrpl_A_Rq'], 0.70)

    controller.ford_radar_inputs = SimpleNamespace(update=lambda: None, radar_valid=True, lead_one=(4.0, 0.0, 0.0), lead_two=None)
    controller.frame = 6
    _, messages = controller.update(command.as_reader(), state, 80_000_000)
    parser.update([(80_000_000, [msg for msg in messages if msg[0] == 0x186])])
    self.assertLess(parser.vl['ACCDATA']['AccPrpl_A_Rq'], 0.60)

    # Non-finite vLead with lead inside 3.5..8 m must fail closed and withhold breakaway
    controller.ford_radar_inputs = SimpleNamespace(update=lambda: None, radar_valid=True, lead_one=(5.0, 0.0, float('nan')), lead_two=None)
    controller.frame = 8
    _, messages = controller.update(command.as_reader(), state, 100_000_000)
    parser.update([(100_000_000, [msg for msg in messages if msg[0] == 0x186])])
    self.assertLess(parser.vl['ACCDATA']['AccPrpl_A_Rq'], 0.60)

  def test_mach_e_releases_hydraulic_brakes_on_standstill_launch_and_downhill(self):
    candidate = CAR.FORD_MUSTANG_MACH_E_MK1
    fingerprint = gen_empty_fingerprint()
    fingerprint[0][0x5A] = 8
    fingerprint[2].update({0x3D6: 8, 0x186: 8})
    cp = CarInterface.get_params(candidate, fingerprint, [], True, False, False)
    state = CarState(cp)
    state.update(state.get_can_parsers(cp))
    controller = CarController(DBC[candidate], cp)
    parser = CANParser(DBC[candidate][Bus.pt], [('ACCDATA', 50)], controller.CAN.main)
    controller.brake_release_inputs = SimpleNamespace(clear_road=lambda *_: False)
    controller.ford_radar_inputs = SimpleNamespace(update=lambda: None, radar_valid=True, lead_one=(9.0, 2.0, 2.0), lead_two=None)

    controller.frame = 0
    controller.brake_request = True
    controller.precharge_request = True
    controller.accel = 0.0
    command = structs.CarControl(longActive=True, orientationNED=[0., -0.025, 0.])
    command.actuators.accel = 0.25
    command.actuators.longControlState = 'pid'
    state.out = structs.CarState(canValid=True, vEgo=0., vEgoRaw=0., standstill=True).as_reader()
    _, messages = controller.update(command.as_reader(), state, 20_000_000)
    parser.update([(20_000_000, [msg for msg in messages if msg[0] == 0x186])])
    self.assertEqual(parser.vl['ACCDATA']['AccBrkPrchg_B_Rq'], 0)
    self.assertEqual(parser.vl['ACCDATA']['AccBrkDecel_B_Rq'], 0)

    controller.frame = 2
    controller.brake_request = True
    controller.precharge_request = True
    controller.accel = -0.60
    command.actuators.accel = 0.40
    _, messages = controller.update(command.as_reader(), state, 40_000_000)
    parser.update([(40_000_000, [msg for msg in messages if msg[0] == 0x186])])
    self.assertEqual(parser.vl['ACCDATA']['AccBrkPrchg_B_Rq'], 0)
    self.assertEqual(parser.vl['ACCDATA']['AccBrkDecel_B_Rq'], 0)

    for blocked in ('stock_fcw', 'driver_brake', 'invalid_can'):
      with self.subTest(blocked=blocked):
        controller.frame = 4
        controller.brake_request = True
        controller.precharge_request = True
        controller.accel = 0.0
        command.actuators.accel = 0.25
        state.out = structs.CarState(
          canValid=blocked != 'invalid_can', vEgo=0., vEgoRaw=0., standstill=True,
          stockFcw=blocked == 'stock_fcw', brakePressed=blocked == 'driver_brake',
        ).as_reader()
        _, messages = controller.update(command.as_reader(), state, 60_000_000)
        parser.update([(60_000_000, [msg for msg in messages if msg[0] == 0x186])])
        self.assertEqual(parser.vl['ACCDATA']['AccBrkPrchg_B_Rq'], 1)
        self.assertEqual(parser.vl['ACCDATA']['AccBrkDecel_B_Rq'], 1)

  def test_manual_turn_coast_preserved_over_standstill_breakaway_and_eps_guard_canfd_only(self):
    candidate = CAR.FORD_F_150_MK14
    fingerprint = gen_empty_fingerprint()
    fingerprint[0][0x5A] = 8
    fingerprint[2].update({0x3D6: 8, 0x186: 8})
    cp = CarInterface.get_params(candidate, fingerprint, [], True, False, False)
    state = CarState(cp)
    state.update(state.get_can_parsers(cp))
    controller = CarController(DBC[candidate], cp)
    parser = CANParser(DBC[candidate][Bus.pt], [('ACCDATA', 50)], controller.CAN.main)
    controller.ford_radar_inputs = SimpleNamespace(update=lambda: None, radar_valid=True, lead_one=None, lead_two=None)

    # Sharp manual turn at standstill with blinker + positive target must feather smoothly into
    # foot-off-gas coast rather than letting standstill breakaway jump propulsion to >= 0.75 m/s^2.
    command = structs.CarControl(longActive=True, latActive=True, orientationNED=[0., 0., 0.])
    command.actuators.accel = 0.6
    command.actuators.longControlState = 'pid'
    state.out = structs.CarState(
      canValid=True, vEgo=0., vEgoRaw=0., standstill=True,
      steeringAngleDeg=45.0, steeringPressed=True, leftBlinker=True,
    ).as_reader()
    for step in range(8):
      controller.frame = 2 * step
      _, messages = controller.update(command.as_reader(), state, (step + 1) * 20_000_000)
      parser.update([((step + 1) * 20_000_000, [msg for msg in messages if msg[0] == 0x186])])
      self.assertLessEqual(parser.vl['ACCDATA']['AccPrpl_A_Rq'], 0.6)
    self.assertLess(parser.vl['ACCDATA']['AccPrpl_A_Rq'], -4.0)

    # Non-CAN-FD angle platform (Explorer/CD6) does not wire LatCtlLim_D_Stat in this branch; guard stays inactive.
    gas_out = controller.eps_turn_coast_guard.update(
      1.2, 12.0, 0.005, 2, CAR.FORD_EXPLORER_MK6,
      lat_active=True, long_active=True, stopping=False,
      gas_pressed=False, brake_pressed=False, steering_pressed=False,
      canfd=False,
    )
    self.assertAlmostEqual(gas_out, 1.2)

  def test_issue35_mache_ev_brake_blend_smooth_and_urgent_fast(self):
    """Mach-E/EV brake rate limit blends smoothly across regen->friction while keeping urgent/FCW fast."""
    from opendbc.car.ford.carcontroller import apply_brake_rate_limit

    a_reg, g_reg = apply_brake_rate_limit(
      -1.75, -1.75, 0.0, 10.0, CAR.FORD_MUSTANG_MACH_E_MK1,
      stopping=False, standstill=False, fcw=False,
    )
    self.assertAlmostEqual(a_reg, -0.036, places=4)
    self.assertAlmostEqual(g_reg, -0.036, places=4)

    a_fric, _ = apply_brake_rate_limit(
      -1.75, -1.75, -0.50, 10.0, CAR.FORD_MUSTANG_MACH_E_MK1,
      stopping=False, standstill=False, fcw=False,
    )
    self.assertGreaterEqual(a_fric, -0.565)
    self.assertLess(a_fric, -0.545)

    a_urg, _ = apply_brake_rate_limit(
      -2.50, -2.50, -0.50, 10.0, CAR.FORD_MUSTANG_MACH_E_MK1,
      stopping=False, standstill=False, fcw=False,
    )
    self.assertAlmostEqual(a_urg, -0.78, places=4)

    a_fcw, g_fcw = apply_brake_rate_limit(
      -2.50, -2.50, 0.0, 10.0, CAR.FORD_MUSTANG_MACH_E_MK1,
      stopping=False, standstill=False, fcw=True,
    )
    self.assertEqual((a_fcw, g_fcw), (-2.50, -2.50))


if __name__ == '__main__':
  unittest.main()
