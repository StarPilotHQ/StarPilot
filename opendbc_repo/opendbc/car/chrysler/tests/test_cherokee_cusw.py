import unittest

from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.chrysler.interface import CarInterface
from opendbc.car.chrysler.values import CAR
from opendbc.safety.tests.libsafety import libsafety_py


class TestCherokeeCusw(unittest.TestCase):
  def test_steering_and_disengagement(self):
    for release in (True, False):
      cp = CarInterface.get_params(CAR.JEEP_CHEROKEE_5TH_GEN, gen_empty_fingerprint(), [], False, release, False)
      self.assertEqual(cp.dashcamOnly, release)
      self.assertTrue(cp.pcmCruise)
      self.assertFalse(cp.openpilotLongitudinalControl)
      self.assertEqual(cp.safetyConfigs[0].safetyModel, structs.CarParams.SafetyModel.chryslerCusw)
    for direction in (-1, 1):
      native = libsafety_py.libsafety
      self.assertEqual(native.set_safety_hooks(structs.CarParams.SafetyModel.chryslerCusw, 0), 0)
      native.init_tests()
      native.set_controls_allowed(True)
      ci = CarInterface(cp)
      ci.update([])
      ci.CC.frame = 202
      ci.CS.out.vEgo = 23.
      command = structs.CarControl(latActive=True)
      command.actuators.torque = direction
      for tick in range(136):
        if tick == 70:
          native.set_controls_allowed(False)
          command.latActive = False
          ci.CS.out.vEgo = 10.
        previous = ci.CC.apply_torque_last
        ci.CS.out.steeringTorqueEps = previous
        native.set_torque_meas(previous, previous)
        native.set_timer(tick * 10_000)
        actuators, sends = ci.CC.update(command.as_reader(), ci.CS, ci.CC.frame * 10_000_000)
        self.assertEqual(sum(addr == 0x1F6 for addr, _, _ in sends), 1)
        for addr, data, bus in sends:
          self.assertTrue(native.safety_tx_hook(libsafety_py.make_CANPacket(addr, bus, data)), (direction, tick, addr))
        if tick >= 69:
          self.assertEqual(actuators.torqueOutputCan, direction * max(250 - 4 * (tick - 69), 0))
