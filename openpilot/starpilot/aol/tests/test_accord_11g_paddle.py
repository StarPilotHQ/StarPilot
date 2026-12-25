"""Accord 11G hybrid with openpilot longitudinal: the deceleration paddle ends longitudinal, steering stays."""
from opendbc.car.honda.values import CAR
from openpilot.starpilot.aol.tests.test_honda_recovery_lifecycle import TestHondaCurrentCaller as CurrentCaller


class TestAccord11gPaddle(CurrentCaller):
  def test_paddle_ends_long_keeps_steering_and_allows_the_next_set(self):
    self.run_current_caller(candidate=CAR.HONDA_ACCORD_11G, word=114, alpha=True, hybrid=True, host_scenario='paddle')

  def test_long_reengages_without_a_paddle(self):
    self.run_current_caller(candidate=CAR.HONDA_ACCORD_11G, word=114, alpha=True, hybrid=True, host_scenario='long_reengage')
