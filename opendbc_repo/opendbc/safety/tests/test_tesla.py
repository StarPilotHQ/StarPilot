#!/usr/bin/env python3
import random
import signal
import subprocess
import sys
import unittest
import numpy as np

from opendbc.car.lateral import get_max_angle_delta_vm, get_max_angle_vm
from opendbc.car.tesla.values import CarControllerParams, TeslaSafetyFlags
from opendbc.car.tesla.carcontroller import get_safety_CP
from opendbc.car.structs import CarParams
from opendbc.car.vehicle_model import VehicleModel
from opendbc.can import CANDefine
import opendbc.safety.tests.common as common
from opendbc.safety.tests.common import MAX_WRONG_COUNTERS, away_round, round_speed, speeds_within_delta
from opendbc.safety.tests.libsafety import libsafety_py

MSG_DAS_steeringControl = 0x488
MSG_APS_eacMonitor = 0x27d
MSG_DAS_Control = 0x2b9


def round_angle(apply_angle, can_offset=0):
  apply_angle_can = (apply_angle + 1638.35) / 0.1 + can_offset
  # 0.49999_ == 0.5
  rnd_offset = 1e-5 if apply_angle >= 0 else -1e-5
  return away_round(apply_angle_can + rnd_offset) * 0.1 - 1638.35


class TestTeslaNativeCallbacks(unittest.TestCase):
  def _assert_checksum_callback_finishes(self, param):
    packet = common.CANPackerSafety('tesla_model3_party').make_can_msg_safety('DI_speed', 0, {'DI_vehicleSpeed': 0})
    self.assertEqual((packet.addr, packet.bus, packet.data_len_code), (0x257, 0, 8))
    try:
      mutant = libsafety_py.libsafety.mutation_get_active_mutant()
    except AttributeError:
      mutant = None
    script = """import sys
from opendbc.car.structs import CarParams
from opendbc.safety.tests.libsafety import libsafety_py
libsafety_py.load(sys.argv[1])
safety = libsafety_py.libsafety
if sys.argv[2] != 'None':
  safety.mutation_set_active_mutant(int(sys.argv[2]))
print('NATIVE_SETUP_BEGIN', flush=True)
status = safety.set_safety_hooks(CarParams.SafetyModel.tesla, int(sys.argv[3]))
print('NATIVE_SETUP_RETURN', flush=True)
if status != 0:
  print('NATIVE_SETUP_ASSERTION', flush=True)
  raise SystemExit(1)
safety.init_tests()
packet = libsafety_py.make_CANPacket(0x257, 0, bytes.fromhex(sys.argv[4]))
print('NATIVE_CALLBACK_BEGIN', flush=True)
accepted = safety.safety_rx_hook(packet)
print('NATIVE_CALLBACK_RETURN', flush=True)
raise SystemExit(0 if accepted else 1)
"""
    try:
      result = subprocess.run([sys.executable, '-c', script, libsafety_py.libpath, str(mutant),
                               str(param), bytes(packet.data[0:8]).hex()], capture_output=True, text=True, timeout=10)
    except subprocess.TimeoutExpired as exc:
      output = exc.stdout or b''
      if isinstance(output, bytes):
        output = output.decode(errors='replace')
      setup_entered = 'NATIVE_SETUP_BEGIN' in output and 'NATIVE_SETUP_RETURN' not in output
      if 'NATIVE_CALLBACK_BEGIN' not in output and not setup_entered:
        raise RuntimeError('Native checksum probe did not reach its callback') from exc
      self.fail('Native checksum callback did not finish within ten seconds')
    setup_entered = 'NATIVE_SETUP_BEGIN' in result.stdout and 'NATIVE_SETUP_RETURN' not in result.stdout
    if result.returncode == -signal.SIGSEGV and setup_entered:
      self.fail('Native initialization faulted on a supported profile: ' + result.stderr)
    entered = 'NATIVE_CALLBACK_BEGIN' in result.stdout
    if result.returncode == -signal.SIGSEGV and entered and 'NATIVE_CALLBACK_RETURN' not in result.stdout:
      self.fail('Native checksum callback faulted on a fully allocated valid packet: ' + result.stderr)
    asserted = 'NATIVE_SETUP_ASSERTION' in result.stdout or 'NATIVE_CALLBACK_RETURN' in result.stdout
    if result.returncode not in (0, 1) or not asserted:
      raise RuntimeError(f'Native checksum probe infrastructure failure ({result.returncode}): {result.stdout}{result.stderr}')
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

  def test_stock_checksum_callback_finishes(self):
    self._assert_checksum_callback_finishes(0)

  def test_longitudinal_checksum_callback_finishes(self):
    self._assert_checksum_callback_finishes(TeslaSafetyFlags.LONG_CONTROL)


