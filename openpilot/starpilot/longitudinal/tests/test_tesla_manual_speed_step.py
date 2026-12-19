import unittest
from unittest.mock import Mock

from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner
from openpilot.starpilot.controllers.coast import CoastPlan
from openpilot.starpilot.longitudinal.tests.test_cruise_ceiling import V_EGO, messages
from opendbc.car.tesla.interface import CarInterface
from opendbc.car.tesla.values import CAR


class TestTeslaManualSpeedStep(unittest.TestCase):
  def setup_planner(self):
    cp = CarInterface.get_non_essential_params(CAR.TESLA_MODEL_Y)
    cp.openpilotLongitudinalControl = True
    return LongitudinalPlanner(cp, init_v=V_EGO)

  def update(self, planner, frame, cruise_kph, *, gas=False, lead=False, force=False, accel=0.0, brake=False, off=False, faster=False, speed=V_EGO):
    sm, _ = messages(lead=lead, force=force)
    sm['carState'].vCruise = cruise_kph
    sm['carState'].vEgo = speed
    sm['carState'].standstill = speed == 0.
    sm['carState'].canValid = True
    sm['carState'].gasPressed = gas
    sm['carState'].brakePressed = brake
    sm['carState'].aEgo = accel
    sm['carState'].cruiseState.enabled = True
    if gas or off:
      sm['controlsState'].longControlState = 'off'
    sm['carControl'].longActive = not (gas or off)
    idle_coast = Mock(sample=Mock(return_value=CoastPlan()))
    planner.update(sm, now_ns=1_000_000_000 + frame * 50_000_000, wheel_coast=(idle_coast, None), faster_lead_takeoff=faster)

  def test_manual_up_and_down(self):
    for speed in (65, 79):
      with self.subTest(speed=speed):
        planner = self.setup_planner()
        for frame in range(20):
          self.update(planner, frame, 72)
        previous = planner.a_cruise
        self.update(planner, 20, speed)
        self.assertGreater(abs(planner.a_cruise - previous), 0.0)
        self.assertLessEqual(abs(planner.a_cruise - previous), 0.013)
        self.assertLessEqual(abs(planner.output_a_target - previous), 0.013)

  def test_small_positive_accel_eases_into_manual_slowdown(self):
    planner = self.setup_planner()
    self.update(planner, 0, 72)
    planner.a_cruise = planner.output_a_target = 0.08
    self.update(planner, 1, 65)
    self.assertAlmostEqual(planner.output_a_target, 0.0675)
    self.assertGreater(planner.manual_cruise_step_until_ns, 4_000_000_000)

  def test_pedal_lead_and_forced_decel_cancel_ramp(self):
    for blocker in ('gas', 'lead', 'force'):
      with self.subTest(blocker=blocker):
        planner = self.setup_planner()
        for frame in range(20):
          self.update(planner, frame, 72)
        self.update(planner, 20, 79)
        self.assertGreater(planner.manual_cruise_step_until_ns, 0)
        self.update(planner, 21, 79, **{blocker: True})
        self.assertEqual(planner.manual_cruise_step_until_ns, 0)
        if blocker != 'gas':
          for frame in range(22, 32):
            self.update(planner, frame, 79, **{blocker: True})
          self.assertLess(planner.output_a_target, 0.0)


  def test_lead_takeoff_preference_does_not_surge_when_empty_road_hold_releases(self):
    planner = self.setup_planner()
    planner.a_cruise = 2.5
    planner.output_a_target = .05
    self.update(planner, 0, 65, faster=True, speed=0.)
    self.assertFalse(planner.output_should_stop)
    self.assertGreaterEqual(planner.output_a_target, .05)
    self.assertAlmostEqual(planner.output_a_target, .13)
