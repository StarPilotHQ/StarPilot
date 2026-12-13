---
title: FIX-PLAN — 2026-12-13 route-log analysis
slug: 2026-12-13-route-log-analysis-fix-plan
status: approved
approved_by: Alexey
approved_at: 2026-12-13
wave0: [F1, F2-yield, F11]
review: review/findings.json (51 findings, 10 blocking amendments required in stories before each build)
source_spec: SPEC.md
inputs:
  - topics/T01..T11/findings.md
  - synthesis/overlap-matrix.md
  - research/follow-gap-baselines.md
capabilities:
  - CAP-F1: CAN bus-health watchdog + stock-ACC yield + correct alert (T03, T11-X1/X2)
  - CAP-F2: DAS_3 TX discipline on bus 0 (T03, T11-X1)
  - CAP-F3: Stock ACC set-speed SoT + speedometer population (T01)
  - CAP-F4: Alpha-long engagement visibility; policy deferred (T02, T03 passive note)
  - CAP-F5: CEM cem_stop no-lead brake-step debounce (T08 brake half)
  - CAP-F6: Follow policy pack — gap curve, personalities, decel profile (T05, T06, T07)
  - CAP-F7: WK2 accel closed loop / grade (T08 accel half)
  - CAP-F8: SLC vision observability + source recovery (T10)
  - CAP-F9: Optional hardening and regression tests (T04 minor, T09 tests/logging)
  - CAP-F10: Housekeeping tickets (T11 X3-X6)
  - CAP-F11: Auto-dismiss belowSteerSpeed orange banner after ~2 s (city UX; once-per-drive still)
no_fix_needed:
  - T09 claim REFUTED (SLC offset never applied to ACC set)
  - T04 claim NOT SUPPORTED (no phantom-radar remediation)
priority_order: [F1, F2, F3, F4, F5, F6, F7, F8, F9, F10, F11]
---

# FIX-PLAN — safety-ordered patches

## Why

Logs from 2026-12-13 (Jeep Grand Cherokee WK2 2019 EU CRD, alpha long) show: five total CAN-bus losses at speed caused by our own duplicate DAS_3 TX (T03/T11); an HUD/planner cruise ceiling that differs from the dash by up to 45 km/h (T01); a driver-visible "ACC not set while SP controls" state 60–82% of the time (T02); gaps ~1.8× stock ACC with 1.1 s extra response lag (T05–T07); a small CEM-driven rubberband (T08); and a dead vision SLC source (T10). Two reported issues are not defects: T09 (SLC +offset on ACC set) is **refuted**, T04 (phantom radar) is **not supported**.

## Constraints

1. Safety first; then performance/accuracy; comfort only when safety-neutral.
2. **Stock ACC set speed (`carState.vCruiseCluster` / DAS_4) is SoT and inviolate**; only downhill-coast surplus may exceed it. SLC and every other ceiling may only *lower* the effective target.
3. **Speedometer (`vEgoCluster`, CAN 0x340 byte 7) is SoT for current speed**; GPS is secondary. Control quantities for gaps stay in **seconds + STOP_DISTANCE**, car lengths are display only.
4. WK2 boundaries: Chrysler/WK2 logic lives in `opendbc_repo/opendbc/car/chrysler/`, `opendbc_repo/opendbc/safety/modes/chrysler.h`, `openpilot/starpilot/car/chrysler/`. No new WK2 special cases in generic `selfdrive/car/cruise.py` — use an existing capability/brand hook (as Subaru/Hyundai/Tesla `stock_software` does) or a `CarParams`/StarPilot flag.
5. Reuse existing modules: `selfdrive/car/cruise.py`, `starpilot/longitudinal/{cruise_ceiling,profile_document,profile_runtime,follow_distance}.py`, `starpilot/speed_limits/{composition,speed_domain,planner_host}.py`, `starpilot/conditional_mode/`. No parallel implementations.
6. Every patch ships tests (listed per patch), a flag/param or revert path, and no Param writes on the device by the build agent.
7. Existing tests must stay green. Note: `msgq` `_ipc.so` is not a valid Mach-O on the analysis Mac — run planner/safety suites on a host where they import, or state not-run explicitly.

