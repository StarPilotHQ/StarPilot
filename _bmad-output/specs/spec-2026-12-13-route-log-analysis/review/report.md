# bmad-review report — FIX-PLAN (2026-12-13 route-log analysis)

Reviewed: `FIX-PLAN.md` against `synthesis/overlap-matrix.md`. Lenses: adversarial, edge-case, verification-gap. Docs/behavioral review only, no implementation. Machine-readable: `findings.json` (same IDs).

## Verdict

**Blocking before bmad-build: YES (10 findings).** The plan's structure (CAN fix first, stock ACC SoT, no-fix verdicts for T04/T09) is sound, but as written P1, P2 and P3 can each leave the car less safe, and the ordering gate is prose-only. The blockers are plan-text amendments, not redesigns.

| Lens | Count | Blocking |
|---|---|---|
| Adversarial critique | 21 | 9 |
| Edge-case hunter | 16 | 0 |
| Verification gap | 14 | 1 |
| **Total** | **51** | **10** |

### Blocking items (amend FIX-PLAN before bmad-build)

- **ADV-01** (critical) — FIX-PLAN P1 Change 1 (card.py watchdog on pandaStates.canState0)
- **ADV-02** (high) — FIX-PLAN P1 Change 1 ('soft disable ... keep lateral if bus healthy') and Change 2 (dead bus alert)
- **ADV-05** (critical) — FIX-PLAN P1 Rollback ('Wk2CanHealthWatchdog ... kill switch reverts to current behaviour') and P2 Rollback (Wk2Das3TxMode: legacy/gap_timed/yield)
- **ADV-06** (critical) — FIX-PLAN P2 Rollback ('default gap_timed only after bench pass')
- **ADV-07** (critical) — FIX-PLAN P2 Change + Tests (regression metric: busOffCnt delta = 0, max TEC < 96)
- **ADV-08** (critical) — FIX-PLAN P3 Change 3 and Rollback ('clamp 0.95-1.15, fall back to 1.0 on invalid')
- **ADV-09** (high) — FIX-PLAN P3 Change 1-2 ('whenever cruiseState.speed > 0 ... on engage, resume'; 'engage seed: stock set if valid')
- **ADV-10** (high) — FIX-PLAN P3 Change 3 (populate vEgoCluster) + 'T09 REFUTED / no_fix_needed' + cruise_ceiling/composition 'min' logic
- **ADV-20** (high) — FIX-PLAN 'Gate: nothing below is road-validated until P1+P2 show 0 bus-off' vs default-on flags in P3 (Wk2StockSetSpeedSoT) and P5 (CemStopNoLeadDebounce)
- **VG-01** (high) — FIX-PLAN Validation road-test step 1 (20+ min, <40 km/h; 'Gate: 0 bus-off per drive')

### Top risks in one line each

- Userspace watchdog (10 Hz-class) cannot beat TEC +8/collision: containment must be panda-level (ADV-01).
- P3 unit-bridge fallback 1.0 / clamp 0.95 puts the target ~8.7% above the stock set (ADV-08); retained stock set can seed a surprise engage target (ADV-09); mixed-domain `min` revives the refuted T09 hazard (ADV-10).
- 'gap_timed' is judged by bus health only, not by whether the ECM honors our brake command next to stock frames (ADV-07); legacy mode and the watchdog kill switch are user-reachable paths back to the storm (ADV-05/06).
- Ordering is only prose: P3/P5 default-on and P6 selectable can ship before the P1/P2 gate (ADV-20); road gate of 20 min at <40 km/h has ~35% chance to pass with the bug intact (VG-01).


---

## Adversarial critique (21)

### ADV-01 [critical] — **BLOCKING**

- **Location:** FIX-PLAN P1 Change 1 (card.py watchdog on pandaStates.canState0)
- **Trigger:** Storm onset: ~99 DAS_3 tx/s with 2-3x duplicates, each colliding frame adds +8 to TEC, so TEC crosses 128 and bus-off (>255) within well under a second. pandaStates is published at a low rate (~10 Hz in stock openpilot; verify) and the disable must travel card -> selfdrived -> controlsd -> carcontroller before DAS_3 TX actually stops. The 15:06:02 onset (err 139 -> 453 -> 2539) shows the counters outrun any userspace loop.
- **Guard:** `# Primary containment must live below userspace (panda firmware / chrysler.h TX hook fed by CAN health): if (can_tec >= 96 || can_err_passive || can_bus_off) { block_tx(0x1F4); }  # userspace watchdog is secondary only. Plan acceptance: replay real 15:06:02 rlog, require t_trip < 0.5 * t(first error -> first busOff).`
- **Consequence:** Watchdog trips after bus-off has already happened: total CAN loss at speed (lateral, long and stock LKAS inputs vanish) exactly as in the 5 observed events; P1 reports 'implemented' but does not prevent the hazard.

### ADV-02 [high] — **BLOCKING**

- **Location:** FIX-PLAN P1 Change 1 ('soft disable ... keep lateral if bus healthy') and Change 2 (dead bus alert)
- **Trigger:** Implementer raises a standard softDisable event. In openpilot a softDisable/disable event drops ALL engagement (lat + long), not just longitudinal; and soft disable has a multi-second countdown. The plan has no long-only disable mechanism and no event-priority choice for dead bus.
- **Guard:** `# Spec both explicitly: (a) bus errors + RX alive -> long-only latch (longActive=False, lateral continues, persistent non-clearing alert, stock ACC authority); (b) busOff / RX frozen -> immediateDisable-class alert with chime, never softDisable countdown. Test asserts event name AND enabled/lateralActive/longActive tri-state per case.`
- **Consequence:** Either lateral silently drops with a calm 3 s countdown while the bus is dead, or lateral continues 'engaged' on a degraded bus that EPS/LKAS timeouts can kill without warning.

