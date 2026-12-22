"""WK2 alpha long: bus-0 CAN health watchdog (2026-12-13 CAN storm containment)."""

import unittest
from types import SimpleNamespace

from opendbc.car import gen_empty_fingerprint
from opendbc.car.chrysler.can_health import (
  TEC_TRIP, CanHealth, CanSample, Wk2CanHealthWatchdog, for_car_params, sample_from_panda_state, yield_urgent,
)
from opendbc.car.chrysler.interface import CarInterface
from opendbc.car.chrysler.values import CAR

OK = CanSample()

# route 0000002b--295c308aee, per-second pandaStates at the first alpha-long engagement
STORM_15_06_02 = [
  (0.0, CanSample(tec=0, bus_off_cnt=0, core_reset_cnt=0)),
  (1.0, CanSample(tec=0, bus_off_cnt=0, core_reset_cnt=0)),
  (2.0, CanSample(tec=135, error_passive=True, bus_off_cnt=106, core_reset_cnt=1)),
  (4.0, CanSample(tec=255, error_passive=True, bus_off=True, bus_off_cnt=315, core_reset_cnt=3)),
  (17.0, CanSample(tec=255, error_passive=True, bus_off=True, bus_off_cnt=1720, core_reset_cnt=16)),
]


class TestWk2CanHealthWatchdog(unittest.TestCase):
  def test_healthy_bus_stays_ok(self):
    watchdog = Wk2CanHealthWatchdog()
    for _ in range(100):
      self.assertEqual(watchdog.update(CanSample(tec=TEC_TRIP - 1), rx_alive=True), CanHealth.OK)
    self.assertFalse(watchdog.long_latched)

  def test_tec_error_passive_and_bus_off_each_trip_long_only(self):
    for sample in (CanSample(tec=TEC_TRIP), CanSample(error_passive=True)):
      watchdog = Wk2CanHealthWatchdog()
      self.assertEqual(watchdog.update(sample, rx_alive=True), CanHealth.LONG_YIELD, sample)
      self.assertTrue(watchdog.long_latched)

  def test_counter_deltas_trip_but_first_sample_is_only_a_baseline(self):
    # A panda that already counted errors in an earlier drive must not trip a fresh watchdog.
    watchdog = Wk2CanHealthWatchdog()
    self.assertEqual(watchdog.update(CanSample(bus_off_cnt=500, core_reset_cnt=40), rx_alive=True), CanHealth.OK)
    self.assertEqual(watchdog.update(CanSample(bus_off_cnt=500, core_reset_cnt=40), rx_alive=True), CanHealth.OK)
    self.assertEqual(watchdog.update(CanSample(bus_off_cnt=501, core_reset_cnt=40), rx_alive=True), CanHealth.LONG_YIELD)
    watchdog = Wk2CanHealthWatchdog()
    watchdog.update(CanSample(core_reset_cnt=3), rx_alive=True)
    self.assertEqual(watchdog.update(CanSample(core_reset_cnt=4), rx_alive=True), CanHealth.LONG_YIELD)

  def test_counter_decrease_is_a_panda_reset_not_an_error(self):
    watchdog = Wk2CanHealthWatchdog()
    watchdog.update(CanSample(bus_off_cnt=900, core_reset_cnt=50), rx_alive=True)
    self.assertEqual(watchdog.update(CanSample(bus_off_cnt=0, core_reset_cnt=0), rx_alive=True), CanHealth.OK)

  def test_storm_with_rx_alive_is_long_only_and_lateral_untouched(self):
    # The caller maps LONG_YIELD to overrideLongitudinal only: no disable event, so enabled/latActive keep going.
    watchdog = Wk2CanHealthWatchdog()
    watchdog.update(OK, rx_alive=True)
    self.assertEqual(watchdog.update(CanSample(tec=140, error_passive=True, bus_off_cnt=0), rx_alive=True), CanHealth.LONG_YIELD)

  def test_bus_off_or_frozen_rx_after_storm_is_bus_lost(self):
    watchdog = Wk2CanHealthWatchdog()
    watchdog.update(CanSample(tec=140), rx_alive=True)
    self.assertEqual(watchdog.update(CanSample(tec=140), rx_alive=False), CanHealth.BUS_LOST)
    watchdog = Wk2CanHealthWatchdog()
    self.assertEqual(watchdog.update(CanSample(tec=255, bus_off=True), rx_alive=True), CanHealth.BUS_LOST)

  def test_frozen_rx_without_a_storm_is_not_ours(self):
    # Plain canBusMissing (cable, ignition) keeps its own alert.
    watchdog = Wk2CanHealthWatchdog()
    self.assertEqual(watchdog.update(OK, rx_alive=False), CanHealth.OK)

  def test_long_latch_survives_bus_recovery_but_bus_lost_does_not(self):
    watchdog = Wk2CanHealthWatchdog()
    self.assertEqual(watchdog.update(CanSample(tec=255, bus_off=True, bus_off_cnt=3), rx_alive=False), CanHealth.BUS_LOST)
    for _ in range(50):
      self.assertEqual(watchdog.update(CanSample(bus_off_cnt=3), rx_alive=True), CanHealth.LONG_YIELD)
    self.assertTrue(watchdog.long_latched)

  def test_replay_15_06_02_onset(self):
    watchdog = Wk2CanHealthWatchdog()
    states = [(t, watchdog.update(sample, rx_alive=t < 17.0)) for t, sample in STORM_15_06_02]
    self.assertEqual([state for _, state in states[:2]], [CanHealth.OK, CanHealth.OK])
    # Tripped on the very first errored sample, long before the bus-off at 15:06:04 and the dead bus at 15:06:18.
    self.assertEqual(states[2], (2.0, CanHealth.LONG_YIELD))
    self.assertEqual(states[3], (4.0, CanHealth.BUS_LOST))
    self.assertEqual(states[4], (17.0, CanHealth.BUS_LOST))

  def test_sample_from_panda_state(self):
    can_state = SimpleNamespace(transmitErrorCnt=130, errorPassive=True, busOff=False, busOffCnt=7, canCoreResetCnt=2)
    self.assertEqual(sample_from_panda_state(SimpleNamespace(canState0=can_state)),
                     CanSample(tec=130, error_passive=True, bus_off=False, bus_off_cnt=7, core_reset_cnt=2))

  def test_threshold_matches_the_safety_layer(self):
    from pathlib import Path
    declarations = (Path(__file__).resolve().parents[3] / 'safety' / 'declarations.h').read_text()
    self.assertIn(f"#define CAN_HEALTH_TEC_TRIP {TEC_TRIP}U", declarations)

  def test_only_wk2_alpha_long_gets_a_watchdog(self):
    wk2 = CarInterface.get_params(CAR.JEEP_GRAND_CHEROKEE_2019, gen_empty_fingerprint(), [], True, False, False)
    self.assertIsNotNone(for_car_params(wk2))
    stock_acc = CarInterface.get_params(CAR.JEEP_GRAND_CHEROKEE_2019, gen_empty_fingerprint(), [], False, False, False)
    self.assertIsNone(for_car_params(stock_acc))
    older = CarInterface.get_params(CAR.JEEP_GRAND_CHEROKEE, gen_empty_fingerprint(), [], True, False, False)
    self.assertIsNone(for_car_params(older))


class TestYieldUrgency(unittest.TestCase):
  def test_calm_cruise_is_not_urgent(self):
    self.assertFalse(yield_urgent(20.0, 0.0, 0.2, None))
    self.assertFalse(yield_urgent(20.0, 0.0, 0.0, 60.0, -1.0))

  def test_hard_braking_is_urgent(self):
    self.assertTrue(yield_urgent(20.0, 0.0, -1.5, None))
    self.assertTrue(yield_urgent(20.0, -2.0, 0.0, None))

  def test_close_or_closing_lead_is_urgent(self):
    self.assertTrue(yield_urgent(20.0, 0.0, 0.0, 25.0, 0.0))    # 1.25 s headway
    self.assertTrue(yield_urgent(20.0, 0.0, 0.0, 40.0, -10.0))  # 4 s to contact
    self.assertFalse(yield_urgent(20.0, 0.0, 0.0, 40.0, -5.0))  # 8 s to contact
    self.assertFalse(yield_urgent(20.0, 0.0, 0.0, 40.0, 3.0))   # opening


if __name__ == "__main__":
  unittest.main()