## Non-goals

- Any change for T09 (offset logic, `cruise_ceiling.py`, `composition.py`) beyond logging/tests.
- Any phantom-radar rework for T04.
- FLM / lateral learning changes (SPEC non-goal; T03 proved they are not needed).
- Lowering `STOP_DISTANCE`, car-length control units, 200% Relaxed, Traffic −20% accel.
- Promoting the offline US sign model to a source; changing `NavigationEnabled`.
- Pushing, deploying, or writing device Params.

## Ordered patches

Fewest patches that clear the most: **F1+F2 clear T03+T11 (and probably T02's drops)**, F3 clears T01, F6 clears T05+T06+T07 together.

---

### P1 — CAP-F1: CAN bus-health watchdog, stock yield, correct alert  *(Critical / safety)*

- **Topics cleared:** T03 (lateral/lane "disabled" via CAN storm; nav-toggle recovery), T11-X1 (symptom), T11-X2 (no self-recovery, misleading alert, loop stall). Also stops the cascade that probably feeds T02.
- **Change:**
  1. In `card.py` read `pandaStates.canState0` deltas (`busOffCnt`, `transmitErrorCnt`/TEC, `errorPassive`, `canCoreResetCnt`). If, while `longActive` on WK2 alpha long, TEC ≥ ~96 or error-passive or bus-off delta > small threshold for N cycles: stop DAS_3 TX immediately, set `longActive=False`, raise a **specific** event "CAN bus errors — longitudinal disabled" (soft disable, driver must take over; stock ACC retains authority if armed; keep lateral if bus healthy).
  2. Dead bus (`busOff` + RX frozen) → distinct alert text instead of "Likely Faulty Cable" when preceded by an error storm; allow a capped panda CAN-core re-init, **never** auto-re-engaging alpha long.
  3. Add a watchdog/log for `optional_feedback` blocking (659 ms stall seen at 15:20:07).
- **Files likely touched:** `openpilot/selfdrive/car/card.py`, `openpilot/selfdrive/selfdrived/events.py` (or equivalent event table), `opendbc_repo/opendbc/car/chrysler/carcontroller.py` (yield path), `opendbc_repo/opendbc/car/chrysler/interface.py`/`carstate.py` if a new flag is exposed, `openpilot/starpilot/car/chrysler/`.
- **Tests:** new unit test feeding synthetic `pandaStates` sequences from the 15:06:02 onset (err 139→453→2539, busOff) → asserts DAS_3 TX stops, `longActive` false, event raised, lateral preserved when bus healthy, no auto re-engage; `opendbc_repo/opendbc/car/chrysler/tests/test_jeep_wk2_radar.py` extension; `opendbc_repo/opendbc/safety/tests/test_chrysler_long.py` for TX-block behaviour.
- **Rollback/flag:** Param/CP flag `Wk2CanHealthWatchdog` default **on**; kill switch reverts to current behaviour. Escape hatch for drivers: alpha long off → window-C stock-ACC mode (`pcmCruise=True`) which had 0 storms.
- **Severity:** Critical.

---

### P2 — CAP-F2: DAS_3 TX discipline on bus 0  *(Critical / root cause; bench-gated)*

- **Topics cleared:** T03 root cause, T11-X1 root cause (merged cluster C1).
- **Change:** Eliminate the dual-transmitter collision: send 0x1F4 at most once per stock radar frame (observed 99/s vs stock 50/s; duplicates 2–3× with counter offset 2/3), never duplicate payloads, align to the inter-frame gap, and hold TX when TEC/error state (from P1) is elevated. If panda/harness cannot make this collision-free (radar not blockable), the permanent outcome is **yield to stock** (P1 behaviour) rather than ship a collision-prone alpha long. Decide on bench evidence (scope/panda loopback) before choosing "gap-timed TX" vs "yield".
- **Files likely touched:** `opendbc_repo/opendbc/car/chrysler/carcontroller.py` (`update_jeep_wk2_2019_long`), `opendbc_repo/opendbc/car/chrysler/chryslercan.py` (`create_das_3_long_command`), `opendbc_repo/opendbc/safety/modes/chrysler.h` (TX rate/duplicate guards, `chrysler_long_stock_owns`), `openpilot/starpilot/car/chrysler/`.
- **Tests:** `opendbc_repo/opendbc/safety/tests/test_chrysler_long.py` (TX rate ≤ stock frame rate, no duplicate, blocked when stock frame stale/health bad); `opendbc_repo/opendbc/car/chrysler/tests/test_jeep_wk2_radar.py` and a new sendcan-cadence test replaying `0000002c--…--4` timing; regression metric per route: `busOffCnt` delta = 0, `max(transmitErrorCnt) < 96`.
- **Rollback/flag:** `Wk2Das3TxMode` (`legacy`/`gap_timed`/`yield`), default `gap_timed` only after bench pass; `yield` is the safe fallback. Keep panda safety change behind a version bump so it can be reverted independently.
- **Severity:** Critical. **Gate:** nothing below is road-validated until P1+P2 show 0 bus-off per drive.

---

### P3 — CAP-F3: Stock ACC set speed as SoT + speedometer population  *(High)*

- **Topics cleared:** T01 (and removes the "SP cruise ≠ dash" input to T09-style confusion).
- **Change:**
  1. For WK2 alpha long, mirror stock set speed: whenever `cruiseState.speed > 0` (DAS_4 state 3/4 retained value) set `v_cruise_kph`/`v_cruise_cluster_kph` from `cruiseState.speed×3.6` on engage, resume, and on every stock change (not only when `not enabled`). Do not synthesise Set±/hold steps locally for this brand; mirror stock (tap 1, hold 5-snap/10) or simply follow the stock value. Implement via an existing brand hook/capability (like `stock_software`) fed by a Chrysler carstate flag — not an inline `if WK2` in `cruise.py`.
  2. Engage seed: stock set if valid; else **speedometer** (`vEgoCluster`), never wheel-speed `vEgo` (`cruise.py:328`); resume must not restore `v_cruise_kph_last` over a valid stock set (`cruise.py:318`).
  3. Populate `vEgoCluster` from CAN 0x340 byte 7 (`SPEED_DIGITAL`, kph) in `chrysler/carstate.py` with hysteresis; fall back to `vEgo` ratio only if absent. Planner unit bridge: convert cluster-unit set speed into planner (true-speed) space using the live `vEgoCluster/vEgo` ratio **at the planner boundary only**; `vCruiseCluster` stays in cluster units for HUD.
  4. SLC adopt-on-engage (`card.py` `slc_match_on_engage`) may only produce a *ceiling* ≤ stock set, never the set value itself.
- **Files likely touched:** `openpilot/selfdrive/car/cruise.py`, `openpilot/selfdrive/car/card.py`, `opendbc_repo/opendbc/car/chrysler/carstate.py`, `opendbc_repo/opendbc/car/interfaces.py` (cluster speed plumbing only if needed), `openpilot/selfdrive/controls/lib/longitudinal_planner.py` (unit bridge), `openpilot/starpilot/longitudinal/cruise_intervals.py`.
- **Tests:** `openpilot/selfdrive/car/tests/test_cruise_speed.py` + `test_cruise_intervals.py` extended; `openpilot/starpilot/longitudinal/tests/test_cruise_taps.py`, `test_cruise_ceiling.py`; new replay test of T01 sequences (`00000038` seg 49–50: stock 84→90, `00000039` seg 21/23) asserting `vCruiseCluster == cruiseState.speed` after each Set± burst; Chrysler carstate test that 0x340 parsing yields ratio ≈1.087 and `vEgoCluster ≠ vEgo`; `pcmCruise=True` (window C) path unchanged (regression).
- **Rollback/flag:** `Wk2StockSetSpeedSoT` default on; off = old software cruise. Document the unit-bridge ratio guard (clamp 0.95–1.15, fall back to 1.0 on invalid).
- **Severity:** High (up to 45 kph mismatch). Open items to verify on road: low-speed (<20 kph) 0x340 behaviour; stock ACC state 3 retains set speed (T02 shows it does after a drop, not verified at first engage).

---

### P4 — CAP-F4: Engagement visibility; policy deferred  *(High, UX / driver awareness)*

- **Topics cleared:** T02 (visibility); T03 passive-toggle note.
- **Change:** Expose raw stock state (`ACC_ACTIVE`/`DAS_4 ACC_STATE`) beyond `cruiseState.enabled` (new `carState`/`starpilotCarState` field). When SP `longActive` and stock ACC not active > debounce, show persistent HUD/alert "StarPilot long active — stock ACC not set" plus Galaxy indicator. Add persistent indicator when `OpenpilotEnabledToggle` is false across ignition cycles (3 h 19 min dashcam unnoticed). **No change** to engage/disengage semantics yet. After P1/P2, re-measure the drop rate (baseline: 38 drops in ~2100 s of A+B, 36/38 without pedal). Only then decide policy (a) pcmDisable-equivalent vs (b) decoupled-by-design.
- **Files likely touched:** `opendbc_repo/opendbc/car/chrysler/carstate.py`, `cereal` custom schema (`custom.capnp`) if a new field is required, `openpilot/selfdrive/controls/controlsd.py` (HUD), `openpilot/selfdrive/car/car_events.py`, `openpilot/starpilot/ui/` + Galaxy status.
- **Tests:** car_events test for the new event with debounce; carstate field test; UI status test in `openpilot/starpilot/ui/tests/`; assert no change to `pcmDisable` generation in WK2 alpha long.
- **Rollback/flag:** `Wk2StockAccStateHint` param; pure display, safe to revert.
- **Severity:** High for mode confusion; not a control-loop fault.

---

### P5 — CAP-F5: CEM `cem_stop` no-lead brake-step debounce  *(Medium, safety-neutral comfort)*

- **Topics cleared:** T08 brake half (5/5 `cem_stop` no-lead events caused a −0.5…−1.2 m/s² step; 79% vs 16% enrichment).
- **Change:** When there is no radar/model lead, no `shouldStop`, no model stop commit and `v < target`, a CEM `cem_stop` flip must not change the basis of the cruise-accel input (use the same speed-error basis in both modes) or must be dwell-debounced. Real stop evidence (lead, `shouldStop`, stop commit, red-light/stop-sign path) is unaffected. Verify offline which condition activates `predicted_speed` (`longitudinal_planner.py:559-568`) before choosing debounce vs basis fix.
- **Files likely touched:** `openpilot/selfdrive/controls/lib/longitudinal_planner.py` (`get_cruise_accel` call, L559-568, L658-677), `openpilot/starpilot/conditional_mode/{policy.py,consumer.py}`.
- **Tests:** `openpilot/starpilot/longitudinal/tests/test_conditional_handoff.py`, `test_cem_green_release.py`, `openpilot/starpilot/conditional_mode/tests/test_policy.py`, `test_stop_commit.py`; new replay test: segments `38-22`, `38-35`, `2d-37`, `39-22` → no `aTarget` step below −0.2 within 1.5 s of `cem_stop` turn-on with no lead and v < target; negative test: with lead or `shouldStop` the stop still brakes.
- **Rollback/flag:** `CemStopNoLeadDebounce` param (default on); revert = old behaviour.
- **Severity:** Medium (comfort; never exceeds set).

---

### P6 — CAP-F6: Follow policy pack (gap curve, personalities, decel profile)  *(Medium, performance/accuracy)*

- **Topics cleared:** T05 (gap, response), T06 (personality params), T07 (dynamic gap). One data-first patch; MPC residual is a gated sub-step.
- **Change (stage 1, data/profile only):**
  - Ship a selectable preset (not a forced overwrite) in the profile document, `following` in **seconds** on the 0–90 mph grid. Aggressive (T07 base): 0.85, 0.85, 0.95, 1.05, 1.10, 1.15, 1.25, 1.30, 1.35, 1.40. Standard ≈ Aggressive +0.20, Relaxed ≈ Aggressive +0.40 **clamped ≤ 1.75 s**, Traffic ≈ Aggressive −0.25 with floor 0.65 s and never above Aggressive. All within 0.5–3.0 s bounds. Display car lengths = `(t·v + 6)/4.5` in UI only.
  - Acceleration scaling Standard 0.9×, Relaxed 0.8×, Aggressive = `dom_default`; **Traffic keeps/boosts low-speed accel** (T06 §5.2), no −20%.
  - Deceleration profile: set `selectedDecelerationProfile = dom_default` (or explicit per-personality values from §5.3). Device today has `eco`, which softens cruise/SLC *speed-limit deceleration* for Aggressive/Standard/Traffic to 0.6 m/s² while Relaxed gets harder braking — inverted vs intent. **Alexey declined the “eco intentional?” question as unclear — default to `dom_default` / explicit table; not asking again.**
  - Fix/replace `close/medium/far` presets that *narrow* with speed, or document them; add a "Native reset" so Relaxed 1.6→1.4 scalar default vs native 1.75 cannot surprise.
  - Jerk factors (T06 §5.4): **defer** — confidence low; validate with P5/T08.
- **Change (stage 2, gated):** Replay MPC offline (acados/QP) with measured lead traces to confirm the +5 m residual (soft `X_EGO_OBSTACLE_COST=3` vs `A_CHANGE_COST=200`); only then adjust weights. Log effective `T_FOLLOW` (`mpc.params[0,4]`), model-lead-path flag, stock gap setting. Keep `STOP_DISTANCE = 6 m`; do **not** act on standstill 2.3–3.4 m dRel until radar offset is understood (log first).
- **Files likely touched:** `openpilot/starpilot/longitudinal/{profile_document.py,profile_runtime.py,profile_preferences.py,follow_distance.py}`, `openpilot/selfdrive/controls/lib/{long_mpc.py,longitudinal_planner.py}` (stage 2/logging), Galaxy/UI profile presets.
- **Tests:** `openpilot/starpilot/longitudinal/tests/test_profile_runtime.py`, `test_profile_document_traffic.py`; new tests: bounds validation (0.5–3.0 / 0–3.5 / 0.5–2.0), monotonic non-decreasing `t_follow(v)`, ordering Traffic ≤ Aggressive ≤ Standard ≤ Relaxed at every grid point, ISO floor ≥ 0.8 s except Traffic low-speed (6 m term), runtime slew 1 s/s unchanged.
- **Rollback/flag:** profiles remain opt-in (`document.enabled`, `CustomPersonalities`); "Native" reset restores today's behaviour.
- **Severity:** Medium (comfort/acceptance; cut-ins). Highway gaps untested — see road test.

---

### P7 — CAP-F7: WK2 accel closed loop / grade  *(Medium-low, accuracy)*

- **Topics cleared:** T08 accel half (command +0.7…+0.98, `aEgo` ≈ 0.015; uphill −0.3 m/s²).
- **Change:** Small bounded `kiV`/`kp` for the WK2 fingerprint and/or pitch feed-forward and torque-map breakpoints extended past 17 m/s (61 km/h). Integrator clamped so output can never exceed existing accel limits or push speed above set (stock max inviolate); active only when `v < v_cruise`. On-car tuning required; do after P1/P2.
- **Files likely touched:** `opendbc_repo/opendbc/car/chrysler/{carcontroller.py,values.py (L129-131)}`, `opendbc_repo/opendbc/car/interfaces.py` (tuning defaults), `openpilot/selfdrive/controls/lib/longcontrol.py` (if PID path used).
- **Tests:** `opendbc_repo/opendbc/car/chrysler/tests/test_wk2_profile.py` (new torque-map and integrator clamp tests, no overshoot above set, anti-windup), safety test unchanged envelope.
- **Rollback/flag:** `Wk2AccelTrim` param default off until road-validated.
- **Severity:** Medium-low (accuracy/comfort). Incline is not a necessary cause (T08).

---

### P8 — CAP-F8: SLC vision observability and source recovery  *(Medium; no logic change to SLC ceiling)*

- **Topics cleared:** T10 (diagnosis path), T09 optional logging.
- **Change:** (1) Recover/merge device branch `local/wk2-smoke-71-2026-12-09` (`3594ac673`, `ru_smoke.py`) into the workspace so the producer can be audited — **prerequisite**. (2) Log vision health (inference ms, cadence, per-frame hit counts, producer uptime) and the planner's ceiling decision (`last_cruise_ceiling_status`, final `v_cruise`) in `slcState`/debug message. (3) Confirm cadence budget (1.17 s/forward → 3.8 s interval) and stale TTL; consider lower-res/ROI. (4) Any new vision source must keep confirmation gating and may only *lower* the cap; reject impossible RU values (35/45/55), pedestrian/glare FPs.
- **Files likely touched:** `openpilot/starpilot/speed_limits/vision/{producer.py,observation.py,model.py,traffic_signs.py}`, `speed_limits/vision_gate.py`, `openpilot/cereal/custom.capnp` (log fields), `openpilot/starpilot/feature_runtime.py`.
- **Tests:** `openpilot/starpilot/speed_limits/vision/tests/`, `speed_limits/tests/test_vision_reader_saturation.py`, `test_selection.py`; new: value-whitelist (RU limits only), confirmation count at 3.8 s cadence, vision never raises effective ceiling.
- **Rollback/flag:** existing vision source toggle; logging fields additive.
- **Severity:** Medium (feature outage; map keeps SLC working).

---

### P9 — CAP-F9: Optional hardening and regression tests  *(Low; optional)*

- **Topics cleared:** T04 optional hardening; T09 regression guard. **No remediation for the refuted/unsupported claims.**
- **Change:** Planner-level assertion/test that `v_cruise <= vCruise` on every non-downhill path; optional log of post-gas settle excess (policy decision separate). T04: debounce stationary-cap chatter (|cap| < 1e-3 → 0), skip unconfirmed creep/hold for objects beyond a nearer vision lead, `Wk2LeadPolicy` radar↔vision match hysteresis and +1.2 m offset compensation, cap state logging.
- **Files likely touched:** `openpilot/selfdrive/controls/lib/longitudinal_planner.py` (assert/log), `openpilot/starpilot/car/chrysler/{radar.py,stationary_object.py}`, `openpilot/starpilot/longitudinal/cruise_ceiling.py` (test only).
- **Tests:** `openpilot/starpilot/longitudinal/tests/test_cruise_ceiling.py`, `openpilot/starpilot/car/chrysler/tests/test_jeep_wk2_radar_assist.py`; replay of swaglog `jeep_stationary_cap` episodes (24 unconfirmed) to show 20 removed, confirmed-brake cases untouched.
- **Rollback/flag:** each hardening behind its own default-on flag; skip entirely if capacity is tight.
- **Severity:** Low.

---

### P10 — CAP-F10: Housekeeping tickets  *(Low; separate, not blocking)*

- GPS almanac NACK / no persisted backup (`pigeond`), 15 min cold-start no fix (T11-X3); VASM TTL 500 ms < 523 ms latency and default-off yet running (X4); FLM `omitted_control_metadata` 100% and EU CRD identity check (X5, **no lateral-learning change per SPEC**); UI FPS, boot-time ERROR-level noise, uploader timeouts, disk fill 79%→39.7% (X6). Tests per ticket; none touch control path.

## Coverage map

| Topic | Cleared by |
|---|---|
| T01 | P3 |
| T02 | P4 (visibility), policy deferred; likely reduced by P1+P2 |
| T03 | P1 + P2 (merged with T11) |
| T04 | **No fix** — optional P9 |
| T05 | P6 |
| T06 | P6 |
| T07 | P6 |
| T08 | P5 (brake half), P7 (accel half) |
| T09 | **No fix** — optional P8/P9 logging + test |
| T10 | P8 |
| T11 | P1+P2 (X1/X2), P10 (X3–X6) |
| Below-63 orange banner (new) | P11 |

## Validation / road-test notes

**Bench / offline (before any drive)**
1. Chrysler safety tests (`opendbc_repo/opendbc/safety/tests/test_chrysler_long.py`, `test_chrysler_cusw.py`, `test_chrysler_aol.py`), car tests (`opendbc_repo/opendbc/car/chrysler/tests/`), `openpilot/starpilot/car/chrysler/tests/`, longitudinal/speed_limits/conditional_mode test dirs. Run on a host where `msgq` imports; report not-run otherwise.
2. P2: scope or panda loopback to confirm no TX/RX same-ID collision; reproduce TEC → bus-off with legacy mode, then 0 with new mode.
3. Replay recorded segments through updated planner/cruise: T01 (`00000038` 49–50, `00000039` 21/23), T08 (`38-22`, `38-35`, `2d-37`, `39-22`), T04 stationary-cap episodes.

**Road test order (stop at first failure; one change at a time)**
1. P1/P2 low-speed (<40 km/h) engaged 20+ min: `busOffCnt` delta 0, `max(transmitErrorCnt) < 96`, no `canBusMissing`; fault-injection (lower thresholds) to verify soft-disable alert and driver takeover with stock ACC not set.
2. P3: Set±/hold/resume/cancel/re-set sequences; assert dash = HUD = `vCruiseCluster` within 1 km/h; engage at speed with stock unset; window-C (stock ACC) unchanged.
3. P4: confirm indicator appears when stock ACC drops; log drop rate vs baseline (1 per ~65 s of stock-active A time). Then decide policy (a)/(b).
4. P5/P7: 20–60 s no-lead cruise at 70 and 100 km/h, level and slope; target mean `aEgo` within ~0.1 of command, no step < −0.2 on `cem_stop` with no lead, speed never above stock set.
5. P6: one route per personality; pass criteria — Aggressive median raw gap within ±0.15 s of stock (~1.5 s raw `dRel/v` at 12–20 m/s), Relaxed p75 ≤ 2.2 s, Traffic ≥ 0.65 s, **plus one highway session 100–120 km/h with stable lead ≥ 5 min** (no highway evidence exists today); lead-accel→`aEgo` lag target ≤ 1.8 s (stock 1.3 s, SP 2.4 s).
6. P8: drive with logging only; count vision valid reads vs visible signs.

### P11 — CAP-F11: Auto-dismiss “Steer Assist Unavailable Below 63 km/h” banner  *(Low–medium UX; safety-neutral)*

- **Topics cleared:** New user report (city driving): orange banner stays for the whole time under 63 km/h and blocks on-road HUD.
- **Cause (code):** StarPilot `LowSpeedAdvisory` ([`low_speed_advisory.py`](openpilot/starpilot/lateral/low_speed_advisory.py)) shows the first under-minSteerSpeed episode after you have been above it; while `showing and under` it keeps re-adding `EventName.belowSteerSpeed` every frame until speed ≥ 63 again. Alert text comes from [`below_steer_speed_alert`](openpilot/selfdrive/selfdrived/events.py) (orange `userPrompt`). Chrysler `car_events` also has a sticky hysteresis path, but `selfdrived` already filters those and uses only the advisory.
- **Change:** Keep once-per-drive semantics (`shown` latch). After the advisory starts, clear `showing` after **~1.5–2.0 s** even if still under minSteerSpeed (timed dismiss). Do not re-show until a new drive / new `drive_id`. Optional: mute audible `prompt` on this advisory (banner-only).
- **Files likely touched:** `openpilot/starpilot/lateral/low_speed_advisory.py`, `openpilot/starpilot/lateral/tests/test_low_speed_advisory.py`, possibly `selfdrive/selfdrived/tests` hook coverage.
- **Tests:** extend unit tests — first crossing shows True for ≤2.0 s wall time under threshold, then False while still under; going above then under again in same drive stays False; new `drive_id` resets.
- **Rollback/flag:** Param `LowSpeedAdvisoryDurationS` default `2.0`; `0` = current sticky-until-above behaviour.
- **Severity:** Low–medium comfort/UX. Not a control-safety requirement to keep the banner up for minutes; the steering already will not engage below minSteerSpeed regardless of the banner.
- **Ordering:** Independent of P1–P10; can ship anytime (even with alpha long yielded).

**Evidence still needed from Alexey (optional):** exact cluster text on stock drops (T02); which stock ACC gap bar was used in window C (T05/T06); which toggle was pressed for the "nav" reset (T03); DTCs after the next storm; device branch `local/wk2-smoke-71-2026-12-09` access (T10). **Dropped:** eco intentional question.

## Review amendments (blocking — apply before bmad-build)

Source: `review/findings.json` / `review/report.md` (51 findings; 10 blocking). These are plan-text corrections, not redesigns.

1. **ADV-01 — P1 containment is panda-level first.** Primary DAS_3 TX block on TEC/error-passive/bus-off must live in panda / `chrysler.h` (or equivalent TX hook), not only a `card.py` watchdog on ~10 Hz `pandaStates`. Userspace watchdog is secondary. Acceptance: replay 15:06:02 onset; trip time < 0.5 × (first error → first busOff).
2. **ADV-02 — Disable semantics explicit.** Bus errors + RX alive → long-only latch (`longActive=False`, lateral may continue, persistent alert). BusOff / RX frozen → immediateDisable-class alert (chime), never softDisable countdown. Tests assert enabled/latActive/longActive tri-state.
3. **ADV-05/06 — Safe defaults, no user kill to legacy.** Pre-bench and release default `Wk2Das3TxMode=yield`. No user-reachable Param that re-enables dual-TX (`legacy` only behind bench-only compile flag). Watchdog has no user kill switch; fail-closed Param reads.
4. **ADV-07 — Bench pass includes ECM obedience.** Bus health alone is insufficient: prove ECM honors our brake command when stock 0x1F4 frames are interleaved (or permanently stay on yield).
5. **ADV-08 — Unit-bridge fail-safe is down, never up.** Invalid/missing `vEgoCluster/vEgo` ratio must lower the planner target (never fall back to 1.0 or clamp that can put target ~8.7% above stock set).
6. **ADV-09 — Engage seed hygiene.** Do not seed cruise from a stale retained stock set across ignition / ACC-main-off; require fresh stock set or speedometer engage base.
7. **ADV-10 — Domain-consistent ceilings.** After populating `vEgoCluster`, SLC/`cruise_ceiling` `min()` must compare like units so cluster-speed vs true-speed mix cannot raise effective cruise above stock set (preserves T09-refuted hazard closed).
8. **ADV-20 — Code-level gate.** P3/P5/P6 flags default **off** until P1+P2 road gate passes; gating is not prose-only.
9. **VG-01 — Stronger road gate.** Replace “20 min <40 km/h” with a power-sufficient protocol covering 22–76 km/h (failure band), ≥3 engaged sessions, ≥60 min total engaged alpha long, or fault-injection that forces TEC path — gate = 0 bus-off under that protocol.
10. **Also adopt (non-blocking but required in build):** ADV-03 escalate alert when yielding mid-decel / close lead; ADV-04 never CAN-core re-init at speed (standstill only, ≤1/drive, default off).

## Review handoff

`bmad-review` complete: `review/findings.json`, `review/report.md`. Do **not** start `bmad-build` until Alexey approves this FIX-PLAN **and** the blocking amendments above are folded into the implementing stories. P2 mode (`gap_timed` vs permanent `yield`) still requires bench evidence.