### ADV-03 [high]

- **Location:** FIX-PLAN P1 Change 1 + overlap-matrix 'WK2 vs Safety' (stock ACC 'not set' 60-82% of the time)
- **Trigger:** Watchdog trips while SP is actively decelerating for a lead (or holding a decel request) and stock ACC is not armed (the common case). DAS_3 TX stops, the brake request disappears instantly, the car coasts, and the driver only gets a 'longitudinal disabled' soft alert.
- **Guard:** `if (watchdog_trip and (a_cmd < -0.5 or lead_ttc < 4.0)) { alert = BRAKE_NOW_class (audible, red, immediate); } # alert severity scales with pending decel / lead TTC at the moment of yield`
- **Consequence:** Driver is told to 'take over' with the same urgency as a benign drop while the car has lost braking toward a close lead; late takeover -> rear-end collision.

### ADV-04 [high]

- **Location:** FIX-PLAN P1 Change 2 ('allow a capped panda CAN-core re-init')
- **Trigger:** Dead bus detected at speed; code performs panda CAN-core re-init. 'Capped' is undefined (count/time). Re-init resets bus 0 for lateral/stock traffic too, panda already auto-recovers bus-off, and a reset during an ongoing collision storm can extend the outage.
- **Guard:** `if (can_core_reinit_allowed := (vEgo < 0.5 and standstill_for > 2.0 and reinit_count_this_drive < 1)) { panda.can_reset(); }  # never at speed; default = no re-init, alert only`
- **Consequence:** Self-inflicted extension of total CAN loss at speed, or repeated resets creating a flapping bus that the driver cannot reason about.

### ADV-05 [critical] — **BLOCKING**

- **Location:** FIX-PLAN P1 Rollback ('Wk2CanHealthWatchdog ... kill switch reverts to current behaviour') and P2 Rollback (Wk2Das3TxMode: legacy/gap_timed/yield)
- **Trigger:** Both rollbacks are user-reachable Params whose 'off' / 'legacy' value IS the collision-prone behaviour. Params are writable from UI/Galaxy/remote, survive reboots, and a missing/corrupt value could resolve to the legacy path.
- **Guard:** `# legacy mode: remove from release builds or gate behind a bench-only compile flag; watchdog has no user kill switch. Param read is fail-closed: mode = {'gap_timed','yield'}.get(val, 'yield'); watchdog_enabled = True unless BENCH_BUILD.`
- **Consequence:** A single mis-set or stale Param re-arms the dual-transmitter storm; 'rollback' becomes a path back to the hazard.

### ADV-06 [critical] — **BLOCKING**

- **Location:** FIX-PLAN P2 Rollback ('default gap_timed only after bench pass')
- **Trigger:** A default in code cannot be conditional on a human bench result. The first build either defaults to legacy (existing hazard) or to gap_timed (unproven) because the plan names no safe default for the pre-bench period.
- **Guard:** `DEFAULT_WK2_DAS3_TX_MODE = 'yield'  # flipped to 'gap_timed' only in a separate commit that cites the bench report id + pass table`
- **Consequence:** Unproven gap-timed TX ships as default and storms on the first road test, or the legacy default ships and nothing changed.

### ADV-07 [critical] — **BLOCKING**

- **Location:** FIX-PLAN P2 Change + Tests (regression metric: busOffCnt delta = 0, max TEC < 96)
- **Trigger:** gap_timed mode removes bus errors but the ECM still receives stock-radar DAS_3 frames interleaved with ours (different payload/counter). The pass metric measures bus health only, not whether the ECM honors OUR accel/brake request versus the stock frame (last-writer-wins, counter/checksum rejection, or flapping torque).
- **Guard:** `# Bench acceptance adds command-fidelity: with stock radar frames interleaved, measured ECM response to commanded decel (>= -1.5 m/s2 step) and accel within tolerance for N min; if stock frames override or flap output -> mode='yield' is the only allowed outcome.`
- **Consequence:** Bus looks healthy, HUD says long is active, but braking/accel commands are partially or intermittently overridden; the car fails to brake for a lead while declaring control.

### ADV-08 [critical] — **BLOCKING**

- **Location:** FIX-PLAN P3 Change 3 and Rollback ('clamp 0.95-1.15, fall back to 1.0 on invalid')
- **Trigger:** Planner target in true-speed space = stock_set_cluster / ratio. Speedometers never under-read, so the true ratio is >= 1.0 (observed ~1.087). Fallback 1.0 (or a clamped 0.95-1.0 value) makes the planner target dash_set true-km/h, i.e. dash shows ~+8.7% above the stock set (90 -> ~97.8).
- **Guard:** `ratio = max(1.0, min(1.15, ratio_live)) if valid else max(last_valid_ratio, STATIC_PRIOR_1_087); v_target_true = min(v_target_true, stock_set_kph / max(ratio, 1.0)); # invalid -> larger ratio (lower target), never smaller. Test: injected ratio in {0.9,0.95,1.0,NaN,0} => v_dash_target <= stock_set.`
- **Consequence:** Direct violation of the inviolate stock-ACC max: car exceeds the driver's set speed by up to ~9 km/h whenever 0x340 is missing, at standstill/low speed, or a unit glitch occurs.

### ADV-09 [high] — **BLOCKING**