class TestTeslaSafetyBase(common.CarSafetyTest, common.AngleSteeringSafetyTest, common.LongitudinalAccelSafetyTest):

  DBC = "tesla_model3_party"
  SAFETY_MODEL = CarParams.SafetyModel.tesla

  RELAY_MALFUNCTION_ADDRS = {0: (MSG_DAS_steeringControl, MSG_APS_eacMonitor)}
  FWD_BLACKLISTED_ADDRS = {2: [MSG_DAS_steeringControl, MSG_APS_eacMonitor]}
  TX_MSGS = [[MSG_DAS_steeringControl, 0], [MSG_APS_eacMonitor, 0], [MSG_DAS_Control, 0]]

  STANDSTILL_THRESHOLD = 0.1
  GAS_PRESSED_THRESHOLD = 3

  # Angle control limits
  STEER_ANGLE_MAX = 360  # deg
  DEG_TO_CAN = 10

  # Real time limits
  LATERAL_FREQUENCY = 50  # Hz

  # Long control limits
  MAX_ACCEL = 3.52
  MIN_ACCEL = -3.48
  INACTIVE_ACCEL = 0.0

  cnt_angle_cmd = 0

  def _get_steer_cmd_angle_max(self, speed):
    return get_max_angle_vm(max(speed, 1), self.VM, CarControllerParams)

  def setUp(self):
    super().setUp()
    self.VM = VehicleModel(get_safety_CP())
    self.define = CANDefine(self.DBC)
    self.acc_states = {d: v for v, d in self.define.dv["DAS_control"]["DAS_accState"].items()}
    self.autopark_states = {d: v for v, d in self.define.dv["DI_state"]["DI_autoparkState"].items()}
    self.active_autopark_states = [self.autopark_states[s] for s in ('ACTIVE', 'COMPLETE', 'SELFPARK_STARTED')]

    self.steer_control_types = {d: v for v, d in self.define.dv["DAS_steeringControl"]["DAS_steeringControlType"].items()}

  def _angle_cmd_msg(self, angle: float, state: bool | int, increment_timer: bool = True, bus: int = 0):
    values = {"DAS_steeringAngleRequest": angle, "DAS_steeringControlType": int(state)}
    if increment_timer:
      self.safety.set_timer(self.cnt_angle_cmd * int(1e6 / self.LATERAL_FREQUENCY))
      self.__class__.cnt_angle_cmd += 1
    return self.packer.make_can_msg_safety("DAS_steeringControl", bus, values)

  def _angle_meas_msg(self, angle: float, hands_on_level: int = 0, eac_status: int = 1, eac_error_code: int = 0):
    values = {"EPAS3S_internalSAS": angle, "EPAS3S_handsOnLevel": hands_on_level,
              "EPAS3S_eacStatus": eac_status, "EPAS3S_eacErrorCode": eac_error_code}
    return self.packer.make_can_msg_safety("EPAS3S_sysStatus", 0, values)

  def _user_brake_msg(self, brake, quality_flag: bool = True):
    values = {"ESP_driverBrakeApply": 2 if brake else 1}
    if not quality_flag:
      values["ESP_driverBrakeApply"] = random.choice((0, 3))  # NotInit_orOff, Faulty_SNA
    return self.packer.make_can_msg_safety("ESP_status", 0, values)

  def _speed_msg(self, speed):
    values = {"DI_vehicleSpeed": speed * 3.6}
    return self.packer.make_can_msg_safety("DI_speed", 0, values)

  def _speed_msg_2(self, speed, quality_flag=True):
    values = {"ESP_vehicleSpeed": speed * 3.6, "ESP_wheelSpeedsQF": quality_flag}
    return self.packer.make_can_msg_safety("ESP_B", 0, values)

  def _vehicle_moving_msg(self, speed: float, quality_flag=True):
    values = {"ESP_vehicleStandstillSts": 1 if speed <= self.STANDSTILL_THRESHOLD else 0,
              "ESP_wheelSpeedsQF": quality_flag}
    return self.packer.make_can_msg_safety("ESP_B", 0, values)

  def _user_gas_msg(self, gas):
    values = {"DI_accelPedalPressed": gas > 0}
    return self.packer.make_can_msg_safety("DI_speed", 0, values)

  def _pcm_status_msg(self, enable, autopark_state=0):
    values = {
      "DI_cruiseState": 2 if enable else 0,
      "DI_autoparkState": autopark_state,
    }
    return self.packer.make_can_msg_safety("DI_state", 0, values)

  def _long_control_msg(self, set_speed, acc_state=0, jerk_limits=(0, 0), accel_limits=(0, 0), aeb_event=0, bus=0):
    values = {
      "DAS_setSpeed": set_speed,
      "DAS_accState": acc_state,
      "DAS_aebEvent": aeb_event,
      "DAS_jerkMin": jerk_limits[0],
      "DAS_jerkMax": jerk_limits[1],
      "DAS_accelMin": accel_limits[0],
      "DAS_accelMax": accel_limits[1],
    }
    return self.packer.make_can_msg_safety("DAS_control", bus, values)

  def _accel_msg(self, accel: float):
    # For common.LongitudinalAccelSafetyTest
    return self._long_control_msg(10, accel_limits=(accel, max(accel, 0)))

  def test_rx_hook(self):
    # counter check
    for msg_type in ("angle", "long", "speed", "speed_2"):
      # send multiple times to verify counter checks
      for i in range(10):
        if msg_type == "angle":
          msg = self._angle_cmd_msg(0, True, bus=2)
        elif msg_type == "long":
          msg = self._long_control_msg(0, bus=2)
        elif msg_type == "speed":
          msg = self._speed_msg(0)
        elif msg_type == "speed_2":
          msg = self._speed_msg_2(0)

        should_rx = i >= 5
        if not should_rx:
          # mess with checksums
          if msg_type == "angle":
            msg[0].data[3] = 0
          elif msg_type == "long":
            msg[0].data[7] = 0
          elif msg_type == "speed":
            msg[0].data[0] = 0
          elif msg_type == "speed_2":
            msg[0].data[7] = 0

        self.safety.set_controls_allowed(True)
        self.assertEqual(should_rx, self._rx(msg))
        self.assertEqual(should_rx, self.safety.get_controls_allowed())

      # Send static counters
      for i in range(MAX_WRONG_COUNTERS + 1):
        should_rx = i + 1 < MAX_WRONG_COUNTERS
        self.assertEqual(should_rx, self._rx(msg))
        self.assertEqual(should_rx, self.safety.get_controls_allowed())

  def test_vehicle_speed_measurements(self):
    # OVERRIDDEN: 79.1667 is the max speed in m/s
    self._common_measurement_test(self._speed_msg, 0, 285 / 3.6, 1,
                                  self.safety.get_vehicle_speed_min, self.safety.get_vehicle_speed_max)

  def test_rx_hook_speed_mismatch(self):
    # TODO: overridden because of custom rounding
    # Tesla relies on speed for lateral limits close to ISO 11270, so it checks two sources
    for speed in np.arange(0, 40, 0.5):
      # match signal rounding on CAN
      speed = away_round(speed / 0.08 * 3.6) * 0.08 / 3.6
      for speed_delta in np.arange(-5, 5, 0.1):
        speed_2 = max(speed + speed_delta, 0)
        speed_2 = away_round(speed_2 * 2 * 3.6) / 2 / 3.6

        # Set controls allowed in between rx since first message can reset it
        self.assertTrue(self._rx(self._speed_msg(speed)))
        self.safety.set_controls_allowed(True)
        self.assertTrue(self._rx(self._speed_msg_2(speed_2)))

        within_delta = speeds_within_delta(speed, speed_2)
        self.assertEqual(self.safety.get_controls_allowed(), within_delta)

    # Test ESP_B quality flag
    for quality_flag in (True, False):
      self.safety.set_controls_allowed(True)
      self.assertTrue(self._rx(self._speed_msg(0)))
      self.assertEqual(quality_flag, self._rx(self._speed_msg_2(0, quality_flag=quality_flag)))
      self.assertEqual(quality_flag, self.safety.get_controls_allowed())

  def test_user_brake_quality_flag(self):
    for quality_flag in (True, False):
      msg = self._user_brake_msg(True, quality_flag=quality_flag)
      self.assertEqual(quality_flag, self._rx(msg))

  def test_steering_wheel_disengage(self):
    # Tesla disengages when the user forcibly overrides the locked-in angle steering control
    # Either when the hands on level is high, or if there is a high angle rate fault
    for hands_on_level in range(4):
      for eac_status in range(8):
        for eac_error_code in range(16):
          self.safety.set_controls_allowed(True)

          should_disengage = hands_on_level >= 3 or (eac_status == 0 and eac_error_code == 9)
          self.assertTrue(self._rx(self._angle_meas_msg(0, hands_on_level=hands_on_level, eac_status=eac_status,
                                                        eac_error_code=eac_error_code)))
          self.assertNotEqual(should_disengage, self.safety.get_controls_allowed())
          self.assertEqual(should_disengage, self.safety.get_steering_disengage_prev())

          # Should not recover
          self.assertTrue(self._rx(self._angle_meas_msg(0, hands_on_level=0, eac_status=1, eac_error_code=0)))
          self.assertNotEqual(should_disengage, self.safety.get_controls_allowed())
          self.assertFalse(self.safety.get_steering_disengage_prev())

  def test_autopark_summon_while_enabled(self):
    # We should not respect Autopark that activates while controls are allowed
    self._rx(self._pcm_status_msg(True, 0))

    self._rx(self._pcm_status_msg(True, self.autopark_states["SELFPARK_STARTED"]))
    self.assertTrue(self.safety.get_controls_allowed())
    self.assertTrue(self._tx(self._angle_cmd_msg(0, True)))
    self.assertTrue(self._tx(self._long_control_msg(0, acc_state=self.acc_states["ACC_CANCEL_GENERIC_SILENT"])))

    # We should still not respect Autopark if we disengage cruise
    self._rx(self._pcm_status_msg(False, self.autopark_states["SELFPARK_STARTED"]))
    self.assertFalse(self.safety.get_controls_allowed())
    self.assertTrue(self._tx(self._angle_cmd_msg(0, False)))
    self.assertTrue(self._tx(self._long_control_msg(0, acc_state=self.acc_states["ACC_CANCEL_GENERIC_SILENT"])))

  def test_autopark_summon_behavior(self):
    for autopark_state in range(16):
      self._rx(self._pcm_status_msg(False, 0))

      # We shouldn't allow controls if Autopark is an active state
      autopark_active = autopark_state in self.active_autopark_states
      self._rx(self._pcm_status_msg(False, autopark_state))
      self._rx(self._pcm_status_msg(True, autopark_state))
      self.assertNotEqual(autopark_active, self.safety.get_controls_allowed())

      # We should also start blocking all inactive/active openpilot msgs
      self.assertNotEqual(autopark_active, self._tx(self._angle_cmd_msg(0, False)))
      self.assertNotEqual(autopark_active, self._tx(self._angle_cmd_msg(0, True)))
      self.assertNotEqual(autopark_active, self._tx(self._long_control_msg(0, acc_state=self.acc_states["ACC_CANCEL_GENERIC_SILENT"])))
      self.assertNotEqual(autopark_active or not self.LONGITUDINAL, self._tx(self._long_control_msg(0, acc_state=self.acc_states["ACC_ON"])))

      # Regain controls when Autopark disables
      self._rx(self._pcm_status_msg(True, 0))
      self.assertTrue(self.safety.get_controls_allowed())
      self.assertTrue(self._tx(self._angle_cmd_msg(0, False)))
      self.assertTrue(self._tx(self._angle_cmd_msg(0, True)))
      self.assertTrue(self._tx(self._long_control_msg(0, acc_state=self.acc_states["ACC_CANCEL_GENERIC_SILENT"])))
      self.assertEqual(self.LONGITUDINAL, self._tx(self._long_control_msg(0, acc_state=self.acc_states["ACC_ON"])))

  def test_steering_control_type(self):
    # Only angle control is allowed (no LANE_KEEP_ASSIST, EMERGENCY_LANE_KEEP, or FSD)
    self.safety.set_controls_allowed(True)
    for steer_control_type in range(8):
      should_tx = steer_control_type in (self.steer_control_types["NONE"],
                                         self.steer_control_types["ANGLE_CONTROL"])
      self.assertEqual(should_tx, self._tx(self._angle_cmd_msg(0, state=steer_control_type)))

  def test_stock_steering_control_passthrough(self):
    # Any car-initiated steering (LKAS, emergency LKAS, Autopark) is passed through (AmyJeanes, commaai/opendbc#2902)
    no_steer_msg = self._angle_cmd_msg(0, state=False)

    for steer_control_type in range(8):
      # stock system sends no steering control -> no forwarding, and OP is allowed to TX
      self.assertEqual(1, self._rx(self._angle_cmd_msg(0, state=self.steer_control_types["NONE"], bus=2)))
      self.assertEqual(-1, self.safety.safety_fwd_hook(2, MSG_DAS_steeringControl))
      self.assertTrue(self._tx(no_steer_msg))

      # stock system sends any steering control -> forwarding, and OP is not allowed to TX
      stock_steering = steer_control_type != self.steer_control_types["NONE"]
      self.assertEqual(1, self._rx(self._angle_cmd_msg(0, state=steer_control_type, bus=2)))
      self.assertEqual(0 if stock_steering else -1, self.safety.safety_fwd_hook(2, MSG_DAS_steeringControl))
      self.assertEqual(not stock_steering, self._tx(no_steer_msg))

  def test_stock_steering_control_while_enabled(self):
    # We should not respect stock steering control that activates while controls are allowed
    self.safety.set_controls_allowed(True)
    self._rx(self._angle_cmd_msg(0, state=self.steer_control_types["NONE"], bus=2))
    self._rx(self._angle_cmd_msg(0, state=self.steer_control_types["ANGLE_CONTROL"], bus=2))
    self.assertEqual(-1, self.safety.safety_fwd_hook(2, MSG_DAS_steeringControl))
    self.assertTrue(self._tx(self._angle_cmd_msg(0, True)))

    # We should still not respect it after controls are disallowed, until a new rising edge
    self.safety.set_controls_allowed(False)
    self._rx(self._angle_cmd_msg(0, state=self.steer_control_types["ANGLE_CONTROL"], bus=2))
    self.assertEqual(-1, self.safety.safety_fwd_hook(2, MSG_DAS_steeringControl))
    self.assertTrue(self._tx(self._angle_cmd_msg(0, False)))

  def test_stock_steering_control_before_controls_allowed(self):
    # Stock steering that came up before cruise stays passed through once controls are allowed, until it is released
    self._rx(self._pcm_status_msg(False))
    self._rx(self._angle_cmd_msg(0, state=self.steer_control_types["NONE"], bus=2))
    self._rx(self._angle_cmd_msg(0, state=self.steer_control_types["ANGLE_CONTROL"], bus=2))
    self._rx(self._pcm_status_msg(True))
    self.assertTrue(self.safety.get_controls_allowed())
    self.assertEqual(0, self.safety.safety_fwd_hook(2, MSG_DAS_steeringControl))
    self.assertFalse(self._tx(self._angle_cmd_msg(0, True)))
    self.assertFalse(self._tx(self._long_control_msg(0, acc_state=self.acc_states["ACC_CANCEL_GENERIC_SILENT"])))

    self._rx(self._angle_cmd_msg(0, state=self.steer_control_types["NONE"], bus=2))
    self.assertEqual(-1, self.safety.safety_fwd_hook(2, MSG_DAS_steeringControl))
    self.assertTrue(self._tx(self._angle_cmd_msg(0, False)))
    self.assertTrue(self._tx(self._long_control_msg(0, acc_state=self.acc_states["ACC_CANCEL_GENERIC_SILENT"])))

  # Tesla uses get_max_angle_delta_vm and get_max_angle_vm for real lateral accel and jerk limits
  # TODO: integrate this into AngleSteeringSafetyTest
  def test_angle_cmd_when_enabled(self):
    # We properly test lateral acceleration and jerk below
    pass

  def test_lateral_accel_limit(self):
    for speed in np.linspace(0, 40, 100):
      speed = max(speed, 1)
      # match DI_vehicleSpeed rounding on CAN
      speed = round_speed(away_round(speed / 0.08 * 3.6) * 0.08 / 3.6)
      for sign in (-1, 1):
        self.safety.set_controls_allowed(True)
        self._reset_speed_measurement(speed + 1)  # safety fudges the speed

        # angle signal can't represent 0, so it biases one unit down
        angle_unit_offset = -1 if sign == -1 else 0

        # at limit (safety tolerance adds 1)
        max_angle = round_angle(get_max_angle_vm(speed, self.VM, CarControllerParams), angle_unit_offset + 1) * sign
        max_angle = np.clip(max_angle, -self.STEER_ANGLE_MAX, self.STEER_ANGLE_MAX)
        self.safety.set_desired_angle_last(round(max_angle * self.DEG_TO_CAN))

        self.assertTrue(self._tx(self._angle_cmd_msg(max_angle, True)))

        # 1 unit above limit
        max_angle_raw = round_angle(get_max_angle_vm(speed, self.VM, CarControllerParams), angle_unit_offset + 2) * sign
        max_angle = np.clip(max_angle_raw, -self.STEER_ANGLE_MAX, self.STEER_ANGLE_MAX)
        self._tx(self._angle_cmd_msg(max_angle, True))

        # at low speeds max angle is above 360, so adding 1 has no effect
        should_tx = abs(max_angle_raw) >= self.STEER_ANGLE_MAX
        self.assertEqual(should_tx, self._tx(self._angle_cmd_msg(max_angle, True)))

  def test_lateral_jerk_limit(self):
    for speed in np.linspace(0, 40, 100):
      speed = max(speed, 1)
      # match DI_vehicleSpeed rounding on CAN
      speed = round_speed(away_round(speed / 0.08 * 3.6) * 0.08 / 3.6)
      for sign in (-1, 1):  # (-1, 1):
        self.safety.set_controls_allowed(True)
        self._reset_speed_measurement(speed + 1)  # safety fudges the speed
        self._tx(self._angle_cmd_msg(0, True))

        # angle signal can't represent 0, so it biases one unit down
        angle_unit_offset = 1 if sign == -1 else 0

        # Stay within limits
        # Up
        max_angle_delta = round_angle(get_max_angle_delta_vm(speed, self.VM, CarControllerParams), angle_unit_offset) * sign
        self.assertTrue(self._tx(self._angle_cmd_msg(max_angle_delta, True)))

        # Don't change
        self.assertTrue(self._tx(self._angle_cmd_msg(max_angle_delta, True)))

        # Down
        self.assertTrue(self._tx(self._angle_cmd_msg(0, True)))

        # Inject too high rates
        # Up
        max_angle_delta = round_angle(get_max_angle_delta_vm(speed, self.VM, CarControllerParams), angle_unit_offset + 1) * sign
        self.assertFalse(self._tx(self._angle_cmd_msg(max_angle_delta, True)))

        # Don't change
        self.safety.set_desired_angle_last(round(max_angle_delta * self.DEG_TO_CAN))
        self.assertTrue(self._tx(self._angle_cmd_msg(max_angle_delta, True)))

        # Down
        self.assertFalse(self._tx(self._angle_cmd_msg(0, True)))

        # Recover
        self.assertTrue(self._tx(self._angle_cmd_msg(0, True)))


