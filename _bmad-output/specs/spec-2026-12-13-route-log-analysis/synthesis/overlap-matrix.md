# Overlap matrix — 2026-12-13 route-log analysis (Phase 2)

Inputs: `topics/T01…T11/findings.md`, `research/follow-gap-baselines.md`. Windows: A = alpha long + radar, B = visual-only (alpha long still on), C = alpha long off (stock ACC).
Priorities: safety → performance/accuracy → comfort (safety-neutral only). Stock ACC set speed (`vCruiseCluster`) and speedometer are SoT.

## 1. Claim verdicts (read this first)

| Topic | Claim | Verdict | Remediation stance |
|---|---|---|---|
| T01 | Set± desyncs from stock ACC set | **Confirmed** (A/B; none in C) | Fix: adopt stock set as SoT |
| T02 | Stock ACC "cancelled", SP keeps control | **Confirmed by design**; cause of stock drops unproven, likely downstream of T03/T11 | Visibility first; re-measure after CAN fix |
| T03 | Errors disabled lateral/lane; nav toggle reset it | Cause is **CAN bus-0 storm from our DAS_3 TX**. **Nav-toggle claim not supported** (reset = onroad cycle, likely `OpenpilotEnabledToggle` off/on; `navd` never ran) | Highest-safety fix |
| T04 | Phantom radar slowdowns | **NOT SUPPORTED.** No radar-only lead path; A vs B decel/km indistinguishable. Stationary cap binds 0.17% of engaged time | **No fix required.** Minor optional hardening only (cap debounce, beyond-lead skip, handoff hysteresis) |
| T05 | Gap ~2× too large, slow response | Confirmed (≈1.8× stock at 30–60 km/h, 2.4 s vs 1.3 s lag); highway unmeasured | Fold into follow policy |
| T06 | Personality ratios | Direction right, magnitudes wrong (200% Relaxed too long; Traffic −20% accel wrong sign) | Fold into follow policy |
| T07 | Speed-dependent gap in car lengths | Shape right, unit wrong (car lengths → 0.32–0.54 s, unsafe) | Fold into follow policy |
| T08 | Rubberbanding at max speed, no lead | Confirmed, small. Brake half = `cem_stop` flips with no lead; accel half = open-loop WK2 torque map. **Incline not necessary** | Two small fixes, ordered after safety |
| T09 | SLC +10 applied to ACC set | **REFUTED.** Offset applies to the sign limit only; `min(SET, limit+offset)`. No settled overspeed > 5 km/h | **No fix for the false claim.** Optional UX/logging + planner-level regression test only |
| T10 | Vision sign detection may not work | **Confirmed dead on device** (0 valid / 22,233 obs); device code (`ru_smoke.py`, commit `3594ac673`) not in workspace | Cannot patch blind; recover code, add observability, keep map as source |
| T11 | Other issues | X1 = T03 cause (critical); X2 recovery; X3–X6 low/medium | Merge X1/X2 into T03 cluster; rest housekeeping |

## 2. Cluster table