- **Location:** FIX-PLAN P3 Change 1-2 ('whenever cruiseState.speed > 0 ... on engage, resume'; 'engage seed: stock set if valid')
- **Trigger:** DAS_4 retains a set speed in state 3/4 after stock ACC is cancelled/disarmed (T02 shows retention after drops; first-engage behaviour unverified). SP long is engaged in e.g. a 50 km/h urban street while a retained 120 km/h stock set from an earlier highway leg is >0, so 'valid' = >0 adopts it as the cruise target.
- **Guard:** `adopt_stock_set = cruiseState.speed > 0 and (stock_acc_active or button_set_event_within(1.0 s)); else seed = min(speedometer_now, stock_retained_set); resume never restores a retained set above current speed + 5 km/h without an explicit driver Resume`
- **Consequence:** Surprise hard acceleration toward a stale set speed immediately after engage (SLC cap is map-only because vision is dead), in a zone where the driver did not set it.

### ADV-10 [high] — **BLOCKING**

- **Location:** FIX-PLAN P3 Change 3 (populate vEgoCluster) + 'T09 REFUTED / no_fix_needed' + cruise_ceiling/composition 'min' logic
- **Trigger:** T09 was refuted with vEgoCluster == vEgo (never populated). After P3, set speed is in speedometer units while SLC/map limits and planner targets are in true-speed units. A numerically-equal min(SET, limit+offset) across mixed domains can resolve to a value that is higher than the stock set in dash terms (e.g. SET 90 dash vs limit 90 true => 90 true = ~97.8 dash).
- **Guard:** `# Tag every speed with domain (speed_domain.py): assert domain(a)==domain(b) before min(); convert limit to the same domain as SET at one boundary; test: for ratio in [1.0,1.087,1.15], effective_ceiling_dash <= stock_set_dash for all SLC/limit combos.`
- **Consequence:** The refuted T09 hazard becomes real after P3: effective ceiling exceeds stock ACC set speed while all P9 'v_cruise <= vCruise' checks (same-domain numerics) still pass.

### ADV-11 [high]

- **Location:** FIX-PLAN P3 Files (longitudinal_planner.py unit bridge; interfaces.py cluster speed plumbing) vs Constraint 4 (no generic WK2 special cases)
- **Trigger:** The bridge is added in generic longitudinal_planner.py / interfaces.py. Other brands already populate vEgoCluster with different ratios; vEgoCluster consumers elsewhere (HUD, SLC, speed_domain, lead logic) silently change for any car where it was previously equal to vEgo.
- **Guard:** `if CP.brand == 'chrysler' and CP.flags & WK2_STOCK_SET_SOT: bridge_ratio = ... else: bridge_ratio = 1.0  # byte-identical behaviour for every other platform; add a cross-brand golden-output test`
- **Consequence:** Regression on non-WK2 platforms and on WK2 consumers that assumed vEgoCluster == vEgo; violates the plan's own boundary constraint.

### ADV-12 [high]

- **Location:** FIX-PLAN P4 ('No change to engage/disengage semantics yet'; persistent 'stock ACC not set' alert; 'assert no change to pcmDisable')
- **Trigger:** Driver presses stock CANCEL / taps brake expecting the car to stop accelerating; per T02 the stock ACC cancel does NOT disengage SP long (by design). Plan defers policy and only adds a banner shown 60-82% of long-active time, which trains the driver to ignore it.
- **Guard:** `# Assert in tests: brakePressed and stalk CANCEL button event => SP long disengaged (WK2 alpha long); gas override never raises target above set. Banner design: distinguish 'normal decoupled' (muted) from 'stock ACC just dropped' (one-shot chime).`
- **Consequence:** Driver cancel does not remove SP acceleration authority, or the persistent banner is habituated away and the one meaningful drop event goes unnoticed (mode confusion).

### ADV-13 [medium]

- **Location:** FIX-PLAN P5 Change + Tests (no aTarget step below -0.2 within 1.5 s of cem_stop with no lead)
- **Trigger:** Debounce keys on 'no lead, no shouldStop, no stop commit'. Other legitimate decel causes can coexist with cem_stop and no lead: SLC/curve ceiling lowering, e2e stop-sign/red-light prediction not yet committed, stationary object not promoted to lead (T04 cap), nav/map slowdown. Dwell up to 1.5 s at 100 km/h is ~42 m.
- **Guard:** `debounce_active = no_lead and not shouldStop and not stop_commit and not ceiling_reduced and not curve_slowdown and not stationary_cap_active and v < target; negative tests for each exempt cause; never delay any decel whose source is a lowered ceiling`
- **Consequence:** Delayed braking for hazards that are not on the 'real stop evidence' list; comfort fix converted into a safety regression.

### ADV-14 [high]

- **Location:** FIX-PLAN P6 stage 1 (gap curve ships before lag fix) + validation step 5 (lag target <= 1.8 s)
- **Trigger:** Stage 1 shortens gaps up to ~45% vs today's Relaxed/Standard flat values while SP end-to-end lead-accel -> aEgo lag stays ~2.4 s (stock 1.3 s). P7 (the only accel-loop work) is default off, so the lag criterion cannot pass, yet presets are selectable. Planner also has an unexplained +5 m residual that may change sign.
- **Guard:** `preset.selectable = (measured_lag_p75 <= 1.8) and (highway_session_passed); offline check: min_gap(v) >= v*lag + v^2/(2*a_lead_brake) - v^2/(2*a_ego_brake) + STOP_DISTANCE at lead decel -3 m/s2; ship presets disabled until both hold`
- **Consequence:** Users select shorter-gap presets that are unsafe against a hard-braking lead given the measured lag; the safety margin that protected them shrinks before the lag is fixed.

