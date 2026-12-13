from types import SimpleNamespace
import unittest

from opendbc.car import structs
from openpilot.starpilot.longitudinal.extension import LongitudinalContext, LongitudinalExtension
from openpilot.starpilot.longitudinal.inputs import LongitudinalInputs

LongCtrlState = structs.CarControl.Actuators.LongControlState


class TestFordPcmResumeGuard(unittest.TestCase):
  def _ford_cp(self):
    return structs.CarParams(brand="ford", openpilotLongitudinalControl=True, autoResumeSng=True)

  def _standstill_cs(self):
    cs = structs.CarState(vEgo=0.0, standstill=True, canValid=True)
    cs.cruiseState.available = True
    cs.cruiseState.enabled = True
    cs.cruiseState.standstill = True
    cs.gearShifter = structs.CarState.GearShifter.drive
    return cs

  def test_fails_closed_without_fresh_leads_and_blocks_stopped_close_lead(self):
    ext = LongitudinalExtension(self._ford_cp())
    self.assertTrue(ext.ford_pcm_resume)
    cs = self._standstill_cs()

    # Missing / stale radar leads (None) must fail closed and keep stopping.
    for _ in range(20):
      state = ext.transition(LongCtrlState.stopping, LongCtrlState.stopping, True, cs, 0.5, False,
                             (-3.5, 2.0), context=LongitudinalContext(leads=None))
      self.assertEqual(state, LongCtrlState.stopping)

    # Stopped lead within 5.2 m must block release even with sustained positive a_target.
    stopped_lead = SimpleNamespace(present=True, dRel=4.0, vLead=0.0)
    for _ in range(20):
      state = ext.transition(LongCtrlState.stopping, LongCtrlState.stopping, True, cs, 0.5, False,
                             (-3.5, 2.0), context=LongitudinalContext(leads=(stopped_lead,)))
      self.assertEqual(state, LongCtrlState.stopping)

    # Fresh clear radar leads release cleanly on tick 12 (0.12 s confirmation).
    clear_lead = SimpleNamespace(present=False, dRel=0.0, vLead=0.0)
    ctx_clear = LongitudinalContext(leads=(clear_lead, clear_lead))
    for _ in range(11):
      state = ext.transition(LongCtrlState.stopping, LongCtrlState.stopping, True, cs, 0.5, False,
                             (-3.5, 2.0), context=ctx_clear)
      self.assertEqual(state, LongCtrlState.stopping)
    state = ext.transition(LongCtrlState.stopping, LongCtrlState.stopping, True, cs, 0.5, False,
                           (-3.5, 2.0), context=ctx_clear)
    self.assertEqual(state, LongCtrlState.pid)

  def test_longitudinal_inputs_populates_ford_standstill_leads(self):
    cs = self._standstill_cs()
    stopped_lead = SimpleNamespace(present=True, dRel=4.0, vLead=0.0)
    inputs = LongitudinalInputs.__new__(LongitudinalInputs)
    for name in (
      'ev9_long_enabled', 'blended_longitudinal_enabled', 'toyota_sienna_replay',
      'toyota_sienna_production', 'toyota_corolla_stop', 'toyota_pedal_resume',
      'ioniq6_start_enabled', 'gm_start_enabled', 'gm_volt_enabled', 'gm_euv_enabled',
      'bolt_cruise_settle', 'gm_cc_enabled', 'gm_cc_stop_enabled', 'gm_ascm_enabled',
      'gm_suburban_enabled', 'force_stop_distance_braking', 'takeoff_enabled',
    ):
      setattr(inputs, name, False)
    inputs.ford_pcm_resume = True
    inputs.gm_cc_evidence = None

    class FakeSM:
      def __getitem__(self, key):
        return {"carState": cs, "selfdriveState": SimpleNamespace(experimentalMode=False)}[key]

      def all_checks(self, _):
        return True

    inputs.messages = lambda: FakeSM()
    inputs._ford_leads = lambda: (stopped_lead,)
    self.assertIn('radarState', inputs.optional_services)
    ctx = inputs._vehicle_context(True)
    self.assertEqual(ctx.leads, (stopped_lead,))


if __name__ == '__main__':
  unittest.main()
