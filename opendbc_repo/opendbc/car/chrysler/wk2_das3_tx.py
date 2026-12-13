"""WK2 alpha long: DAS_3 (0x1F4) TX mode and the Wave 0 capability gate (CAP-F2 / P2).

Root cause (T03/T11): the radar transmits DAS_3 on bus 0 and cannot be blocked, so every DAS_3 we send is a
second transmitter on the same ID. At ~99 frames/s against the stock 50/s that drives bus 0 into error-passive and
bus-off. Story 1 (P1) reacts to the bus errors. This module is the proactive half.

Mode (`Wk2Das3TxMode`):
  yield      SHIPPED DEFAULT. Stock ACC owns DAS_3 always. We never send 0x1F4, healthy bus or not. No dual-TX, so no
             storm, by design. Panda enforces the same (chrysler.h `chrysler_long_stock_owns`).
  gap_timed  NOT IMPLEMENTED. Would send once per stock frame inside the inter-frame gap. Needs a separate commit
             that cites bench evidence (see wave0-bench-gate.md). Until then it resolves to `yield`.
  legacy     The pre-P2 dual-TX behaviour. Bench builds only (BENCH_BUILD below AND panda built with
             BENCH_BUILD_WK2_DAS3_LEGACY=1). Not a Param, not settable at runtime: the user cannot restore the storm.

What `yield` costs: openpilot no longer shapes WK2 acceleration/braking, and the disengaged standstill hold (which
bridged the factory 2 s ACC stop timeout) is off. Steering, buttons, radar parsing and the Story 1 watchdog are
unchanged. Stock ACC keeps speed and braking.

Capability gate (ADV-20): Wave 1+ capabilities stay off in code until the Wave 0 road/bench gate is recorded.
Wave 1 stories must ask `wk2_capability_enabled(...)` rather than add their own default-on flag.
"""

from enum import StrEnum

# Build-time switch for bench builds. Flip only in a throwaway bench commit, never in a release. The pair on the panda
# side is the BENCH_BUILD_WK2_DAS3_LEGACY env var of panda/SConscript. A host/panda mismatch fails safe: panda blocks.
BENCH_BUILD = False

# Recorded by a dedicated commit once Alexey's road/bench pass (wave0-bench-gate.md) is written up. Flipping it is the
# explicit unlock of the Wave 1 capabilities below; nothing else does.
WAVE0_ROAD_GATE_RECORDED = False


class Das3TxMode(StrEnum):
  YIELD = "yield"
  GAP_TIMED = "gap_timed"
  LEGACY = "legacy"


# The mode this build asks for. Source constant on purpose: no Param, no env var.
REQUESTED_MODE = Das3TxMode.YIELD

# gap_timed is stubbed until a bench-cited commit implements it and flips this.
GAP_TIMED_IMPLEMENTED = False

# Capabilities that must stay OFF until the Wave 0 gate is recorded (FIX-PLAN P3/P5/P6).
GATED_CAPABILITIES = frozenset({
  "P3_STOCK_SET_SPEED_SOT",
  "P5_CEM_DEBOUNCE",
  "P6_FOLLOW_POLICY_PACK",
})


def effective_das3_tx_mode(requested: Das3TxMode = REQUESTED_MODE, *, bench_build: bool | None = None,
                           gap_timed_implemented: bool | None = None) -> Das3TxMode:
  """Fail-safe resolution: anything that is not explicitly and validly something else is `yield`."""
  bench_build = BENCH_BUILD if bench_build is None else bench_build
  gap_timed_implemented = GAP_TIMED_IMPLEMENTED if gap_timed_implemented is None else gap_timed_implemented
  if requested == Das3TxMode.LEGACY and bench_build:
    return Das3TxMode.LEGACY
  if requested == Das3TxMode.GAP_TIMED and gap_timed_implemented:
    return Das3TxMode.GAP_TIMED
  return Das3TxMode.YIELD


def wk2_capability_enabled(capability: str, *, gate_recorded: bool | None = None) -> bool:
  """True only for a known gated capability once the Wave 0 road gate is recorded. Unknown names are off."""
  gate_recorded = WAVE0_ROAD_GATE_RECORDED if gate_recorded is None else gate_recorded
  return bool(gate_recorded and capability in GATED_CAPABILITIES)