### ADV-15 [medium]

- **Location:** FIX-PLAN P6 Traffic profile ('ISO floor >= 0.8 s except Traffic low-speed (6 m term)')
- **Trigger:** The Traffic exemption (0.65 s, 4-9 m/s) is justified by the 6 m STOP_DISTANCE term, but the plan itself records standstill dRel of 2.3-3.4 m (< 6 m) and an unexplained +5 m residual, i.e. the 6 m term is not demonstrably honored. Traffic is also typically auto-selected by speed/lead rather than chosen consciously.
- **Guard:** `# Until effective gap (dRel at standstill and at 5-10 m/s) is measured >= STOP_DISTANCE: Traffic floor = 0.8 s like the others; log T_FOLLOW + dRel/v per frame; add test: effective_gap(v) = dRel_measured >= max(0.8*v, 6 m)`
- **Consequence:** Effective time gap in stop-and-go falls to <0.5 s at 5-9 m/s; rear-end risk with the already-slow actuator lag.

### ADV-16 [medium]

- **Location:** FIX-PLAN P7 Change (bounded kiV/kp, pitch FF, torque map past 17 m/s) + Tests
- **Trigger:** Integrator accumulates while command is +0.7..+0.98 and car lags (uphill, driver gas override, hand-off, standstill hold), then the road crests or the driver releases gas: stored integral drives speed past v_cruise. 'Active only when v < v_cruise' does not unwind existing state, and v_cruise may be compared in the wrong speed domain (ADV-10).
- **Guard:** `integ = 0 on {gasPressed, brakePressed, standstill, !longActive, yield, engage, v>=v_target_true-0.3}; integ leaky + clamped to +/-0.3 m/s2; a_out = min(a_out, a_limit(v)); test: crest/downhill/gas-release traces => v <= stock_set_true at all times`
- **Consequence:** Speed overshoot above the stock set after grade change or gas release; breaches the stock-max invariant in a feature labeled 'bounded'.

### ADV-17 [medium]

- **Location:** FIX-PLAN P8 item 4 (vision 'may only lower the cap'; reject impossible RU values)
- **Trigger:** Vision FP (21% on non-signs; truck rear stickers, glare) that passes a confirmation count at 3.8 s cadence yields a legal-looking low limit (e.g. 30/40) on a highway. 'Only lowers' guarantees stock-max safety but not following-traffic safety: the planner brakes hard to the new cap.
- **Guard:** `vision_cap = max(vision_cap, v_ego - X_kph_per_event) unless corroborated by map or 2 independent sightings >= 2 s apart; cap drops use the SLC ramp (<= 0.8 m/s2); reject vision values that differ from map limit by > 30 km/h without corroboration`
- **Consequence:** Phantom braking on false sign detections, a known trust-eroding hazard when a feature returns from 'dead' to 'live'.

### ADV-18 [medium]

- **Location:** FIX-PLAN P9 ('Planner-level assertion/test that v_cruise <= vCruise on every non-downhill path')
- **Trigger:** Implemented as a literal assert/raise in longitudinal_planner.py. T09 notes real states where v_cruise legitimately exceeds SET (post-gas settle up to 19 km/h, e2e/lead +4.7 km/h). The assert fires on the road and crashes plannerd (lose long control).
- **Guard:** `# Runtime: clamp + log, never raise: v_cruise = min(v_cruise, vCruise) if not downhill_surplus_active else bounded; log violation counter. Hard asserts only in unit/replay tests.`
- **Consequence:** A 'safety assertion' becomes a crash trigger on the control path, or silently tuned out when it fires in normal driving.

### ADV-19 [medium]

- **Location:** FIX-PLAN P9 T04 hardening ('skip unconfirmed creep/hold ... +1.2 m offset compensation, handoff hysteresis') vs no_fix_needed: T04
- **Trigger:** Plan declares T04 'NOT SUPPORTED, no remediation' yet P9 changes radar/stationary-object behavior. Every listed hardening makes the system LESS likely to brake for a stationary object, and a +1.2 m offset applied with the wrong sign shortens/lengthens dRel unsafely. Handoff hysteresis delays radar->vision lead transitions.
- **Guard:** `# Move all T04 items to log-only in this plan (cap state logging). Any behavior change needs its own spec, sign-checked offset test (dRel_comp <= dRel_raw), and a confirmed-brake replay that proves zero loss of true positives.`
- **Consequence:** Reduced response to a real stopped vehicle in exchange for removing mostly comfort-level phantom events (<0.2% of engaged time).

### ADV-20 [high] — **BLOCKING**

- **Location:** FIX-PLAN 'Gate: nothing below is road-validated until P1+P2 show 0 bus-off' vs default-on flags in P3 (Wk2StockSetSpeedSoT) and P5 (CemStopNoLeadDebounce)
- **Trigger:** The gate is a validation statement, not a release gate. P3/P5 default on, P6 presets selectable, P4/P8 additive; a single release can ship P3+P5+P6 with alpha long still storm-capable and before their own road tests (steps 2, 4, 5 come AFTER step 1). Ordering exists only in prose.
- **Guard:** `# One gating Param/CP capability: wk2_alpha_long_available = (das3_tx_mode != 'legacy') and watchdog_present; all P3-P8 behavior flags default OFF until their road-test step is recorded; CI check that default flag table == off for unvalidated patches`
- **Consequence:** Behavior-changing patches (set-speed SoT, braking debounce, shorter gaps) reach the car on an alpha-long path that can still lose the CAN bus at speed.

### ADV-21 [medium]

