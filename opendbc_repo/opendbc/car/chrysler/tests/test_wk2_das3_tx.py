"""WK2 DAS_3 TX mode resolution and the Wave 0 capability gate (CAP-F2 / P2, ADV-05/06/20)."""

import unittest

from opendbc.car.chrysler import wk2_das3_tx
from opendbc.car.chrysler.wk2_das3_tx import Das3TxMode, effective_das3_tx_mode, wk2_capability_enabled


class TestDas3TxMode(unittest.TestCase):
  def test_shipped_defaults_are_yield_and_gate_closed(self):
    self.assertEqual(wk2_das3_tx.REQUESTED_MODE, Das3TxMode.YIELD)
    self.assertFalse(wk2_das3_tx.BENCH_BUILD)
    self.assertFalse(wk2_das3_tx.GAP_TIMED_IMPLEMENTED)
    self.assertFalse(wk2_das3_tx.WAVE0_ROAD_GATE_RECORDED)
    self.assertEqual(effective_das3_tx_mode(), Das3TxMode.YIELD)

  def test_legacy_needs_a_bench_build(self):
    self.assertEqual(effective_das3_tx_mode(Das3TxMode.LEGACY), Das3TxMode.YIELD)
    self.assertEqual(effective_das3_tx_mode(Das3TxMode.LEGACY, bench_build=False), Das3TxMode.YIELD)
    self.assertEqual(effective_das3_tx_mode(Das3TxMode.LEGACY, bench_build=True), Das3TxMode.LEGACY)

  def test_bench_build_alone_does_not_select_legacy(self):
    self.assertEqual(effective_das3_tx_mode(Das3TxMode.YIELD, bench_build=True), Das3TxMode.YIELD)

  def test_gap_timed_is_stubbed_and_falls_back_to_yield(self):
    self.assertEqual(effective_das3_tx_mode(Das3TxMode.GAP_TIMED), Das3TxMode.YIELD)
    self.assertEqual(effective_das3_tx_mode(Das3TxMode.GAP_TIMED, bench_build=True), Das3TxMode.YIELD)
    self.assertEqual(effective_das3_tx_mode(Das3TxMode.GAP_TIMED, gap_timed_implemented=True), Das3TxMode.GAP_TIMED)

  def test_garbage_request_is_yield(self):
    for requested in ("legacy ", "LEGACY", None, 0, "gap"):
      self.assertEqual(effective_das3_tx_mode(requested), Das3TxMode.YIELD, requested)

  def test_no_runtime_param_can_select_legacy(self):
    # ADV-05/06: the mode is a source constant. Neither a Param nor an environment variable is read.
    source = open(wk2_das3_tx.__file__).read()
    code = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))
    for forbidden in ("Params(", "os.environ", "getenv", "import os"):
      self.assertNotIn(forbidden, code)


class TestWave0CapabilityGate(unittest.TestCase):
  def test_p3_p5_p6_are_off_until_the_gate_is_recorded(self):
    for capability in wk2_das3_tx.GATED_CAPABILITIES:
      self.assertFalse(wk2_capability_enabled(capability), capability)
    self.assertEqual(wk2_das3_tx.GATED_CAPABILITIES, {"P3_STOCK_SET_SPEED_SOT", "P5_CEM_DEBOUNCE", "P6_FOLLOW_POLICY_PACK"})

  def test_gate_recorded_opens_only_known_capabilities(self):
    for capability in wk2_das3_tx.GATED_CAPABILITIES:
      self.assertTrue(wk2_capability_enabled(capability, gate_recorded=True), capability)
    self.assertFalse(wk2_capability_enabled("P4_ENGAGEMENT_VISIBILITY", gate_recorded=True))
    self.assertFalse(wk2_capability_enabled("", gate_recorded=True))


if __name__ == '__main__':
  unittest.main()