| # | Cluster | Topics | Shared cause | Shared modules | Merge opportunity | Priority |
|---|---|---|---|---|---|---|
| **C1** | **DAS_3 dual TX / CAN bus-off (highest safety)** | **T03 + T11 (MUST merge)** (+ likely T02 drops, and T01 button/ACC flaps) | Alpha long transmits 0x1F4 at ~100/s on bus 0 while the stock radar still sends 0x1F4 at ~50/s (radar cannot be blocked). Same ID, different payload → bit errors → TEC 128 → error-passive → bus-off → total CAN loss (5 events, ~11 min dead bus, ~26k bus-offs). Window C: 0 | `opendbc_repo/opendbc/car/chrysler/{carcontroller.py (update_jeep_wk2_2019_long), chryslercan.py (create_das_3_long_command)}`, `opendbc_repo/opendbc/safety/modes/chrysler.h`, `selfdrive/car/card.py`, `selfdrive/selfdrived/events.py`, panda CAN health in `pandaStates.canState0` | One CAP: containment watchdog (fail-safe) + TX discipline (root cause) + alert text ("Likely Faulty Cable" is wrong) + bus-off recovery | **P0** |
| **C2** | Cruise set-speed sync | **T01** (+ T09 as non-issue consumer) | SP `v_cruise_kph` is an independent software state on WK2 alpha long (`pcmCruise=False`); stock `DAS_4.ACC_SET_SPEED_KPH` parsed but never adopted; engage seeds from wheel-speed `vEgo`; stock set is in speedometer units (≈ +8.7% vs wheel speed); `vEgoCluster` never populated from 0x340 | `selfdrive/car/cruise.py` (L96-138, 205, 248, 318, 328), `selfdrive/car/card.py` (`slc_match_on_engage`), `opendbc_repo/opendbc/car/chrysler/carstate.py` (DAS_4, 0x340 `SPEED_DIGITAL`), `opendbc/car/interfaces.py` (vEgoCluster copy), `starpilot/longitudinal/cruise_intervals.py` | Single CAP: stock-set adoption + speedometer population + unit bridge | **P1** |
| **C3** | Engagement UX / policy | **T02** (+ T03 passive-toggle note; T01 button semantics) | Alpha long deliberately decoupled from stock `ACC_ACTIVE`; `cruiseState.enabled` forced False; `car_events.pcm_enable = CP.pcmCruise` so no `pcmDisable`. 60% (A) / 82% (B) of long-active time has stock ACC "not set". Stock drops (38) only while OP long active → hypothesis: DAS_3 override side effect (C1) | `chrysler/carstate.py` L98-121, `selfdrive/car/car_events.py`, `chrysler.h`, `selfdrive/controls/controlsd.py` HUD, Galaxy/UI status | Visibility only now; policy (a)/(b) decided **after** C1 is fixed and drop rate re-measured | **P2** |
| **C4** | Follow policy | **T05 + T06 + T07** (research baselines) | Device runs native flat T_FOLLOW (Relaxed 1.75) + 6 m `STOP_DISTANCE` (0.3–0.9 s at urban speed) + unexplained +5 m (soft distance cost / lead path) + 2.4 s end-to-end lag; presets `close/medium/far` *narrow* with speed; `eco` decel profile leaks 0.6 m/s² into Aggressive/Standard/Traffic and makes Relaxed brake harder than Aggressive | `starpilot/longitudinal/{profile_document.py, profile_runtime.py, profile_preferences.py, follow_distance.py, follow_jerk.py, lead_approach.py}`, `selfdrive/controls/lib/{long_mpc.py, longitudinal_planner.py}` | One data-first "follow policy pack" (profile document + decel profile + presets); MPC residual investigation as a gated follow-up. T06 owns level offsets, T07 owns curve shape, T05 owns overshoot | **P4** |
| **C5** | CEM + WK2 open-loop | **T08** | (a) CEM flips `experimentalMode` on `cem_stop` with no lead → cruise-accel input switches basis → −0.5 m/s² step; (b) WK2 accel→torque map is open-loop (kp/ki = 0, flat above 61 km/h, no grade term) → car 2–4 km/h under set while commanded +0.7…+0.98; uphill −0.3 m/s² | `starpilot/conditional_mode/{policy.py,consumer.py}`, `selfdrive/controls/lib/longitudinal_planner.py` L559-568, L658-677 (`get_cruise_accel`, predicted_speed), `opendbc/car/chrysler/{carcontroller.py, values.py L129-131}`, `selfdrive/controls/lib/longcontrol.py` | Two patches (distinct modules), one CAP family; both keep stock max inviolate | **P5 / P6** |
| **C6** | Vision SLC dead | **T10** (+ T09 context, T11-X4 VASM same compute contention) | Device vision source emits 0 valid reads; ~1.17 s/forward → one sample per ~3.8 s (50–95 m of road); producer absent ~760 s; device code not in workspace. Offline US model: 21% FP on non-signs, impossible values (35/45/55) | `openpilot/starpilot/speed_limits/vision/{producer.py, observation.py, model.py, traffic_signs.py}`, `speed_limits/vision_gate.py`, `feature_runtime.py` | Observability + source recovery; never promote vision without confirmation gates. Map stays source | **P7** |
| **C7** | Refuted / not-supported (no fix) | **T09, T04** | T09: offset is on the sign, ceiling logic is strictly `min`. T04: radar cannot create leads (`lead_prob > 0.5` gate) | `cruise_ceiling.py`, `composition.py`, `radar.py`, `stationary_object.py` | Tests + logging only | **P8 (optional)** |
| **C8** | Housekeeping | **T11 X3–X6** | GPS almanac NACK, VASM TTL 500 ms vs 523 ms latency, FLM `omitted_control_metadata`, UI FPS, ERROR-level boot noise, uploader | `pigeond`, `starpilot/spot_monitor/runtime.py`, `steerlearnerd`, uploader | Separate tickets; not blocking | **P9 (optional)** |

