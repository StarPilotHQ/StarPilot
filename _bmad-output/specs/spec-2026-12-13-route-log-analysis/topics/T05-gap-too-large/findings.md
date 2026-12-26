# T05 — Following gap too large / lead response too slow

Analyst: T05 only. No code edits, no Param writes. Scope: measure caution, gap and response. Personality ratios (T06) and the speed curve (T07) are not redesigned here.

## 1. Claim under test

> StarPilot navigation is much too cautious: lead gap ~2x necessary; accel after a lead speed change is too relaxed or delayed; the gap stays large at highway and city speeds, causing cut-ins.

Verdict in one line: **gap claim CONFIRMED (about 1.8x stock ACC at 30–60 km/h, about 1.3–1.5x the upstream Standard/Aggressive nominal). The response delay is CONFIRMED (about 2.4 s vs 1.3 s for stock). The highway part could NOT be tested because the data has no steady following above about 90 km/h. The cut-in link is plausible but statistically unproven.**

## 2. Data and method

- Source: all 308 segments in `realdata/` (rlog), 4.9 h of data. Extracted at 20 Hz (radarState clock) with pycapnp against `openpilot/cereal/log.capnp`.
  - Window A (alpha long + radar): 3.9 h. Window B (vision only): 0.54 h. Window C (alpha long off, stock ACC): 0.46 h.
- Speed = `carState.vEgoCluster` (median ratio to `vEgo` = 1.00). Time gap = `dRel / vEgoCluster`.
- The lead is the one that matches `longitudinalPlan.source` (lead0 → `leadOne`, lead1 → `leadTwo`).
- Filters for the engaged long-active state:
  - `enabled` and `carControl.longActive`
  - no experimental mode
  - no gas or brake pressed
  - `|yRel| < 1.8`
  - ego speed ≥ 2 m/s
- "Steady following" = 2 s window with `|vRel| < 1.5 m/s` and `|aEgo| < 0.8 m/s²`. This filter is the same for A, B and C.
- Personality actually logged (`selfdriveState.personality`):
  - Window A engaged: Relaxed(2) 103,539 rows (86 %), Aggressive(0) 6,793 rows (5.7 %), Standard(1) 603 rows (0.5 %).
  - So Alexey switched personality during the day. Aggressive appears early (routes 2b, 2c, 2d seg 22–23, 39, 48–49).
  - Windows B and C are Relaxed only.
- Params snapshot: `LongitudinalPersonality=2`, `LongitudinalPersonalityProfiles.enabled=false`. All profiles are `dom_default`, so no custom follow curve is applied.
- Reproduction scripts: `evidence/` (`extract.py` → `build.py` → `final_table.py`, `an9.py`, `an11–14.py`). Intermediate arrays were written to `/tmp/t05` and are not committed.

### Reference values

| Reference | Value |
|---|---|
| Upstream `get_T_FOLLOW` Aggressive / Standard / Relaxed | 1.25 / 1.45 / 1.75 s |
| `STOP_DISTANCE` | 6.0 m |
| `COMFORT_BRAKE` | 2.5 m/s² |
| Equal-speed steady-state desired gap | `dRel = T·v + 6 m` (the lead stopping-equivalent term cancels) |
| Nominal time gap | `T + 6/v` |

## 3. Evidence — how large is the steady-state gap?

### 3a. Relaxed (personality 2, T = 1.75 s) vs stock ACC on the same car and day

Window A with radar and Relaxed (28 min steady) against window C with stock ACC and a vision lead (7.5 min steady). The stock ACC gap-button setting is unknown (no `gapAdjustCruise` events in C), so it is a same-car reference, not a spec.

| km/h | A Relaxed time gap p25 / **med** / p75 (s) | A dRel med (m) | C stock time gap med (s) | C dRel med (m) | A ÷ C (time gap) |
|---|---|---|---|---|---|
| 15–30 | 2.41 / **2.81** / 3.32 (106 s) | 17.6 | 2.07 (67 s) | 12.8 | 1.36 |
| 30–45 | 2.48 / **2.79** / 3.01 (303 s) | 30.6 | 1.49 (168 s) | 16.4 | 1.87 |
| 45–60 | 2.21 / **2.49** / 2.78 (737 s) | 35.8 | 1.40 (161 s) | 20.2 | 1.78 |
| 60–80 | 2.15 / **2.38** / 2.68 (495 s) | 43.1 | 2.03 (22 s, low N) | 35.2 | 1.17 (low N) |
| 80–120 | 1.93 (7 s, ignore) | 42.9 | 1.20 (20 s) | 29.4 | n/a |

