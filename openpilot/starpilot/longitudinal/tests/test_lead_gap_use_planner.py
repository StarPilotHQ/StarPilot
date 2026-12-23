import unittest
from unittest.mock import patch

from opendbc.car.ford.interface import CarInterface as FordInterface
from opendbc.car.ford.values import CAR as FORD
from openpilot.selfdrive.controls.lib import longitudinal_planner as planner_module
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib import long_mpc as m
from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner
from openpilot.starpilot.longitudinal.tests.test_model_lead_trajectory import BOOT_OFFSET, NOW, inputs


class TestLeadGapUsePlanner(unittest.TestCase):
  def setUp(self):
    clock = patch.object(m, '_model_lead_clock_pair_ns', return_value=(NOW, NOW + BOOT_OFFSET))
    clock.start()
    self.addCleanup(clock.stop)

  def run_planner(self, distance, v_lead, a_lead, *, enabled=True, car=FORD.FORD_F_150_LIGHTNING_MK1, gas=False):
    cp = FordInterface.get_non_essential_params(car)
    cp.openpilotLongitudinalControl = True
    planner = LongitudinalPlanner(cp, init_v=30.)
    if not enabled:
      planner.lead_gap_use = None
    sm, _ = inputs()
    sm['carState'].vEgo = 30.
    sm['carState'].gasPressed = gas
    sm['modelV2'].velocity.x = [30.]
    lead = sm['radarState'].leadOne
    lead.dRel, lead.vLead, lead.vLeadK, lead.vRel, lead.aLeadK = distance, v_lead, v_lead, v_lead - 30., a_lead
    sm['radarState'].leadTwo.present = False
    for _ in range(20):
      planner.update(sm)
    return planner

  def test_lightning_brakes_softer_with_room_and_the_same_without(self):
    for name, lead, softer in (('room', (80., 27., -1.5), True), ('tight', (35., 24., -4.), False)):
      with self.subTest(name):
        plan, stock = self.run_planner(*lead), self.run_planner(*lead, enabled=False)
        if softer:
          self.assertGreater(plan.mpc.a_solution[4], stock.mpc.a_solution[4] + .1)
        else:
          self.assertEqual(plan.mpc.a_solution.tolist(), stock.mpc.a_solution.tolist())

  def test_warning_keeps_the_measured_lead(self):
    planner = self.run_planner(80., 27., -1.5)
    with patch.object(planner.mpc, 'process_lead', wraps=planner.mpc.process_lead) as process:
      sm, _ = inputs()
      planner.mpc.update(sm['radarState'], lead_brake_scales=(.4, 1.))
    self.assertEqual([call.kwargs.get('brake_scale') for call in process.call_args_list], [None, None, .4])

  def test_only_the_lightning_holds_speed_toward_a_camera_only_lead(self):
    for car, used in ((FORD.FORD_F_150_LIGHTNING_MK1, True), (FORD.FORD_MUSTANG_MACH_E_MK1, False)):
      with self.subTest(car=str(car)), patch.object(planner_module, 'camera_lead_ceiling', return_value=-.25) as ceiling:
        planner = self.run_planner(80., 27., -1.5, car=car)
        self.assertEqual(ceiling.called, used)
        self.assertEqual(planner.output_a_target == -.25, used)

  def test_gas_and_other_fords_keep_native_following(self):
    self.assertEqual(self.run_planner(80., 27., -1.5, gas=True).lead_gap_use.borrow, 0.)
    self.assertIsNone(self.run_planner(80., 27., -1.5, car=FORD.FORD_MUSTANG_MACH_E_MK1).lead_gap_use)


if __name__ == '__main__':
  unittest.main()
