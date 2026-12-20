#!/usr/bin/env python3
from opendbc.testing import parameterized_class
import unittest

from opendbc.car.hyundai.values import Buttons, HyundaiSafetyFlags
from opendbc.car.structs import CarParams
from opendbc.safety.tests.common import CANPackerSafety
from opendbc.safety.tests.libsafety import libsafety_py
import opendbc.safety.tests.common as common
from opendbc.safety.tests.hyundai_common import HyundaiButtonBase, HyundaiLongitudinalBase

# All combinations of radar/camera-SCC and gas/hybrid/EV cars
ALL_GAS_EV_HYBRID_COMBOS = [
  # Radar SCC
  {"GAS_MSG": ("ACCELERATOR_BRAKE_ALT", "ACCELERATOR_PEDAL_PRESSED"), "SCC_BUS": 0, "EXTRA_SAFETY_PARAM": 0},
  {"GAS_MSG": ("ACCELERATOR", "ACCELERATOR_PEDAL"), "SCC_BUS": 0, "EXTRA_SAFETY_PARAM": HyundaiSafetyFlags.EV_GAS},
  {"GAS_MSG": ("ACCELERATOR_ALT", "ACCELERATOR_PEDAL"), "SCC_BUS": 0, "EXTRA_SAFETY_PARAM": HyundaiSafetyFlags.HYBRID_GAS},
  # Camera SCC
  {"GAS_MSG": ("ACCELERATOR_BRAKE_ALT", "ACCELERATOR_PEDAL_PRESSED"), "SCC_BUS": 2, "EXTRA_SAFETY_PARAM": HyundaiSafetyFlags.CAMERA_SCC},
  {"GAS_MSG": ("ACCELERATOR", "ACCELERATOR_PEDAL"), "SCC_BUS": 2, "EXTRA_SAFETY_PARAM": HyundaiSafetyFlags.EV_GAS | HyundaiSafetyFlags.CAMERA_SCC},
  {"GAS_MSG": ("ACCELERATOR_ALT", "ACCELERATOR_PEDAL"), "SCC_BUS": 2, "EXTRA_SAFETY_PARAM": HyundaiSafetyFlags.HYBRID_GAS | HyundaiSafetyFlags.CAMERA_SCC},
]


class TestHyundaiCanfdBase(HyundaiButtonBase, common.CarSafetyTest, common.DriverTorqueSteeringSafetyTest, common.SteerRequestCutSafetyTest):

  DBC = "hyundai_canfd_generated"
  SAFETY_MODEL = CarParams.SafetyModel.hyundaiCanfd

  TX_MSGS = [[0x50, 0], [0x1CF, 1], [0x2A4, 0]]
  STANDSTILL_THRESHOLD = 12  # 0.375 kph
  FWD_BLACKLISTED_ADDRS = {2: [0x50, 0x2a4]}

  MAX_RATE_UP = 10
  MAX_RATE_DOWN = 3
  MAX_TORQUE_LOOKUP = [0], [409]

  MAX_RT_DELTA = 375

  DRIVER_TORQUE_ALLOWANCE = 250
  DRIVER_TORQUE_FACTOR = 2

  # Safety around steering req bit
  MIN_VALID_STEERING_FRAMES = 89
  MAX_INVALID_STEERING_FRAMES = 2

  PT_BUS = 0
  SCC_BUS = 2
  STEER_BUS = 0
  STEER_MSG = ""
  GAS_MSG = ("", "")
  BUTTONS_TX_BUS = 1

  def _torque_driver_msg(self, torque):
    values = {"MDPS_StrTqSnsrVal": torque}
    return self.packer.make_can_msg_safety("MDPS", self.PT_BUS, values)

  def _torque_cmd_msg(self, torque, steer_req=1):
    values = {"StrTqReqVal": torque, "ActToiSta": steer_req}
    return self.packer.make_can_msg_safety(self.STEER_MSG, self.STEER_BUS, values)

  def _speed_msg(self, speed):
    values = {f"WHL_Spd{pos}Val": speed * 0.03125 for pos in ["FL", "FR", "RL", "RR"]}
    return self.packer.make_can_msg_safety("WHEEL_SPEEDS", self.PT_BUS, values)

  def _user_brake_msg(self, brake):
    values = {"DriverBraking": brake}
    return self.packer.make_can_msg_safety("TCS", self.PT_BUS, values)

  def _user_gas_msg(self, gas):
    values = {self.GAS_MSG[1]: gas}
    return self.packer.make_can_msg_safety(self.GAS_MSG[0], self.PT_BUS, values)

  def _pcm_status_msg(self, enable):
    values = {"ACCMode": 1 if enable else 0}
    return self.packer.make_can_msg_safety("SCC_CONTROL", self.SCC_BUS, values)

  def _button_msg(self, buttons, main_button=0, bus=None):
    if bus is None:
      bus = self.PT_BUS
    values = {
      "CRUISE_BUTTONS": buttons,
      "ADAPTIVE_CRUISE_MAIN_BTN": main_button,
    }
    return self.packer.make_can_msg_safety("CRUISE_BUTTONS", bus, values)


