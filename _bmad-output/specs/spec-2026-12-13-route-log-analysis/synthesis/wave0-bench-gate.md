# Wave 0 bench / road gate (P1 + P2)

Status: **OPEN. Not passed.** The 2026-12-25/26 road drives engaged alpha long and failed bus health: late DAS_3 echoes, error-passive, and selfdrived crashes. The 2026-12-27 build changes the gap window and still needs this gate. Nothing below is a passing result; every box is for Alexey to tick with evidence.
Wave 1 (stories 4+) stays off until this is recorded
(`WAVE0_ROAD_GATE_RECORDED` in `opendbc_repo/opendbc/car/chrysler/wk2_das3_tx.py`, read via `wk2_capability_enabled()`).
P3 stock-set SoT is already on: StarPilot mirrors DAS_4 and does not let SLC rewrite SET.
P5 CEM debounce stays gated. P6 follow-policy pack is shipped as a selectable document written once at WK2 fingerprint.

## What ships

| Piece | Default | Where |
| --- | --- | --- |
| `Wk2Das3TxMode` | **legacy**: StarPilot owns DAS_3 while healthy. One frame per stock counter, requested 3–12 ms after the stock frame | `wk2_das3_tx.py`, `carcontroller.py`, `chrysler.h` |
| `legacy` | shipped control path, with gap timing and panda one-TX-per-counter / 3–16 ms gap / stock+2 only | same |
| `gap_timed` | implemented on the same TX path as shipped legacy | `GAP_TIMED_IMPLEMENTED = True` |
| P1 bus-0 latch + watchdog | stock takes DAS_3 back on OEM FCW / ACC fault / degraded bus 0 | Story 1 |
| Capability gate | `P5_CEM_DEBOUNCE` stays off until `WAVE0_ROAD_GATE_RECORDED`. P3 and P6 are on. | `wk2_das3_tx.py`, `wk2_defaults.py` |

Consequence Alexey should expect: StarPilot owns DAS_3 while the bus is healthy. Stock ACC takes DAS_3 back only for
OEM FCW / collision braking, an ACC fault, or the bus-0 CAN health watchdog. After a full stop StarPilot holds the brake
and auto-resumes when the lead moves. Lateral, buttons, radar parsing, events and the watchdog stay on.

## A. Flash and sanity (bench, car off or parked)

- [ ] Build and flash panda from this tree **without** `BENCH_BUILD_WK2_DAS3_LEGACY`. Version string has no `-WK2LEGACY`.
- [ ] Host `wk2_das3_tx.BENCH_BUILD` is `False`; `effective_das3_tx_mode()` is `legacy`.
- [ ] Panda: `chrysler_das3_yield_always` is false; DAS_3 TX is one frame per stock counter, 3–16 ms after the stock frame, counter stock+2 only.
- [ ] Car on, alpha long selected, engage via stalk: radar 0x1F4 stays ~50/s and StarPilot adds one gap-timed frame per stock counter (no 99/s storm, no same-slot collision).
- [ ] Engage/cancel via stalk still toggles `controls_allowed`; steering torque still reaches the EPS; HUD/alerts normal.

## B. Bus health (road, P1 + P2 acceptance, VG-01)

Protocol (all of it, not the old "20 min < 40 km/h"):

- [ ] ≥ 3 separate engaged sessions, **≥ 60 min total** engaged alpha long.
- [ ] Sessions cover **22–76 km/h** (the failure band of the 15:06:02 storm), including stop-and-go.
- [ ] Per drive: `busOffCnt` delta = 0; `max(transmitErrorCnt)` < 96; no `canBusMissing`; no `wk2CanLongYield` / `wk2CanBusLost` events.
- [ ] Optional fault injection (lower TEC threshold or panda `PANDA_FAULT_INJECTION=1` bench build): events fire, driver takeover works with stock ACC not set. Skip if not available; record the skip.

Record: route names, `busOffCnt` start/end, max TEC, total engaged minutes.

## C. ECM brake obedience with interleaved stock frames (ADV-07)

Gap-timed TX is already the shipped path. This section records whether the ECM/ESC obeys our DAS_3 while stock radar frames stay on the bus.

Bench or lifted-car brake test, stock radar 0x1F4 still transmitting:

- [ ] Scope/panda loopback: confirm no TX/RX same-ID collision with our frame placed in the inter-frame gap.
- [ ] While stock radar 0x1F4 frames are **interleaved** on the bus (not blocked), command braking (e.g. −1.0, −2.0 m/s²). The ECM/ESC **obeys our decel** (brake pressure / measured decel follows our command, not the stock idle values).
- [ ] Repeat with stock frames arriving every cycle for ≥ 60 s: still obeys, `busOffCnt` delta 0, TEC < 96.
- [ ] Failure of any item: stop the smoke and keep DAS_3 yielded until the bus/ECM evidence is understood.

## D. Recording the gate (the only way Wave 1 unlocks)

- [ ] A / B / C signed off.
- [ ] Dedicated commit sets `WAVE0_ROAD_GATE_RECORDED = True` with this file's results linked.
- [ ] `sprint-status`: story 2 → done; start Wave 1 (story 4).

## Automated coverage (what the tests do and do not prove)

Proven in software: shipped legacy TX is one DAS_3 per stock counter, requested 3–12 ms after stock; panda rejects a second TX,
a TX before 3 ms or after 16 ms, and any counter other than stock+2; OEM FCW / ACC fault / bus-0 degradation still yield to stock;
RES/SET engage; standstill hold is restored; stock DAS_4 is the SET source of truth; P5 reports off; P6 pack writes once
on a generic WK2 profile document. **Not proven:** real-bus collision behaviour, ECM obedience, any road behaviour.
