from types import SimpleNamespace as NS
from unittest import TestCase
import math
import tempfile
from unittest.mock import patch

from openpilot.starpilot.longitudinal.enhanced_stop_braking import current_braking, distance_target, model_approach_target, smooth_handoff_target

BASE = 100_000_000_000
NOW = BASE+1_000_000_000


def inputs():
  class Messages(dict):
    pass
  sm = Messages(deviceState=NS(started=True,startedMonoTime=BASE),
                carState=NS(canValid=True,canTimeout=False,brakePressed=False,gasPressed=False),
                longitudinalPlan=NS(shouldStop=True,modelMonoTime=NOW-20_000_000),
                starpilotLongitudinalPlan=NS(version=1,forceStopBraking=True,driveStartMonoTime=BASE,
                  forceStopEpisodeMonoTime=BASE+1,modelMonoTime=NOW-20_000_000,sourcePlanMonoTime=NOW-10_000_000))
  sm.logMonoTime = dict.fromkeys(sm,NOW-10_000_000)
  sm.recv_time = dict.fromkeys(sm,(NOW-5_000_000)/1e9)
  sm.valid = dict.fromkeys(sm,True)
  sm.alive = dict.fromkeys(sm,True)
  sm.seen = dict.fromkeys(sm,True)
  return sm