class TestHyundaiCanfdLFASteeringBase(TestHyundaiCanfdBase):

  TX_MSGS = [[0x12A, 0], [0x1A0, 1], [0x1CF, 0], [0x1E0, 0]]
  RELAY_MALFUNCTION_ADDRS = {0: (0x12A, 0x1E0)}  # LFA, LFAHDA_CLUSTER
  FWD_BLACKLISTED_ADDRS = {2: [0x12A, 0x1E0]}

  STEER_MSG = "LFA"
  BUTTONS_TX_BUS = 2
  EXTRA_SAFETY_PARAM: int

  @classmethod
  def setUpClass(cls):
    super().setUpClass()
    if cls.__name__ in ("TestHyundaiCanfdLFASteering", "TestHyundaiCanfdLFASteeringAltButtons"):
      cls.packer = None
      raise unittest.SkipTest

  @property
  def SAFETY_PARAM(self):
    return self.EXTRA_SAFETY_PARAM


@parameterized_class(ALL_GAS_EV_HYBRID_COMBOS)
class TestHyundaiCanfdLFASteering(TestHyundaiCanfdLFASteeringBase):
  pass


class TestHyundaiCanfdLFASteeringAltButtonsBase(TestHyundaiCanfdLFASteeringBase):

  EXTRA_SAFETY_PARAM: int

  @property
  def SAFETY_PARAM(self):
    return HyundaiSafetyFlags.CANFD_ALT_BUTTONS | self.EXTRA_SAFETY_PARAM

  def _button_msg(self, buttons, main_button=0, bus=1):
    values = {
      "CRUISE_BUTTONS": buttons,
      "ADAPTIVE_CRUISE_MAIN_BTN": main_button,
    }
    return self.packer.make_can_msg_safety("CRUISE_BUTTONS_ALT", self.PT_BUS, values)

  def _acc_cancel_msg(self, cancel, accel=0):
    values = {"ACCMode": 4 if cancel else 0, "aReqRaw": accel, "aReqValue": accel}
    return self.packer.make_can_msg_safety("SCC_CONTROL", self.PT_BUS, values)

  def test_button_sends(self):
    """
      No button send allowed with alt buttons.
    """
    for enabled in (True, False):
      for btn in range(8):
        self.safety.set_controls_allowed(enabled)
        self.assertFalse(self._tx(self._button_msg(btn)))

  def test_acc_cancel(self):
    # FIXME: the CANFD_ALT_BUTTONS cars are the only ones that use SCC_CONTROL to cancel, why can't we use buttons?
    for enabled in (True, False):
      self.safety.set_controls_allowed(enabled)
      self.assertTrue(self._tx(self._acc_cancel_msg(True)))
      self.assertFalse(self._tx(self._acc_cancel_msg(True, accel=1)))
      self.assertFalse(self._tx(self._acc_cancel_msg(False)))


