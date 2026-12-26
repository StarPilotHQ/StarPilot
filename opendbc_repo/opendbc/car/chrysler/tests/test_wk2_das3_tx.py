"""WK2 DAS_3 TX mode resolution and the remaining Wave 0 capability gate."""

import unittest

from opendbc.car.chrysler import wk2_das3_tx
from opendbc.car.chrysler.wk2_das3_tx import Das3TxMode, effective_das3_tx_mode, wk2_capability_enabled


class TestDas3TxMode(unittest.TestCase):
  def test_shipped_default_is_starpilot_das3_control(self):
    self.assertEqual(wk2_das3_tx.REQUESTED_MODE, Das3TxMode.LEGACY)
    self.assertTrue(wk2_das3_tx.GAP_TIMED_IMPLEMENTED)
    self.assertFalse(wk2_das3_tx.WAVE0_ROAD_GATE_RECORDED)
    self.assertEqual(effective_das3_tx_mode(), Das3TxMode.LEGACY)

  def test_legacy_is_the_shipped_control_path(self):
    self.assertEqual(effective_das3_tx_mode(Das3TxMode.LEGACY), Das3TxMode.LEGACY)
    self.assertEqual(effective_das3_tx_mode(Das3TxMode.LEGACY, bench_build=False), Das3TxMode.LEGACY)
    self.assertEqual(effective_das3_tx_mode(Das3TxMode.LEGACY, bench_build=True), Das3TxMode.LEGACY)

  def test_explicit_yield_still_resolves_to_yield(self):
    self.assertEqual(effective_das3_tx_mode(Das3TxMode.YIELD), Das3TxMode.YIELD)
    self.assertEqual(effective_das3_tx_mode(Das3TxMode.YIELD, bench_build=True), Das3TxMode.YIELD)

  def test_gap_timed_is_implemented_on_the_shipped_tx_path(self):
    self.assertEqual(effective_das3_tx_mode(Das3TxMode.GAP_TIMED), Das3TxMode.GAP_TIMED)
    self.assertEqual(effective_das3_tx_mode(Das3TxMode.GAP_TIMED, gap_timed_implemented=False), Das3TxMode.YIELD)

  def test_garbage_request_is_yield(self):
    for requested in ("legacy ", "LEGACY", None, 0, "gap"):
      self.assertEqual(effective_das3_tx_mode(requested), Das3TxMode.YIELD, requested)

  def test_no_runtime_param_can_select_the_tx_mode(self):
    source = open(wk2_das3_tx.__file__).read()
    code = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))
    for forbidden in ("Params(", "os.environ", "getenv", "import os"):
      self.assertNotIn(forbidden, code)


class TestWave0CapabilityGate(unittest.TestCase):
  def test_p5_p6_are_off_until_the_gate_is_recorded(self):
    for capability in wk2_das3_tx.GATED_CAPABILITIES:
      self.assertFalse(wk2_capability_enabled(capability), capability)
    self.assertEqual(wk2_das3_tx.GATED_CAPABILITIES, {"P5_CEM_DEBOUNCE"})

  def test_gate_recorded_opens_only_known_capabilities(self):
    for capability in wk2_das3_tx.GATED_CAPABILITIES:
      self.assertTrue(wk2_capability_enabled(capability, gate_recorded=True), capability)
    self.assertFalse(wk2_capability_enabled("P4_ENGAGEMENT_VISIBILITY", gate_recorded=True))
    self.assertFalse(wk2_capability_enabled("", gate_recorded=True))


if __name__ == '__main__':
  unittest.main()