class TestTeslaStockSafety(TestTeslaSafetyBase):

  LONGITUDINAL = False

  def test_cancel(self):
    for acc_state in range(16):
      self.safety.set_controls_allowed(True)
      should_tx = acc_state == self.acc_states["ACC_CANCEL_GENERIC_SILENT"]
      self.assertFalse(self._tx(self._long_control_msg(0, acc_state=acc_state, accel_limits=(self.MIN_ACCEL, self.MAX_ACCEL))))
      self.assertEqual(should_tx, self._tx(self._long_control_msg(0, acc_state=acc_state)))

  def test_no_aeb(self):
    for aeb_event in range(4):
      should_tx = aeb_event == 0
      ret = self._tx(self._long_control_msg(10, acc_state=self.acc_states["ACC_CANCEL_GENERIC_SILENT"], aeb_event=aeb_event))
      self.assertEqual(ret, should_tx)

  def test_stock_aeb_no_cancel(self):
    # No passthrough logic since we always forward DAS_control,
    # but ensure we can't send cancel cmd while stock AEB is active
    no_aeb_msg = self._long_control_msg(10, acc_state=self.acc_states["ACC_CANCEL_GENERIC_SILENT"], aeb_event=0)
    no_aeb_msg_cam = self._long_control_msg(10, aeb_event=0, bus=2)
    aeb_msg_cam = self._long_control_msg(10, aeb_event=1, bus=2)

    # stock system sends no AEB -> no forwarding, and OP is allowed to TX
    self.assertEqual(1, self._rx(no_aeb_msg_cam))
    self.assertEqual(0, self.safety.safety_fwd_hook(2, no_aeb_msg_cam.addr))
    self.assertTrue(self._tx(no_aeb_msg))

    # stock system sends AEB -> forwarding, and OP is not allowed to TX
    self.assertEqual(1, self._rx(aeb_msg_cam))
    self.assertEqual(0, self.safety.safety_fwd_hook(2, aeb_msg_cam.addr))
    self.assertFalse(self._tx(no_aeb_msg))