@parameterized_class(ALL_GAS_EV_HYBRID_COMBOS)
class TestHyundaiCanfdLFASteeringAltButtons(TestHyundaiCanfdLFASteeringAltButtonsBase):
  pass


class TestHyundaiCanfdLKASteeringEV(TestHyundaiCanfdBase):

  SAFETY_PARAM = HyundaiSafetyFlags.CANFD_LKA_STEER_MSG | HyundaiSafetyFlags.EV_GAS

  TX_MSGS = [[0x50, 0], [0x1CF, 1], [0x2A4, 0]]
  RELAY_MALFUNCTION_ADDRS = {0: (0x50, 0x2a4)}  # LKAS, CAM_0x2A4
  FWD_BLACKLISTED_ADDRS = {2: [0x50, 0x2a4]}

  PT_BUS = 1
  SCC_BUS = 1
  STEER_MSG = "LKAS"
  GAS_MSG = ("ACCELERATOR", "ACCELERATOR_PEDAL")


# TODO: Handle ICE and HEV configurations once we see cars that use the new messages
class TestHyundaiCanfdLKASteeringAltEV(TestHyundaiCanfdBase):

  SAFETY_PARAM = HyundaiSafetyFlags.CANFD_LKA_STEER_MSG | HyundaiSafetyFlags.EV_GAS | HyundaiSafetyFlags.CANFD_LKA_STEER_MSG_ALT

  TX_MSGS = [[0x110, 0], [0x1CF, 1], [0x362, 0]]
  RELAY_MALFUNCTION_ADDRS = {0: (0x110, 0x362)}  # LKAS_ALT, CAM_0x362
  FWD_BLACKLISTED_ADDRS = {2: [0x110, 0x362]}

  PT_BUS = 1
  SCC_BUS = 1
  STEER_MSG = "LKAS_ALT"
  GAS_MSG = ("ACCELERATOR", "ACCELERATOR_PEDAL")


