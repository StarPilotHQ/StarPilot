"""JEEP_GRAND_CHEROKEE_2019 alpha-long + radar admission."""

import math
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from opendbc.can import CANParser
from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.chrysler.aol_contract import qualified as aol_qualified
from opendbc.car.chrysler.brake_hold import brake_hold_supported
from opendbc.car.chrysler.carcontroller import CarController
from opendbc.car.chrysler.carstate import CarState
from opendbc.car.chrysler.interface import CarInterface
from opendbc.car.chrysler.wk2_das3_tx import Das3TxMode
from opendbc.car.chrysler.values import CAR, DBC, ChryslerFlags, ChryslerSafetyFlags
from opendbc.car.common.conversions import Conversions as CV

LongCtrlState = structs.CarControl.Actuators.LongControlState
NOW_NS = 100_000_000_000


def _fp_with_radar():
  fp = gen_empty_fingerprint()
  # OEM Chrysler track IDs observed on WK2 bus 1.
  fp[1] = {addr: 8 for addr in list(range(0x2a2, 0x2b4 + 2, 2)) + list(range(0x2c2, 0x2d4 + 2, 2))}
  return fp


class TestJeepWk2AlphaLong(unittest.TestCase):
  def test_alpha_long_off_keeps_stock_acc_and_hold(self):
    cp = CarInterface.get_params(CAR.JEEP_GRAND_CHEROKEE_2019, _fp_with_radar(), [], False, False, False)
    self.assertTrue(cp.flags & ChryslerFlags.ALPHA_LONG_AVAILABLE)
    self.assertTrue(cp.alphaLongitudinalAvailable)
    self.assertFalse(cp.openpilotLongitudinalControl)
    self.assertTrue(cp.pcmCruise)
    # Stock ACC owns longitudinal; radar stays off without alpha long.
    self.assertTrue(cp.radarUnavailable)
    self.assertEqual(cp.safetyConfigs[0].safetyParam & ChryslerSafetyFlags.LONG_CONTROL, 0)
    self.assertTrue(brake_hold_supported(cp))
    self.assertTrue(aol_qualified(cp))

  def test_alpha_long_on_enables_op_long_and_disables_hold(self):
    cp = CarInterface.get_params(CAR.JEEP_GRAND_CHEROKEE_2019, _fp_with_radar(), [], True, False, False)
    self.assertTrue(cp.openpilotLongitudinalControl)
    self.assertFalse(cp.pcmCruise)
    self.assertTrue(cp.autoResumeSng)
    self.assertEqual(cp.minEnableSpeed, -1.)
    self.assertTrue(cp.safetyConfigs[0].safetyParam & ChryslerSafetyFlags.LONG_CONTROL)
    self.assertFalse(brake_hold_supported(cp))
    self.assertFalse(aol_qualified(cp))
    # Fusion radar is parsed (wk2_radar.py phantom filter) only with alpha long.
    self.assertFalse(cp.radarUnavailable)

  def test_alpha_long_without_radar_tracks_keeps_radar_off(self):
    # A missing bus-1 radar would never parse valid and raise radarFault on every drive.
    cp = CarInterface.get_params(CAR.JEEP_GRAND_CHEROKEE_2019, gen_empty_fingerprint(), [], True, False, False)
    self.assertTrue(cp.openpilotLongitudinalControl)
    self.assertTrue(cp.radarUnavailable)
    partial = _fp_with_radar()
    del partial[1][0x2d4]
    cp = CarInterface.get_params(CAR.JEEP_GRAND_CHEROKEE_2019, partial, [], True, False, False)
    self.assertTrue(cp.radarUnavailable)

  def test_alpha_long_hidden_on_release(self):
    cp = CarInterface.get_params(CAR.JEEP_GRAND_CHEROKEE_2019, _fp_with_radar(), [], True, True, False)
    self.assertFalse(cp.alphaLongitudinalAvailable)
    self.assertFalse(cp.openpilotLongitudinalControl)
    self.assertTrue(cp.pcmCruise)

  def test_radar_stays_unavailable_without_alpha_long(self):
    # Track presence alone never enables radar; only the alpha-long path does.
    for fp in (gen_empty_fingerprint(), _fp_with_radar()):
      cp = CarInterface.get_params(CAR.JEEP_GRAND_CHEROKEE_2019, fp, [], False, False, False)
      self.assertTrue(cp.radarUnavailable)
    for car in (CAR.JEEP_GRAND_CHEROKEE, CAR.CHRYSLER_PACIFICA_2020, CAR.DODGE_DURANGO):
      cp = CarInterface.get_params(car, _fp_with_radar(), [], True, False, False)
      self.assertTrue(cp.radarUnavailable, car)

  def test_older_wk2_has_no_alpha_long(self):
    cp = CarInterface.get_params(CAR.JEEP_GRAND_CHEROKEE, gen_empty_fingerprint(), [], True, False, False)
    self.assertFalse(cp.flags & ChryslerFlags.ALPHA_LONG_AVAILABLE)
    self.assertFalse(getattr(cp, 'alphaLongitudinalAvailable', False))
    self.assertFalse(cp.openpilotLongitudinalControl)

  def test_gap_stalk_distance_plus_is_wk2_2019_only(self):
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / 'carstate.py').read_text()
    self.assertIn('WK2_2019', src)
    self.assertIn('ACC_Distance_Inc', src)
    # Older Chrysler keeps Distance_Dec-only path.
    self.assertIn('self.distance_button = buttons["ACC_Distance_Dec"]', src)

  def test_older_jeep_keeps_stock_pid(self):
    older = CarInterface.get_params(CAR.JEEP_GRAND_CHEROKEE, gen_empty_fingerprint(), [], True, False, False)
    newer = CarInterface.get_params(CAR.JEEP_GRAND_CHEROKEE_2019, gen_empty_fingerprint(), [], False, False, False)
    self.assertAlmostEqual(older.lateralTuning.pid.kpV[0], 0.15)
    self.assertAlmostEqual(older.lateralTuning.pid.kpV[1], 0.30)
    self.assertAlmostEqual(newer.lateralTuning.pid.kpV[0], 0.12)
    self.assertAlmostEqual(newer.lateralTuning.pid.kpV[1], 0.22)
    self.assertFalse(older.flags & ChryslerFlags.ALPHA_LONG_AVAILABLE)

  def test_oem_fcw_frame_is_optional_and_alpha_long_only(self):
    long_cp = CarInterface.get_params(CAR.JEEP_GRAND_CHEROKEE_2019, gen_empty_fingerprint(), [], True, False, False)
    parser = CarState.get_can_parsers(long_cp)[Bus.pt]
    self.assertTrue(parser.message_states[0x346].ignore_alive)
    stock_cp = CarInterface.get_params(CAR.JEEP_GRAND_CHEROKEE_2019, gen_empty_fingerprint(), [], False, False, False)
    self.assertNotIn(0x346, CarState.get_can_parsers(stock_cp)[Bus.pt].addresses)

  def test_alpha_long_reads_radar_das_3_from_car_bus(self):
    # 2026-12-06 EU CRD drive: DAS_3 arrived only on bus 0; reading bus 2 latched canError.
    from collections import defaultdict
    for car in (CAR.JEEP_GRAND_CHEROKEE_2019, CAR.JEEP_GRAND_CHEROKEE_2019_EU_CRD):
      cp = CarInterface.get_params(car, gen_empty_fingerprint(), [], True, False, False)
      self.assertTrue(cp.openpilotLongitudinalControl, car)

      def parser():
        return SimpleNamespace(vl=defaultdict(lambda: defaultdict(float)), ts_nanos=defaultdict(lambda: defaultdict(int)))
      pt, cam = parser(), parser()
      pt.vl['DAS_3'].update(ACC_AVAILABLE=1, ACC_FAULTED=1, COUNTER=7)
      pt.ts_nanos['DAS_3']['COUNTER'] = NOW_NS
      CS = CarState(cp)
      ret = CS.update({Bus.pt: pt, Bus.cam: cam})
      self.assertTrue(ret.accFaulted, car)
      self.assertTrue(ret.cruiseState.available, car)
      self.assertEqual(CS.das_3['COUNTER'], 7, car)
      self.assertEqual(CS.das_3_timestamp, NOW_NS, car)

      # Same bit the panda requires to engage; DAS_4 state or a held main button alone is not enough.
      pt.vl['DAS_3']['ACC_AVAILABLE'] = 0
      pt.vl['DAS_4']['ACC_STATE'] = 3
      pt.vl['DAS_4']['ACC_SET_SPEED_KPH'] = 60
      pt.vl['CRUISE_BUTTONS']['ACC_OnOff'] = 1
      unavailable = CS.update({Bus.pt: pt, Bus.cam: cam})
      self.assertFalse(unavailable.cruiseState.available, car)
      self.assertAlmostEqual(unavailable.cruiseState.speed, 60 * CV.KPH_TO_MS, places=5)
      self.assertAlmostEqual(unavailable.cruiseState.speedCluster, unavailable.cruiseState.speed, places=5)


