"""WK2 alpha long: DAS_3 (0x1F4) TX mode.

The radar transmits DAS_3 on bus 0 and cannot be blocked, so every DAS_3 we send is a second
transmitter on the same ID. The Dec 13 storm was ~99 frames/s against the stock 50/s, with our
frames landing on the radar slot. StarPilot now sends one DAS_3 per stock counter, on the next
10 ms control cycle (the inter-frame gap), and yields DAS_3 only when stock collision handling,
an ACC fault, or the bus-0 CAN health watchdog asks for it.

Mode (`Wk2Das3TxMode`):
  legacy     SHIPPED DEFAULT. StarPilot owns DAS_3 while healthy. Gap-timed, one frame per stock counter.
  yield      Stock ACC owns DAS_3 always. Used as the fail-safe resolution and by tests.
  gap_timed  Same TX discipline as the shipped legacy path. Kept as a named mode.

CAN health, OEM FCW, and ACC faults still hand DAS_3 back to stock. That is the only stock takeover.
Panda also rejects a DAS_3 that arrives within 2 ms of the stock frame, a second TX for the same
stock counter, and any counter other than stock+2.
"""

from enum import StrEnum

# Kept so existing bench scripts still parse. Shipped firmware no longer requires it for TX.
BENCH_BUILD = False

# Recorded by a dedicated commit once Alexey's road/bench pass (wave0-bench-gate.md) is written up.
WAVE0_ROAD_GATE_RECORDED = False


class Das3TxMode(StrEnum):
  YIELD = "yield"
  GAP_TIMED = "gap_timed"
  LEGACY = "legacy"


# The mode this build asks for. Source constant on purpose: no Param, no env var.
REQUESTED_MODE = Das3TxMode.LEGACY

# Gap timing is implemented on the shipped TX path (one frame per stock counter, next 10 ms cycle).
GAP_TIMED_IMPLEMENTED = True

# P5 stays gated: 7.1.3 no longer lets CEM override experimentalMode, so the
# Dec 13 cem_stop brake-step path is gone. P6 is shipped as a selectable pack.
# P3 stock-set SoT is required for the HUD/cluster match and is no longer gated.
GATED_CAPABILITIES = frozenset({
  "P5_CEM_DEBOUNCE",
})


def effective_das3_tx_mode(requested: Das3TxMode = REQUESTED_MODE, *, bench_build: bool | None = None,
                           gap_timed_implemented: bool | None = None) -> Das3TxMode:
  """Fail-safe resolution: unknown requests yield. Legacy is the shipped StarPilot control path."""
  del bench_build  # retained for call-site compatibility; shipped TX no longer needs a bench flag
  gap_timed_implemented = GAP_TIMED_IMPLEMENTED if gap_timed_implemented is None else gap_timed_implemented
  if requested == Das3TxMode.LEGACY:
    return Das3TxMode.LEGACY
  if requested == Das3TxMode.GAP_TIMED and gap_timed_implemented:
    return Das3TxMode.GAP_TIMED
  return Das3TxMode.YIELD


def wk2_capability_enabled(capability: str, *, gate_recorded: bool | None = None) -> bool:
  """True only for a known gated capability once the Wave 0 road gate is recorded. Unknown names are off."""
  gate_recorded = WAVE0_ROAD_GATE_RECORDED if gate_recorded is None else gate_recorded
  return bool(gate_recorded and capability in GATED_CAPABILITIES)