class HyundaiCanfdLongitudinalMixin:
  def setUp(self):
    self.safety = libsafety_py.libsafety
    self.release = self.safety.set_safety_hooks(CarParams.SafetyModel.allOutput, 0) != 0
    super().setUp()
    if self.release:
      self.LONGITUDINAL = False
      if self.SAFETY_PARAM & HyundaiSafetyFlags.CANFD_LKA_STEER_MSG:
        alternate = self.SAFETY_PARAM & HyundaiSafetyFlags.CANFD_LKA_STEER_MSG_ALT
        self.STEER_MSG, self.STEER_BUS = ("LKAS_ALT" if alternate else "LKAS"), 0
        steering, camera = (0x110, 0x362) if alternate else (0x50, 0x2A4)
        self.TX_MSGS = [[steering, 0], [camera, 0], [0x1CF, 1]]
        self.RELAY_MALFUNCTION_ADDRS = {0: (steering, camera)}
        self.FWD_BLACKLISTED_ADDRS = {2: [steering, camera]}
      else:
        self.TX_MSGS = [[0x12A, 0], [0x1E0, 0], [0x1A0, 0], [0x1CF, 2]]
        relay = [0x12A, 0x1E0]
        if self.SAFETY_PARAM & HyundaiSafetyFlags.CAMERA_SCC:
          if self.SAFETY_PARAM & HyundaiSafetyFlags.CCNC:
            self.TX_MSGS += [[0x161, 0], [0x162, 0]]
            relay += [0x161, 0x162]
          else:
            self.TX_MSGS += [[0x160, 0]]
        self.RELAY_MALFUNCTION_ADDRS = {0: tuple(relay)}
        self.FWD_BLACKLISTED_ADDRS = {2: relay}

  def _pcm_status_msg(self, enable):
    return TestHyundaiCanfdBase._pcm_status_msg(self, enable)

  def test_enable_control_allowed_from_cruise(self):
    if self.release:
      HyundaiButtonBase.test_enable_control_allowed_from_cruise(self)
    else:
      super().test_enable_control_allowed_from_cruise()

  def test_disable_control_allowed_from_cruise(self):
    if self.release:
      common.CarSafetyTest.test_disable_control_allowed_from_cruise(self)
    else:
      super().test_disable_control_allowed_from_cruise()

  def test_sampling_cruise_buttons(self):
    if self.release:
      HyundaiButtonBase.test_sampling_cruise_buttons(self)
    else:
      super().test_sampling_cruise_buttons()

  def test_cruise_engaged_prev(self):
    if self.release:
      common.CarSafetyTest.test_cruise_engaged_prev(self)
    else:
      super().test_cruise_engaged_prev()

  def test_button_sends(self):
    if self.release:
      if self.SAFETY_PARAM & HyundaiSafetyFlags.CANFD_ALT_BUTTONS:
        TestHyundaiCanfdLFASteeringAltButtonsBase.test_button_sends(self)
      else:
        HyundaiButtonBase.test_button_sends(self)
    else:
      super().test_button_sends()

  def test_set_resume_buttons(self):
    if not self.release:
      super().test_set_resume_buttons()
    else:
      for previous in range(8):
        for current in range(8):
          self.safety.set_controls_allowed(False)
          for button in (0, *([previous] * 10), current):
            self._rx(self._button_msg(button))
            self.assertFalse(self.safety.get_controls_allowed(), (previous, current, button))
          self.assertFalse(self._tx(self._accel_msg(1)))

  def test_cancel_button(self):
    if not self.release:
      super().test_cancel_button()
    else:
      self._rx(self._pcm_status_msg(False))
      self._rx(self._button_msg(2))
      self._rx(self._pcm_status_msg(True))
      self.assertTrue(self.safety.get_controls_allowed())
      self._rx(self._button_msg(4))
      self.assertTrue(self.safety.get_controls_allowed())
      self.assertFalse(self._tx(self._accel_msg(1)))
      self._rx(self._pcm_status_msg(False))
      self.assertFalse(self.safety.get_controls_allowed())

  def _acc_cancel_msg(self, cancel, accel=0):
    values = {"ACCMode": 4 if cancel else 0, "aReqRaw": accel, "aReqValue": accel}
    return self.packer.make_can_msg_safety("SCC_CONTROL", self.PT_BUS, values)

  def test_tester_present_allowed(self, ecu_disable=True):
    super().test_tester_present_allowed(ecu_disable=ecu_disable and not self.release)

  def test_disabled_ecu_alive(self):
    if not self.release:
      super().test_disabled_ecu_alive()
    else:
      self.assertFalse(self.safety.get_relay_malfunction())
      self._rx(self._pcm_status_msg(False))
      self.assertFalse(self.safety.get_relay_malfunction())
      self.assertFalse(self._tx(self._accel_msg(1)))