class TestJeepWk2LongController(unittest.TestCase):
  """Decoded DAS_3 output of the WK2 alpha-long controller against stock-measured semantics."""

  def setUp(self):
    self.CP = CarInterface.get_params(CAR.JEEP_GRAND_CHEROKEE_2019, gen_empty_fingerprint(), [], True, False, False)
    self.controller = CarController(DBC[self.CP.carFingerprint], self.CP)
    self.controller.jeep_hold_replay = True  # use the passed clock; CLOCK_BOOTTIME is Linux-only
    self.assertEqual(self.controller.das3_tx_mode, Das3TxMode.LEGACY)
    self.parser = CANParser(DBC[self.CP.carFingerprint][Bus.pt], [('DAS_3', math.nan), ('CRUISE_BUTTONS', math.nan)], 0)
    self.stock = {
      'ACC_AVAILABLE': 1, 'ACC_ACTIVE': 1, 'ACC_DECEL_REQ': 0, 'ACC_DECEL': 4.0,
      'ENGINE_TORQUE_REQUEST': 50.0, 'ENGINE_TORQUE_REQUEST_MAX': 1, 'ACC_STANDSTILL': 0, 'ACC_GO': 0,
      'COLLISION_BRK_PREP': 0, 'ACC_BRK_PREP': 0, 'ACC_FAULTED': 0, 'GR_MAX_REQ': 0, 'COUNTER': 5,
    }

  def step(self, accel, *, accel_last=None, v_ego=5.0, state=LongCtrlState.pid, stock_fcw=False):
    if accel_last is not None:
      self.controller.accel_last = accel_last
    CS = SimpleNamespace(
      das_3=dict(self.stock), das_3_timestamp=NOW_NS, button_counter=0,
      out=structs.CarState(canValid=True, vEgo=v_ego, standstill=v_ego < 1e-3, stockFcw=stock_fcw),
    )
    CC = structs.CarControl(enabled=True, longActive=True)
    CC.actuators.accel = accel
    CC.actuators.longControlState = state
    sends = []
    # Stock just arrived: too early to TX. 8 ms later the frame is inside the gap.
    CS.das_3_timestamp = NOW_NS
    self.controller.update_jeep_wk2_2019_long(CC, CS, NOW_NS, sends)
    self.controller.frame += 1
    sends = []
    self.controller.update_jeep_wk2_2019_long(CC, CS, NOW_NS + 8_000_000, sends)
    self.controller.frame += 1
    self.stock['COUNTER'] = (int(self.stock['COUNTER']) + 1) % 16
    das_3 = [s for s in sends if s[0] == 0x1F4]
    if not das_3:
      return None, sends
    self.parser.update([(NOW_NS, das_3)])
    return dict(self.parser.vl['DAS_3']), sends

  def test_torque_mode_uses_stock_idle_decel_and_fitted_torque(self):
    out, _ = self.step(1.0, accel_last=1.0, v_ego=5.0)
    self.assertEqual(out['ACC_DECEL_REQ'], 0)
    self.assertAlmostEqual(out['ACC_DECEL'], 4.0, delta=0.01)
    self.assertEqual(out['ENGINE_TORQUE_REQUEST_MAX'], 1)
    # base 55..71 Nm and gain 100..130 Nm/(m/s^2) interpolated at 5 m/s
    self.assertAlmostEqual(out['ENGINE_TORQUE_REQUEST'], 62.27 + 113.64, delta=0.5)
    self.assertEqual(out['COUNTER'], 7)  # stock started at 5, TX uses stock+2

  def test_torque_is_capped_at_oem_peak(self):
    # Gasoline default on this CP (no EU CRD flag): 353 Nm. CRD Overland uses 570.
    out, _ = self.step(2.0, accel_last=2.0, v_ego=20.0)
    self.assertAlmostEqual(out['ENGINE_TORQUE_REQUEST'], self.controller.params.TORQUE_MAX, delta=0.3)
    self.assertAlmostEqual(self.controller.params.TORQUE_MAX, 353.0, delta=0.1)

  def test_eu_crd_overland_allows_oem_570_nm(self):
    from opendbc.car.chrysler.tests.test_eu_diesel_firmware import firmware
    cp = CarInterface.get_params(CAR.JEEP_GRAND_CHEROKEE_2019_EU_CRD, gen_empty_fingerprint(), firmware(), True, False, False)
    self.assertEqual(cp.carFingerprint, CAR.JEEP_GRAND_CHEROKEE_2019_EU_CRD)
    controller = CarController(DBC[cp.carFingerprint], cp)
    # OEM MultiJet peak. The Nov 28 ACC feedforward only reaches ~454 Nm at +2 m/s²;
    # the ceiling is the factory limit, not the soft ACC request seen in those logs.
    self.assertAlmostEqual(controller.params.TORQUE_MAX, 570.0, delta=0.1)
    self.assertGreater(controller.params.TORQUE_MAX, 454.0)

  def test_braking_mode_and_hysteresis(self):
    out, _ = self.step(-1.5, accel_last=-1.5)
    self.assertEqual((out['ACC_DECEL_REQ'], out['ENGINE_TORQUE_REQUEST_MAX']), (1, 0))
    self.assertAlmostEqual(out['ACC_DECEL'], -1.5, delta=0.01)
    self.assertAlmostEqual(out['ENGINE_TORQUE_REQUEST'], -52.0, delta=0.3)
    out, _ = self.step(0.05, accel_last=0.0)
    self.assertEqual(out['ACC_DECEL_REQ'], 1)  # stays braking until accel exceeds +0.1
    out, _ = self.step(0.3, accel_last=0.2)
    self.assertEqual(out['ACC_DECEL_REQ'], 0)

  def test_accel_clamped_to_envelope(self):
    out, _ = self.step(-5.0, accel_last=-3.5)
    self.assertAlmostEqual(out['ACC_DECEL'], -3.5, delta=0.01)

  def test_standstill_hold_and_start(self):
    out, _ = self.step(-0.5, accel_last=-2.0, v_ego=0.0, state=LongCtrlState.stopping)
    self.assertEqual((out['ACC_STANDSTILL'], out['ACC_DECEL_REQ']), (1, 1))
    self.assertAlmostEqual(out['ACC_DECEL'], -2.0, delta=0.01)
    self.controller.frame = 9  # gap cycle lands on frame 10, when the resume pulse is sent
    out, sends = self.step(0.5, accel_last=0.5, v_ego=0.0, state=LongCtrlState.starting)
    self.assertEqual((out['ACC_GO'], out['ACC_STANDSTILL']), (1, 0))
    self.assertTrue(any(s[0] == 0x23B for s in sends), "resume pulse while starting")

  def test_sends_once_per_stock_frame_in_the_gap(self):
    CS = SimpleNamespace(
      das_3=dict(self.stock), das_3_timestamp=NOW_NS, button_counter=0,
      out=structs.CarState(canValid=True, vEgo=5.0, standstill=False),
    )
    CC = structs.CarControl(enabled=True, longActive=True)
    CC.actuators.accel = 0.5
    CC.actuators.longControlState = LongCtrlState.pid
    self.controller.accel_last = 0.5
    sends = []
    self.controller.update_jeep_wk2_2019_long(CC, CS, NOW_NS, sends)
    self.assertFalse(any(frame[0] == 0x1F4 for frame in sends), "do not TX on the stock slot")
    sends = []
    self.controller.update_jeep_wk2_2019_long(CC, CS, NOW_NS + 8_000_000, sends)
    self.assertEqual(sum(frame[0] == 0x1F4 for frame in sends), 1)
    sends = []
    self.controller.update_jeep_wk2_2019_long(CC, CS, NOW_NS + 9_000_000, sends)
    self.assertFalse(any(frame[0] == 0x1F4 for frame in sends), "no second TX for the same counter")
    sends = []
    CS.das_3 = dict(self.stock, COUNTER=(int(self.stock['COUNTER']) + 1) % 16)
    CS.das_3_timestamp = NOW_NS + 20_000_000
    self.controller.update_jeep_wk2_2019_long(CC, CS, NOW_NS + 34_000_000, sends)
    self.assertFalse(any(frame[0] == 0x1F4 for frame in sends), "do not TX 14 ms after stock")

  def test_measured_phase_sends_once_the_gap_opens(self):
    # Dec 25-26 engages first saw DAS_3 about 2.7 ms after the radar frame. The next 10 ms
    # cycle was already past the 12 ms host ceiling, so that counter has to send on this cycle.
    CS = SimpleNamespace(
      das_3=dict(self.stock), das_3_timestamp=NOW_NS, button_counter=0,
      out=structs.CarState(canValid=True, vEgo=5.0, standstill=False),
    )
    CC = structs.CarControl(enabled=True, longActive=True)
    CC.actuators.accel = 0.5
    CC.actuators.longControlState = LongCtrlState.pid
    self.controller.accel_last = 0.5
    sends = []
    self.controller.update_jeep_wk2_2019_long(CC, CS, NOW_NS + 2_700_000, sends)
    self.assertFalse(any(frame[0] == 0x1F4 for frame in sends), "2.7 ms is still inside the stock slot margin")
    self.assertTrue(self.controller.das3_gap_pending)
    sends = []
    self.controller.update_jeep_wk2_2019_long(CC, CS, NOW_NS + 3_200_000, sends)
    self.assertEqual(sum(frame[0] == 0x1F4 for frame in sends), 1)

  def test_live_gap_waits_until_three_ms_instead_of_the_next_cycle(self):
    self.controller.jeep_hold_replay = False
    clock = {"now": NOW_NS + 2_700_000}

    def read_clock(_clock_id=None):
      return clock["now"]

    def advance(seconds):
      clock["now"] += int(seconds * 1e9)

    CS = SimpleNamespace(
      das_3=dict(self.stock), das_3_timestamp=NOW_NS, button_counter=0,
      out=structs.CarState(canValid=True, vEgo=5.0, standstill=False),
    )
    CC = structs.CarControl(enabled=True, longActive=True)
    CC.actuators.accel = 0.5
    CC.actuators.longControlState = LongCtrlState.pid
    self.controller.accel_last = 0.5
    sends = []
    with patch("opendbc.car.chrysler.carcontroller.time.clock_gettime_ns", side_effect=read_clock), \
         patch("opendbc.car.chrysler.carcontroller.time.sleep", side_effect=advance):
      self.controller.update_jeep_wk2_2019_long(CC, CS, NOW_NS, sends)
    self.assertEqual(sum(frame[0] == 0x1F4 for frame in sends), 1)
    self.assertGreaterEqual(clock["now"] - NOW_NS, 3_000_000)
    self.assertLessEqual(clock["now"] - NOW_NS, 12_000_000)

  def test_yields_to_oem_collision_handling(self):
    self.assertIsNone(self.step(0.5, accel_last=0.5, stock_fcw=True)[0])
    self.stock['COLLISION_BRK_PREP'] = 1
    self.assertIsNone(self.step(0.5, accel_last=0.5)[0])
    self.stock.update(COLLISION_BRK_PREP=0, ACC_FAULTED=1)
    self.assertIsNone(self.step(0.5, accel_last=0.5)[0])
    self.stock.update(ACC_FAULTED=0, ACC_DECEL_REQ=1, ACC_DECEL=-4.0)
    self.assertIsNone(self.step(0.5, accel_last=0.5)[0])
    self.assertAlmostEqual(self.controller.accel_last, -3.5)
    self.stock.update(ACC_ACTIVE=0)  # AEB-style braking need not set ACC_ACTIVE
    self.assertIsNone(self.step(0.5, accel_last=0.5)[0])

  def test_stock_braking_is_a_floor_while_moving(self):
    self.stock.update(ACC_DECEL_REQ=1, ACC_DECEL=-2.5)
    out, _ = self.step(0.5, accel_last=0.5, v_ego=10.0)
    self.assertEqual(out['ACC_DECEL_REQ'], 1)
    self.assertAlmostEqual(out['ACC_DECEL'], -2.5, delta=0.01)
    # 2026-11-29 ACC fault: stock braked at -0.55 while OP sent a +0.1 torque frame.
    self.stock.update(ACC_DECEL=-0.55)
    out, _ = self.step(0.1, accel_last=0.1, v_ego=16.5)
    self.assertEqual((out['ACC_DECEL_REQ'], out['ENGINE_TORQUE_REQUEST_MAX']), (1, 0))
    self.assertAlmostEqual(out['ACC_DECEL'], -0.55, delta=0.01)
    # A barely-negative stock request still selects braking mode, not a torque frame.
    self.controller.jeep_long_braking = False
    self.stock.update(ACC_DECEL=-0.05)
    out, _ = self.step(0.5, accel_last=0.5, v_ego=16.5)
    self.assertEqual(out['ACC_DECEL_REQ'], 1)
    self.assertAlmostEqual(out['ACC_DECEL'], -0.05, delta=0.01)
    # OP may still brake harder than stock.
    self.stock.update(ACC_DECEL=-0.5)
    out, _ = self.step(-1.5, accel_last=-1.5, v_ego=16.5)
    self.assertAlmostEqual(out['ACC_DECEL'], -1.5, delta=0.01)

  def test_yield_without_stock_braking_drops_stale_acceleration(self):
    self.assertIsNone(self.step(1.8, accel_last=1.8, stock_fcw=True)[0])
    self.assertEqual(self.controller.accel_last, 0.0)
    out, _ = self.step(1.8, v_ego=16.5)
    self.assertLessEqual(out['ACC_DECEL'], 4.0)
    self.assertAlmostEqual(self.controller.accel_last, 0.2, delta=1e-6)  # two 10 ms ramp steps after hand-back

  def test_long_state_transitions_are_logged_once(self):
    with self.assertLogs('carlog', 'WARNING') as logs:
      self.step(0.5, accel_last=0.5, stock_fcw=True)
      self.step(0.5, accel_last=0.5, stock_fcw=True)
      self.stock.update(ACC_DECEL_REQ=1, ACC_DECEL=-1.0)
      self.step(0.5, accel_last=0.5, v_ego=10.0)
      self.step(0.5, accel_last=0.5, v_ego=10.0)
    self.assertEqual(len(logs.output), 2, logs.output)
    self.assertIn('yield to stock (fcw=1', logs.output[0])
    self.assertIn('-> stock braking floor', logs.output[1])

  def _lateral_update(self, controller, now_ns, *, torque=0.5, accel=0.7):
    CS = SimpleNamespace(das_3={}, das_3_timestamp=0, button_counter=0, lkas_car_model=-1, auto_high_beam=0,
                         brake_hold=False, out=structs.CarState(canValid=True, vEgo=25.0, steeringTorqueEps=0.0))
    CC = structs.CarControl(enabled=True, latActive=True)
    CC.actuators.torque = torque
    CC.actuators.accel = accel
    actuators, _ = controller.update(CC.as_reader(), CS, now_ns)
    return actuators

  def test_steering_reenters_from_zero_after_a_handoff_gap(self):
    # Over 100 ms without our LKAS_COMMAND, panda forwards the factory camera's. Resume as after
    # a falling edge so the EPS sees no torque step and no fast LKAS re-enable.
    t = NOW_NS
    for _ in range(400):
      self._lateral_update(self.controller, t)
      t += 10_000_000
    self.assertTrue(self.controller.lkas_control_bit_prev)
    self.assertGreater(self.controller.apply_torque_last, 0)
    t += 150_000_000
    self._lateral_update(self.controller, t)
    self.assertFalse(self.controller.lkas_control_bit_prev)
    self.assertEqual(self.controller.apply_torque_last, 0)
    for _ in range(150):
      t += 10_000_000
      self._lateral_update(self.controller, t)
    self.assertFalse(self.controller.lkas_control_bit_prev)  # still inside the 2 s re-enable lockout
    for _ in range(100):
      t += 10_000_000
      self._lateral_update(self.controller, t)
    self.assertTrue(self.controller.lkas_control_bit_prev)

  def test_stock_acc_wk2_keeps_steering_and_accel_output_across_a_gap(self):
    cp = CarInterface.get_params(CAR.JEEP_GRAND_CHEROKEE_2019, gen_empty_fingerprint(), [], False, False, False)
    self.assertFalse(cp.openpilotLongitudinalControl)
    controller = CarController(DBC[cp.carFingerprint], cp)
    t = NOW_NS
    for _ in range(400):
      actuators = self._lateral_update(controller, t)
      t += 10_000_000
    self.assertAlmostEqual(actuators.accel, 0.7, delta=1e-6)  # passed through, as on stable
    self._lateral_update(controller, t + 150_000_000)
    self.assertTrue(controller.lkas_control_bit_prev)

  def test_stock_not_braking_leaves_op_torque_mode(self):
    self.stock.update(ACC_ACTIVE=1, ACC_DECEL_REQ=0)
    out, _ = self.step(0.5, accel_last=0.5, v_ego=16.5)
    self.assertEqual(out['ACC_DECEL_REQ'], 0)

  def test_disengaged_standstill_hold_takes_over_when_stock_releases(self):
    self.stock.update(ACC_ACTIVE=1, ACC_DECEL_REQ=1, ACC_DECEL=-2.0)
    out = structs.CarState(canValid=True, vEgo=0.0, standstill=True, gearShifter=structs.CarState.GearShifter.drive)
    CS = SimpleNamespace(
      das_3=dict(self.stock), das_3_timestamp=NOW_NS, button_counter=0, brake_hold=False, jeep_driver_cancel=False, out=out,
    )
    CC = structs.CarControl(enabled=False, longActive=False)
    sends = []
    self.controller.update_jeep_wk2_2019_long(CC, CS, NOW_NS, sends)
    self.assertFalse(any(frame[0] == 0x1F4 for frame in sends))
    self.assertTrue(self.controller.jeep_long_standstill_hold)
    CS.das_3 = dict(self.stock, ACC_ACTIVE=0, COUNTER=6)
    CS.das_3_timestamp = NOW_NS
    sends = []
    self.controller.update_jeep_wk2_2019_long(CC, CS, NOW_NS, sends)
    self.assertFalse(any(frame[0] == 0x1F4 for frame in sends))
    sends = []
    self.controller.update_jeep_wk2_2019_long(CC, CS, NOW_NS + 8_000_000, sends)
    self.assertEqual(sum(frame[0] == 0x1F4 for frame in sends), 1)
    self.assertTrue(CS.brake_hold)

  def test_default_mode_sends_das_3_when_engaged(self):
    controller = CarController(DBC[self.CP.carFingerprint], self.CP)
    controller.jeep_hold_replay = True
    self.assertEqual(controller.das3_tx_mode, Das3TxMode.LEGACY)
    for state, v_ego, accel in ((LongCtrlState.pid, 5.0, 0.5), (LongCtrlState.pid, 5.0, -1.5),
                                (LongCtrlState.stopping, 0.0, -0.5), (LongCtrlState.starting, 0.0, 0.5)):
      stock = dict(self.stock, COUNTER=int(self.stock['COUNTER']))
      CS = SimpleNamespace(
        das_3=stock, das_3_timestamp=NOW_NS, button_counter=0, brake_hold=False, jeep_driver_cancel=False,
        out=structs.CarState(canValid=True, vEgo=v_ego, standstill=v_ego < 1e-3),
      )
      CC = structs.CarControl(enabled=True, longActive=True)
      CC.actuators.accel = accel
      CC.actuators.longControlState = state
      controller.accel_last = accel
      sends = []
      controller.frame = 0
      controller.update_jeep_wk2_2019_long(CC, CS, NOW_NS, sends)
      self.assertFalse(any(frame[0] == 0x1F4 for frame in sends), state)
      sends = []
      controller.update_jeep_wk2_2019_long(CC, CS, NOW_NS + 8_000_000, sends)
      self.assertTrue(any(frame[0] == 0x1F4 for frame in sends), state)
      self.stock['COUNTER'] = (int(self.stock['COUNTER']) + 1) % 16

  def test_default_mode_bridges_the_factory_standstill_timeout(self):
    controller = CarController(DBC[self.CP.carFingerprint], self.CP)
    controller.jeep_hold_replay = True
    self.stock.update(ACC_ACTIVE=1, ACC_DECEL_REQ=1, ACC_DECEL=-2.0)
    out = structs.CarState(canValid=True, vEgo=0.0, standstill=True, gearShifter=structs.CarState.GearShifter.drive)
    CS = SimpleNamespace(
      das_3=dict(self.stock), das_3_timestamp=NOW_NS, button_counter=0, brake_hold=False, jeep_driver_cancel=False, out=out,
    )
    CC = structs.CarControl(enabled=False, longActive=False)
    sends = []
    controller.update_jeep_wk2_2019_long(CC, CS, NOW_NS, sends)
    self.assertTrue(controller.jeep_long_standstill_hold)
    CS.das_3 = dict(self.stock, ACC_ACTIVE=0, COUNTER=6)
    sends = []
    controller.update_jeep_wk2_2019_long(CC, CS, NOW_NS, sends)
    self.assertFalse(any(frame[0] == 0x1F4 for frame in sends))
    sends = []
    controller.update_jeep_wk2_2019_long(CC, CS, NOW_NS + 8_000_000, sends)
    self.assertEqual(sum(frame[0] == 0x1F4 for frame in sends), 1)
    self.assertTrue(CS.brake_hold)

  def test_can_health_yield_stops_das_3_and_never_resumes(self):
    # 2026-12-13 15:06:02: our second 0x1F4 transmitter drove bus 0 into bus-off. Stock owns DAS_3 from the trip on.
    self.assertIsNotNone(self.step(0.5, accel_last=0.5)[0])
    self.controller.can_health_yield = True
    out, sends = self.step(-1.0, accel_last=-1.0)
    self.assertIsNone(out)
    self.assertFalse(any(frame[0] == 0x1F4 for frame in sends))
    self.assertEqual(self.controller.accel_last, 0.0)
    self.assertFalse(self.controller.jeep_long_braking)
    self.assertEqual(self.controller.jeep_long_state, "yield to stock (CAN bus errors)")
    # Alpha long asked for again, healthy-looking stock frames, standstill start: still nothing.
    for state, v_ego in ((LongCtrlState.pid, 5.0), (LongCtrlState.stopping, 0.0), (LongCtrlState.starting, 0.0)):
      out, sends = self.step(0.5, v_ego=v_ego, state=state)
      self.assertIsNone(out)
      self.assertFalse(any(frame[0] in (0x1F4, 0x23B) for frame in sends))

  def test_can_health_yield_also_stops_the_disengaged_standstill_hold(self):
    self.stock.update(ACC_ACTIVE=1, ACC_DECEL_REQ=1, ACC_DECEL=-2.0)
    out = structs.CarState(canValid=True, vEgo=0.0, standstill=True, gearShifter=structs.CarState.GearShifter.drive)
    CS = SimpleNamespace(
      das_3=dict(self.stock), das_3_timestamp=NOW_NS, button_counter=0, brake_hold=False, jeep_driver_cancel=False, out=out,
    )
    CC = structs.CarControl(enabled=False, longActive=False)
    sends = []
    self.controller.update_jeep_wk2_2019_long(CC, CS, NOW_NS, sends)
    self.assertTrue(self.controller.jeep_long_standstill_hold)
    CS.das_3 = dict(self.stock, ACC_ACTIVE=0, COUNTER=6)
    self.controller.can_health_yield = True
    sends = []
    self.controller.update_jeep_wk2_2019_long(CC, CS, NOW_NS, sends)
    self.assertFalse(any(frame[0] == 0x1F4 for frame in sends))
    self.assertFalse(self.controller.jeep_long_standstill_hold)
    self.assertFalse(CS.brake_hold)