class TestTeslaLongitudinalSafety(TestTeslaSafetyBase):
  SAFETY_PARAM = TeslaSafetyFlags.LONG_CONTROL

  RELAY_MALFUNCTION_ADDRS = {0: (MSG_DAS_steeringControl, MSG_APS_eacMonitor, MSG_DAS_Control)}
  FWD_BLACKLISTED_ADDRS = {2: [MSG_DAS_steeringControl, MSG_APS_eacMonitor, MSG_DAS_Control]}

  def test_no_aeb(self):
    for aeb_event in range(4):
      self.assertEqual(self._tx(self._long_control_msg(10, aeb_event=aeb_event)), aeb_event == 0)

  def test_stock_aeb_passthrough(self):
    no_aeb_msg = self._long_control_msg(10, aeb_event=0)
    no_aeb_msg_cam = self._long_control_msg(10, aeb_event=0, bus=2)
    aeb_msg_cam = self._long_control_msg(10, aeb_event=1, bus=2)

    # stock system sends no AEB -> no forwarding, and OP is allowed to TX
    self.assertEqual(1, self._rx(no_aeb_msg_cam))
    self.assertEqual(-1, self.safety.safety_fwd_hook(2, no_aeb_msg_cam.addr))
    self.assertTrue(self._tx(no_aeb_msg))

    # stock system sends AEB -> forwarding, and OP is not allowed to TX
    self.assertEqual(1, self._rx(aeb_msg_cam))
    self.assertEqual(0, self.safety.safety_fwd_hook(2, aeb_msg_cam.addr))
    self.assertFalse(self._tx(no_aeb_msg))

  def test_stock_steering_control_passes_its_own_long_through(self):
    # Autopark steers and sets its speed itself: while the car steers (rising edge with controls not allowed), its
    # DAS_control is forwarded and openpilot's is blocked, as for stock AEB
    self._rx(self._angle_cmd_msg(0, state=self.steer_control_types["NONE"], bus=2))
    self.assertEqual(-1, self.safety.safety_fwd_hook(2, MSG_DAS_Control))
    self.assertTrue(self._tx(self._long_control_msg(10, acc_state=self.acc_states["ACC_ON"])))

    self._rx(self._angle_cmd_msg(0, state=self.steer_control_types["ANGLE_CONTROL"], bus=2))
    self.assertEqual(0, self.safety.safety_fwd_hook(2, MSG_DAS_Control))
    self.assertFalse(self._tx(self._long_control_msg(10, acc_state=self.acc_states["ACC_ON"])))
    self.assertFalse(self._tx(self._long_control_msg(0, acc_state=self.acc_states["ACC_CANCEL_GENERIC_SILENT"])))

    # back to NONE: openpilot's DAS_control again
    self._rx(self._angle_cmd_msg(0, state=self.steer_control_types["NONE"], bus=2))
    self.assertEqual(-1, self.safety.safety_fwd_hook(2, MSG_DAS_Control))
    self.assertTrue(self._tx(self._long_control_msg(10, acc_state=self.acc_states["ACC_ON"])))

  def test_prevent_reverse(self):
    # Note: Tesla can reverse while at a standstill if both accel_min and accel_max are negative.
    self.safety.set_controls_allowed(True)

    # accel_min and accel_max are positive
    self.assertTrue(self._tx(self._long_control_msg(set_speed=10, accel_limits=(1.1, 0.8))))
    self.assertTrue(self._tx(self._long_control_msg(set_speed=0, accel_limits=(1.1, 0.8))))

    # accel_min and accel_max are both zero
    self.assertTrue(self._tx(self._long_control_msg(set_speed=10, accel_limits=(0, 0))))
    self.assertTrue(self._tx(self._long_control_msg(set_speed=0, accel_limits=(0, 0))))

    # accel_min and accel_max have opposing signs
    self.assertTrue(self._tx(self._long_control_msg(set_speed=10, accel_limits=(-0.8, 1.3))))
    self.assertTrue(self._tx(self._long_control_msg(set_speed=0, accel_limits=(0.8, -1.3))))
    self.assertTrue(self._tx(self._long_control_msg(set_speed=0, accel_limits=(0, -1.3))))

    # accel_min and accel_max are negative
    self.assertFalse(self._tx(self._long_control_msg(set_speed=10, accel_limits=(-1.1, -0.6))))
    self.assertFalse(self._tx(self._long_control_msg(set_speed=0, accel_limits=(-0.6, -1.1))))
    self.assertFalse(self._tx(self._long_control_msg(set_speed=0, accel_limits=(-0.1, -0.1))))

  def test_accel_with_gas_pressed(self):
    # The accelerator does not block acceleration limits: the request carries on under the pedal (the car shows
    # OVERRIDE and follows the pedal), so it is already in place when the pedal comes up. Limits still apply.
    self.safety.set_controls_allowed(True)
    self._rx(self._user_gas_msg(50))
    self._rx(self._user_gas_msg(50))
    self.assertTrue(self.safety.get_gas_pressed_prev())
    self.assertTrue(self.safety.get_controls_allowed())
    for accel in (-1.5, 0.0, 1.2, self.MAX_ACCEL):
      self.assertTrue(self._tx(self._accel_msg(accel)), accel)
    self.assertFalse(self._tx(self._accel_msg(self.MAX_ACCEL + 0.5)))
    self.assertFalse(self._tx(self._accel_msg(self.MIN_ACCEL - 0.5)))

    for jerk_limits in ((-4.9, 0.0), (0.0, 4.9), (-4.9, 4.9)):
      self.assertFalse(self._tx(self._long_control_msg(10, jerk_limits=jerk_limits, accel_limits=(1.2, 1.2))))

    # Controls not allowed: only the inactive value, as without the pedal
    self.safety.set_controls_allowed(False)
    self.assertFalse(self._tx(self._accel_msg(1.2)))
    self.assertTrue(self._tx(self._accel_msg(self.INACTIVE_ACCEL)))


  def test_pedal_bit_chatter_with_confirmed_release(self):
    def pedal_pos(percent):
      return self.packer.make_can_msg_safety("DI_systemStatus", 0, {"DI_accelPedalPos": percent})

    normal_jerk = self._long_control_msg(10, jerk_limits=(-4.9, 4.9), accel_limits=(-2.12, 0))
    zero_jerk = self._long_control_msg(10, accel_limits=(-2.12, 0))
    self._rx(self._pcm_status_msg(True))
    self._rx(self._user_gas_msg(1))
    self.assertFalse(self._tx(normal_jerk))  # No position sample yet
    self._rx(pedal_pos(0))
    for pressed in (1, 0, 1, 0, 1):
      self._rx(self._user_gas_msg(pressed))
      self.assertFalse(self.safety.get_gas_pressed_prev())
      self.assertTrue(self._tx(normal_jerk))

    self.safety.set_timer(30_001)
    self.assertFalse(self._tx(normal_jerk))  # Stale position
    self._rx(pedal_pos(0.4))
    self._rx(self._user_gas_msg(0))
    self.assertTrue(self.safety.get_gas_pressed_prev())
    self.assertFalse(self._tx(normal_jerk))
    self.assertTrue(self._tx(zero_jerk))

    self._rx(pedal_pos(0))
    takeover = self.packer.make_can_msg_safety("DI_state", 0, {"DI_cruiseState": 4})
    self._rx(takeover)
    self.assertFalse(self._tx(normal_jerk))
    self._rx(self._user_gas_msg(1))
    self.assertTrue(self.safety.get_gas_pressed_prev())
    self.assertFalse(self._tx(normal_jerk))
    self._rx(self._pcm_status_msg(True))
    self.assertTrue(self._tx(normal_jerk))
    self.safety.set_timer(230_002)
    self._rx(pedal_pos(0))
    self._rx(self._user_gas_msg(1))
    self.assertFalse(self._tx(normal_jerk))  # Stale cruise state


