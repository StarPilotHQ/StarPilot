import unittest

from opendbc.car import DT_CTRL, gen_empty_fingerprint, structs
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.chrysler.interface import CarInterface
from opendbc.car.chrysler.pacifica_eco import (
  PacificaHybridEcoPacer,
  apply_pacifica_hybrid_eco,
  clip_pacifica_hybrid_eco_mph,
  pacifica_hybrid_eco_mph,
  pacifica_hybrid_eco_supported,
)
from opendbc.car.chrysler.values import CAR, ChryslerSafetyFlags


class TestPacificaHybridEco(unittest.TestCase):
  def test_clip_bounds(self):
    self.assertEqual(clip_pacifica_hybrid_eco_mph(0), 0)
    self.assertEqual(clip_pacifica_hybrid_eco_mph(-3), 0)
    self.assertEqual(clip_pacifica_hybrid_eco_mph(1), 2)
    for v in range(2, 8):
      self.assertEqual(clip_pacifica_hybrid_eco_mph(v), v)
    self.assertEqual(clip_pacifica_hybrid_eco_mph(12), 7)
    self.assertEqual(clip_pacifica_hybrid_eco_mph("bad"), 0)

  def test_support_and_apply_scoped_to_pacifica_hybrids(self):
    for candidate, expected in (
      (CAR.CHRYSLER_PACIFICA_2018_HYBRID, True),
      (CAR.CHRYSLER_PACIFICA_2019_HYBRID, True),
      (CAR.CHRYSLER_PACIFICA_2018, False),
      (CAR.CHRYSLER_PACIFICA_2020, False),
      (CAR.RAM_1500_5TH_GEN, False),
    ):
      cp = CarInterface.get_params(candidate, gen_empty_fingerprint(), [], False, False, False)
      self.assertEqual(pacifica_hybrid_eco_supported(cp), expected, candidate)
      apply_pacifica_hybrid_eco(cp, 4)
      if expected:
        self.assertEqual(pacifica_hybrid_eco_mph(cp), 4)
        self.assertTrue(cp.safetyConfigs[0].safetyParam & ChryslerSafetyFlags.PACIFICA_HYBRID_ECO)
        apply_pacifica_hybrid_eco(cp, 0)
        self.assertEqual(pacifica_hybrid_eco_mph(cp), 0)
        self.assertFalse(cp.safetyConfigs[0].safetyParam & ChryslerSafetyFlags.PACIFICA_HYBRID_ECO)
      else:
        self.assertEqual(pacifica_hybrid_eco_mph(cp), 0)
        self.assertFalse(cp.safetyConfigs[0].safetyParam & ChryslerSafetyFlags.PACIFICA_HYBRID_ECO)

  def test_pacer_burst_cadence_and_traffic_slowdown_recovery(self):
    pacer = PacificaHybridEcoPacer(4)
    # Engage at 65 mph while slowing to 20 mph -> 3-on / 1-off burst [1, 1, 0, None]
    results = []
    for i in range(4):
      results.append(pacer.update(
        100 + i * 2, DT_CTRL, enabled=True, can_valid=True, button_counter=i + 1,
        v_ego_ms=20.0 * CV.MPH_TO_MS, acc_speed_ms=65.0 * CV.MPH_TO_MS,
        gas_pressed=False, brake_pressed=False, pause_stock_acc=False, can_send_button=True,
      ))
    self.assertEqual(results, [("decel", 1), ("decel", 1), ("decel", 0), (None, 0)])
    self.assertEqual(pacer.max_speed_mph, 65)

    # Transient can_valid glitch while at 24 mph must NOT wipe max_speed_mph
    cmd, _ = pacer.update(
      110, DT_CTRL, enabled=True, can_valid=False, button_counter=5,
      v_ego_ms=20.0 * CV.MPH_TO_MS, acc_speed_ms=24.0 * CV.MPH_TO_MS,
      gas_pressed=False, brake_pressed=False, pause_stock_acc=False, can_send_button=True,
    )
    self.assertIsNone(cmd)
    self.assertEqual(pacer.max_speed_mph, 65)

    # Traffic clears: car accelerates to 21 mph -> target = 25 > 24 -> sends accel burst
    cmd, offset = pacer.update(
      112, DT_CTRL, enabled=True, can_valid=True, button_counter=6,
      v_ego_ms=21.0 * CV.MPH_TO_MS, acc_speed_ms=24.0 * CV.MPH_TO_MS,
      gas_pressed=False, brake_pressed=False, pause_stock_acc=False, can_send_button=True,
    )
    self.assertEqual((cmd, offset), ("accel", 1))
    self.assertEqual(pacer.max_speed_mph, 65)

    # Brief disengage at 24 mph followed by resume restores 65 mph max
    pacer.update(
      120, DT_CTRL, enabled=False, can_valid=True, button_counter=7,
      v_ego_ms=21.0 * CV.MPH_TO_MS, acc_speed_ms=24.0 * CV.MPH_TO_MS,
      gas_pressed=False, brake_pressed=False, pause_stock_acc=False, can_send_button=True,
    )
    cmd, offset = pacer.update(
      130, DT_CTRL, enabled=True, can_valid=True, button_counter=8,
      v_ego_ms=22.0 * CV.MPH_TO_MS, acc_speed_ms=24.0 * CV.MPH_TO_MS,
      gas_pressed=False, brake_pressed=False, pause_stock_acc=False, can_send_button=True,
    )
    self.assertEqual(pacer.max_speed_mph, 65)
    self.assertEqual((cmd, offset), ("accel", 1))

  def test_pacer_respects_driver_button_adjustments(self):
    pacer = PacificaHybridEcoPacer(4)
    pacer.update(100, DT_CTRL, enabled=True, can_valid=True, button_counter=1,
                 v_ego_ms=35.0 * CV.MPH_TO_MS, acc_speed_ms=65.0 * CV.MPH_TO_MS,
                 gas_pressed=False, brake_pressed=False, pause_stock_acc=False, can_send_button=True)
    pacer.update(102, DT_CTRL, enabled=True, can_valid=True, button_counter=2,
                 v_ego_ms=35.0 * CV.MPH_TO_MS, acc_speed_ms=39.0 * CV.MPH_TO_MS,
                 gas_pressed=False, brake_pressed=False, pause_stock_acc=False, can_send_button=True)
    self.assertEqual(pacer.max_speed_mph, 65)

    cmd, _ = pacer.update(104, DT_CTRL, enabled=True, can_valid=True, button_counter=3,
                          v_ego_ms=35.0 * CV.MPH_TO_MS, acc_speed_ms=40.0 * CV.MPH_TO_MS,
                          gas_pressed=False, brake_pressed=False, pause_stock_acc=False, can_send_button=True,
                          driver_accel=True)
    self.assertIsNone(cmd)
    self.assertEqual(pacer.max_speed_mph, 66)

  def test_controller_sends_decel_then_accel_for_eco_pacing(self):
    cp = CarInterface.get_params(CAR.CHRYSLER_PACIFICA_2019_HYBRID, gen_empty_fingerprint(), [], False, False, False)
    apply_pacifica_hybrid_eco(cp, 3)
    ci = CarInterface(cp)
    ci.CC.frame = 100
    ci.CS.button_counter = 1
    ci.CS.out.canValid = True
    ci.CS.out.canTimeout = False
    ci.CS.out.cruiseState.enabled = True
    ci.CS.out.vEgo = 30.0 * CV.MPH_TO_MS
    ci.CS.out.cruiseState.speed = 65.0 * CV.MPH_TO_MS

    cc = structs.CarControl(latActive=True)
    _, sends = ci.CC.update(cc.as_reader(), ci.CS, 1_000_000_000)
    button_msgs = [m for m in sends if m[0] == 0x23B]
    self.assertEqual(len(button_msgs), 1)
    self.assertEqual(button_msgs[0][1][0], 0x08)  # ACC_Decel

    # Stock ACC settled at 33 mph, car accelerates to 32 mph -> target 35 -> sends ACC_Accel
    ci.CC.frame = 102
    ci.CS.button_counter = 2
    ci.CS.out.cruiseState.speed = 33.0 * CV.MPH_TO_MS
    ci.CS.out.vEgo = 32.0 * CV.MPH_TO_MS
    _, sends = ci.CC.update(cc.as_reader(), ci.CS, 1_020_000_000)
    button_msgs = [m for m in sends if m[0] == 0x23B]
    self.assertEqual(len(button_msgs), 1)
    self.assertEqual(button_msgs[0][1][0], 0x04)  # ACC_Accel

    # Gas pressed: no button press sent
    ci.CC.frame = 104
    ci.CS.button_counter = 3
    ci.CS.out.vEgo = 35.0 * CV.MPH_TO_MS
    ci.CS.out.gasPressed = True
    _, sends = ci.CC.update(cc.as_reader(), ci.CS, 1_040_000_000)
    self.assertEqual([m for m in sends if m[0] == 0x23B], [])


if __name__ == "__main__":
  unittest.main()
