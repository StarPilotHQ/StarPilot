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
        (False, False, True, 0., 0. if candidate == CAR.FORD_MUSTANG_MACH_E_MK1 else -.2, True),
        (True, False, True, 0., 0. if candidate == CAR.FORD_MUSTANG_MACH_E_MK1 else -.27, True),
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

  def test_light_decel_at_speed_coasts_without_brake_bits(self):
    for candidate in (CAR.FORD_MUSTANG_MACH_E_MK1, CAR.FORD_F_150_LIGHTNING_MK1, CAR.FORD_F_150_MK14):
      fingerprint = gen_empty_fingerprint()
      fingerprint[0][0x5A] = 8
      fingerprint[2].update({0x3D6: 8, 0x186: 8})
      cp = CarInterface.get_params(candidate, fingerprint, [], True, False, False)
      state = CarState(cp)
      state.update(state.get_can_parsers(cp))
      controller = CarController(DBC[candidate], cp)
      parser = CANParser(DBC[candidate][Bus.pt], [('ACCDATA', 50)], controller.CAN.main)

      # case: (brake_request before, accel, speed, expected brake_request)
      cases = {
        'coast': (False, -.1, 25., False),
        'brake': (False, -.2, 25., True),
        'hold': (True, -.1, 25., True),
        'release': (True, -.05, 25., False),
        'release_positive': (True, .12, 25., False),
        'low_speed_brake': (False, -.05, 3., True),
        'low_speed_hold': (True, .2, 3., True),
      }
      cases.update({guard: (True, -.05, 25., True) for guard in
                    ('stop', 'standstill', 'stock_fcw', 'stock_aeb', 'force_decel', 'driver_brake', 'invalid_can', 'no_pitch')})
      for case, (before, accel, speed, expected) in cases.items():
        with self.subTest(candidate=candidate, case=case):
          controller.frame = 0
          controller.brake_request = before
          controller.accel = accel
          controller.gas = accel
          command = structs.CarControl(longActive=True, orientationNED=[] if case == 'no_pitch' else [0., 0., 0.],
                                       driverMonitoringEscalation=case == 'force_decel')
          command.actuators.accel = accel
          command.actuators.longControlState = 'stopping' if case == 'stop' else 'pid'
          state.out = structs.CarState(canValid=case != 'invalid_can', vEgo=speed, vEgoRaw=speed,
                                      standstill=case == 'standstill', brakePressed=case == 'driver_brake',
                                      stockFcw=case == 'stock_fcw', stockAeb=case == 'stock_aeb').as_reader()
          _, messages = controller.update(command.as_reader(), state, 20_000_000)
          parser.update([(20_000_000, [msg for msg in messages if msg[0] == 0x186])])
          decoded = parser.vl['ACCDATA']
          if candidate == CAR.FORD_MUSTANG_MACH_E_MK1 and case in ('brake', 'hold'):
            # Issue #41: Mach-E stays in smooth motor regen (Precharge=0, Decel=0, AccPrpl >= -0.50)
            # above -0.42/-0.50 m/s^2 (and releases hold above -0.15) instead of split Precharge=1/Decel=0 bits.
            self.assertEqual(decoded['AccBrkPrchg_B_Rq'], 0)
            self.assertEqual(decoded['AccBrkDecel_B_Rq'], 0)
            self.assertAlmostEqual(decoded['AccPrpl_A_Rq'], accel, delta=.01)
          else:
            self.assertEqual(decoded['AccBrkPrchg_B_Rq'], int(expected))
            ev_coast = candidate == CAR.FORD_F_150_LIGHTNING_MK1 and case in ('brake', 'hold')
            self.assertEqual(decoded['AccBrkDecel_B_Rq'], int(expected and not ev_coast))
            if not expected or ev_coast:
              self.assertAlmostEqual(decoded['AccPrpl_A_Rq'], accel, delta=.01)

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

      # Pure motor regen at -0.35 m/s^2: keeps AccBrkDecel_B_Rq=0 (no friction brake) while
      # AccPrpl_A_Rq carries -0.35 m/s^2 motor regen (Lightning uses EvDecelRequest with precharge;
      # Mach-E keeps stock-safe precharge=0/decel=0 down to -0.42/-0.50 to avoid Issue #41 ABS fault).
      controller.frame = 0
      controller.accel = -0.35
      command = structs.CarControl(longActive=True, orientationNED=[0., 0., 0.])
      command.actuators.accel = -0.35
      command.actuators.longControlState = 'pid'
      state.out = structs.CarState(canValid=True, vEgo=15., vEgoRaw=15.).as_reader()
      _, messages = controller.update(command.as_reader(), state, 20_000_000)
      parser.update([(20_000_000, [msg for msg in messages if msg[0] == 0x186])])
      self.assertEqual(parser.vl['ACCDATA']['AccBrkDecel_B_Rq'], 0)
      self.assertAlmostEqual(parser.vl['ACCDATA']['AccPrpl_A_Rq'], -0.35, delta=.02)

      # Stronger braking (-0.60 m/s^2) blends hydraulic precharge and brake decel cleanly
      controller.frame = 2
      controller.accel = -0.60
      command.actuators.accel = -0.60
      _, messages = controller.update(command.as_reader(), state, 40_000_000)
      parser.update([(40_000_000, [msg for msg in messages if msg[0] == 0x186])])
      self.assertEqual(parser.vl['ACCDATA']['AccBrkPrchg_B_Rq'], 1)
      self.assertEqual(parser.vl['ACCDATA']['AccBrkDecel_B_Rq'], 1)

      # Issue #41 uphill stop guard: coming to a stop at 15 mph (6.7 m/s) on a +6% uphill (pitch=+0.06 rad,
      # accel=-0.85 -> pitch-compensated=-0.26) MUST assert AccBrkDecel_B_Rq=1 and INACTIVE_GAS,
      # never leaving decel=0 while commanding -0.85 m/s^2 on AccPrpl_A_Rq!
      controller.frame = 4
      controller.accel = -0.85
      controller.brake_request = False
      controller.precharge_request = False
      if controller.decel_request is not None:
        controller.decel_request.active = False
      cmd_uphill = structs.CarControl(longActive=True, orientationNED=[0., 0.06, 0.])
      cmd_uphill.actuators.accel = -0.85
      cmd_uphill.actuators.longControlState = 'pid'
      state.out = structs.CarState(canValid=True, vEgo=6.7, vEgoRaw=6.7).as_reader()
      _, messages = controller.update(cmd_uphill.as_reader(), state, 60_000_000)
      parser.update([(60_000_000, [msg for msg in messages if msg[0] == 0x186])])
      self.assertEqual(parser.vl['ACCDATA']['AccBrkPrchg_B_Rq'], 1)
      self.assertEqual(parser.vl['ACCDATA']['AccBrkDecel_B_Rq'], 1)
      self.assertLessEqual(parser.vl['ACCDATA']['AccPrpl_A_Rq'], -4.9)

  def test_mach_e_releases_hydraulic_brakes_on_standstill_launch_and_downhill(self):
    """Issue #33 regression: Mach-E guarded_brake_hold must never clamp hydraulic brakes at standstill
    when longitudinal control transitions from stopping to launch (including slight downhill pitch)."""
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
    from opendbc.bluepilot_lateral.hosts.starpilot.lateral import FrameInputs
    controller.bluepilot_inputs = SimpleNamespace(
      update=lambda: FrameInputs(), radar_valid=True, lead_one=(9.0, 2.0, 2.0), lead_two=None,
    )

    # 1. Mild standstill launch on slight downhill (pitch -0.025 rad -> accel_pitch_compensated <= 0.3):
    #    must release AccBrkPrchg_B_Rq and AccBrkDecel_B_Rq immediately!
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

    # 2. Breakaway launch from prior -0.60 brake hold (apply_brake_rate_limit keeps accel=0.05 while
    #    apply_ford_standstill_breakaway_gas lifts gas >= 0.45): must release hydraulic brakes on tick 1!
    controller.frame = 2
    controller.brake_request = True
    controller.precharge_request = True
    controller.accel = -0.60
    command.actuators.accel = 0.40
    _, messages = controller.update(command.as_reader(), state, 40_000_000)
    parser.update([(40_000_000, [msg for msg in messages if msg[0] == 0x186])])
    self.assertEqual(parser.vl['ACCDATA']['AccBrkPrchg_B_Rq'], 0)
    self.assertEqual(parser.vl['ACCDATA']['AccBrkDecel_B_Rq'], 0)

    # 3. Safety gates: stock FCW / driver brake / invalid CAN still keep hydraulic brakes held at standstill!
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

  def test_manual_turn_coast_preserved_over_standstill_breakaway(self):
    from opendbc.bluepilot_lateral.hosts.starpilot.lateral import FrameInputs
    candidate = CAR.FORD_F_150_MK14
    fingerprint = gen_empty_fingerprint()
    fingerprint[0][0x5A] = 8
    fingerprint[2].update({0x3D6: 8, 0x186: 8})
    cp = CarInterface.get_params(candidate, fingerprint, [], True, False, False)
    state = CarState(cp)
    state.update(state.get_can_parsers(cp))
    controller = CarController(DBC[candidate], cp)
    parser = CANParser(DBC[candidate][Bus.pt], [('ACCDATA', 50)], controller.CAN.main)
    controller.bluepilot_inputs = SimpleNamespace(update=lambda: FrameInputs(), radar_valid=True, lead_one=None, lead_two=None)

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

    # Non-finite vLead inside 3.5..8 m must fail closed and withhold standstill breakaway.
    controller.manual_turn_coast_guard.reset()
    controller.bluepilot_inputs = SimpleNamespace(
      update=lambda: FrameInputs(), radar_valid=True, lead_one=(5.0, 0.0, float('nan')), lead_two=None,
    )
    state.out = structs.CarState(canValid=True, vEgo=0., vEgoRaw=0., standstill=True).as_reader()
    controller.frame = 16
    _, messages = controller.update(command.as_reader(), state, 180_000_000)
    parser.update([(180_000_000, [msg for msg in messages if msg[0] == 0x186])])
    self.assertLess(parser.vl['ACCDATA']['AccPrpl_A_Rq'], 0.65)

  def test_issue35_mache_ev_brake_blend_smooth_and_urgent_fast(self):
    """Issue #35: Mach-E EV brake rate limit blends smoothly across regen->friction while keeping urgent/FCW fast."""
    from opendbc.car.ford.carcontroller import apply_brake_rate_limit

    # 1. Pure motor regen entry (0.0 -> -1.75 at 10 m/s, dt=0.02): eases at -1.8 m/s^3 (-0.036 per tick)
    a_reg, g_reg = apply_brake_rate_limit(
      -1.75, -1.75, 0.0, 10.0, CAR.FORD_MUSTANG_MACH_E_MK1,
      stopping=False, standstill=False, fcw=False,
    )
    self.assertAlmostEqual(a_reg, -0.036, places=4)
    self.assertAlmostEqual(g_reg, -0.036, places=4)

    # 2. Friction-brake onset crossing -0.50 m/s^2 for everyday -1.75 m/s^2 stoplight braking:
    #    blends progressively (~3.0 m/s^3 -> -0.060/tick) instead of jumping straight to 5.8 m/s^3 (-0.116/tick)
    a_fric, _ = apply_brake_rate_limit(
      -1.75, -1.75, -0.50, 10.0, CAR.FORD_MUSTANG_MACH_E_MK1,
      stopping=False, standstill=False, fcw=False,
    )
    self.assertGreaterEqual(a_fric, -0.565)
    self.assertLess(a_fric, -0.545)

    # 3. Urgent / emergency braking (-2.50 m/s^2) retains full 14.0 m/s^3 ramp speed (-0.28/tick)
    a_urg, _ = apply_brake_rate_limit(
      -2.50, -2.50, -0.50, 10.0, CAR.FORD_MUSTANG_MACH_E_MK1,
      stopping=False, standstill=False, fcw=False,
    )
    self.assertAlmostEqual(a_urg, -0.78, places=4)

    # 4. FCW passes through instantaneously with zero rate-limit delay
    a_fcw, g_fcw = apply_brake_rate_limit(
      -2.50, -2.50, 0.0, 10.0, CAR.FORD_MUSTANG_MACH_E_MK1,
      stopping=False, standstill=False, fcw=True,
    )
    self.assertEqual((a_fcw, g_fcw), (-2.50, -2.50))


if __name__ == '__main__':
  unittest.main()