- Pooled 20–100 km/h: Relaxed median **2.51 s** (p90 3.13 s); stock ACC median **1.46 s**.
- Relaxed time gap is above 2.0 s for 92 % of steady following time and above 2.5 s for 51 %. It is below 1.5 s for 0.3 %.
- Vision-only window B (Relaxed, 45–80 km/h) gives 2.27–2.33 s, the same as radar window A. So the gap size is not a radar artifact.

### 3b. Versus the commanded `T_FOLLOW`

Decomposition of the measured time gap at the median speed of each bin (Relaxed):

| km/h (median v) | measured tg | T = 1.75 | 6 m stop term (6/v) | residual |
|---|---|---|---|---|
| 23 (6.4 m/s) | 2.81 | 1.75 | 0.94 | +0.12 s (≈ +0.8 m) |
| 41 (11.4 m/s) | 2.79 | 1.75 | 0.53 | +0.51 s (≈ +5.8 m) |
| 52 (14.4 m/s) | 2.49 | 1.75 | 0.42 | +0.32 s (≈ +4.6 m) |
| 65 (18.1 m/s) | 2.38 | 1.75 | 0.33 | +0.30 s (≈ +5.4 m) |

- The car sits **about 5 m behind even the commanded Relaxed target at 40–65 km/h**. The median `(dRel − 6)/v` is 2.04–2.26 s against the 1.75 s command.
- The extra 5 m is not explained by the personality value. The Aggressive samples show the same offset: effective T = 1.44–1.65 s against a 1.25 s command (136 s of steady data, mostly 15–45 km/h).
- Overall excess `dRel − (1.75·v + 6)` for Relaxed lead-following (v ≥ 5 m/s, not at the cruise ceiling, 2,521 s):

| Percentile | 10 % | 25 % | 50 % | 75 % | 90 % |
|---|---|---|---|---|---|
| Excess (m) | −2.8 | +0.6 | **+5.2** | +9.3 | +15.3 |

- Excess of +5 to +20 m is held without closing. Median closing speed is 0.0 m/s in the 5–10 m and 10–20 m bins. Ego accelerates gently (mean `aTarget` +0.14 to +0.27 m/s²) only to match a moving lead.

### 3c. Versus upstream nominal gaps (distance at the measured speed)

At 52 km/h: Relaxed measured dRel 35.8 m. Nominal Standard (1.45 s) = 26.8 m, nominal Aggressive (1.25 s) = 24.0 m.

| km/h | measured ÷ Aggressive nominal (distance) |
|---|---|
| 41 | 1.52 |
| 52 | 1.49 |
| 65 | 1.50 |

- Time gap at 52 km/h is 2.49 s against 1.87 s (Standard) and 1.67 s (Aggressive).
- So the "about 2x" claim holds against stock ACC (1.8x) but is about 1.3x against upstream Standard and about 1.5x against upstream Aggressive. The user-chosen Relaxed personality accounts for the 1.75 s part.

### 3d. Standstill and crawl

- Six standstill episodes (≥ 3 s, behind a stopped lead, radar-matched): median dRel per episode **2.3–3.4 m** (median 2.6 m). This is below `STOP_DISTANCE` = 6 m.
- Episode `00000038--26` is typical: the car decelerated from 30 km/h with `aTarget` −2.0 m/s², stopped at 3.2 m, and then the track read 2.31 m for the next 50 s.
- So at standstill the car is not conservative. Either the radar `dRel` reference differs from the planner `x_lead` by ≥ 3 m, or the stop overshoots the MPC goal. This is unresolved; see section 8.
- The Relaxed crawl bin (2–15 km/h) reads 2.77 s / 8.8 m, which is dominated by the 6 m term.

### 3e. Highway

- Engaged lead-controlled time by speed in window A: 80–100 km/h only 46 s; 100+ km/h 0 s. Ego was mostly at 45–80 km/h.
- **No evidence can be extracted for highway speeds.** Only a formula projection applies: Relaxed nominal at 33 m/s (120 km/h) = 1.75·33 + 6 = 63.8 m = **1.93 s**; at 27.8 m/s (100 km/h) = **1.97 s**. This is a calculation, not a measurement.

## 4. Evidence — response timing after a lead speed change

Method: pooled normalized cross-correlation of smoothed lead acceleration (derivative of `vLead`, 1 s smoothing) against each signal, over contiguous lead-following episodes ≥ 20 s. A is 43 episodes (28 min), C is 9 episodes (11 min), B is 5 episodes (3 min, low N).

| Link | A (SP long, Relaxed) | B (vision only) | C (stock ACC) |
|---|---|---|---|
| lead accel → `radarState.aLeadK` | 0.6 s | 0.5 s | 0.4 s (vision lead) |
| `aLeadK` → `longitudinalPlan.aTarget` | **1.2 s** (per episode 1.1–1.4) | 1.4 s | not applicable (plan not applied) |
| `aTarget` → `aEgo` (actuator + car) | 0.6 s | 0.7 s | not applicable |
| **lead accel → `aEgo` (end to end)** | **2.4 s** (IQR 2.1–3.2) | 2.5 s | **1.3 s** (IQR 1.1–1.4) |
| `vLead` → `vEgo` (speed tracking) | 1.9 s pooled | 1.8 s | 1.2 s |
| gain `aEgo / aLead` at best lag | 0.69 | not computed | 0.65 |

