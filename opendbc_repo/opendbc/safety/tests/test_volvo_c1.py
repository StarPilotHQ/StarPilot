#!/usr/bin/env python3
"""
Safety tests for Volvo C1 (V40), safetyParam 2. The mode lives at
``opendbc/safety/modes/volvo_c1.h`` and is selected by ``volvo_dispatch.h``.

C1 uses the V40's legacy CAN layout and its own safety allowlist, exercised
through the generic ``CarSafetyTest`` harness.
"""

import unittest

from opendbc.car.structs import CarParams
from opendbc.car.volvo.interface import SAFETY_VOLVO
from opendbc.car.volvo.values import VolvoSafetyFlags
from opendbc.car.volvo.volvocan import create_c1_checksum, create_c1_steering_control
from opendbc.safety.tests.libsafety import libsafety_py
import opendbc.safety.tests.common as common
from opendbc.safety.tests.common import CANPackerSafety

# Must match VOLVO_FLAG_C1 in opendbc/safety/modes/volvo_dispatch.h
VOLVO_FLAG_C1 = VolvoSafetyFlags.C1.value

# Bus layout (must match VOLVO_C1_PT_BUS / VOLVO_C1_CAM_BUS in volvo_c1.h)
VOLVO_MAIN_BUS = 0
VOLVO_PARTY_BUS = 2


