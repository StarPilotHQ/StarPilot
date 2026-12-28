"""Current CP eligibility and bounded Toyota target-shaping traces."""

import json
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from opendbc.car.toyota.interface import CarInterface
from opendbc.car.toyota.values import CAR, ToyotaFlags
from openpilot.cereal import messaging
from openpilot.common.test import require_value
from openpilot.starpilot.longitudinal.toyota_output_policy import Lead, ToyotaOutputPolicy, clock_pair_ns, eligible, leads_from_radar


class ToyotaOutputPolicyTests(unittest.TestCase):
  def test_resume_clock_pair_requires_real_boottime(self):
    clock = NS(monotonic_ns=iter((100, 102)).__next__, clock_gettime_ns=lambda _clock: 900, CLOCK_BOOTTIME=7)
    with patch('openpilot.starpilot.longitudinal.toyota_output_policy.time', clock):
      self.assertEqual(clock_pair_ns(), (101, 900))
    clock = NS(monotonic_ns=lambda: 100, clock_gettime_ns=lambda _clock: 900)
    with patch('openpilot.starpilot.longitudinal.toyota_output_policy.time', clock):
      self.assertIsNone(clock_pair_ns())

  def assert_target(self, actual: float | None, expected: float) -> None:
    self.assertIsNotNone(actual)
    assert actual is not None
    self.assertAlmostEqual(actual, expected)

  @staticmethod
  def cp(car):
    return CarInterface.get_non_essential_params(car)

  def test_actual_cp_eligibility_and_stock_gates(self):
    self.assertTrue(eligible(self.cp(CAR.TOYOTA_COROLLA_TSS2)))
    self.assertTrue(eligible(self.cp(CAR.TOYOTA_SIENNA_4TH_GEN)))
    self.assertFalse(eligible(self.cp(CAR.TOYOTA_SIENNA)))  # Current stock-PCM 3G.
    self.assertFalse(eligible(self.cp(CAR.TOYOTA_CAMRY_TSS2)))
    cp = self.cp(CAR.TOYOTA_COROLLA_TSS2)
    cp.openpilotLongitudinalControl = False
    self.assertFalse(eligible(cp))
    cp.openpilotLongitudinalControl = True
    cp.dashcamOnly = True
    self.assertFalse(eligible(cp))
    self.assertFalse(eligible(NS(brand='toyota', carFingerprint=CAR.TOYOTA_COROLLA_TSS2)))

  def test_corolla_release_brake_bypass_and_reset(self):
    policy = ToyotaOutputPolicy(self.cp(CAR.TOYOTA_COROLLA_TSS2))
    self.assert_target(policy.target(1.0, 1.0, False, 0.0), 0.03225806451612903)
    self.assert_target(policy.target(1.0, 1.0, False, 0.0), 0.06347554630593132)
    self.assertEqual(policy.target(-1.0, 1.0, False, 0.0), -1.0)  # Hard braking bypass.
    self.assertEqual(policy.target(0.5, 1.0, True, -1.0), 0.5)  # Stop clears prior filter.
    self.assert_target(policy.target(1.0, 1.0, False, -0.5), -0.45161290322580644)
    policy.reset()
    self.assert_target(policy.target(1.0, 1.0, False, 0.0), 0.03225806451612903)

  def test_corolla_standstill_release_skips_unwind(self):
    policy = ToyotaOutputPolicy(self.cp(CAR.TOYOTA_COROLLA_TSS2))
    self.assertGreaterEqual(require_value(policy.target(0.1, 0.0, False, -2.0, release_brake=True)), 0.0)
    policy.reset()
    self.assert_target(policy.target(0.1, 0.5, False, -2.0, release_brake=True), -2.0 + 0.01 / 0.31 * 2.1)
    policy.reset()
    self.assertLess(require_value(policy.target(0.1, 0.0, False, -2.0)), -1.5)

  def test_corolla_breakaway_floor_only_at_standstill_with_known_clear_leads(self):
    clear = (Lead(False, 0.0, 0.0, 0.0, 0.0), Lead(False, 0.0, 0.0, 0.0, 0.0))
    policy = ToyotaOutputPolicy(self.cp(CAR.TOYOTA_COROLLA_TSS2))
    self.assertLess(require_value(policy.target(0.2, 0.0, False, -2.0, leads=clear, release_brake=True)), 1.0)
    policy.reset()
    policy.go_frames = 8
    self.assertEqual(policy.target(0.2, 0.0, False, -2.0, leads=clear, release_brake=True), 1.0)
    self.assertLess(require_value(policy.target(0.2, 0.5, False, 1.0, leads=clear)), 1.0)
    policy.go_frames = 0
    policy.reset()
    self.assertLess(require_value(policy.target(0.1, 0.0, False, 0.0, leads=clear)), 1.0)
    policy.reset()
    self.assertLess(require_value(policy.target(0.2, 0.0, False, 0.0)), 1.0)
    policy.reset()
    self.assertEqual(policy.target(0.2, 0.0, True, -2.0, leads=clear), 0.2)
    stopped = (Lead(True, 5.0, 0.0, 0.0, 0.0),)
    policy.reset()
    self.assertLess(require_value(policy.target(0.2, 0.0, False, 0.0, leads=stopped)), 1.0)
    moving = (Lead(True, 6.0, 0.0, 1.0, 0.5),)
    policy.reset()
    self.assertEqual(policy.target(0.2, 0.0, False, 0.0, leads=moving), 1.0)

  def test_corolla_ignores_a_weak_go_and_launches_firmly_once_confirmed(self):
    clear = (Lead(False, 0.0, 0.0, 0.0, 0.0), Lead(False, 0.0, 0.0, 0.0, 0.0))
    policy = ToyotaOutputPolicy(self.cp(CAR.TOYOTA_COROLLA_TSS2))
    for a_target in (0.14, 0.16, 0.14, 0.25, 0.14):
      self.assertFalse(policy.observe_go(a_target, 0.0, False, clear))
      self.assertLess(require_value(policy.target(a_target, 0.0, False, 0.0, leads=clear)), 1.0)
    for _ in range(7):
      self.assertFalse(policy.observe_go(0.25, 0.0, False, clear))
    policy.observe_go(0.25, 0.0, True, clear)
    for frame in range(8):
      self.assertEqual(policy.observe_go(0.25, 0.0, False, clear), frame == 7)
    self.assertEqual(policy.target(0.3, 0.0, False, -0.8, leads=clear), 1.5)
    self.assertTrue(policy.observe_go(0.1, 2.0, False, clear))
    self.assertEqual(policy.target(0.1, 2.0, False, 1.5, leads=clear), 1.5)
    self.assertLess(require_value(policy.target(0.1, 2.0, False, 0.5, leads=(Lead(True, 9.0, 0.0, 0.0, 0.0),))), 1.5)
    self.assertFalse(policy.observe_go(0.0, 2.0, False, clear))
    self.assertLess(require_value(policy.target(0.1, 2.0, False, 0.5, leads=clear)), 1.5)

    near = (Lead(True, 9.0, 0.0, 0.0, 0.0),)
    for speed, should_stop, leads, interrupted in ((1.0, True, clear, False), (1.0, False, clear, True), (4.2, False, clear, False),
                                                   (1.0, False, near, False), (1.0, False, None, False)):
      policy = ToyotaOutputPolicy(self.cp(CAR.TOYOTA_COROLLA_TSS2))
      for _ in range(8):
        policy.observe_go(0.25, 0.0, False, clear)
      self.assertTrue(policy.launching)
      self.assertFalse(policy.observe_go(0.5, speed, should_stop, leads, interrupted=interrupted))

    policy = ToyotaOutputPolicy(self.cp(CAR.TOYOTA_COROLLA_TSS2))
    for _ in range(20):
      self.assertFalse(policy.observe_go(0.5, 0.0, False, (Lead(True, 6.0, 0.0, 1.0, 0.5),)))
    self.assertFalse(ToyotaOutputPolicy(self.cp(CAR.TOYOTA_SIENNA_4TH_GEN)).observe_go(0.5, 0.0, False, clear))

  def test_corolla_kick_fades_instead_of_dropping_once_rolling(self):
    moving = (Lead(True, 6.0, 0.0, 1.0, 0.5), Lead(False, 0.0, 0.0, 0.0, 0.0))
    policy = ToyotaOutputPolicy(self.cp(CAR.TOYOTA_COROLLA_TSS2))
    self.assertEqual(policy.target(0.3, 0.0, False, 0.0, leads=moving), 1.0)
    outputs = [require_value(policy.target(0.3, 0.5, False, 1.0, leads=moving)) for _ in range(250)]
    self.assertAlmostEqual(outputs[0], 1.0, delta=0.01)
    self.assertTrue(all(-0.001 <= before - after <= 0.0051 for before, after in zip(outputs, outputs[1:], strict=False)))
    self.assertAlmostEqual(outputs[99], 0.5, delta=0.01)
    self.assertLess(outputs[-1], 0.35)
    for a_target, should_stop, leads in ((-0.1, False, moving), (0.3, True, moving), (0.3, False, None)):
      policy = ToyotaOutputPolicy(self.cp(CAR.TOYOTA_COROLLA_TSS2))
      policy.target(0.3, 0.0, False, 0.0, leads=moving)
      policy.target(0.3, 0.5, False, 1.0, leads=moving)
      policy.target(a_target, 0.5, should_stop, 1.0, leads=leads)
      self.assertEqual(policy.kick, 0.0)
    policy = ToyotaOutputPolicy(self.cp(CAR.TOYOTA_COROLLA_TSS2))
    policy.target(0.3, 0.0, False, 0.0, leads=moving)
    policy.observe_go(0.3, 0.5, False, moving, interrupted=True)
    self.assertEqual(policy.kick, 0.0)

  def test_corolla_rollout_holds_behind_a_lead_that_keeps_pulling_away(self):
    away = (Lead(True, 6.0, 0.0, 1.0, 0.5), Lead(False, 0.0, 0.0, 0.0, 0.0))

    def step(policy, a_target, speed, should_stop, last, leads):
      return policy.target(a_target, speed, should_stop, last, leads=leads, faster_takeoff=True)

    policy = ToyotaOutputPolicy(self.cp(CAR.TOYOTA_COROLLA_TSS2))
    self.assertEqual(step(policy, 0.3, 0.0, False, 0.0, away), 1.5)
    outputs = [require_value(step(policy, 0.3, 0.5, False, 1.0, away)) for _ in range(150)]
    self.assertTrue(all(-0.001 <= before - after <= 0.0081 for before, after in zip(outputs, outputs[1:], strict=False)))
    self.assertAlmostEqual(outputs[49], 1.1, delta=0.01)
    self.assertEqual(outputs[-1], 1.0)
    self.assertEqual(step(policy, -0.4, 0.5, False, 1.0, away), 1.0)
    self.assertEqual(step(policy, 2.0, 0.5, False, 1.0, away), max(1.0, policy.filtered_target))

    for tight in ((Lead(True, 3.9, 0.0, 1.0, 0.5),), (Lead(True, 6.0, 0.0, 1.0, -0.3),)):
      policy = ToyotaOutputPolicy(self.cp(CAR.TOYOTA_COROLLA_TSS2))
      self.assertEqual(step(policy, 0.2, 0.0, False, 0.0, tight), 1.0)
      self.assertFalse(policy.rollout)

    def rolling():
      policy = ToyotaOutputPolicy(self.cp(CAR.TOYOTA_COROLLA_TSS2))
      step(policy, 0.3, 0.0, False, 0.0, away)
      step(policy, 0.3, 0.5, False, 1.5, away)
      self.assertTrue(policy.rollout)
      return policy

    for slower in ((Lead(True, 6.0, 0.0, 0.4, 0.5),), (Lead(True, 6.0, 0.0, 1.0, -0.3),), (Lead(True, 4.4, 0.0, 1.0, 0.5),)):
      policy = rolling()
      held = policy.kick
      released = require_value(step(policy, 0.3, 0.5, False, 1.5, slower))
      self.assertFalse(policy.rollout)
      self.assertAlmostEqual(policy.kick, held - 0.005)
      self.assertAlmostEqual(released, policy.kick)
      step(policy, 0.3, 0.5, False, 1.5, away)
      self.assertFalse(policy.rollout)
    quick = (Lead(True, 20.0, 0.0, 6.0, 0.5), Lead(False, 0.0, 0.0, 0.0, 0.0))
    policy = rolling()
    held = policy.kick
    self.assertAlmostEqual(require_value(step(policy, 0.3, 4.0, False, 1.5, quick)), held - 0.008)
    self.assertTrue(policy.rollout)
    self.assertAlmostEqual(require_value(step(policy, 0.3, 4.2, False, 1.5, quick)), held - 0.013)
    self.assertFalse(policy.rollout)
    for a_target, should_stop, leads, speed in ((-0.5, False, away, 0.5), (-2.0, False, away, 0.5), (0.3, True, away, 0.5),
                                                (0.3, False, None, 0.5), (0.3, False, away, 8.4)):
      policy = rolling()
      result = step(policy, a_target, speed, should_stop, 1.0, leads)
      self.assertFalse(policy.rollout)
      self.assertEqual(policy.kick, 0.0)
      if leads is not None and speed < 3.0:
        self.assertLessEqual(require_value(result), max(a_target, 1.0 - 0.5))
    policy = rolling()
    policy.observe_go(0.3, 0.5, False, away, interrupted=True)
    self.assertEqual((policy.kick, policy.rollout), (0.0, False))
    policy = rolling()
    held = policy.kick
    policy.target(0.3, 0.5, False, 1.5, leads=away)
    self.assertEqual((policy.rollout, policy.kick), (False, held - 0.005))
    hybrid = self.cp(CAR.TOYOTA_COROLLA_TSS2)
    hybrid.flags |= int(ToyotaFlags.HYBRID)
    self.assertLess(require_value(step(ToyotaOutputPolicy(hybrid), 0.3, 0.0, False, 0.0, away)), 1.0)

  def test_corolla_launch_is_unchanged_without_faster_takeoff(self):
    away = (Lead(True, 6.0, 0.0, 1.0, 0.5), Lead(False, 0.0, 0.0, 0.0, 0.0))
    policy = ToyotaOutputPolicy(self.cp(CAR.TOYOTA_COROLLA_TSS2))
    self.assertEqual(policy.target(0.3, 0.0, False, 0.0, leads=away), 1.0)
    self.assertFalse(policy.rollout)
    outputs = [require_value(policy.target(0.3, 0.5, False, 1.0, leads=away)) for _ in range(250)]
    self.assertAlmostEqual(outputs[99], 0.5, delta=0.01)
    self.assertFalse(policy.rollout)
    policy = ToyotaOutputPolicy(self.cp(CAR.TOYOTA_COROLLA_TSS2))
    policy.target(0.3, 0.0, False, 0.0, leads=away)
    self.assertLess(require_value(policy.target(-0.4, 0.5, False, 1.0, leads=away)), 0.0)

  def test_corolla_lead_creep_needs_a_confirmed_close_accelerating_lead(self):
    policy = ToyotaOutputPolicy(self.cp(CAR.TOYOTA_COROLLA_TSS2))
    creeping = (Lead(True, 5.0, 0.0, 0.3, 0.2),)
    self.assertFalse(policy.lead_creeping(0.0, creeping))
    for _ in range(11):
      confirmed = policy.lead_creeping(0.0, creeping)
    self.assertTrue(confirmed)
    policy.reset()
    self.assertTrue(policy.lead_creeping(0.0, creeping))
    for other in ((Lead(True, 5.0, 0.0, 0.2, 0.2),), (Lead(True, 5.0, 0.0, 0.3, 0.1),), (Lead(True, 13.0, 0.0, 0.3, 0.2),),
                  (Lead(True, 2.0, 0.0, 0.3, 0.2),), (Lead(True, 5.0, 2.0, 0.3, 0.2),), (Lead(False, 5.0, 0.0, 0.3, 0.2),), None,
                  (Lead(True, 4.0, 0.0, 0.0, 0.0), Lead(True, 9.0, 0.0, 1.0, 0.5))):
      self.assertFalse(policy.lead_creeping(0.0, other))
      for _ in range(14):
        policy.lead_creeping(0.0, creeping)
    self.assertFalse(policy.lead_creeping(0.5, creeping))
    self.assertFalse(ToyotaOutputPolicy(self.cp(CAR.TOYOTA_SIENNA_4TH_GEN)).lead_creeping(0.0, creeping))

  def test_sienna_low_speed_comfort_bypass_departure_cap_and_reset(self):
    policy = ToyotaOutputPolicy(self.cp(CAR.TOYOTA_SIENNA_4TH_GEN))
    empty = ()
    self.assert_target(policy.target(1.0, 0.0, False, 0.0, leads=empty), 0.0196078431372549)
    self.assert_target(policy.target(1.0, 0.0, False, 0.0, leads=empty), 0.03883121876201461)
    departing = (Lead(True, 15.0, 0.0, 10.0, 0.0),)
    paced = (Lead(True, 15.0, 0.0, 2.1, 0.0),)
    policy.reset()
    self.assertEqual(policy.target(2.0, 2.0, False, 0.0, leads=paced), 2.0)  # Centered comfort lead bypasses low-speed filter.
    policy.reset()
    self.assertEqual(policy.target(2.0, 6.0, False, 0.0, leads=departing), 1.55)  # Departure cap after target shape.
    policy.reset()
    self.assertEqual(policy.target(-3.0, 4.0, False, 0.0, leads=departing), -3.0)  # Urgent brake bypass.
    self.assertEqual(policy.target(1.0, 4.0, True, 0.0, leads=departing), 1.0)
    self.assert_target(policy.target(1.0, 0.0, False, 0.0, leads=empty), 0.0196078431372549)

  def test_invalid_or_missing_inputs_reset_and_never_produce_a_target(self):
    sienna = ToyotaOutputPolicy(self.cp(CAR.TOYOTA_SIENNA_4TH_GEN))
    self.assertIsNone(sienna.target(1.0, 1.0, False, 0.0, leads=None))
    self.assertIsNone(sienna.target(float('nan'), 1.0, False, 0.0, leads=()))
    self.assert_target(sienna.target(0.5, -0.238205, False, 0.0, leads=()), 0.5 * 0.01 / 0.51)
    self.assertIsNone(sienna.target(1.0, 1.0, False, 0.0, leads=(Lead(True, float('inf'), 0.0, 0.0, 0.0),)))
    self.assertIsNone(sienna.target(1.0, 1.0, True, True, leads=()))
    self.assert_target(sienna.target(1.0, 0.0, False, 0.0, leads=()), 0.0196078431372549)

  def test_actual_radar_message_requires_fresh_same_drive_transport(self):
    event = messaging.new_message('radarState', valid=True)
    event.radarState.leadOne.present = True
    event.radarState.leadOne.dRel = 15.0
    event.radarState.leadOne.yRel = 0.25
    event.radarState.leadOne.vLead = 10.0
    event.radarState.leadOne.aLeadK = -0.5
    radar = messaging.log_from_bytes(event.to_bytes()).radarState
    leads = leads_from_radar(radar, message_ns=1_000_000_000, receipt_ns=1_001_000_000,
                             now_ns=1_002_000_000, drive_id=900_000_000, valid=True)
    self.assertIsNotNone(leads)
    assert leads is not None
    self.assertEqual(leads[0].distance_m, 15.0)
    self.assertFalse(leads[1].present)
    self.assertIsNone(leads_from_radar(radar, message_ns=1_000_000_000, receipt_ns=1_001_000_000,
                                       now_ns=1_002_000_000, drive_id=900_000_000, valid=False))
    self.assertIsNone(leads_from_radar(radar, message_ns=1_000_000_000, receipt_ns=1_001_000_000,
                                       now_ns=1_100_000_001, drive_id=900_000_000, valid=True))
    self.assertIsNone(leads_from_radar(radar, message_ns=1_000_000_000, receipt_ns=999_000_000,
                                       now_ns=1_002_000_000, drive_id=900_000_000, valid=True))
    self.assertIsNone(leads_from_radar(radar, message_ns=1_000_000_000, receipt_ns=1_001_000_000,
                                       now_ns=1_002_000_000, drive_id=1_000_000_000, valid=True))