- SP Relaxed responds about **1.1 s later** than stock ACC, with the same response gain (about 0.65–0.69).
- The extra delay sits in the planner (`aLeadK` → `aTarget` 1.2 s) plus the actuator lag (0.6 s). This is consistent with a relaxed MPC that works on a longer time gap and soft distance cost, not with a low gain.
- Sparse event checks (lead speed change ≥ 2 m/s with a steady lead before it, N = 45): ego speed leaves its baseline 2–3 s after the lead departs (median). The event detector is noisy because radar `vLead` has a 0.6 m/s² RMS jitter. Treat the cross-correlation numbers as the primary evidence.
- Hard lead braking events (decel ≥ 1.2 m/s²) with a quiet lead beforehand: N = 0. No evidence about emergency braking lag was found. Nothing here says braking is unsafe.
- Standstill take-off delay (lead starts, ego starts): only N = 1 clean event (1.8 s). Not enough to conclude. See section 8.

## 5. Mechanism (code reading + measurement)

Live planner: `openpilot/selfdrive/controls/lib/longitudinal_planner.py` plus `long_mpc.py`. The `openpilot/starpilot/longitudinal/upstream/` files are the fork reference copy and are not the running path.

1. **Base time gap.** With profiles disabled, `profile_smoother.sample(None)` returns `None`, so `last_profile` is `None`. `base_follow = get_T_FOLLOW(personality)` = 1.75 s for Relaxed, 1.45 s for Standard, 1.25 s for Aggressive.
2. **Distance target.** `desired = v²/(2·2.5) + T·v + STOP_DISTANCE (6 m)`. The lead obstacle is `dRel + vLead²/(2·2.5)`. At equal speed the nominal gap is `T·v + 6`. The 6 m term alone is 0.33–0.94 s over 6–18 m/s. Of the Relaxed gap, about 1.75 s is T and about 0.3–0.9 s is the stop term.
3. **Soft distance cost.** `X_EGO_OBSTACLE_COST = 3` on `err / (v + 10)`, against `A_CHANGE_COST = 200` and `J_EGO_COST = 5` scaled by a jerk factor (1.0 for Relaxed and Standard, 0.5 for Aggressive). A positive gap error of a few metres has a small cost slope, so the MPC holds the excess instead of closing it. The measured "+5 m, zero closing speed" matches this, but **this has not been verified by replaying the solver** (acados/casadi are not installed in the analysis venv).
4. **Lead trajectory input.** `build_model_lead_trajectory` (in `long_mpc.py`) can replace the radar Kalman extrapolation with a model-fused lead path. It starts at raw radar `dRel`, uses the model's predicted lead acceleration clipped to +2 m/s², and falls back to a pessimistic radar blend only when the obstacle is close (obstacle within ~`STOP_DISTANCE` + stopping distance at 2.5–3.5 m/s²). If this path is active, the lead's speed-up is anticipated by the model rather than the lagged `aLeadK` estimate (0.6 s). The logs do not record whether this path was used on each frame, so its share is unknown.
5. **Small extras on top of base T.**
   - `lead_approach.py`: adds at most +0.162 s (+0.216 s extra for vision leads) while closing on a lead. Gated by the saved `LeadApproachBuffer` param, which is not in the downloaded params snapshot. It cannot explain a steady gap.
   - `lane_change_gap.py`: can only shorten the follow time.
   - `lead_behavior.inside_gap_cap`: only brakes when inside the desired gap.
6. **Gap vs `aLeadK` delay.** The 0.6 s lag of `aLeadK` behind actual lead acceleration comes from the radar estimator (`radard`). It is the same order in stock-ACC window C (0.4 s), so it is not the main cause of the 1.1 s difference.

## 6. Root-cause status and severity

| Item | Status | Confidence |
|---|---|---|
| Gap is about 1.8x stock ACC at 30–60 km/h on this car | **Confirmed by measurement** (same car, same day; caveat: unknown stock gap setting) | High for 30–60 km/h, medium below 30 |
| Largest single contributor = Relaxed `T = 1.75 s` (user-selected) | **Confirmed** from logged personality and params | High |
| 6 m `STOP_DISTANCE` adds 0.3–0.9 s at urban speeds | **Confirmed by arithmetic** and consistent with data | High |
| Extra +5 m (≈ +0.3 s) beyond `T·v + 6` that is not closed | **Measured**; mechanism (soft cost weight / lead path) is a hypothesis | Medium |
| End-to-end lead-accel → ego-accel lag 2.4 s vs 1.3 s stock | **Confirmed by measurement** | Medium-high (43 episodes, 28 min; one day, one car) |
| Highway gap | **Not measurable** (≤ 46 s above 80 km/h) | n/a |
| Cut-ins caused by the large gap | **Plausible, unproven** | Low |