class TestHyundaiCanfdLKASteeringLongEV(HyundaiCanfdLongitudinalMixin, HyundaiLongitudinalBase, TestHyundaiCanfdLKASteeringEV):

  SAFETY_PARAM = HyundaiSafetyFlags.CANFD_LKA_STEER_MSG | HyundaiSafetyFlags.LONG | HyundaiSafetyFlags.EV_GAS

  TX_MSGS = [[0x50, 0], [0x1CF, 1], [0x2A4, 0], [0x51, 0], [0x730, 1], [0x12a, 1], [0x160, 1],
             [0x1e0, 1], [0x1a0, 1], [0x1ea, 1], [0x200, 1], [0x345, 1], [0x1da, 1]]

  RELAY_MALFUNCTION_ADDRS = {0: (0x50, 0x2a4), 1: (0x1a0,)}  # LKAS, CAM_0x2A4, SCC_CONTROL

  DISABLED_ECU_UDS_MSG = (0x730, 1)
  DISABLED_ECU_ACTUATION_MSG = (0x1a0, 1)

  STEER_MSG = "LFA"
  GAS_MSG = ("ACCELERATOR", "ACCELERATOR_PEDAL")
  STEER_BUS = 1

  def _torque_cmd_msg(self, torque, steer_req=1):
    # Match the reached HDA2 LONG sender's neutral status/damping fields.
    values = {"LKA_OptUsmSta": 2, "LKA_SysIndReq": 2, "StrTqReqVal": torque,
              "LKA_SysWrn": 0, "ActToiSta": steer_req, "LKA_UsmMod": 0,
              "LKA_RcgSta": 0, "Damping_Gain": 100}
    return self.packer.make_can_msg_safety(self.STEER_MSG, self.STEER_BUS, values)

  def _accel_msg(self, accel, aeb_req=False, aeb_decel=0):
    values = {
      "aReqRaw": accel,
      "aReqValue": accel,
    }
    return self.packer.make_can_msg_safety("SCC_CONTROL", 1, values)


class TestHyundaiCanfdLKASteeringAltLongEV(TestHyundaiCanfdLKASteeringLongEV):
  SAFETY_PARAM = TestHyundaiCanfdLKASteeringLongEV.SAFETY_PARAM | HyundaiSafetyFlags.CANFD_LKA_STEER_MSG_ALT
  TX_MSGS = [[0x110, 0], [0x1CF, 1], [0x362, 0], [0x51, 0], [0x730, 1], [0x12a, 1], [0x160, 1],
             [0x1e0, 1], [0x1a0, 1], [0x1ea, 1], [0x200, 1], [0x345, 1], [0x1da, 1]]
  RELAY_MALFUNCTION_ADDRS = {0: (0x110, 0x362), 1: (0x1a0,)}
  FWD_BLACKLISTED_ADDRS = {2: [0x110, 0x362]}


# Tests longitudinal for ICE, hybrid, EV cars with LFA steering
class TestHyundaiCanfdLFASteeringLongBase(HyundaiCanfdLongitudinalMixin, HyundaiLongitudinalBase, TestHyundaiCanfdLFASteeringBase):

  def setUp(self):
    if not self.EXTRA_SAFETY_PARAM & HyundaiSafetyFlags.CCNC:
      addresses = (0x12A, 0x1E0, 0x1A0)
      if not self.EXTRA_SAFETY_PARAM & HyundaiSafetyFlags.CAMERA_SCC:
        addresses += (0x160,)
      self.FWD_BLACKLISTED_ADDRS = {2: list(addresses)}
      self.RELAY_MALFUNCTION_ADDRS = {0: addresses}
    super().setUp()

  DISABLED_ECU_UDS_MSG = (0x7D0, 0)
  DISABLED_ECU_ACTUATION_MSG = (0x1a0, 0)

  @property
  def SAFETY_PARAM(self):
    return HyundaiSafetyFlags.LONG | self.EXTRA_SAFETY_PARAM

  def _accel_msg(self, accel, aeb_req=False, aeb_decel=0):
    values = {
      "aReqRaw": accel,
      "aReqValue": accel,
    }
    return self.packer.make_can_msg_safety("SCC_CONTROL", 0, values)

  def test_tester_present_allowed(self, ecu_disable: bool = True):
    super().test_tester_present_allowed(ecu_disable=not self.EXTRA_SAFETY_PARAM & HyundaiSafetyFlags.CAMERA_SCC)


@parameterized_class(ALL_GAS_EV_HYBRID_COMBOS)
class TestHyundaiCanfdLFASteeringLong(TestHyundaiCanfdLFASteeringLongBase):
  @classmethod
  def setUpClass(cls):
    super().setUpClass()
    if cls.__name__ == "TestHyundaiCanfdLFASteeringLong":
      raise unittest.SkipTest