class TestVolvoC1(common.CarSafetyTest, common.AngleSteeringSafetyTest):
  TX_MSGS = [[0xD0, VOLVO_MAIN_BUS], [0x125, VOLVO_PARTY_BUS], [0x10, VOLVO_MAIN_BUS]]
  RELAY_MALFUNCTION_ADDRS = {
    VOLVO_MAIN_BUS: (0xD0,),
    VOLVO_PARTY_BUS: (0x125,),
  }
  FWD_BLACKLISTED_ADDRS = {
    VOLVO_MAIN_BUS: [0x125],
    VOLVO_PARTY_BUS: [0xD0],
  }
  STANDSTILL_THRESHOLD = 0.1
  GAS_PRESSED_THRESHOLD = 5.0

  STEER_ANGLE_MAX = 359.9
  STEER_ANGLE_TEST_MAX = 350.0
  DEG_TO_CAN = 1 / 0.04395
  ANGLE_RATE_BP = [7.0, 17.0, 36.0]
  ANGLE_RATE_UP = [2.0, 0.25, 0.1]
  ANGLE_RATE_DOWN = [2.0, 0.25, 0.1]

  def setUp(self):
    self.packer = CANPackerSafety("volvo_v40_2017_pt")
    self.safety = libsafety_py.libsafety
    self.safety.set_safety_hooks(SAFETY_VOLVO, VOLVO_FLAG_C1)
    self.safety.init_tests()

  def _angle_cmd_msg(self, angle: float, enabled: bool, increment_timer: bool = True):
    values = {
      "SET_X_E3": 0xE3,
      "SET_X_B4": 0xB4,
      "SET_X_08": 0x08,
      "LKAAngleReq": angle,
      "LKASteerDirection": 3 if enabled else 0,
      "TrqLim": 0,
      "SET_X_25": 0x25,
      "SET_X_02": 0x02,
    }

    def fix_checksum(msg):
      address, data, bus = msg
      data = bytearray(data)
      data[6] = create_c1_checksum(data)
      return address, data, bus

    return self.packer.make_can_msg_safety("FSM1", VOLVO_MAIN_BUS, values, fix_checksum)

  def _angle_meas_msg(self, angle: float):
    return self.packer.make_can_msg_safety(
      "PSCM1", VOLVO_MAIN_BUS, {"SteeringAngleServo": angle})

  def _speed_msg(self, speed):
    return self.packer.make_can_msg_safety(
      "VehicleSpeed1", VOLVO_MAIN_BUS, {"VehicleSpeed": speed * 3.6})

  def _speed_msg_2(self, speed):
    return None

  def _user_brake_msg(self, brake):
    return self.packer.make_can_msg_safety(
      "PedalandBrake", VOLVO_MAIN_BUS, {"BrakePedalActive2": bool(brake)})

  def _user_gas_msg(self, gas):
    return self.packer.make_can_msg_safety(
      "PedalandBrake", VOLVO_MAIN_BUS, {"AccPedal": gas})

  def _pcm_status_msg(self, enable):
    return self.packer.make_can_msg_safety(
      "FSM0", VOLVO_PARTY_BUS, {"ACCStatusActive": bool(enable)})

  def test_cancel_button_only(self):
    allowed = self.packer.make_can_msg_safety(
      "CCButtons", VOLVO_MAIN_BUS, {"ACCStopBtn": 1})
    self.assertTrue(self._tx(allowed))

    for signal in ("ACCOnOffBtn", "ACCSetBtn", "ACCResumeBtn", "ACCMinusBtn",
                   "TimeGapIncreaseBtn", "TimeGapDecreaseBtn"):
      msg = self.packer.make_can_msg_safety("CCButtons", VOLVO_MAIN_BUS, {signal: 1})
      self.assertFalse(self._tx(msg), signal)

  def test_pscm_relay_cannot_invent_angle(self):
    for _ in range(common.MAX_SAMPLE_VALS):
      self._rx(self._angle_meas_msg(10))
    valid = self.packer.make_can_msg_safety(
      "PSCM1", VOLVO_PARTY_BUS, {"SteeringAngleServo": 10, "LKATorque": 0})
    invalid = self.packer.make_can_msg_safety(
      "PSCM1", VOLVO_PARTY_BUS, {"SteeringAngleServo": 20, "LKATorque": 0})
    self.assertTrue(self._tx(valid))
    self.assertFalse(self._tx(invalid))

  def test_pscm_relay_requires_zero_lka_torque(self):
    # The controller always relays LKATorque 0 (raw 2000); any other torque is rejected.
    for _ in range(common.MAX_SAMPLE_VALS):
      self._rx(self._angle_meas_msg(10))
    for torque, allowed in ((0, True), (1, False), (-1, False)):
      msg = self.packer.make_can_msg_safety(
        "PSCM1", VOLVO_PARTY_BUS, {"SteeringAngleServo": 10, "LKATorque": torque})
      self.assertEqual(allowed, self._tx(msg), torque)

  def test_pscm_relay_preserves_full_lock_angle(self):
    for angle in (-720, 500):
      for _ in range(common.MAX_SAMPLE_VALS):
        self._rx(self._angle_meas_msg(angle))
      relayed = self.packer.make_can_msg_safety(
        "PSCM1", VOLVO_PARTY_BUS, {"SteeringAngleServo": angle, "LKATorque": 0})
      self.assertTrue(self._tx(relayed), angle)

  def test_steering_static_fields_and_checksum(self):
    self.safety.set_controls_allowed(True)
    self._reset_angle_measurement(0)
    self._reset_speed_measurement(10)
    self._set_prev_desired_angle(0)
    valid = self._angle_cmd_msg(0, True)
    self.assertTrue(self._tx(valid))

    for byte_index in (0, 1, 2, 3, 4, 6, 7):
      invalid = self._angle_cmd_msg(0, True)
      invalid[0].data[byte_index] ^= 0x4 if byte_index in (4, 7) else 0x1
      self.assertFalse(self._tx(invalid), byte_index)

  def test_controller_steering_message_is_allowed(self):
    self.safety.set_controls_allowed(True)
    self._reset_angle_measurement(0)
    self._reset_speed_measurement(10)
    self._set_prev_desired_angle(0)
    address, data, bus = create_c1_steering_control(self.packer, 0, True)
    self.assertTrue(self._tx(libsafety_py.make_CANPacket(address, bus, data)))

  def test_angle_error_band_forces_convergence(self):
    # The command may sit at most 455 CAN counts (~20 deg) from the measured angle.
    # When the last command is already outside that band (above or below), the
    # next one must step back toward the measurement: holding is rejected and only
    # steps of at least the relaxed rate are accepted.
    self.safety.set_controls_allowed(True)
    self._reset_angle_measurement(0)
    self._reset_speed_measurement(10)
    step = 0.04395  # one CAN count in degrees
    for prev in (30.0, -30.0):
      toward_meas = -1 if prev > 0 else 1

      self._set_prev_desired_angle(prev)
      self.assertFalse(self._tx(self._angle_cmd_msg(prev, True)), prev)

      allowed = []
      for i in range(1, 100):
        angle = prev + toward_meas * i * step
        self._set_prev_desired_angle(prev)
        if self._tx(self._angle_cmd_msg(angle, True)):
          allowed.append(i)
      self.assertTrue(allowed, f"no convergent step accepted from {prev}")
      # Small steps that don't converge fast enough are rejected...
      self.assertGreater(min(allowed), 1, prev)
      # ...and so are steps beyond the normal rate limit.
      self.assertLess(max(allowed), 99, prev)

  def test_angle_error_band_edge_is_exact(self):
    # The band is 455 counts plus one, so a command one count past a last command at the
    # edge is still allowed, and one more is not.
    self.safety.set_controls_allowed(True)
    self._reset_angle_measurement(0)
    self._reset_speed_measurement(10)
    for sign in (1, -1):
      for raw, allowed in ((456, True), (457, False)):
        self.safety.set_desired_angle_last(sign * 455)
        self.assertEqual(allowed, self._tx(self._angle_cmd_msg(sign * raw * 0.04395, True)), sign * raw)

  def test_gas_pressed_edge_is_exactly_5_percent(self):
    # AccPedal is DBC factor 0.1, so this is raw 50 (not pressed) against raw 51
    for gas, pressed in ((5.0, False), (5.1, True), (5.0, False)):
      self._rx(self._user_gas_msg(gas))
      self.assertEqual(pressed, self.safety.get_gas_pressed_prev(), gas)

  def test_each_brake_bit_alone(self):
    # Both BrakePedalActive2 (bit 24) and BrakePedalActive (bit 38) mean braking, no other bit does
    for bit in range(64):
      data = bytearray(8)
      data[bit // 8] = 1 << (bit % 8)
      self.assertTrue(self._rx(libsafety_py.make_CANPacket(0x55, VOLVO_MAIN_BUS, bytes(data))), bit)
      self.assertEqual(bit in (24, 38), self.safety.get_brake_pressed_prev(), bit)
      self.assertTrue(self._rx(libsafety_py.make_CANPacket(0x55, VOLVO_MAIN_BUS, bytes(8))), bit)
      self.assertFalse(self.safety.get_brake_pressed_prev(), bit)

  def test_pscm_relay_rejects_byte_1_bit_5(self):
    for _ in range(common.MAX_SAMPLE_VALS):
      self._rx(self._angle_meas_msg(10))
    valid = self.packer.make_can_msg_safety(
      "PSCM1", VOLVO_PARTY_BUS, {"SteeringAngleServo": 10, "LKATorque": 0})
    self.assertTrue(self._tx(valid))
    valid[0].data[1] |= 0x20
    self.assertFalse(self._tx(valid))

  def test_cancel_requires_a_zero_prefix(self):
    # Bytes 0-5 must stay at the controller's all-zero template
    for index in range(6):
      msg = self.packer.make_can_msg_safety("CCButtons", VOLVO_MAIN_BUS, {"ACCStopBtn": 1})
      self.assertTrue(self._tx(msg), index)
      msg[0].data[index] = 1
      self.assertFalse(self._tx(msg), index)


class TestVolvoSafetyParam(unittest.TestCase):
  def setUp(self):
    self.safety = libsafety_py.libsafety

  def test_supported_params_select_volvo(self):
    for param in (0, VolvoSafetyFlags.C1.value, VolvoSafetyFlags.EUCD.value):
      self.assertEqual(self.safety.set_safety_hooks(SAFETY_VOLVO, param), 0, param)
      self.assertEqual(self.safety.get_current_safety_mode(), SAFETY_VOLVO, param)
      self.assertEqual(self.safety.get_current_safety_param(), param, param)

  def test_unsupported_params_fall_back_to_no_output(self):
    for param in (1, 3, 4, 5, 6, 7, 9, 10, 0xFFFF):
      self.assertNotEqual(self.safety.set_safety_hooks(SAFETY_VOLVO, param), 0, param)
      self.assertEqual(self.safety.get_current_safety_mode(), CarParams.SafetyModel.noOutput, param)
      self.assertEqual(self.safety.get_current_safety_param(), 0, param)


if __name__ == "__main__":
  unittest.main()