### Claim-level notes (explicit)

- **T09 claim REFUTED.** Do **not** change SLC offset logic, ceiling selection, or `composition.py`. Optional only: log `last_cruise_ceiling_status` and the final `v_cruise` per frame; add a planner-level assertion `v_cruise <= vCruise` for all non-downhill paths. Post-gas-release settle (up to 19 km/h over SET for ~10 s) and the single e2e/lead +4.7 km/h case are *separate policy/observation items*, not offset leakage.
- **T04 claim NOT SUPPORTED.** No phantom-lead remediation. Optional hardening (low): debounce stationary-cap sign chatter (|cap| < 1e-3 → 0), skip unconfirmed creep/hold when the object is beyond a nearer vision lead (20/24 episodes), hysteresis in `Wk2LeadPolicy` radar↔vision handoff. Decel/km is the same in A and B; Stock ACC decel rate = A's.
- **T03 + T11 MUST merge.** T11-X1/X2 are the same CAN storm as T03 §3.2–3.3; one fix plan, one test set, one road-test gate.
- **T03 nav-toggle sub-claim**: not supported — treat the "reset" as the onroad cycle; do not touch `NavigationEnabled`.

## 3. Cross-topic dependencies

```
C1 (CAN storm) ──► may explain C3 stock-ACC drops (re-measure after C1)
C1 ──► gate for ALL on-car validation of C2, C5b (alpha long unusable at speed until safe)
C2 (SoT sync) ──► C6 (SLC adopt-on-engage must be a ceiling only, never a set-speed writer)
C4 (follow pack) ◄── C5a (Aggressive jerk 0.5 invites rubberbanding; validate together)
C4 ◄── standstill dRel 2.3–3.4 m < STOP_DISTANCE 6 m (T04/T05/T07 open; do NOT tune, log first)
```

## 4. Rejected remediations (fight stock ACC SoT or speedometer SoT, or unsafe)

| Rejected | From | Why |
|---|---|---|
| Local re-synthesis of Set±/hold steps independent of stock | T01 (status quo) | It *is* the bug; SP must mirror stock (tap 1, hold 5-snap/10) |
| Letting SLC adopt-on-engage, `InitialCruiseSpeedKph`, or last-SP value define the cruise set | T01 | Stock set is SoT; SLC may only lower the effective ceiling |
| Seeding engage from **wheel-speed** `vEgo` | T01 | Not speedometer; fall back to speedometer (`vEgoCluster`) only when stock set = 0 |
| Any SLC offset change / "clamp offset to SET" rework | T09 | Claim refuted; code already strictly `min` |
| Raising `v_cruise` above stock set for any reason except downhill-coast surplus | T08/T09 | Inviolate max |
| Pitch/torque feed-forward or integrator that can push speed above set | T08 | Must cap at set; gate with `v < v_cruise` and existing accel limits |
| Panda rule `controls_allowed=false` on every stock `ACC_ACTIVE` 1→0 (T02 option a) **now** | T02 | Would make alpha long a ~1 min/engage feature (38 drops); decide only after C1 re-measure |
| Car-length control units, 0.5/1/2/3 car-length targets | T07 | 0.32–0.54 s time gap vs ISO 15622 ≥ 0.8 s; UI display unit only |
| Lowering `STOP_DISTANCE` (6 m) toward 0.5 length | T07 | Standstill 2.3 m readings look like radar artifact; no data support |
| Relaxed = 200% of Aggressive (≈2.5–3.1 s) | T06 | Above ISO 1.5–2.2 s, cut-in prone, longer than the gap already complained about |
| Traffic accel −20% | T06 | Wrong sign for stop-and-go; native `TRAFFIC_ALL` already weakest |
| Phantom-radar rework / removal of `Wk2LeadPolicy` | T04 | Not supported by data |
| Promoting the offline US MUTCD model to an accepted source | T10 | 21% FP, impossible values; would violate "never above SET" spirit via bad low caps |
| Treating `vCruiseCluster` as GPS-derived or using GPS for current speed | T01 | Speedometer SoT; GPS secondary |
| Fixing `OpenpilotEnabledToggle`/nav toggle behaviour as the "reset" | T03 | Not the cause; only add a persistent passive indicator |