@parameterized_class(ALL_GAS_EV_HYBRID_COMBOS)
class TestHyundaiCanfdLFASteeringLongAltButtons(TestHyundaiCanfdLFASteeringLongBase, TestHyundaiCanfdLFASteeringAltButtonsBase):
  @classmethod
  def setUpClass(cls):
    super().setUpClass()
    if cls.__name__ == "TestHyundaiCanfdLFASteeringLongAltButtons":
      raise unittest.SkipTest

  @property
  def SAFETY_PARAM(self):
    return HyundaiSafetyFlags.LONG | HyundaiSafetyFlags.CANFD_ALT_BUTTONS | self.EXTRA_SAFETY_PARAM

  def test_acc_cancel(self):
    # Alt buttons does not use SCC_CONTROL to cancel if longitudinal
    if self.release:
      TestHyundaiCanfdLFASteeringAltButtonsBase.test_acc_cancel(self)


class TestHyundaiCanfdCCNC(TestHyundaiCanfdLFASteeringBase):
  """Ordinary non-LKA CCNC replaces 0x160/0x1e0 with paired camera display frames."""

  TX_MSGS = [[0x12A, 0], [0x1A0, 0], [0x1CF, 2], [0x161, 0], [0x162, 0]]
  RELAY_MALFUNCTION_ADDRS = {0: (0x12A, 0x161, 0x162, 0x1E0)}
  FWD_BLACKLISTED_ADDRS = {2: [0x12A, 0x161, 0x162, 0x1E0]}
  STEER_MSG = "LFA"
  GAS_MSG = ("ACCELERATOR_BRAKE_ALT", "ACCELERATOR_PEDAL_PRESSED")
  SAFETY_PARAM = HyundaiSafetyFlags.CAMERA_SCC | HyundaiSafetyFlags.CCNC

  def test_only_paired_ccnc_display_ids_have_permission(self):
    for addr, name in ((0x161, "CCNC_0x161"), (0x162, "CCNC_0x162")):
      with self.subTest(addr=hex(addr)):
        self.assertTrue(self._tx(self.packer.make_can_msg_safety(name, 0, {})))
        for bus in (1, 2):
          self.assertFalse(self._tx(self.packer.make_can_msg_safety(name, bus, {})))
        self.assertFalse(self._tx(common.make_msg(0, addr, 8)))
    for addr, size, bus in ((0x160, 16, 0), (0x7C4, 8, 2), (0xEA, 24, 2)):
      self.assertFalse(self._tx(common.make_msg(bus, addr, size)))

  def test_ccnc_flag_without_non_lka_camera_topology_grants_no_display_tx(self):
    for param in (HyundaiSafetyFlags.CCNC,
                  HyundaiSafetyFlags.CCNC | HyundaiSafetyFlags.CAMERA_SCC | HyundaiSafetyFlags.CANFD_LKA_STEER_MSG):
      with self.subTest(param=param):
        self.safety.set_safety_hooks(CarParams.SafetyModel.hyundaiCanfd, param)
        self.safety.init_tests()
        for name in ("CCNC_0x161", "CCNC_0x162"):
          self.assertFalse(self._tx(self.packer.make_can_msg_safety(name, 0, {})))


class TestHyundaiCanfdCCNCLong(TestHyundaiCanfdLFASteeringLongBase):
  TX_MSGS = TestHyundaiCanfdCCNC.TX_MSGS
  RELAY_MALFUNCTION_ADDRS = {0: (0x12A, 0x1A0, 0x161, 0x162, 0x1E0)}
  FWD_BLACKLISTED_ADDRS = {2: [0x12A, 0x1A0, 0x161, 0x162, 0x1E0]}
  STEER_MSG = "LFA"
  GAS_MSG = ("ACCELERATOR_BRAKE_ALT", "ACCELERATOR_PEDAL_PRESSED")
  EXTRA_SAFETY_PARAM = HyundaiSafetyFlags.CAMERA_SCC | HyundaiSafetyFlags.CCNC
  SAFETY_PARAM = HyundaiSafetyFlags.LONG | EXTRA_SAFETY_PARAM

  def test_tester_present_allowed(self, ecu_disable=False):
    super().test_tester_present_allowed(ecu_disable=False)

  def test_only_paired_ccnc_display_ids_have_permission(self):
    TestHyundaiCanfdCCNC.test_only_paired_ccnc_display_ids_have_permission(self)