class TestWk2EngageButtons(unittest.TestCase):
  def _interface(self, alpha_long):
    cp = CarInterface.get_params(CAR.JEEP_GRAND_CHEROKEE_2019, gen_empty_fingerprint(), [], alpha_long, False, False)
    interface = CarInterface.__new__(CarInterface)
    interface.CP = cp
    return interface

  def test_set_plus_and_resume_engage_alpha_long(self):
    interface = self._interface(True)
    button = structs.CarState.ButtonEvent.Type
    for kind in (button.accelCruise, button.decelCruise, button.resumeCruise):
      self.assertTrue(interface.update_button_enable([structs.CarState.ButtonEvent(type=kind, pressed=False)]))
    self.assertFalse(interface.update_button_enable([structs.CarState.ButtonEvent(type=button.resumeCruise, pressed=True)]))
    # Live path: CarInterface.update_carstate uses CarState.update_button_enable.
    cs = CarState(interface.CP)
    for kind in (button.accelCruise, button.decelCruise, button.resumeCruise):
      self.assertTrue(cs.update_button_enable([structs.CarState.ButtonEvent(type=kind, pressed=False)]))
    self.assertFalse(cs.update_button_enable([structs.CarState.ButtonEvent(type=button.resumeCruise, pressed=True)]))

  def test_stock_acc_does_not_use_the_alpha_long_buttons(self):
    interface = self._interface(False)
    button = structs.CarState.ButtonEvent.Type
    self.assertFalse(interface.update_button_enable([structs.CarState.ButtonEvent(type=button.resumeCruise, pressed=False)]))
    cs = CarState(interface.CP)
    self.assertFalse(cs.update_button_enable([structs.CarState.ButtonEvent(type=button.resumeCruise, pressed=False)]))


if __name__ == '__main__':
  unittest.main()