class TestTeslaIgnition(common.SafetyTestBase):
  DBC = "tesla_model3_party"
  SAFETY_MODEL = None

  TX_MSGS: list = []

  def _msg(self, counter, state):
    return self.packer.make_can_msg_safety("VCFRONT_LVPowerState", 0,
                                           {"VCFRONT_LVPowerStateCounter": counter,
                                            "VCFRONT_vehiclePowerState": state})

  # VEHICLE_POWER_STATE_DRIVE=3 (counter-gated)
  def test_ignition_on(self):
    for i in range(16):
      self.safety.init_tests()
      self.safety.ignition_can_hook(self._msg(i, 3))
      self.assertFalse(self.safety.get_ignition_can())
      self.safety.ignition_can_hook(self._msg((i + 1) % 16, 3))
      self.assertTrue(self.safety.get_ignition_can())

  def test_ignition_off(self):
    self.safety.ignition_can_hook(self._msg(0, 3))
    self.safety.ignition_can_hook(self._msg(1, 3))
    self.assertTrue(self.safety.get_ignition_can())
    self.safety.ignition_can_hook(self._msg(2, 2))
    self.safety.ignition_can_hook(self._msg(3, 2))
    self.assertFalse(self.safety.get_ignition_can())


class TestTeslaHW4Gen2Param(unittest.TestCase):
  """2026+ Model Y (HW4 gen2): safety bit 4, only on a plain word."""
  HW4_GEN2 = int(TeslaSafetyFlags.HW4_GEN2)
  LONG = int(TeslaSafetyFlags.LONG_CONTROL)

  def setUp(self):
    self.safety = libsafety_py.libsafety

  def _accepted(self, param):
    self.safety.set_safety_hooks(CarParams.SafetyModel.tesla, param)
    return (self.safety.get_current_safety_mode() == CarParams.SafetyModel.tesla and
            self.safety.get_current_safety_param() == param)

  def test_plain_words_only(self):
    self.assertTrue(self._accepted(self.HW4_GEN2))
    self.assertTrue(self._accepted(self.HW4_GEN2 | self.LONG))
    for other in (256, 257, 512, 513, 2048, 2049, 4097, 16, 17, 2):
      self.assertFalse(self._accepted(self.HW4_GEN2 | other), other)

  def _rx(self, *messages):
    packer = common.CANPackerSafety("tesla_model3_party")
    for name, bus, values in messages:
      self.safety.safety_rx_hook(packer.make_can_msg_safety(name, bus, values))
    return self.safety.safety_config_valid()

  def test_no_ui_warning_needed(self):
    # UI_warning (0x311) is not sent on HW4 gen2, so it is not one of the messages the safety mode needs there
    needed = (("DAS_control", 2, {}), ("DAS_steeringControl", 2, {}), ("DI_speed", 0, {}),
              ("ESP_B", 0, {"ESP_wheelSpeedsQF": 1}), ("EPAS3S_sysStatus", 0, {"EPAS3S_eacStatus": 1}),
              ("DI_systemStatus", 0, {}), ("ESP_status", 0, {"ESP_driverBrakeApply": 1}), ("DI_state", 0, {}))
    for longitudinal in (0, self.LONG):
      self.assertTrue(self._accepted(self.HW4_GEN2 | longitudinal))
      self.assertFalse(self._rx(*needed[:-1]))
      self.assertTrue(self._rx(needed[-1]))

      self.assertTrue(self._accepted(longitudinal))
      self.assertFalse(self._rx(*needed))
      self.assertTrue(self._rx(("UI_warning", 0, {})))


if __name__ == "__main__":
  unittest.main()