class ForceStopBrakingTests(TestCase):
  def test_only_current_matching_stop_intent_qualifies(self):
    self.assertTrue(current_braking(inputs(),NOW))
    for field,value in [('version',0),('forceStopBraking',False),('driveStartMonoTime',BASE-1),
                        ('forceStopEpisodeMonoTime',BASE),('forceStopEpisodeMonoTime',NOW+1),
                        ('modelMonoTime',NOW-21_000_000),('sourcePlanMonoTime',NOW-11_000_000)]:
      with self.subTest(field=field,value=value):
        sm = inputs()
        setattr(sm['starpilotLongitudinalPlan'],field,value)
        self.assertFalse(current_braking(sm,NOW))

  def test_withdrawal_override_or_stale_source_keeps_original_stop(self):
    for field in ['brakePressed','gasPressed','canTimeout']:
      sm = inputs()
      setattr(sm['carState'],field,True)
      self.assertFalse(current_braking(sm,NOW))
    for name in inputs():
      for bad in ['seen','valid','alive']:
        sm = inputs()
        getattr(sm,bad)[name] = False
        self.assertFalse(current_braking(sm,NOW))
    sm = inputs()
    sm['longitudinalPlan'].shouldStop = False
    self.assertFalse(current_braking(sm,NOW))
    self.assertFalse(current_braking(inputs(),NOW+2_000_000_000))

  def test_distance_target_strengthens_with_less_room_or_more_latency(self):
    self.assertLess(distance_target(4.,0.,6.,.5),distance_target(4.,0.,12.,.5))
    self.assertLess(distance_target(4.,0.,12.,.5),distance_target(4.,0.,12.,.1))
    self.assertLessEqual(distance_target(4.,1.,12.,.5),distance_target(4.,0.,12.,.5))
    self.assertEqual(distance_target(4.,0.,0.,.5),-3.5)
    self.assertEqual(distance_target(4.,float('nan'),12.,.5),-3.5)
    self.assertEqual(distance_target(4.,0.,12.,-1.),-3.5)
    self.assertEqual(distance_target(0.,0.,0.,.5),0.)

  def test_issue21c_walking_pace_final_foot_never_slams_min_accel(self):
    # Issue #21c: at walking pace in the final foot (<= 0.6 m/s = 1.3 mph), 1/max(remaining, 0.01)
    # must stay smoothly bounded at -1.25 m/s^2 instead of snapping to -3.5 m/s^2.
    self.assertGreaterEqual(distance_target(0.6, -0.8, 0.52, 0.25, existing_brake=True), -1.25)
    self.assertGreaterEqual(distance_target(0.6, 0.0, 0.50, 0.25, existing_brake=False), -1.25)
    self.assertLessEqual(distance_target(0.6, -0.8, 0.52, 0.25, existing_brake=True), -0.4)
    # Smoothly ramps authority back up between 0.6 and 1.8 m/s and retains full -3.5 m/s^2 at >= 1.8 m/s
    mid = distance_target(1.2, 0.0, 0.50, 0.25, existing_brake=False)
    self.assertAlmostEqual(mid, -2.375, places=4)
    self.assertEqual(distance_target(1.8, 0.0, 0.50, 0.25, existing_brake=False), -3.5)

  def test_model_stop_handoff_softens_only_while_there_is_braking_reserve(self):
    speed, accel, delay = 15.2, -.88, .55
    distance = 87.
    target = distance_target(speed, accel, distance, delay)
    eased = model_approach_target(target, -.91, speed, accel, distance, delay, 0., .05)
    self.assertAlmostEqual(eased, -.985)
    self.assertEqual(model_approach_target(target, -.91, speed, accel, distance, delay, .6, .05), target)
    self.assertEqual(model_approach_target(target, -.91, speed, accel, distance, delay, None, .05), target)
    close = distance_target(speed, accel, 60., delay)
    self.assertEqual(model_approach_target(close, -.91, speed, accel, 60., delay, 0., .05), close)

  def test_cycle14_smooth_handoff_target_progressive_slew_and_early_envelope(self):
    # 1. Comfortable approach (should_stop=False): stays completely silent (None) so strong models stop cleanly.
    self.assertIsNone(smooth_handoff_target(8.5, -2.0, 22.0, 0.20, -2.0, 0.05, should_stop=False))
    # 2. Late-braking hot approach (v=10.1 m/s at 14.0 m): activates smooth early safety envelope instead of waiting for 4.5 m cliff!
    early = smooth_handoff_target(10.1, -2.0, 14.0, 0.20, -2.2, 0.05, should_stop=False)
    self.assertIsNotNone(early)
    assert early is not None
    self.assertLess(early, -2.2)
    self.assertGreaterEqual(early, -2.2 - 3.4 * 0.05 - 1e-6)
    # 3. Handoff at v >= 2.5 m/s (old slew-bypass bug): progressive jerk limit prevents 1-tick -2.60 -> -3.50 slam!
    handoff = smooth_handoff_target(5.5, -2.6, 3.7, 0.20, -2.6, 0.05, should_stop=True)
    self.assertIsNotNone(handoff)
    assert handoff is not None
    self.assertGreaterEqual(handoff, -2.6 - 4.5 * 0.05 - 1e-6)
    self.assertGreater(handoff, -3.5)
    # 4. FCW still retains immediate un-slewed emergency authority.
    self.assertEqual(smooth_handoff_target(5.5, -2.6, 3.7, 0.20, -2.6, 0.05, should_stop=True, fcw=True), -3.5)

  def test_cycle17_stop_sign_anti_pumping_ieee754_and_bidirectional_slew(self):
    """Issue #24a: no IEEE-754 zero-collapse and bidirectional jerk limiting prevents 1 Hz brake pumping."""
    # 1. IEEE-754 guard: speed + (-speed/delay)*delay == +1.4e-17 must never return 0.0 m/s^2.
    for v_cm in range(6, 120):
      v = v_cm * 0.01
      cmd = distance_target(v, -v / 0.20 - 0.5, 3.0, 0.20, existing_brake=True)
      self.assertLessEqual(cmd, -0.4)
    # 2. Post-handoff upward brake release must be smoothly slew-limited (no -1.80 -> -0.17 dump).
    up = smooth_handoff_target(1.8, -1.8, 4.4, 0.20, -1.8, 0.05, should_stop=True)
    self.assertIsNotNone(up)
    assert up is not None
    self.assertLessEqual(up, -1.8 + 1.5 * 0.05 + 1e-6)
    # 3. Approach envelope uses monotone kinematic demand (no a_ego feedback ON/OFF chatter).
    v, d, a_real, a_kf, a_prev = 12.0, 32.0, 0.0, 0.0, 0.0
    dt, q, on_off, was_on = 0.05, [0.0, 0.0, 0.0], 0, False
    for _ in range(220):
      if v <= 0.05:
        break
      should_stop = d <= 4.5
      sh = smooth_handoff_target(v, a_kf, max(0.0, d * 0.93 - 0.15), 0.20, a_prev, dt, should_stop=should_stop)
      if not should_stop and (sh is not None) != was_on:
        on_off += 1
      was_on = sh is not None
      a_cmd = sh if (should_stop and sh is not None) else (min(-2.0, sh) if sh is not None else -2.0)
      q.append(a_cmd)
      a_real += (dt / (0.22 + dt)) * (q.pop(0) - a_real)
      a_kf += (dt / (0.10 + dt)) * (a_real - a_kf)
      v = max(0.0, v + a_real * dt)
      d -= v * dt
      a_prev = a_cmd
    self.assertLessEqual(on_off, 2)
    self.assertGreater(d, 0.0)


