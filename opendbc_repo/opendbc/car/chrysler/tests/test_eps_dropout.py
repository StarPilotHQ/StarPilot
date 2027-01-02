"""EPS_2.LKAS_STATE falls to 0 when the EPS stops accepting steering commands."""
import unittest

from opendbc.can import CANPacker
from opendbc.car import Bus, DT_CTRL, gen_empty_fingerprint, structs
from opendbc.car.chrysler.interface import CarInterface
from opendbc.car.chrysler.values import CAR, DBC, ChryslerFlags

EPS_OFF, EPS_ACTIVE, EPS_FAULT = 0, 8, 4


class TestChryslerEpsDropout(unittest.TestCase):
  def setup_car(self, candidate=CAR.CHRYSLER_PACIFICA_2018_HYBRID, flags=0):
    self.cp = CarInterface.get_params(candidate, gen_empty_fingerprint(), [], False, False, False)
    self.cp.flags |= int(flags)
    self.ci = CarInterface(self.cp)
    self.packer = CANPacker(DBC[candidate][Bus.pt])
    self.ci.CC.frame = 202  # past the controller's re-enable delay
    self.tick = 0
    self.ci.update([])

  def run_for(self, seconds, eps_state, *, speed=30.0, temporary=False, active=True):
    """Runs the real parser, car state and controller together. Returns the last car state."""
    CC = structs.CarControl(latActive=active, enabled=active)
    CC.actuators.torque = 0.1
    for _ in range(round(seconds / DT_CTRL)):
      self.tick += 1
      now = self.tick * 10_000_000
      frames = [
        self.packer.make_can_msg("SPEED_1", 0, {"SPEED_LEFT": speed, "SPEED_RIGHT": speed}),
        self.packer.make_can_msg("EPS_2", 0, {"LKAS_STATE": eps_state, "LKAS_TEMPORARY_FAULT": int(temporary)}),
      ]
      cs = self.ci.update([(now, frames)])
      self.ci.apply(CC.as_reader(), now)
    return cs

  def test_dropout_while_steering_is_reported(self):
    # Dec 30 log: state 8 -> 0, temporary fault for 0.05 s, then no fault bit for the rest of the drive.
    self.setup_car()
    self.assertFalse(self.run_for(2.0, EPS_ACTIVE).steerFaultPermanent)
    self.assertTrue(self.run_for(0.05, EPS_OFF, temporary=True).steerFaultTemporary)
    cs = self.run_for(1.0, EPS_OFF)
    self.assertFalse(cs.steerFaultTemporary)
    self.assertTrue(cs.steerFaultPermanent)

  def test_report_is_held_until_eps_is_active_again(self):
    self.setup_car()
    self.run_for(2.0, EPS_ACTIVE)
    self.assertTrue(self.run_for(1.0, EPS_OFF).steerFaultPermanent)
    self.assertTrue(self.run_for(2.0, EPS_OFF, speed=0.0, active=False).steerFaultPermanent)
    self.assertFalse(self.run_for(0.1, EPS_ACTIVE).steerFaultPermanent)

  def test_autopark_is_not_lkas_readiness(self):
    self.setup_car()
    self.run_for(1., 2)
    self.assertFalse(self.run_for(1., EPS_OFF).steerFaultPermanent)
    self.run_for(1., EPS_ACTIVE)
    self.assertTrue(self.run_for(1., EPS_OFF).steerFaultPermanent)
    self.assertTrue(self.run_for(1., 2).steerFaultPermanent)
    self.assertFalse(self.run_for(0.1, EPS_ACTIVE).steerFaultPermanent)

  def test_normal_inactive_states_are_not_faults(self):
    for name, steps in {
      "short blip": ((2.0, EPS_ACTIVE, {}), (0.1, EPS_OFF, {}), (0.5, EPS_ACTIVE, {})),
      "never active": ((3.0, EPS_OFF, {}),),
      "below minimum speed": ((2.0, EPS_ACTIVE, {}), (3.0, EPS_OFF, {"speed": 1.0})),
      "temporary fault still set": ((2.0, EPS_ACTIVE, {}), (3.0, EPS_OFF, {"temporary": True})),
    }.items():
      with self.subTest(name):
        self.setup_car()
        for seconds, state, kwargs in steps:
          self.assertFalse(self.run_for(seconds, state, **kwargs).steerFaultPermanent)

  def test_control_bit_not_requested_is_not_a_fault(self):
    self.setup_car()
    self.run_for(2.0, EPS_ACTIVE)
    self.ci.CC.last_lkas_falling_edge = self.ci.CC.frame  # controller holds the bit off for 2 s
    self.assertFalse(self.run_for(1.5, EPS_OFF).steerFaultPermanent)

  def test_steering_speed_bypass_is_unchanged(self):
    self.setup_car(flags=ChryslerFlags.STEERING_SPEED_BYPASS)
    self.run_for(2.0, EPS_ACTIVE)
    self.assertFalse(self.run_for(2.0, EPS_OFF).steerFaultPermanent)

  def test_existing_permanent_fault_state_is_immediate(self):
    self.setup_car()
    self.assertTrue(self.run_for(DT_CTRL, EPS_FAULT).steerFaultPermanent)


if __name__ == "__main__":
  unittest.main()
