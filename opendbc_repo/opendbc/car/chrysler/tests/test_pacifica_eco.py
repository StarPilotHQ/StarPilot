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
  def test_cancel_during_eco_burst_preempts_the_next_frame(self):
    cp = CarInterface.get_params(CAR.CHRYSLER_PACIFICA_2019_HYBRID, gen_empty_fingerprint(), [], False, False, False)
    apply_pacifica_hybrid_eco(cp, 4)
    ci = CarInterface(cp)
    ci.CS.out = structs.CarState(canValid=True, vEgo=20.0, cruiseState={"enabled": True, "speed": 30.0})
    control = structs.CarControl(enabled=True)
    ci.CC.frame = 10
    ci.CS.button_counter = 5
    _, before = ci.CC.update(control.as_reader(), ci.CS, 100_000_000)
    self.assertEqual([dat[0] for addr, dat, _ in before if addr == 0x23B], [8])
    control.cruiseControl.cancel = True
    ci.CS.button_counter = 6
    _, after = ci.CC.update(control.as_reader(), ci.CS, 110_000_000)
    self.assertEqual([dat[0] for addr, dat, _ in after if addr == 0x23B], [1])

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

  def _step(self, pacer, frame, acc_mph, v_mph=35.0, **buttons):
    return pacer.update(frame, DT_CTRL, enabled=True, can_valid=True, button_counter=frame // 2,
                        v_ego_ms=v_mph * CV.MPH_TO_MS, acc_speed_ms=acc_mph * CV.MPH_TO_MS,
                        gas_pressed=False, brake_pressed=False, pause_stock_acc=False, can_send_button=True, **buttons)

  def _press(self, pacer, frame, frames, acc_mph, **button):
    for f in range(frame, frame + frames):
      self._step(pacer, f, acc_mph, **button)
    self._step(pacer, frame + frames, acc_mph)
    return frame + frames + 1

  def test_driver_buttons_edit_max_like_jvepilot(self):
    pacer = PacificaHybridEcoPacer(4)
    self._step(pacer, 100, 65.0)
    self._step(pacer, 101, 39.0)  # Eco pacing lowers stock ACC; max is kept
    self.assertEqual(pacer.max_speed_mph, 65)

    # Tap SET+ adds 1 mph to the max even though stock ACC's setpoint never moves
    frame = self._press(pacer, 200, 10, 39.0, driver_accel=True)
    self.assertEqual(pacer.max_speed_mph, 66)

    # Tap SET- at the 20 mph stock floor still lowers the max
    frame = self._press(pacer, frame, 10, 20.0, driver_decel=True)
    self.assertEqual(pacer.max_speed_mph, 65)

    # Hold SET+ for 1.2 s: 5 mph steps at 0.3 s and 1.0 s (aligned to 5), no extra tap on release
    frame = self._press(pacer, frame, 120, 39.0, driver_accel=True)
    self.assertEqual(pacer.max_speed_mph, 75)

    # Hold SET- for 0.4 s from 75 -> 70
    self._press(pacer, frame, 40, 39.0, driver_decel=True)
    self.assertEqual(pacer.max_speed_mph, 70)

  def test_engaging_press_is_not_a_max_adjustment(self):
    pacer = PacificaHybridEcoPacer(4)
    for f in range(100, 110):
      self._step(pacer, f, 45.0, driver_decel=True)
    self._step(pacer, 110, 45.0)
    self.assertEqual(pacer.max_speed_mph, 45)

  def test_engage_waits_for_valid_set_speed(self):
    pacer = PacificaHybridEcoPacer(4)
    for f in range(100, 104):
      self.assertEqual(self._step(pacer, f, 0.0, v_mph=60.0), (None, 0))
    self.assertIsNone(pacer.max_speed_mph)
    self._step(pacer, 104, 69.0, v_mph=60.0)
    self.assertEqual(pacer.max_speed_mph, 69)

    # Cancel then RES restores the real max, not a 20 mph floor
    pacer.update(200, DT_CTRL, enabled=False, can_valid=True, button_counter=100, v_ego_ms=0.0, acc_speed_ms=0.0,
                 gas_pressed=False, brake_pressed=False, pause_stock_acc=False, can_send_button=True)
    self._step(pacer, 300, 0.0, v_mph=60.0)
    self._step(pacer, 301, 64.0, v_mph=60.0)
    self.assertEqual(pacer.max_speed_mph, 69)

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