class NativeForceStopBrakingTests(TestCase):
  def test_actual_inputs_control_hold_and_can_request(self):
    from openpilot.cereal import messaging
    from openpilot.common.params import Params
    from openpilot.selfdrive.controls.lib.longcontrol import LongControl, LongCtrlState
    from openpilot.starpilot.longitudinal.inputs import LongitudinalInputs
    from openpilot.starpilot.longitudinal.tests.test_ioniq6_start import candidate, car_state
    from opendbc.can.packer import CANPacker
    from opendbc.car.hyundai.hyundaicanfd import create_acc_control
    from opendbc.car.hyundai.ioniq6_longitudinal import Ioniq6LongitudinalPolicy

    stock,cp = candidate()
    sm = inputs()
    sm.all_checks = lambda names: all(sm.valid.get(name,False) for name in names)
    stop = messaging.new_message('starpilotLongitudinalPlan',valid=True)
    stop.logMonoTime = NOW-10_000_000
    for key,value in vars(sm['starpilotLongitudinalPlan']).items():
      setattr(stop.starpilotLongitudinalPlan,key,value)
    plan = messaging.new_message('longitudinalPlan',valid=True)
    plan.logMonoTime = NOW-10_000_000
    plan.longitudinalPlan.modelMonoTime = NOW-20_000_000
    plan.longitudinalPlan.shouldStop = True
    sm['starpilotLongitudinalPlan'] = messaging.log_from_bytes(stop.to_bytes()).starpilotLongitudinalPlan
    sm['longitudinalPlan'] = messaging.log_from_bytes(plan.to_bytes()).longitudinalPlan
    car = car_state(speed=4.,standstill=False)
    sm['carState'] = car
    with tempfile.TemporaryDirectory() as directory:
      reader = LongitudinalInputs(cp,Params(directory),lambda:sm)
      self.assertIn('starpilotLongitudinalPlan',reader.optional_services)
      with patch('openpilot.starpilot.longitudinal.inputs.time.monotonic_ns',return_value=NOW):
        context = reader.context(True)
      self.assertTrue(context.force_stop_braking)
      control = LongControl(cp)
      control.long_control_state = LongCtrlState.pid
      control.last_output_accel = -1.5
      result = control.update(True,car,-.8,True,(-3.5,2.),context=context)
      self.assertAlmostEqual(result,-.8)
      self.assertEqual(control.long_control_state,LongCtrlState.stopping)
      strong = control.update(True,car,-3.,True,(-3.5,2.),context=context)
      self.assertEqual(strong,-3.)
      self.assertTrue(math.isfinite(control.update(True,car,math.nan,True,(-3.5,2.),context=context)))
      with patch('openpilot.starpilot.longitudinal.inputs.time.monotonic_ns',return_value=NOW+200_000_000):
        stale = reader.context(True)
      self.assertFalse(stale.force_stop_braking)
      control.last_output_accel = -.8
      self.assertLess(control.update(True,car,-.8,True,(-3.5,2.),context=stale),-.8)
      stopped = car_state()
      control.last_output_accel = -1.5
      self.assertLess(control.update(True,stopped,0.,True,(-3.5,2.),context=context),-1.5)
      policy = Ioniq6LongitudinalPolicy()
      request = policy.update(0,active=True,override=False,accel=-.8,speed=4.,measured_accel=-1.5,
                              control_state=LongCtrlState.stopping,last_sent_accel=-1.5)
      packet = create_acc_control(CANPacker('hyundai_canfd_generated'),NS(ECAN=1),True,-1.5,request.accel,
                                  request.stopping,False,40.,NS(leadDistanceBars=2),direct_accel=True)
      bits = int.from_bytes(packet[1],'little')
      self.assertEqual((bits>>184)&1,1)
      self.assertEqual((bits>>68)&7,1)
      normal = LongControl(stock)
      normal.long_control_state = LongCtrlState.pid
      normal.last_output_accel = -1.5
      self.assertLess(normal.update(True,car,-.8,True,(-3.5,2.),context=context),-1.5)


def pe_pair():
  from opendbc.car.hyundai.tests.test_ioniq5pe_stock import params
  from opendbc.car.hyundai.ioniq5pe_long_profile import candidate
  stock = params()
  return stock, candidate(stock, enabled=True, is_release=False)