- **Location:** FIX-PLAN 'Review handoff' ('Do not start bmad-build before P1/P2 scope ... decided after bench evidence') and P2 'yield' outcome
- **Trigger:** (a) P1 (fail-safe containment) is independent of the gap_timed-vs-yield decision, yet the handoff blocks all building until bench evidence exists, leaving the fielded car on the hazard longer. (b) If bench outcome = yield, alpha long is effectively gone and P5/P6/P7 (and most of P3's engage-at-speed tests) have no target; the plan never states what survives.
- **Guard:** `# Split: build P1 + P2-yield first (no bench dependency, becomes the safe default); P3-P8 carry 'requires alpha long active' precondition and a stated disposition if P2=yield (shelve P5/P6/P7, keep P3/P4 only for pcmCruise path)`
- **Consequence:** Longer exposure window on the hazard, or wasted/incoherent builds of patches that cannot be validated if alpha long is yielded.


---

## Edge-case hunter (16)

### EDGE-01 [high]

- **Location:** FIX-PLAN P1 Change 1 (bus-off delta, TEC >= ~96, 'N cycles')
- **Trigger:** Counters reset on panda restart/reconnect/ignition (negative delta, or wrap), TEC transiently >= 96 during normal ECU wake, or thresholds left as 'small threshold / N cycles / ~96'. No baseline of healthy TEC distribution (window C, healthy A/B segments) is cited.
- **Guard:** `delta = cur - prev if cur >= prev else 0  # reset/wrap safe; trip = (tec>=96 for >=3 consecutive samples spanning >=300 ms) or err_passive_2x or busoff_delta>=1; thresholds table with units, derived from healthy-window p99.9`
- **Consequence:** Nuisance long disables (driver distrust, turn the feature off) or missed trips from negative/zero deltas after a counter reset.

### EDGE-02 [medium]

- **Location:** FIX-PLAN P1 Change 3 (optional_feedback 659 ms stall) and 'N cycles' debounce
- **Trigger:** card.py loop stalls (659 ms seen at 15:20:07) while the watchdog counts cycles. N 'cycles' equals N x stall duration of wall time exactly when the bus is most at risk.
- **Guard:** `use time.monotonic_ns() windows, not loop counts; if (now - last_pandaStates_ts) > 0.3 s: treat as unhealthy and yield`
- **Consequence:** Watchdog debounce stretches to seconds under load; trips late or not at all.

### EDGE-03 [medium]

- **Location:** FIX-PLAN P1 (dependency on pandaStates.canState0)
- **Trigger:** pandad crash, USB hiccup, or stale/absent pandaStates during the storm - the watchdog input itself disappears, so no trigger fires; or the Jeep layout reports counters on a different bus index than assumed.
- **Guard:** `if stale(pandaStates, 0.3 s) or canState0 missing: long_allowed = False; unit test with dropped pandaStates + correct-bus-index assertion on the WK2 harness config`
- **Consequence:** Safety logic silently fails open exactly during communication failures.

### EDGE-04 [medium]

- **Location:** FIX-PLAN P1 Change 2 ('never auto-re-engaging alpha long')
- **Trigger:** Watchdog trips; driver immediately re-engages manually while the root cause (legacy TX, physical fault) persists; plan only forbids AUTOMATIC re-engage. Repeated engage/trip cycles at speed.
- **Guard:** `latch wk2_long_locked = True on trip; clear only on ignition cycle or (healthy >= 60 s AND standstill AND explicit user re-enable); persistent 'Alpha long unavailable this drive' status`
- **Consequence:** Storm -> disengage -> re-engage loop; each cycle risks another total bus loss.

### EDGE-05 [medium]

- **Location:** FIX-PLAN P1 Change 1 ('stock ACC retains authority if armed')
- **Trigger:** SP was capped by SLC/limit/curve below the stock set (e.g. SP 60, stock set 100). On yield, stock ACC (armed) resumes toward its own higher set speed; the driver expected a 'disabled' state, not an acceleration back to 100 within stock limits.
- **Guard:** `on yield with stock_acc_active and sp_target < stock_set - 10 kph: alert text 'Stock ACC resumes to set speed <N>'; log; optional driver-visible cancel prompt`
- **Consequence:** Unexpected acceleration at handoff in zones where SP was holding a lower ceiling (stock max respected but driver surprised).

### EDGE-06 [high]

- **Location:** FIX-PLAN P2 Change ('send at most once per stock radar frame ... align to gap'; test 'blocked when stock frame stale')
- **Trigger:** Stock 0x1F4 absent/late (radar fault, window-B visual-only, bus load, first frames after engage, radar frame period drift): gap_timed has no phase reference. Options undefined: free-run (reintroduces collisions), stop (long silently dies), or burst to catch up.
- **Guard:** `if (now - last_stock_0x1F4_rx) > 2.5 * 20 ms: hold TX, raise 'radar frame missing' event, long inhibited; never free-run; unit tests for missing, late, and doubled stock frames`
- **Consequence:** Collisions resume under radar anomalies, or alpha long drops without explanation.

### EDGE-07 [high]

- **Location:** FIX-PLAN P2 Change (gap-timed TX) and Files (carcontroller.py, chrysler.h)
- **Trigger:** A 0x1F4 frame at 500 kbps occupies ~0.2-0.25 ms of a 20 ms period, while userspace sendcan -> pandad -> USB timing jitters at the ms level (and stalls up to hundreds of ms). Userspace can request 'send now', but cannot guarantee landing in the inter-frame gap; collision avoidance needs panda-side scheduling keyed to RX of the stock frame.
- **Guard:** `# Feasibility gate for bench: measure sendcan-to-wire jitter histogram (p99/p99.9) under load; if p99.9 jitter > gap budget, gap_timed requires firmware-side TX scheduling, otherwise choose yield. Record the number in the plan.`
- **Consequence:** 'gap_timed' appears collision-free in light bench tests and collides intermittently on the road (rare storms are what the data shows).

### EDGE-08 [high]

- **Location:** FIX-PLAN P3 Change 1 (mirror cruiseState.speed continuously)
- **Trigger:** DAS_4 frames stale/degraded (storm degrades neighbors to ~24%), cruiseState.speed reads 0 or a frozen value, or flips to 0 transiently when stock ACC state toggles. Mirror logic either keeps a stale higher set or collapses to 0/seed-from-speedometer.
- **Guard:** `if das4_stale(> 0.5 s): hold target = min(target, last_good_set); never raise; on stock_set -> 0 transition: keep prior set for <= 1 s then require explicit driver action to raise; test with DAS_4 dropout + glitch`
- **Consequence:** Target jumps up or to a bogus value during CAN trouble, in the exact scenario P1 is meant to protect.

### EDGE-09 [medium]

- **Location:** FIX-PLAN P3 Change 3 (live vEgoCluster/vEgo ratio at the planner boundary) and open item <20 km/h
- **Trigger:** Ratio computed at low speed/standstill (divide by ~0), during wheel slip/ABS/ESP, hard accel/brake, or tire diameter change; wheel spin raises vEgo and LOWERS the ratio (raises target). 0x340 low-speed behaviour is explicitly unverified.
- **Guard:** `update ratio only if vEgo > 8 m/s and |aEgo| < 0.5 and no ABS/ESP flag; low-pass 5-10 s; ratio_used = max(ratio_filtered, ratio_floor_1.0); freeze when cluster speed field == 0 or non-monotonic`
- **Consequence:** Transient upward target error equal to the ratio jitter; at standstill/launch, bogus ratios feed the planner.

### EDGE-10 [medium]

- **Location:** FIX-PLAN P3 Change 3 (0x340 byte 7 SPEED_DIGITAL 'kph'; DAS_4 set speed units)
- **Trigger:** Cluster set to mph (IsMetric toggled, imported car, rental/EU->US use) so DAS_4 set speed or 0x340 is in mph while code assumes kph; ratio then ~0.62/1.6, clamped or rejected, hitting the unsafe fallback path of ADV-08.
- **Guard:** `derive unit from CarParams/IsMetric + a sanity check: abs(cluster/vEgo_kph - 1.0..1.15) else flag invalid and use conservative path; test mph-cluster fixture`
- **Consequence:** Mis-scaled set speed in both directions; ~60% overshoot if set is read as kph while display is mph.

### EDGE-11 [low]

- **Location:** FIX-PLAN P3 test ('vCruiseCluster == cruiseState.speed after each Set+- burst')
- **Trigger:** Driver lowers set speed; DAS_4 reflects it 1-3 cycles later; SP keeps the old, higher target during the lag. Tests compare steady state only.
- **Guard:** `v_cruise = min(v_cruise_sp, stock_set_latest)  # every cycle, before mirror settles; test bounds the transient (<= 1 cycle above new set)`
- **Consequence:** Brief exceedance of the newly lowered stock set.

### EDGE-12 [low]

- **Location:** FIX-PLAN P6 profile grid (0-90 mph, 10 points) and persisted profile documents
- **Trigger:** EU speeds > 90 mph (145 km/h) or interpolation indexed by cluster speed instead of true speed; persisted documents from older versions with values outside new bounds or non-monotonic curves; 'selectable not forced overwrite' interacting with existing CustomPersonalities values.
- **Guard:** `t_follow = interp(min(v_true_mph, 90), grid, table); load-time validation: clamp to 0.5-3.0 s, enforce monotonic, reject doc otherwise (fall back to native); index on true speed only`
- **Consequence:** Out-of-range or non-monotonic gaps at autobahn speeds or after upgrade migration.

### EDGE-13 [low]

- **Location:** FIX-PLAN P8 item 4 ('reject impossible RU values (35/45/55)')
- **Trigger:** Whitelist is RU-specific; the car (EU CRD) may cross jurisdictions (EU/US signs, 35/45/55 legal elsewhere) or the map region is wrong. Over-rejection fails open (no vision cap, acceptable); under-rejection with a wrong region accepts FPs.
- **Guard:** `whitelist = LIMITS[region_from_map_or_gps]; unknown region => vision disabled (fail-open to map), never fail to 'accept all'`
- **Consequence:** Region-wrong whitelists either miss valid signs or admit FPs; low severity but undefined behavior.

### EDGE-14 [medium]

- **Location:** FIX-PLAN P1-P8 flags and P10 X4 ('VASM default-off yet running')
- **Trigger:** The plan itself records a default-off feature running on device, i.e. param default plumbing is unreliable. New flags (Wk2CanHealthWatchdog, Wk2Das3TxMode, Wk2StockSetSpeedSoT, ...) may be unregistered, read as missing, or raise on read in card.py, crashing the car process.
- **Guard:** `params.get_bool(key, default=SAFE_DEFAULT) wrapped in try/except -> SAFE_DEFAULT (per-flag safe value defined in the plan); startup self-test logs resolved flag table; unit test with missing/garbage values`
- **Consequence:** Flags resolve to unintended values, or a Param read exception takes down card.py (loss of vehicle control path).

### EDGE-15 [low]

- **Location:** FIX-PLAN P4 and P8 (both edit cereal custom.capnp)
- **Trigger:** Two patches add fields to the same struct; ordinals collide on merge, a non-additive change breaks replay of the very rlogs used as evidence, or a partially updated device runs mismatched UI/services after rollback.
- **Guard:** `reserve ordinals up front; additive-only; CI replay of 2026-12-13 rlogs; rollback test with old reader reading new messages`
- **Consequence:** Broken log replay (verification evidence lost) or schema mismatch crashing consumers.

### EDGE-16 [medium]

- **Location:** FIX-PLAN P7 ('torque-map breakpoints extended past 17 m/s')
- **Trigger:** No measured data above 61 km/h for the map; extension is extrapolation. At highway speed an over-optimistic torque point yields more accel than commanded; panda envelope bounds magnitude but not tracking.
- **Guard:** `# torque-map points above 17 m/s only from measured traces; clamp output a <= a_cmd*(1+0.1) + safety envelope; test: commanded vs realized accel never exceeds +0.2 m/s2 at 70-130 km/h in logged data`
- **Consequence:** Overshoot above stock set on highway where there is least margin and no evidence.


---

## Verification gap (14)

### VG-01 [high] — **BLOCKING**

- **Location:** FIX-PLAN Validation road-test step 1 (20+ min, <40 km/h; 'Gate: 0 bus-off per drive')
- **Trigger:** Baseline: 5 total-loss events in ~1.6 h of alpha long (~1 per 19 min) at 6-21 m/s (22-76 km/h). A 20 min session below 40 km/h has ~35% chance of zero events even if the bug is untouched, and does not cover the speed range of the failures.
- **Guard:** `gate = >= 3 h cumulative (or >= 60 min per mode with P(no event | old rate) < 5%), spanning 20-80 km/h and urban/suburban load, 0 busOff and max TEC < 96 on every segment; pre-register stop rule`
- **Consequence:** False confidence: P1/P2 declared 'passed' by luck, unlocking road validation of everything below on an unfixed bus.

### VG-02 [medium]

- **Location:** FIX-PLAN P2 root-cause claim (overlap-matrix C1 shared cause; evidence: windows A/B vs C)
- **Trigger:** Causal claim rests on correlation between modes (alpha long on vs window C stock ACC) over few sessions. A physical-layer factor (harness tap, termination, connector, radar tap loading), which the 'Likely Faulty Cable' alert hints at, could co-contribute and survive a TX-only fix.
- **Guard:** `bench/vehicle checklist: scope bus-0 differential at idle & storm; termination 60 ohm check; reproduce storm in legacy mode on the bench, 0 in yield mode on the same harness; record DTCs after next storm (listed 'evidence needed') as an entry criterion`
- **Consequence:** Fix passes the bench and still fails on the car, or masks a hardware fault under a software explanation.

### VG-03 [high]

- **Location:** FIX-PLAN P1 Tests (synthetic pandaStates sequences)
- **Trigger:** Only synthetic traces are specified; real rlog pandaStates from the 5 events and from healthy A/B/C segments exist but are not used. No negative control, no measurement of false-positive rate, no time-to-trip.
- **Guard:** `replay_test: for each of the 5 real events assert trip_time < t_busoff; for N healthy hours assert 0 trips; report TEC/err p99.9 table; include the lateral-preserved and no-reengage assertions on real traces`
- **Consequence:** Thresholds validated only against the author's model of the failure; unknown nuisance-trip or late-trip behavior.

### VG-04 [high]

- **Location:** FIX-PLAN P2 Tests / Validation bench step 2
- **Trigger:** Safety unit tests (test_chrysler_long.py) model hook logic, not bus arbitration; the 'scope or panda loopback' bench step has no duration, load, stock-radar emulation fidelity, or numeric pass/fail beyond 'reproduce then 0'.
- **Guard:** `bench protocol: radar emulator @50 Hz with jitter model, >= 60 min per mode, bus-load sweep, pass = 0 busOff & max TEC < 64 (margin) & 0 duplicate/overlap frames in capture; report attached to the commit that flips the default`
- **Consequence:** Unit tests pass while real timing collides; flipping default on weak evidence.

### VG-05 [high]

- **Location:** FIX-PLAN Constraint 7 and Validation bench step 1 (msgq _ipc.so not valid Mach-O; 'report not-run')
- **Trigger:** The primary safety/planner suites cannot import on the analysis Mac. Constraint allows 'state not-run explicitly' and still proceeds, so P1-P3 could be built and handed off with their key tests never executed.
- **Guard:** `merge rule: P1/P2/P3/P5 require a green run on a host where msgq imports (CI/Linux/device sim); not-run is a BLOCKER for those patches, only acceptable for P8/P9/P10`
- **Consequence:** Safety-critical patches land with zero executed test evidence.

### VG-06 [medium]

- **Location:** FIX-PLAN Validation road-test step 1 ('fault-injection (lower thresholds) ... driver takeover with stock ACC not set')
- **Trigger:** Fault injection executed on a public road with traffic, at speed, with stock ACC unset and a deliberately degraded safety net; no protocol, speed ceiling, safety driver rules, or abort criteria.
- **Guard:** `run injection on bench/closed course or at <= 20 km/h empty road with a second person; abort on any unexpected lateral loss; injection hooks compiled only in BENCH build`
- **Consequence:** Test itself creates an uncontrolled loss-of-assist event on public roads.

### VG-07 [high]

- **Location:** FIX-PLAN P3 Tests
- **Trigger:** Listed tests cover happy-path replay and ratio parsing. Missing: retained-set engage (ADV-09), ratio fallback/clamp injection (ADV-08), mixed-domain min (ADV-10), DAS_4 dropout (EDGE-08), mph cluster (EDGE-10), re-run of T09 SLC refutation with populated vEgoCluster, and byte-identical output for other brands (ADV-11).
- **Guard:** `add property test: for any (set, ratio, limit, offset) in valid ranges => dash_target <= stock_set_dash; add golden test for non-chrysler cars; add T09 regression after P3`
- **Consequence:** Stock-max invariant untested exactly where P3 changes units.

### VG-08 [medium]

- **Location:** FIX-PLAN P4 Tests ('assert no change to pcmDisable generation')
- **Trigger:** The test freezes current semantics without verifying they are safe: no test that brake, stalk CANCEL, or gas override disengage/limit SP long on WK2 alpha long; no test for the banner debounce vs the 60-82% steady state; evidence item 'exact cluster text on stock drops' unresolved.
- **Guard:** `tests: brakePressed => disable; CANCEL button => disable or explicit documented exception; gas override => v_target <= set; banner states table (muted/active/drop-event) with debounce values`
- **Consequence:** Mode-confusion hazard remains unmeasured while declared 'visibility only'.

### VG-09 [medium]

- **Location:** FIX-PLAN P5 Tests (4 replay segments; 5/5 events)
- **Trigger:** Replaying the planner with recorded states is open-loop: it cannot show the real response to the changed output; evidence is 5 events from one drive set; planner path for predicted_speed activation is explicitly 'verify offline' (open); negative tests only cover lead and shouldStop.
- **Guard:** `answer the activation question before coding (document condition in the spec); add negatives (ceiling reduction, stop-sign/red-light, stationary cap, curve); validate on held-out segments not used for tuning`
- **Consequence:** Overfit patch with unknown side effects shipped default-on (ADV-20).

### VG-10 [high]

- **Location:** FIX-PLAN Validation road-test step 5 (P6 pass criteria)
- **Trigger:** Criteria are median/p75 gap and lag only. No tail metric (p5/min THW, min TTC), no lead hard-brake or cut-in scenario, highway has zero prior evidence, and no offline minimum-gap calculation using the measured 2.4 s lag and actual decel limits.
- **Guard:** `add: p5(dRel/v) >= 0.8 s (Traffic exempt per ADV-15), min TTC >= 2.5 s in logged cut-ins, scripted lead-brake test on closed course at 60 and 100 km/h with chase vehicle, offline min-gap calc table in the spec`
- **Consequence:** Presets pass 'median looks like stock' and still fail in the rare lead-braking event that matters.

### VG-11 [medium]

- **Location:** FIX-PLAN all 'Rollback/flag' sections
- **Trigger:** Rollbacks are declared but never exercised. No test that every flag OFF reproduces baseline (TX bytes/planner outputs), no flag-combination matrix (e.g. P3 on + P1 off), no procedure for panda firmware revert (Params cannot revert firmware safety; re-flash at boot, offroad only), no device-branch rollback steps.
- **Guard:** `golden test: all new flags OFF => identical sendcan stream and planner outputs vs baseline on recorded segments; documented firmware-revert procedure; pairwise flag-matrix smoke run`
- **Consequence:** Rollback is discovered to be broken only when it is needed.

### VG-12 [medium]

- **Location:** FIX-PLAN P8 (vision health logging, extra capnp fields) and P10 X4 (compute contention, VASM latency 523 ms)
- **Trigger:** Device is already compute-starved (vision 1.17 s/forward, VASM TTL exceeded, card.py 659 ms stall). New logging and the recovered device producer add load; no metric proves control-path timing is unaffected.
- **Guard:** `acceptance: no change in card/plannerd/controlsd cycle p99, modeld frameDropPerc, CPU temp before/after logging; logging runs off the control loop (non-blocking, rate limited)`
- **Consequence:** Observability patch degrades control-loop timing on the very platform with known stalls.

### VG-13 [low]

- **Location:** FIX-PLAN vs synthesis/overlap-matrix.md (patch numbering and priorities)
- **Trigger:** Matrix labels C1=P0, C2(set speed)=P1, C3=P2, C4(follow)=P4, C5=P5/P6, C6=P7, C7=P8, C8=P9; FIX-PLAN labels CAN=P1, set speed=P3, follow=P6, accel=P7, vision=P8, hardening=P9, housekeeping=P10. A reader/agent following the matrix would implement set-speed sync as 'P1' ahead of the CAN fix.
- **Guard:** `add a mapping table (matrix cluster -> FIX-PLAN patch) at the top of FIX-PLAN; tag matrix priorities as superseded; use FIX-PLAN IDs in findings and commits`
- **Consequence:** Ordering inversion (set-speed or follow work before CAN fix) through documentation drift.

### VG-14 [low]

- **Location:** FIX-PLAN 'Evidence still needed from Alexey' (DTCs after next storm, cluster text, device branch local/wk2-smoke-71-2026-12-09)
- **Trigger:** Items that feed P1/P2 acceptance (DTCs, which gap setting) and P4/P6 decisions are listed as open but have no owner, no decision deadline, and are not tied to entry criteria of specific patches.
- **Guard:** `table: evidence item -> patch it blocks -> default decision if never obtained (default = safest option)`
- **Consequence:** Decisions made on missing evidence by default, or silent drift of the safe default.


---

## Not tested / limits of this review

- Doc-only review: no code, logs, or rlogs were opened; claims about panda/openpilot internals (pandaStates rate ~10 Hz, softDisable semantics, userspace TX jitter, speedometer never under-reading) are from general knowledge and flagged 'verify' where load-bearing.
- No tests were run.