if __name__ == '__main__':
  unittest.main()


HYBRID_FIXTURE = Path(__file__).with_name('fixtures') / 'corolla_hybrid_4be7cbf3.json'


def replay_corolla(hybrid):
  from opendbc.car.toyota.values import ToyotaFlags
  cp = CarInterface.get_non_essential_params(CAR.TOYOTA_COROLLA_TSS2)
  if hybrid:
    cp.flags |= int(ToyotaFlags.HYBRID)
  policy = ToyotaOutputPolicy(cp)
  frames = json.loads(HYBRID_FIXTURE.read_text())['frames']
  matched = []
  for frame in frames:
    a, v, stop, last, release, leads = frame['input']
    leads = tuple(Lead(*lead) for lead in leads)
    policy.observe_go(a, v, stop, leads)
    creeping = policy.lead_creeping(v, leads)
    out = policy.target(a, v, stop, last, leads=leads, release_brake=release)
    matched.append(out == frame['output'] and policy.hold_stopped_lead(v, leads) == frame['hold'] and
                   policy.moving_lead_for_resume(leads) == frame['moving'] and not (hybrid and creeping))
  return matched


def test_hybrid_corolla_matches_testing_policy_output():
  assert all(replay_corolla(hybrid=True))
  assert not all(replay_corolla(hybrid=False))


def test_hybrid_corolla_gets_no_corolla_long_features():
  from opendbc.car.toyota import corolla_launch
  from opendbc.car.toyota.values import ToyotaFlags
  from openpilot.starpilot.longitudinal.toyota_output_policy import corolla_eligible, corolla_gas
  from openpilot.starpilot.longitudinal.traffic_coast import supported as coast_supported
  cp = CarInterface.get_non_essential_params(CAR.TOYOTA_COROLLA_TSS2)
  assert corolla_gas(cp) and corolla_eligible(cp) and corolla_launch.enabled(cp)
  cp.flags |= int(ToyotaFlags.HYBRID)
  assert not any((corolla_gas(cp), corolla_eligible(cp), coast_supported(cp), corolla_launch.enabled(cp)))
  policy = ToyotaOutputPolicy(cp)
  assert policy.corolla and not policy.corolla_gas
