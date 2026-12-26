"""WK2 alpha long: DAS_3 (0x1F4) TX mode.

The radar transmits DAS_3 on bus 0 and cannot be blocked, so every DAS_3 we send is a second
transmitter on the same ID. The Dec 13 storm was ~99 frames/s against the stock 50/s, with our
frames landing on the radar slot. The Dec 25-26 drives waited one extra 10 ms cycle, then the
~5.5 ms panda path put the frame on the wire at the next radar slot and bus 0 went error-passive.
StarPilot now sends one DAS_3 per stock counter once the stock frame is 3-12 ms old. The Dec 25-26
control phase first saw that frame about 2.7 ms later, so a cycle that is still early waits only
until the 3 ms gap opens. Waiting for the next 10 ms cycle landed past the host ceiling and dropped
the command. DAS_3 is yielded only when stock collision handling, an ACC fault, or the bus-0 CAN
health watchdog asks for it.

Mode (`Wk2Das3TxMode`):
  legacy     SHIPPED DEFAULT. StarPilot owns DAS_3 while healthy. Gap-timed, one frame per stock counter.
  yield      Stock ACC owns DAS_3 always. Used as the fail-safe resolution and by tests.
  gap_timed  Same TX discipline as the shipped legacy path. Kept as a named mode.

CAN health, OEM FCW, and ACC faults still hand DAS_3 back to stock. That is the only stock takeover.
Panda also rejects a DAS_3 outside the 3-16 ms gap after the stock frame, a second TX for the same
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

# Gap timing is implemented on the shipped TX path (one frame per stock counter, 3-12 ms after stock).
GAP_TIMED_IMPLEMENTED = True

# Host request window. Measured sendcan-to-echo latency is about 5.5 ms, so a request in this
# window lands on the wire inside the 20 ms stock period. Panda allows a slightly later arrival
# because the request reaches it after the host decides. A first sighting under 3 ms waits out
# the remainder of this minimum instead of deferring to the next control cycle.
DAS3_GAP_MIN_NS = 3_000_000
DAS3_GAP_MAX_NS = 12_000_000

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
