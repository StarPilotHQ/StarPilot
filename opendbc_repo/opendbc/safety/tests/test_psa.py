#!/usr/bin/env python3
import unittest
import numpy as np

from opendbc.car.lateral import AngleSteeringLimitsVM, get_max_angle_delta_vm, get_max_angle_vm
from opendbc.car.psa.carcontroller import get_safety_CP
from opendbc.car.psa.values import CarControllerParams, PSASafetyFlags
from opendbc.car.structs import CarParams
from opendbc.car.vehicle_model import VehicleModel
import opendbc.safety.tests.common as common

LANE_KEEP_ASSIST = 0x3F2


class SafetyLimits(CarControllerParams):
  ANGLE_LIMITS = AngleSteeringLimitsVM(390)  # safety uses the ISO limits


class TestPsaSafetyBase(common.CarSafetyTest, common.AngleSteeringSafetyTest):
  DBC = "psa_aee2010_r3"
  SAFETY_MODEL = CarParams.SafetyModel.psa

  RELAY_MALFUNCTION_ADDRS = {0: (LANE_KEEP_ASSIST,)}
  FWD_BLACKLISTED_ADDRS = {2: [LANE_KEEP_ASSIST]}
  TX_MSGS = [[1010, 0]]

  MAIN_BUS = 0
  ADAS_BUS = 1
  CAM_BUS = 2
  ANGLE_BUS = MAIN_BUS

  STEER_ANGLE_MAX = 390
  DEG_TO_CAN = 10

  LATERAL_FREQUENCY = 20  # Hz

  cnt_angle_cmd = 0

  def setUp(self):
    super().setUp()
    self.VM = VehicleModel(get_safety_CP())

  def _get_steer_cmd_angle_max(self, speed):
    return get_max_angle_vm(max(speed, 1), self.VM, SafetyLimits)

  def _angle_cmd_msg(self, angle: float, enabled: bool, increment_timer: bool = True):
    if increment_timer:
      self.safety.set_timer(self.cnt_angle_cmd * int(1e6 / self.LATERAL_FREQUENCY))
      self.__class__.cnt_angle_cmd += 1
    values = {"SET_ANGLE": angle, "TORQUE_FACTOR": 100 if enabled else 0}
    return self.packer.make_can_msg_safety("LANE_KEEP_ASSIST", self.MAIN_BUS, values)

  def _angle_meas_msg(self, angle: float):
    values = {"ANGLE": angle}
    return self.packer.make_can_msg_safety("STEERING_ALT", self.ANGLE_BUS, values)

  def _pcm_status_msg(self, enable):
    values = {"RVV_ACC_ACTIVATION_REQ": enable}
    return self.packer.make_can_msg_safety("HS2_DAT_MDD_CMD_452", self.ADAS_BUS, values)

  def _speed_msg(self, speed):
    values = {"VITESSE_VEHICULE_ROUES": speed * 3.6}
    return self.packer.make_can_msg_safety("HS2_DYN_ABR_38D", self.MAIN_BUS, values)

  def _user_brake_msg(self, brake):
    values = {"P013_MainBrake": brake}
    return self.packer.make_can_msg_safety("Dat_BSI", self.CAM_BUS, values)

  def _user_gas_msg(self, gas):
    values = {"GAS_PEDAL": int(gas * 100)}
    return self.packer.make_can_msg_safety("DRIVER", self.CAM_BUS, values)

  def test_rx_hook(self):
    # speed
    for _ in range(10):
      self.assertTrue(self._rx(self._speed_msg(0)))
    msg = self._speed_msg(0)
    # invalidate checksum
    msg[0].data[5] = 0x00
    self.assertFalse(self._rx(msg))

    # cruise
    for _ in range(10):
      self.assertTrue(self._rx(self._pcm_status_msg(0)))
    msg = self._pcm_status_msg(0)
    # invalidate checksum
    msg[0].data[5] = 0x00
    self.assertFalse(self._rx(msg))
    msg = self._pcm_status_msg(0)
    # write to unused payload byte
    msg[0].data[6] = 0xAB
    self.assertTrue(self._rx(msg))

  def test_speed_quality_and_moving_bits(self):
    for raw in (0, 1, 0x00FF, 0xFF00, 0xFEFF, 0xFFFE, 0xFFFF, *(1 << i for i in range(16))):
      self._reset_safety_hooks()
      self.assertTrue(self._rx(self._speed_msg(0)))
      self.safety.set_controls_allowed(True)
      msg = self._speed_msg(raw / 360)
      self.assertEqual(bytes(msg[0].data[0:2]), raw.to_bytes(2, 'big'))
      self.assertEqual(self._rx(msg), raw != 0xFFFF)
      self.assertEqual(self.safety.get_vehicle_moving(), raw not in (0, 0xFFFF))
      if raw == 0xFFFF:
        self.assertFalse(self.safety.get_controls_allowed())
        self.assertTrue(self._rx(self._speed_msg(0)))

  def test_gas_msg_lengths(self):
    for length in (6, 7):
      self._reset_safety_hooks()
      for gas in (1, 0):
        self.assertTrue(self._rx(common.make_msg(self.CAM_BUS, 0x56E, dat=bytes([0, 0, 0, gas]).ljust(length, b"\x00"))))
        self.assertEqual(gas, self.safety.get_gas_pressed_prev())

  def test_angle_cmd_when_enabled(self):
    # lateral accel and jerk limits, safety allows one CAN unit of tolerance
    for speed in np.linspace(1, 40, 100):
      speed = common.round_speed(common.away_round(speed * 360) / 360)  # 0.01 km/h on CAN
      self._reset_speed_measurement(speed + 1)  # safety fudges the speed
      max_angle = int(get_max_angle_vm(speed, self.VM, SafetyLimits) * self.DEG_TO_CAN + 1)
      max_delta = int(get_max_angle_delta_vm(speed, self.VM, SafetyLimits) * self.DEG_TO_CAN + 1)

      for last, limit in ((max_angle, max_angle), (0, max_delta)):
        if limit >= self.STEER_ANGLE_MAX * self.DEG_TO_CAN:
          continue
        for sign in (-1, 1):
          for over in (0, 1):
            self.safety.set_controls_allowed(True)
            self.safety.set_desired_angle_last(sign * last)
            self.assertEqual(not over, self._tx(self._angle_cmd_msg(sign * (limit + over) / self.DEG_TO_CAN, True)))

  def test_angle_bus(self):
    for bus in (self.MAIN_BUS, self.CAM_BUS):
      self._reset_safety_hooks()
      msg = self.packer.make_can_msg_safety("STEERING_ALT", bus, {"ANGLE": 10})
      self._rx(msg)
      self.assertEqual(self.safety.get_angle_meas_max(), 100 if bus == self.ANGLE_BUS else 0)

  def test_torque_factor(self):
    self.safety.set_controls_allowed(False)
    for torque_factor in range(101):
      values = {"TORQUE_FACTOR": torque_factor}
      self.assertEqual(torque_factor == 0, self._tx(self.packer.make_can_msg_safety("LANE_KEEP_ASSIST", self.MAIN_BUS, values)))


class TestPsaStockSafety(TestPsaSafetyBase):
  pass


class TestPsaAngleCamBusSafety(TestPsaSafetyBase):
  SAFETY_PARAM = PSASafetyFlags.ANGLE_CAM_BUS.value
  ANGLE_BUS = TestPsaSafetyBase.CAM_BUS


if __name__ == "__main__":
    unittest.main()
