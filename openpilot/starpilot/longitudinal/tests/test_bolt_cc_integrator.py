from openpilot.starpilot.longitudinal.tests.extension_helpers import extension_state
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.gm.interface import CarInterface
from opendbc.car.gm.values import CAR
from opendbc.car.gm.bolt_cc import BoltCcLongitudinalPolicy
from opendbc.car.gm.longitudinal import GMPedalLongitudinalPolicy
from openpilot.cereal import log, messaging
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.controls.lib.longcontrol import LongControl
from openpilot.starpilot.longitudinal.extension import LongitudinalContext
from openpilot.starpilot.longitudinal.inputs import LongitudinalInputs
from openpilot.starpilot.longitudinal.tests.test_cruise_ceiling import messages


def params(identity, pedal=False):
  fingerprint = gen_empty_fingerprint()
  fingerprint[2][0x320] = 8
  fingerprint[2][0x180] = 4
  if pedal:
    fingerprint[0][0x201] = 6
  return CarInterface.get_params(identity, fingerprint, [], False, False, False)


class TestBoltCcIntegrator(unittest.TestCase):
  def test_mild_cruise_correction_retains_pedal_integrator_only_with_current_evidence(self):
    cp = params(CAR.CHEVROLET_BOLT_CC_2018_2021, pedal=True)
    sm, _ = messages()
    plan = log.LongitudinalPlan.new_message(aTarget=-.06, allowThrottle=True, longitudinalPlanSource='cruise')
    device = messaging.new_message('deviceState').deviceState
    device.started, device.startedMonoTime = True, 1_000_000_000
    state = sm['carState']
    state.canValid, state.vCruise, state.vEgo, state.aEgo = True, 123.9, 34.483, .292
    sm.update(longitudinalPlan=plan, deviceState=device)
    inputs = LongitudinalInputs.__new__(LongitudinalInputs)
    inputs.messages = lambda: sm
    for checks, lead, target, source, stop, permitted in (
      (True, False, -.06, 'cruise', False, True),
      (False, False, -.06, 'cruise', False, False),
      (True, True, -.06, 'cruise', False, False),
      (True, False, -.20, 'cruise', False, False),
      (True, False, -.06, 'e2e', False, False),
      (True, False, -.06, 'cruise', True, False),
    ):
      plan.hasLead, plan.aTarget, plan.longitudinalPlanSource, plan.shouldStop = lead, target, source, stop
      with patch('openpilot.starpilot.longitudinal.inputs.time.monotonic_ns', return_value=2_000_000_000), \
           patch('openpilot.starpilot.longitudinal.inputs.fresh_service', return_value=checks):
        settle = inputs._bolt_cruise_settle()
      self.assertEqual(settle, permitted)
      controller = LongControl(cp)
      controller.pid.i = .34
      controller.update(True, state, target, stop, (-3., 2.), context=LongitudinalContext(bolt_cruise_settle=settle))
      if permitted:
        self.assertGreater(controller.pid.i, .32)
      else:
        self.assertLess(controller.pid.i, .19)
    plan.shouldStop = False
    sm['radarState'].leadTwo.present = True
    with patch('openpilot.starpilot.longitudinal.inputs.fresh_service', return_value=True):
      self.assertFalse(inputs._bolt_cruise_settle())

  def test_actual_longcontrol_reduces_stale_positive_integrator_during_deceleration(self):
    for identity in (CAR.CHEVROLET_BOLT_CC_2017, CAR.CHEVROLET_BOLT_CC_2018_2021, CAR.CHEVROLET_BOLT_CC_2022_2023):
      controller = LongControl(params(identity))
      self.assertIsInstance(extension_state(controller, 'vehicle_policy'), BoltCcLongitudinalPolicy)
      controller.pid.i = 0.8
      state = structs.CarState.new_message()
      state.vEgo, state.aEgo = 28.0, 0.2
      output = controller.update(True, state, -0.2, False, (-3.0, 2.0))
      expected_i = 0.8 * 0.46 + controller.pid.k_i * DT_CTRL * -0.4
      self.assertAlmostEqual(controller.pid.i, expected_i)
      self.assertAlmostEqual(output, 2.0 * -0.4 + expected_i - 0.2)
      controller.reset()
      self.assertEqual(controller.pid.i, 0.0)

  def test_actual_longcontrol_caps_positive_command_on_negative_target(self):
    controller = LongControl(params(CAR.CHEVROLET_BOLT_CC_2018_2021))
    controller.pid.i = 2.0
    state = structs.CarState.new_message()
    state.vEgo, state.aEgo = 28.0, 0.16
    output = controller.update(True, state, -0.2, False, (-3.0, 2.0))
    self.assertAlmostEqual(output, 0.04)

  def test_active_pedal_retains_its_existing_policy_and_creep_exclusion(self):
    controller = LongControl(params(CAR.CHEVROLET_BOLT_CC_2018_2021, pedal=True))
    self.assertIsInstance(extension_state(controller, 'vehicle_policy'), GMPedalLongitudinalPolicy)
    policy = BoltCcLongitudinalPolicy()
    pid = SimpleNamespace(i=0.8)
    policy.prepare_pid(pid, -0.2, -0.4, 0.35, 0, (-3, 2))
    self.assertEqual(pid.i, 0.8)
    self.assertEqual(policy.shape_output(0.3, -0.2, -0.4, 0.35), 0.3)
    controller.pid.i = 0.8
    extension_state(controller, 'vehicle_policy').prepare_pid(controller.pid, -0.2, -0.4, 28.0, 0, (-3, 2))
    self.assertAlmostEqual(controller.pid.i, 0.368)