## 5. Persona collision notes

**Safety.** Five total CAN losses at 6–21 m/s in ~1.6 h of alpha-long is the only thing in the dataset that can hurt someone: all lateral/long/stock-LKAS inputs vanish, the cluster says "faulty cable", and recovery needs a manual toggle. Everything else is comfort or expectation mismatch. Stance: C1 ships first and fails safe (drop long, keep stock ACC authority, specific alert); nothing else validates on-car until C1 shows 0 bus-off per drive. C2 is next because the HUD cruise value can differ from the dash by up to 45 km/h.

**Longitudinal MPC.** Wants to fix the +5 m residual and 1.2 s planner lag, but acados is not installed in the analysis venv, so the soft-cost hypothesis is unreplayed. Opposes lowering `A_CHANGE_COST`/`J_EGO_COST` blind and opposes Aggressive jerk 0.5→75 without T08 validation. Stance: ship the profile-document pack (data-only, reversible), do MPC replay as a follow-up, and keep the 6 m stop term. Agrees CEM must not change the cruise-accel *basis* mid-flight; disagrees with suppressing real stop evidence, so the debounce must only act when no lead, no `shouldStop`, and no model stop commit.

**WK2 Car Interface.** Alpha long on WK2 is `pcmCruise=False` with panda gating on SET±/RES and ACC_AVAILABLE; stock ACC_ACTIVE is intentionally ignored. The radar cannot be blocked, so "never transmit 0x1F4" is not an option if SP is to command accel; viable options are send only into the inter-frame gap / never duplicate, or yield. Stance: keep WK2 logic inside `opendbc/car/chrysler/` and `modes/chrysler.h` (no WK2 special cases in `cruise.py`; add a brand hook or capability flag), add a flag/param to fall back to stock ACC (window C behaviour) as the escape hatch, and require panda safety tests for any TX-rule change. Mirror stock set speed through `cruiseState.speed` and populate `vEgoCluster` from 0x340 byte 7 inside `carstate.py`.

**SLC / Vision.** T09 is refuted: the planner has a single `min` path and the offset lives on the sign; touching it risks a regression for no gain. T10 is a real outage but unpatchable from this workspace because the running `ru_smoke.py` is on an unmerged device branch; replaying the workspace model at the device's 3.8 s cadence yields 2 changes (1 FP). Stance: no SLC logic change; add ceiling-decision logging; recover the device branch before any vision work; map remains accepted source; any vision value may only lower the cap and only after confirmation.

**Lateral Faults.** No EPS/LKAS/ESP fault ever reached `carState`; "lateral disabled" is 72% `minSteerSpeed` (63 km/h) and 15% steer override, plus the CAN storm degrading 0x102/0x220 to 24% and mirroring that to the stock camera. The nav toggle is innocent; the onroad cycle fixed it. Stance: no FLM/lateral-learning change (SPEC non-goal), no lateral gain changes; C1 is the lateral fix. Add a persistent indicator when `OpenpilotEnabledToggle` is off (3 h 19 min dashcam mode went unnoticed) and a "Steer assist unavailable below 63 km/h" hint is already present.

**Where they collided and how it resolved**
- Safety vs MPC: should Aggressive jerk drop to 75% now? → defer jerk values (low confidence) to C4 stage 2 after T08 validation.
- WK2 vs Safety: yield-to-stock vs keep controlling → watchdog yields; stock ACC is "not set" 60% of the time, so the fallback must raise a driver-visible alert, not silently disengage.
- SLC vs WK2 (C2): who owns the cruise number on engage → stock `DAS_4` owns it; SLC only caps.
- T06 vs T07 gap tables: T06 flat Aggressive 1.05 s vs T07 rising 0.85→1.40 s → use T07 shape for Aggressive, T06 offset logic with ISO bounds (Standard ≈ +0.20, Relaxed ≈ +0.40 s clamped ≤ 1.75 s), Traffic ≥ 0.65 s and never above Aggressive.
