# Wave 0 bench / road gate (P1 + P2)

Status: **OPEN. Not run.** Nothing below is a passing result; every box is for Alexey to tick with evidence.
Wave 1 (stories 4+) and the capabilities P3/P5/P6 stay OFF in code until this is recorded
(`WAVE0_ROAD_GATE_RECORDED` in `opendbc_repo/opendbc/car/chrysler/wk2_das3_tx.py`, read via `wk2_capability_enabled()`).

## What ships

| Piece | Default | Where |
| --- | --- | --- |
| `Wk2Das3TxMode` | **yield**: stock owns DAS_3 (0x1F4) always, we never transmit it | `wk2_das3_tx.py`, `carcontroller.py`, `chrysler.h` `chrysler_das3_yield_always` |
| `legacy` (dual TX, the storm) | bench builds only: `BENCH_BUILD = True` in `wk2_das3_tx.py` **and** panda built with `BENCH_BUILD_WK2_DAS3_LEGACY=1`. Not a Param, not an env var read at runtime (ADV-05/06) | same |
| `gap_timed` | stub: resolves to `yield`. Needs a separate commit citing section C evidence (ADV-07) | `GAP_TIMED_IMPLEMENTED = False` |
| P1 bus-0 latch + watchdog | composes: in yield it is redundant but kept as defence and for the bench legacy build | Story 1 |
| Capability gate | `P3_STOCK_SET_SPEED_SOT`, `P5_CEM_DEBOUNCE`, `P6_FOLLOW_POLICY_PACK` → False until `WAVE0_ROAD_GATE_RECORDED` | `wk2_das3_tx.py` |

Consequence Alexey should expect: with yield, alpha long does **not** shape WK2 acceleration or braking. Stock ACC keeps
speed and brake; the disengaged standstill hold that bridged the factory 2 s ACC stop timeout is off. Lateral, buttons,
radar parsing, events and the watchdog are unchanged.

## A. Flash and sanity (bench, car off or parked)

- [ ] Build and flash panda from this tree **without** `BENCH_BUILD_WK2_DAS3_LEGACY`. Version string has no `-WK2LEGACY`.
- [ ] Host `wk2_das3_tx.BENCH_BUILD` is `False`; `effective_das3_tx_mode()` is `yield`.
- [ ] Panda: `safety_tx_hook` for 0x1F4 returns false in every state (unit coverage: `TestChryslerLongYieldDefault`).
- [ ] Car on, alpha long selected, engage via stalk: scope or panda log shows **only the radar's** 0x1F4 at ~50/s, no second source (no 99/s, no counter offset 2/3 duplicates).
- [ ] Engage/cancel via stalk still toggles `controls_allowed`; steering torque still reaches the EPS; HUD/alerts normal.

## B. Bus health (road, P1 + P2 acceptance, VG-01)

Protocol (all of it, not the old "20 min < 40 km/h"):

- [ ] ≥ 3 separate engaged sessions, **≥ 60 min total** engaged alpha long.
- [ ] Sessions cover **22–76 km/h** (the failure band of the 15:06:02 storm), including stop-and-go.
- [ ] Per drive: `busOffCnt` delta = 0; `max(transmitErrorCnt)` < 96; no `canBusMissing`; no `wk2CanLongYield` / `wk2CanBusLost` events.
- [ ] Optional fault injection (lower TEC threshold or panda `PANDA_FAULT_INJECTION=1` bench build): events fire, driver takeover works with stock ACC not set. Skip if not available; record the skip.

Record: route names, `busOffCnt` start/end, max TEC, total engaged minutes.

## C. ECM brake obedience with interleaved stock frames (ADV-07)

Only needed to **leave yield** (to `gap_timed`). Bus health alone is not enough. If Alexey decides to stay on yield
permanently, mark C "not applicable, yield is final" and stop here.

Bench build only (legacy / future gap_timed candidate), car lifted or stationary with a safe brake test:

- [ ] Scope/panda loopback: confirm no TX/RX same-ID collision with our frame placed in the inter-frame gap.
- [ ] While stock radar 0x1F4 frames are **interleaved** on the bus (not blocked), command braking (e.g. −1.0, −2.0 m/s²). The ECM/ESC **obeys our decel** (brake pressure / measured decel follows our command, not the stock idle values).
- [ ] Repeat with stock frames arriving every cycle for ≥ 60 s: still obeys, `busOffCnt` delta 0, TEC < 96.
- [ ] Failure of any item: stay on yield. Do not ship gap_timed.
- [ ] If it passes: a **separate commit** implements `gap_timed`, cites these measurements, and flips `GAP_TIMED_IMPLEMENTED` / `REQUESTED_MODE`. Never in the same commit as other work.

## D. Recording the gate (the only way Wave 1 unlocks)

- [ ] A / B signed off (C if leaving yield).
- [ ] Dedicated commit sets `WAVE0_ROAD_GATE_RECORDED = True` with this file's results linked.
- [ ] `sprint-status`: story 2 → done; start Wave 1 (story 4).
- [ ] Decide: gap_timed vs permanent yield (open action item).

## Automated coverage (what the tests do and do not prove)

Proven in software: default yield never transmits 0x1F4 (panda safety and host controller, healthy bus, engaged, standstill
hold included); camera/stock DAS_3 path is not blocked; lateral and cancel buttons unaffected; `legacy`/`gap_timed` cannot be
selected without bench constants; no Param/env path; P3/P5/P6 report off. **Not proven:** real-bus collision behaviour,
ECM obedience, any road behaviour.
