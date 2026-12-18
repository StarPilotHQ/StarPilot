from types import SimpleNamespace
import unittest

from opendbc.car import structs
from openpilot.starpilot.car.ford.bluepilot import RADAR_MAX_AGE_NS, _extract_radar_leads
from openpilot.starpilot.longitudinal.extension import LongitudinalContext, LongitudinalExtension
from openpilot.starpilot.longitudinal.inputs import LongitudinalInputs
from openpilot.starpilot.longitudinal.toyota_output_policy import Lead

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

    # Missing / empty radar leads must fail closed and keep stopping.
    for empty_leads in (None, ()):
      for _ in range(20):
        state = ext.transition(LongCtrlState.stopping, LongCtrlState.stopping, True, cs, 0.5, False,
                               (-3.5, 2.0), context=LongitudinalContext(leads=empty_leads))
        self.assertEqual(state, LongCtrlState.stopping)

    # Projected Lead (distance_m / speed_mps) stopped within 5.2 m must block release.
    stopped_lead = Lead(present=True, distance_m=4.0, lateral_m=0.0, speed_mps=0.0, accel_mps2=0.0)
    clear_lead = Lead(present=False, distance_m=0.0, lateral_m=0.0, speed_mps=0.0, accel_mps2=0.0)
    for _ in range(20):
      state = ext.transition(LongCtrlState.stopping, LongCtrlState.stopping, True, cs, 0.5, False,
                             (-3.5, 2.0), context=LongitudinalContext(leads=(stopped_lead, clear_lead)))
      self.assertEqual(state, LongCtrlState.stopping)

    # Malformed present lead lacking distance/speed fails closed.
    malformed = SimpleNamespace(present=True)
    for _ in range(20):
      state = ext.transition(LongCtrlState.stopping, LongCtrlState.stopping, True, cs, 0.5, False,
                             (-3.5, 2.0), context=LongitudinalContext(leads=(malformed, clear_lead)))
      self.assertEqual(state, LongCtrlState.stopping)

    # Active stock FCW must keep standstill hold latched even with clear radar and positive a_target.
    ctx_clear = LongitudinalContext(leads=(clear_lead, clear_lead))
    cs_fcw = self._standstill_cs()
    cs_fcw.stockFcw = True
    for _ in range(20):
      state = ext.transition(LongCtrlState.stopping, LongCtrlState.stopping, True, cs_fcw, 0.5, False,
                             (-3.5, 2.0), context=ctx_clear)
      self.assertEqual(state, LongCtrlState.stopping)

    # Fresh clear projected radar leads release cleanly on tick 12 (0.12 s confirmation).
    for _ in range(11):
      state = ext.transition(LongCtrlState.stopping, LongCtrlState.stopping, True, cs, 0.5, False,
                             (-3.5, 2.0), context=ctx_clear)
      self.assertEqual(state, LongCtrlState.stopping)
    state = ext.transition(LongCtrlState.stopping, LongCtrlState.stopping, True, cs, 0.5, False,
                           (-3.5, 2.0), context=ctx_clear)
    self.assertEqual(state, LongCtrlState.pid)

  def test_extract_radar_leads_enforces_freshness_window(self):
    now_ns = 10_000_000_000
    clear_rs = SimpleNamespace(
      radarErrors=SimpleNamespace(canError=False, radarFault=False, wrongConfig=False, radarUnavailableTemporary=False),
      leadOne=SimpleNamespace(present=False, dRel=0.0, vRel=0.0, vLead=0.0),
      leadTwo=SimpleNamespace(present=False, dRel=0.0, vRel=0.0, vLead=0.0),
    )

    class FakeRadarSM:
      def __init__(self, msg_ns, recv_s, *, seen=True, alive=True, valid=True):
        self.seen = {"radarState": seen}
        self.alive = {"radarState": alive}
        self.valid = {"radarState": valid}
        self.logMonoTime = {"radarState": msg_ns}
        self.recv_time = {"radarState": recv_s}

      def __getitem__(self, key):
        return clear_rs

    fresh_sm = FakeRadarSM(now_ns - 40_000_000, (now_ns - 20_000_000) / 1e9)
    self.assertEqual(_extract_radar_leads(fresh_sm, now_ns=now_ns), (True, None, None))

    stale_msg_sm = FakeRadarSM(now_ns - RADAR_MAX_AGE_NS - 1, (now_ns - 20_000_000) / 1e9)
    self.assertEqual(_extract_radar_leads(stale_msg_sm, now_ns=now_ns), (False, None, None))

    stale_recv_sm = FakeRadarSM(now_ns - 20_000_000, (now_ns - RADAR_MAX_AGE_NS - 1_000_000) / 1e9)
    self.assertEqual(_extract_radar_leads(stale_recv_sm, now_ns=now_ns), (False, None, None))

    missing_ts_sm = FakeRadarSM(None, None)
    self.assertEqual(_extract_radar_leads(missing_ts_sm, now_ns=now_ns), (False, None, None))

  def test_longitudinal_inputs_populates_ford_standstill_leads(self):
    cs = self._standstill_cs()
    stopped_lead = Lead(present=True, distance_m=4.0, lateral_m=0.0, speed_mps=0.0, accel_mps2=0.0)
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
