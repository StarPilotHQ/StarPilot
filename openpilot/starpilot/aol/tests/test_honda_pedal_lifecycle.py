"""Nidec pedal actual acquisition/parser/Card/Controls/native recovery."""
from opendbc.car.honda.values import CAR
from openpilot.starpilot.aol.tests.test_honda_recovery_lifecycle import TestHondaCurrentCaller as CurrentCaller

class TestHondaPedal(CurrentCaller):
  def test_pedal_0_eps_reverse_recovery(self):
    self.run_current_caller(candidate=CAR.HONDA_CIVIC, word=544, pedal=True)

  def test_pedal_1_eps_reverse_recovery(self):
    self.run_current_caller(candidate=CAR.ACURA_ILX, word=548, pedal=True)

  def test_pedal_2_eps_reverse_recovery(self):
    self.run_current_caller(candidate=CAR.HONDA_ODYSSEY_TWN, word=804, pedal=True)

  def test_odyssey_pedal_driver_override(self):
    self.run_current_caller(candidate=CAR.HONDA_ODYSSEY, word=544, pedal=True, eps_pedal='brake', eps_end=82, eps_repeat=(85, 88))

  def test_modified_odyssey_rolling_lockout(self):
    self.run_current_caller(candidate=CAR.HONDA_ODYSSEY, word=544, pedal=True, host_scenario='rolling_lockout')