Cut-in evidence (rough). Method: the lead `dRel` steps closer by ≥ 5 m and below 75 % of the previous value within 0.5 s, and the new gap persists for 1 s.

| Window | Events | Per 100 km engaged | Gap before (med) | Gap after (med) |
|---|---|---|---|---|
| A (SP long) | 10 | 15.3 | 2.54 s | 1.76 s |
| B (SP vision) | 3 | 19.3 | 2.64 s | 1.88 s |
| C (stock ACC) | 1 | 6.7 | 1.97 s | 1.32 s |

N is too small for any statistical claim. The events do show that the new leads enter a space that is about 2.5 s ahead, with the post-cut-in gap still about 1.8 s.

Severity: **Medium** for usability and traffic flow. This is a comfort/acceptance defect, not a safety hazard. A large gap is safe; the only safety-relevant observation is the standstill dRel of 2.3–3.4 m, which is closer than the 6 m design value (see section 8) and should go to whichever topic owns phantom/lead distance accuracy.

## 7. Candidate fixes (directions only; no redesign of personality ratios or the speed curve)

1. **Reduce the +5 m residual.** Replay the MPC offline (needs the acados build or an equivalent QP) with the measured lead traces. If confirmed, test a stronger or asymmetric weight on positive distance error, or an equivalent dead-zone fix. Acceptance: median `(dRel − 6)/v` within ±0.1 s of the commanded T at 30–80 km/h in steady following.
2. **Review `STOP_DISTANCE` use at urban speed.** The term is a fixed 6 m. Whether to scale it with speed is T07's territory (speed curve). T05 only reports that it contributes 0.3–0.9 s at 6–18 m/s.
3. **Shorten the planner lag.** Measure how much of the `aLeadK` → `aTarget` 1.2 s comes from `A_CHANGE_COST` (200) and the jerk factor versus the model-lead path. A replay with the lead path forced off and on would show it.
4. **Log what is missing.** Add to the next log: the effective `T_FOLLOW` actually passed to the MPC (`mpc.params[0,4]`), a flag for whether the model-fused lead path was used, and the stock ACC gap setting. These would close the open items below.
5. **Re-measure at highway speed.** Drive ≥ 100 km/h following traffic for 5+ minutes before changing anything for highway.

## 8. Non-findings, caveats and open items

- **Not a bug in the profile system.** Custom profiles were disabled, so the running gap comes from the native `get_T_FOLLOW` plus the MPC. Nothing in `profile_runtime.py` modified the follow time.
- **`lead_approach` / `lane_change_gap` are not responsible** for a steady gap. Their effect is capped at +0.16–0.22 s and only while closing, or they only shorten the gap.
- **Personality inflates the gap by design.** Relaxed T = 1.75 s vs Aggressive 1.25 s is +0.5 s. About 40 % of the "2x" vs stock is this setting. The remaining excess over the Relaxed nominal is the unexplained +5 m.
- **Stock ACC gap setting unknown.** Window C has no `gapAdjustCruise` events, so stock gap 1.4–1.5 s is "whatever the car had" and may not be its shortest or longest setting. The 60–80 km/h stock value (2.03 s, N = 22 s) is an outlier at low N.
- **Vision lead in window C.** The stock window has no radar-matched lead in the log. Window B shows vision `dRel` agrees with radar-matched `dRel` in Relaxed time gaps (2.3 vs 2.4 s at 60–80 km/h), so the bias looks small, but a vision-distance error in C can't be excluded.
- **Standstill gap of 2.3–3.4 m** is below `STOP_DISTANCE`. Radar `dRel` reference point (sensor vs bumper), a late stop, or radar quantization are all possible. Do not use absolute metres below about 15 km/h for any conclusion. The exact 2.31 m plateau (1,540 rows, 99 % at v < 1 m/s, all window A) may also be a radar track artifact; that belongs to the phantom-radar topic and is not concluded here.
- **Low data for several subsets:** Aggressive steady following 136 s, Standard 0.3 s, window B 293 s, hard braking events 0, standstill take-offs 1. The day was mostly Relaxed at 45–80 km/h.
- **One day, one car, one driver.** Moscow traffic, Jeep WK2 EU CRD. No generalization to other vehicles or roads is made.
- **No code was changed** and no params were written. Scripts and raw extraction are outside the repo (`/tmp/t05`); the scripts in `evidence/` are the reproducible part.
