import unittest

from opendbc.can import CANPacker, CANParser
from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.ford.carcontroller import STOP_BIT_SPEED, CarController, StopBit
from opendbc.car.ford.carstate import CarState
from opendbc.car.ford.interface import CarInterface
from opendbc.car.ford.values import CAR, DBC


class TestStopBit(unittest.TestCase):
  def test_waits_for_walking_pace_then_latches_until_stopping_ends(self):
    bit = StopBit()
    self.assertFalse(bit.update(True, 3., False))
    self.assertFalse(bit.update(True, STOP_BIT_SPEED + .01, False))
    self.assertTrue(bit.update(True, STOP_BIT_SPEED - .01, False))
    self.assertTrue(bit.update(True, STOP_BIT_SPEED + .2, False))
    self.assertFalse(bit.update(False, 0., True))
    self.assertTrue(bit.update(True, 0., True))
    self.assertFalse(StopBit().update(False, 0., True))

  def test_every_ford_sends_the_bit_only_near_standstill(self):
    for candidate in (CAR.FORD_F_150_LIGHTNING_MK1, CAR.FORD_MUSTANG_MACH_E_MK1, CAR.FORD_F_150_MK14, CAR.FORD_ESCAPE_MK4):
      fp = gen_empty_fingerprint()
      fp[0][0x5A] = 8
      fp[2].update({0x3D6: 8, 0x186: 8})
      cp = CarInterface.get_params(candidate, fp, [], True, False, False)
      state = CarState(cp)
      state.update(state.get_can_parsers(cp))
      controller = CarController(DBC[candidate], cp)
      parser = CANParser(DBC[candidate][Bus.pt], [("ACCDATA", 50)], controller.CAN.main)
      command = structs.CarControl()
      command.longActive = True
      command.actuators.longControlState = "stopping"
      command.actuators.accel = -1.
      for i, (v_ego, expected) in enumerate(((3., 0), (STOP_BIT_SPEED - .05, 1))):
        out = structs.CarState()
        out.vEgo = out.vEgoRaw = v_ego
        state.out = out.as_reader()
        controller.frame = 2 * i
        _, msgs = controller.update(command.as_reader(), state, (i + 1) * 20_000_000)
        parser.update([(0, [m for m in msgs if m[0] == 0x186])])
        self.assertEqual(parser.vl["ACCDATA"]["AccStopStat_B_Rq"], expected, candidate)


if __name__ == "__main__":
  unittest.main()