class TestHyundaiCanfdCCNCAltButtons(TestHyundaiCanfdCCNC):
  def setUp(self):
    self.packer = CANPackerSafety("hyundai_canfd_generated")
    self.safety = libsafety_py.libsafety
    self.safety.set_safety_hooks(CarParams.SafetyModel.hyundaiCanfd, self.SAFETY_PARAM | HyundaiSafetyFlags.CANFD_ALT_BUTTONS)
    self.safety.init_tests()

  _button_msg = TestHyundaiCanfdLFASteeringAltButtonsBase._button_msg
  _acc_cancel_msg = TestHyundaiCanfdLFASteeringAltButtonsBase._acc_cancel_msg
  test_button_sends = TestHyundaiCanfdLFASteeringAltButtonsBase.test_button_sends
  test_acc_cancel = TestHyundaiCanfdLFASteeringAltButtonsBase.test_acc_cancel


class TestHyundaiCanfdCCNCLongAltButtons(TestHyundaiCanfdCCNCLong):
  def setUp(self):
    self.SAFETY_PARAM |= HyundaiSafetyFlags.CANFD_ALT_BUTTONS | HyundaiSafetyFlags.LONG
    super().setUp()

  _button_msg = TestHyundaiCanfdLFASteeringAltButtonsBase._button_msg
  test_button_sends = TestHyundaiCanfdLFASteeringAltButtonsBase.test_button_sends



def test_stock_slc_decrement_requires_fresh_factory_buttons_and_authority():
  safety = libsafety_py.libsafety
  packer = CANPackerSafety("hyundai_canfd_generated")

  def rx(name, fields):
    assert safety.safety_rx_hook(packer.make_can_msg_safety(name, 1, fields)), name

  def decrement(counter, *, valid_crc=True):
    frame = packer.make_can_msg_safety("CRUISE_BUTTONS", 1, {
      "COUNTER": counter, "CRUISE_BUTTONS": Buttons.SET_DECEL, "SET_ME_1": 1,
    })
    if valid_crc:
      frame.data[0] = {3: 0x0C, 4: 0x04}[counter]
    return frame

  safety.set_alternative_experience(0)
  for word in (0x0811, 0x1811):
    assert safety.set_safety_hooks(CarParams.SafetyModel.hyundaiCanfd, word) == 0
    safety.init_tests()
    safety.set_timer(1_000_000)
    for name in ("ACCELERATOR", "TCS", "MDPS"):
      rx(name, {})
    rx("WHEEL_SPEEDS", {f"WHL_Spd{wheel}Val": 36 for wheel in ("FL", "FR", "RL", "RR")})
    rx("CRUISE_BUTTONS", {"COUNTER": 2})
    rx("SCC_CONTROL", {"ACCMode": 0, "VSetDis": 80})
    rx("SCC_CONTROL", {"ACCMode": 1, "VSetDis": 80})
    safety.safety_tick()
    assert safety.aol_rx_healthy()

    # Set the independent cruise-authority input only after validating native RX.
    safety.set_controls_allowed(False)
    assert not safety.safety_tx_hook(decrement(3))
    safety.set_controls_allowed(True)
    assert not safety.safety_tx_hook(decrement(4))
    assert not safety.safety_tx_hook(decrement(3, valid_crc=False))
    assert bool(safety.safety_tx_hook(decrement(3))) == (word == 0x1811)
    assert not safety.safety_tx_hook(decrement(3))
    safety.set_timer(1_250_000)
    assert not safety.safety_tx_hook(decrement(3))

if __name__ == "__main__":
  unittest.main()