class Ioniq5PEDistanceBrakingTests(TestCase):
  def test_only_the_existing_sealed_pe_owner_is_admitted(self):
    from openpilot.starpilot.longitudinal.enhanced_stop_braking import eligible
    stock, cp = pe_pair()
    self.assertFalse(eligible(stock))
    self.assertTrue(eligible(cp))
    for field, value in [('passive', True), ('dashcamOnly', True), ('notCar', True),
                         ('pcmCruise', True), ('openpilotLongitudinalControl', False),
                         ('alphaLongitudinalAvailable', False), ('alternativeExperience', 1),
                         ('longitudinalActuatorDelay', math.nan)]:
      with self.subTest(field=field):
        _, invalid = pe_pair()
        setattr(invalid, field, value)
        self.assertFalse(eligible(invalid))
    _, invalid = pe_pair()
    invalid.safetyConfigs[0].safetyParam = 0x5491
    self.assertFalse(eligible(invalid))

  def test_real_inputs_and_control_keep_the_pe_stop_without_ioniq6_start(self):
    from openpilot.common.params import Params
    from openpilot.selfdrive.controls.lib.longcontrol import LongControl, LongCtrlState
    from openpilot.starpilot.longitudinal.inputs import LongitudinalInputs
    from openpilot.starpilot.longitudinal.tests.test_ioniq6_start import car_state
    from opendbc.can.packer import CANPacker
    from opendbc.car.hyundai.hyundaicanfd import CanBus, create_acc_control
    stock, cp = pe_pair()
    sm = inputs()
    sm.all_checks = lambda names: all(sm.valid.get(name, False) for name in names)
    state = car_state(speed=4., standstill=False)
    sm['carState'] = state
    with tempfile.TemporaryDirectory() as directory:
      reader = LongitudinalInputs(cp, Params(directory), lambda: sm)
      self.assertFalse(reader.ioniq6_start_enabled)
      self.assertIn('starpilotLongitudinalPlan', reader.optional_services)
      if reader.ev9_long_enabled:
        self.assertIn('slcState', reader.optional_services)
      with patch('openpilot.starpilot.longitudinal.inputs.time.monotonic_ns', return_value=NOW):
        context = reader.context(True)
      self.assertTrue(context.force_stop_braking)
      control = LongControl(cp)
      self.assertIsNone(control.extension.ioniq6_start)
      control.long_control_state = LongCtrlState.pid
      control.last_output_accel = -1.5
      output = control.update(True, state, -.8, True, (-3.5, 2.), context=context)
      self.assertAlmostEqual(output, -.8)
      self.assertEqual(control.long_control_state, LongCtrlState.stopping)
      packet = create_acc_control(CANPacker('hyundai_canfd_generated'), CanBus(cp), True,
                                  -1.5, output, True, False, 40., NS(leadDistanceBars=2))
      self.assertEqual((int.from_bytes(packet[1], 'little') >> 184) & 1, 1)
      with patch('openpilot.starpilot.longitudinal.inputs.time.monotonic_ns', return_value=NOW+200_000_000):
        stale = reader.context(True)
      self.assertFalse(stale.force_stop_braking)
      control.last_output_accel = -.8
      self.assertLess(control.update(True, state, -.8, True, (-3.5, 2.), context=stale), -.8)
      normal = LongControl(stock)
      normal.long_control_state = LongCtrlState.pid
      normal.last_output_accel = -1.5
      self.assertLess(normal.update(True, state, -.8, True, (-3.5, 2.), context=context), -1.5)


class KonaDistanceBrakingTests(TestCase):
  def test_exact_profile_keeps_the_stop_line_and_uses_delivered_braking(self):
    from dataclasses import replace

    from opendbc.car.hyundai.tests.test_kona_ccnc_long_aol import CARS, kona_params
    from openpilot.starpilot.longitudinal.enhanced_stop import EnhancedStop, vehicle_tune
    from openpilot.starpilot.longitudinal.enhanced_stop_braking import eligible, kona_eligible
    from openpilot.starpilot.longitudinal.tests.test_force_stop import frame

    cp = kona_params(CARS[0])
    cp.alternativeExperience = 32
    cp.safetyConfigs[0].safetyParam = 0x1C0C
    self.assertTrue(eligible(cp) and kona_eligible(cp))
    cp.safetyConfigs[0].safetyParam = 0x0C0C
    self.assertFalse(eligible(cp))
    current, new = EnhancedStop(), EnhancedStop()
    tune = vehicle_tune(str(cp.carFingerprint))
    for force in (current, new):
      force.forcing = True
      force.distance = force.distance_cap = 6.2
    sample = frame(20, speed_mps=3.58, horizon_m=23.1, light=True)
    legacy = current.step(sample, tune)
    candidate = new.step(sample, replace(tune, distance_handoff=True))
    self.assertEqual(legacy.should_stop, candidate.should_stop)
    self.assertEqual(legacy.tracked_distance_m, candidate.tracked_distance_m)
    self.assertEqual(legacy.speed_ceiling_mps, candidate.speed_ceiling_mps)
    self.assertTrue(candidate.should_stop)
    self.assertIsNotNone(candidate.obstacle_m)
    delivered, speed = -1.3, 3.58
    command = distance_target(speed, delivered, candidate.obstacle_m, .55, existing_brake=True)
    self.assertAlmostEqual(command, -1.2, delta=.15)
    self.assertLess(distance_target(speed, 0., candidate.obstacle_m, .55, existing_brake=True), -1.8)
    self.assertEqual(distance_target(speed, 0., .5, .55, existing_brake=True), -3.5)
