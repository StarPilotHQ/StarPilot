# T06 — Personality parameters (Aggressive / Standard / Relaxed / Traffic)

Analyst: T06 only. No code edits, no Param writes. Date: 2026-12-13 (MSK data).

## 1. Claim / ask

Alexey: stock ACC lowest gap ≈ **Aggressive**. Then:

| Personality | Gap (vs Aggressive) | Accel / brake (vs Aggressive) |
|---|---|---|
| Standard | 150 % | −10 % |
| Relaxed | 200 % | −20 % |
| Traffic | 70 % | −20 % |

Ask: critique these, propose better parameters that fit the StarPilot profile schema.

**Verdict (short):** the direction is right (Aggressive ≈ stock short gap; Traffic tighter; softer accel/brake as you go Relaxed). The magnitudes are wrong in two ways:

1. **Gap is not a "percent of distance".** The planner uses `d = v·t_follow + 6 m` (steady state), so a ratio on `t_follow` and a ratio on measured gap differ a lot at low speed.
2. **200 % Relaxed is too long.** It exceeds ISO's 1.5–2.2 s long setting and invites cut-ins. Today's Relaxed already runs at about 1.6–1.8× stock ACC.

Also, "Traffic −20 % accel" is the wrong sign for stop-and-go. And "brake −X %" only touches *cruise/SLC* braking in this schema, not lead-following braking.

## 2. Evidence

### 2.1 Research baseline (`research/follow-gap-baselines.md`)

- ISO 15622: min time gap ≥ 0.8 s; at least one setting in 1.5–2.2 s above 8 m/s.
- Ford ACC (at 100 km/h): about 1.0 / 1.4 / 1.8 / 2.2 s. Delft field test: 1.1 / 1.7 / 2.2 s, with long gaps causing frequent cut-ins. FHWA: drivers often pick the shortest gap (~1.1 s).
- Upstream openpilot: 1.25 / 1.45 / 1.75 s (Aggressive / Standard / Relaxed). Jerk factor 0.5 / 1.0 / 1.0.

**Correction to the research note:** `FOLLOWING_PRESET_CURVES["traffic"] = (0.75, 1.6)` has breakpoints **0 and 25 m/s (~56 mph)**, not "25 mph" (`profile_document.py`, `_FOLLOWING_PRESET_SPEEDS_MPH` uses `25.0/0.44704` mph). Named `close/medium/far` use 45 mph and 70 mph breakpoints, and are flat below 45 mph.

### 2.2 Device snapshot (`.../tuning/params/`)

- `LongitudinalPersonality = 2` (Relaxed).
- `LongitudinalPersonalityProfiles`: `schemaVersion 6`, **`enabled: false`**, all four `following` = `dom_default`, all `acceleration` = `selected_profile` (relaxed: `dom_default`), `selectedAccelerationProfile = dom_default`, `selectedDecelerationProfile = eco`, `extraStoppedGapM = 0`.
- **Not in the snapshot:** `CustomPersonalities` (master switch) and the scalar `*Follow` / `*Jerk*` params. So I cannot prove from files whether the master was on. The route data points to master off (see 2.3).

### 2.3 Spot-check, actual gaps from qlog (window A alpha long, personality = 2)

Method: `radarState.leadOne.dRel / carState.vEgoCluster`, v > 5 m/s, modelProb > 0.5, `|vLead − v| < 1.5` m/s for "steady follow". Predicted steady gap = `t_nominal·v + 6 m`. The qlog sample is decimated and may be biased (lead hand-offs, radar offset). The result is a proxy, not proof.

| Route / window | Pers. | n steady | Median raw gap dRel/v | p10–p90 raw | Implied t_eff = (dRel−6)/v | Nominal t | Actual / predicted gap |
|---|---|---|---|---|---|---|---|
| `0000002d` (A) | 2 Relaxed | 1786 | ≈2.45 s (12–20 m/s) | 1.95–3.33 | 2.04 | 1.75 | 1.14 |
| `00000031` (A) | 2 | 2838 | ≈2.41 s | 1.79–3.39 | 1.92 | 1.75 | 1.08 |
| `00000035` (A) | 2 | 2155 | ≈2.82 s | 2.16–4.12 | 2.28 | 1.75 | 1.23 |
| `00000038` (A) | 2 | 5217 | ≈2.72 s | 1.99–4.34 | 2.30 | 1.75 | 1.25 |
| `0000002d` (A) | 0 Aggressive (n=233 only) | 233 | ≈2.3–2.6 s | 1.63–4.5 | 1.83 | 1.25 | 1.37 |
| `0000003b` (C, alpha long **off** = stock ACC) | label 2, irrelevant | 3478 | **1.56 s** | **1.27–2.45** | 1.04 | n/a | n/a |

Takeaways:

- Implied t_eff ≈ 1.9–2.3 s against nominal 1.75 s. That is flat 1.75 plus 8–25 % overshoot. It does not look like the master-on `RelaxedFollow` 1.6 → 1.4 path, which supports "master off, native `get_T_FOLLOW`".
- **Stock ACC (window C) ≈ 1.56 s raw median, 1.27 s p10.** The stock gap-bar setting is unknown, so I cannot say it was the lowest bar. T05 owns gap-too-large.
- Alpha Relaxed (2.4–2.8 s raw) runs at **1.55–1.8× stock**. Alexey's Relaxed = 200 % of stock lowest would be ~3.1 s raw, which is *longer* than the Relaxed he already finds too large.
- Aggressive stats are thin (n=233, one route). Treat as weak.

## 3. Mechanism (how personality params reach the planner)

1. **Native path (master off):** `get_T_FOLLOW` is a flat 1.25 / 1.45 / 1.75 s (`long_mpc.py`). `get_jerk_factor` is 0.5 / 1.0 / 1.0.
2. **Steady-state gap:** `get_safe_obstacle_distance = v²/(2·2.5) + t·v + 6 m`. When the lead speed equals the ego speed the v² terms cancel, so `d = t·v + STOP_DISTANCE (6 m)`. Effective time gap = `t + 6/v`. At 8.9 m/s (20 mph) that is +0.67 s, at 22 m/s +0.27 s.
3. **Custom scalar path (`CustomPersonalities` on):** `profile_runtime.resolve` ramps `{Aggressive,Standard,Relaxed}Follow` (≤45 mph) to `…FollowHigh` (≥70 mph). Defaults: 1.25→1.0, 1.45→1.2, **1.6→1.4** (Relaxed default silently differs from native 1.75). Jerk params are percent 25–200 (defaults 50 / 100 / 100). Traffic is 0.75 at 0 m/s ramping to `AggressiveFollow` at 25 m/s, so **Traffic's high end is coupled to Aggressive** and blended by `AggressiveFollowHigh`.
4. **Document path (schema v6):** per personality, three categories on a 0–90 mph / 10 mph grid.
   - `following`: seconds, 0.5–3.0.
   - `acceleration`: m/s², 0–3.5. It is the **cruise** max-accel cap (`get_cruise_accel`), not lead-follow braking.
   - `braking`: m/s², 0.5–2.0 (Traffic min 0.35). It is the **cruise/SLC** deceleration magnitude only (`cruise_slc_deceleration_magnitude`).
   - Following from the document applies only if the master is on **and** `document.enabled`. Custom accel/brake presets resolve through `resolve_selected_profiles`, which does not check `enabled`.
5. **Device state today:**
   - Following is native for every personality.
   - Acceleration is `dom_default` for all (`A_CRUISE_MAX_VALS` 1.6 → 0.6 m/s²), so Aggressive / Standard / Relaxed have **identical accel caps**. Only the jerk factor distinguishes Aggressive.
   - `selectedDecelerationProfile = eco` makes Aggressive, Standard and Traffic inherit cruise-brake **0.6 m/s²**, while Relaxed is `dom_default` = **1.2**. Relaxed therefore brakes harder than Aggressive in cruise/SLC deceleration. This is inverted relative to intent and touches T09 territory (SLC), so I only flag it.

## 4. Analysis of Alexey's ratios

Reference level: Aggressive ≈ stock short gap. Measured stock raw ≈ 1.5 s at 12–20 m/s (t ≈ 1.1 s plus the 6 m term). Time gap here means `t_follow`.

| | Alexey (% of Aggressive t=1.05) | Alexey applied to effective gap @13 m/s | Research-backed | Verdict |
|---|---|---|---|---|
| Aggressive | 1.05 | 1.5 s eff | 1.0–1.1 | **Keep.** Native 1.25 is ≈0.15–0.2 s above stock at urban/suburban speeds. |
| Standard | 1.58 s (eff 2.03) or eff 2.25 → t 1.8 | too long | 1.35–1.45 | **Reduce.** 150 % of a 1.1 s gap = 1.65 s, which Delft calls "long". |
| Relaxed | 2.1 s (eff 2.55) or t 2.5 | over ISO 2.2 s | 1.6–1.75 | **Reduce hard.** 200 % is cut-in prone and beyond today's complaint. |
| Traffic | 0.74 s | ok | 0.7–0.9, floor ≥ 0.65 | **Keep ~0.75–0.9**, never above Aggressive. |

Accel / brake:

- "−10 % / −20 % accel" is **sensible for Standard / Relaxed**. Relaxed −20 % of Sport = StandardGas curve almost exactly, so the scale is coherent.
- **Traffic −20 % accel is wrong.** A shorter gap with weaker pull-away causes gap-opening and cut-ins in stop-and-go. Keep or raise low-speed accel. The native `TRAFFIC_ALL` curve (1.1 → 0.23 m/s²) is already the weakest in the stack.
- "Brake −X %" can only change the cruise/SLC deceleration magnitude. Lead-brake behavior comes from the MPC jerk / danger costs, not this field. Traffic brake is at its 0.35 floor (native 0.42), so −20 % has nowhere to go.
- Use gap-ratio near **1 : 1.24 : 1.48** (Agg : Std : Rel) rather than 1 : 1.5 : 2.0.

## 5. Recommended parameters

All values fit schema v6. Grid = mph 0, 10, 20, 30, 40, 50, 60, 70, 80, 90 (= km/h 0, 16, 32, 48, 64, 80, 97, 113, 129, 145). T06 owns the **level offsets between personalities**. T07 owns the final speed-curve shape, which may override the within-row shape.

### 5.1 Following, `following` preset = `custom` (s, bounds 0.5–3.0)

| mph | 0 | 10 | 20 | 30 | 40 | 50 | 60 | 70 | 80 | 90 |
|---|---|---|---|---|---|---|---|---|---|---|
| **Aggressive** | 1.10 | 1.10 | 1.05 | 1.05 | 1.05 | 1.05 | 1.05 | 1.10 | 1.15 | 1.20 |
| **Standard** | 1.35 | 1.35 | 1.30 | 1.30 | 1.30 | 1.30 | 1.30 | 1.35 | 1.40 | 1.45 |
| **Relaxed** | 1.65 | 1.65 | 1.60 | 1.60 | 1.60 | 1.60 | 1.60 | 1.65 | 1.70 | 1.75 |
| **Traffic** | 0.75 | 0.75 | 0.80 | 0.85 | 0.90 | 0.95 | 1.00 | 1.05 | 1.10 | 1.15 |

Steady-state effective gap = `t + 6/v` (so you can sanity-check against the 1.56 s stock median):

| Speed | Agg (new / native flat) | Std (new / native) | Rel (new / native) | Traffic (new) |
|---|---|---|---|---|
| 20 mph, 8.9 m/s | 1.72 / 1.92 | 1.97 / 2.12 | 2.27 / 2.42 | 1.47 |
| 30 mph, 13.4 m/s | 1.50 / 1.70 | 1.75 / 1.90 | 2.05 / 2.20 | 1.30 |
| 50 mph, 22.4 m/s | 1.32 / 1.52 | 1.57 / 1.72 | 1.87 / 2.02 | 1.22 |
| 70 mph, 31.3 m/s | 1.29 / 1.44 | 1.54 / 1.64 | 1.84 / 1.94 | 1.24 |

(Native = upstream flat 1.25 / 1.45 / 1.75 + 6/v.)

Scalar-param equivalent if the document path is not used (needs `CustomPersonalities` on): `AggressiveFollow` 1.05 / `AggressiveFollowHigh` 1.10, `StandardFollow` 1.30 / `High` 1.35, `RelaxedFollow` 1.60 / `High` 1.65, `TrafficFollow` 0.75. Note the scalar path ramps at 45–70 mph only, and Traffic's top end follows `AggressiveFollow`.

Measured overshoot (Relaxed realized 8–25 % above predicted) is **not** compensated here; it belongs to T05. If T05 fixes it, these nominal values should be right as is.

### 5.2 Acceleration, `acceleration` preset = `custom` (m/s², cruise max accel; bounds 0–3.5)

Base = `dom_default` curve (`A_CRUISE_MAX_VALS` 1.6 / 1.2 / 0.8 / 0.6 at 0 / 10 / 25 / 40 m/s) resampled to the mph grid.

| mph | 0 | 10 | 20 | 30 | 40 | 50 | 60 | 70 | 80 | 90 |
|---|---|---|---|---|---|---|---|---|---|---|
| **Aggressive** (1.0×) | 1.60 | 1.42 | 1.24 | 1.11 | 0.99 | 0.87 | 0.78 | 0.72 | 0.66 | 0.60 |
| **Standard** (0.9×) | 1.44 | 1.28 | 1.12 | 1.00 | 0.89 | 0.78 | 0.70 | 0.64 | 0.59 | 0.54 |
| **Relaxed** (0.8×) | 1.28 | 1.14 | 0.99 | 0.89 | 0.79 | 0.70 | 0.62 | 0.57 | 0.53 | 0.48 |
| **Traffic** (native `TRAFFIC_ALL` above 50 mph, boosted below) | 1.30 | 1.10 | 0.85 | 0.65 | 0.50 | 0.40 | 0.34 | 0.30 | 0.25 | 0.23 |

Why Aggressive = `dom_default` and not Sport: Sport-gas is ~55 % above the current default (2.5 vs 1.6 at 0). That would be a large jump on a diesel Jeep WK2 and is outside the asked "≈ stock".

### 5.3 Braking, cruise/SLC deceleration magnitude (m/s²)

| Personality | Preset | Value | Note |
|---|---|---|---|
| Aggressive | `dom_default` | 1.2 | Native default. |
| Standard | `custom`, flat curve | 1.1 | About −8 %. |
| Relaxed | `custom`, flat curve | 1.0 | About −17 %. |
| Traffic | `dom_default` | 0.42 | Native floor-adjacent. **Do not reduce.** |

Also set `selectedDecelerationProfile = dom_default` (today `eco` leaks 0.6 m/s² into Aggressive, Standard and Traffic through `selected_profile`). This is a user decision: if `eco` was deliberate for SLC smoothness, keep it and set explicit values instead.

### 5.4 Jerk / cost factors (scalar params, percent, 25–200; need `CustomPersonalities` on)

| Personality | Accel | Decel | Speed | Speed-decrease | Danger |
|---|---|---|---|---|---|
| Aggressive | 75 | 75 | 75 | 75 | 100 |
| Standard | 100 | 100 | 100 | 100 | 100 |
| Relaxed | 125 | 125 | 125 | 125 | 120 |
| Traffic | 80 | 80 | 80 | 80 | 120 |

Rationale: native Aggressive at 50 % is a very low jerk cost, which invites rubberbanding (T08). 75 keeps it more responsive than Standard without that extreme. Higher Danger discourages the planner from entering the buffer on the shorter gaps. **Confidence low; no log evidence for exact jerk values.** Validate against T08 before shipping.

### 5.5 Other schema knobs

- `extraStoppedGapM`: keep **0.0** (global, 0–3.048 m, not per-personality). Consider 0.5 only if stopped-lead feel is too tight after the shorter Aggressive.
- `enabled`: must be **true** for the document following curves to apply, with `CustomPersonalities` on (the snapshot has `enabled: false`).

## 6. Root-cause status and severity

- **Status:** *partially confirmed.* Confirmed: device is running native flat gaps, identical accel caps, and an inverted eco / dom braking split. Hypothesis (supported by data, not proven): Alexey's gap complaint is mostly native Relaxed 1.75 plus 8–25 % overshoot plus the 6 m stop term. Not proven: that stock ACC was on its lowest gap bar.
- **Severity:** **Medium** (comfort and acceptance, plus a small safety angle on cut-ins for long gaps). No hard-safety defect found.
- **Confidence:** gap numbers medium (qlog decimation, one stock window), accel scale medium, jerk values low.

## 7. Candidate fix (not implemented)

1. Enable master and `document.enabled`, then load the §5.1 / §5.2 / §5.3 tables as `custom` curves (or the scalar equivalents for gap only). Verify in the UI that the grid values pass 0.5–3.0 / 0–3.5 / 0.5–2.0 bounds.
2. Decide on `selectedDecelerationProfile` (`dom_default` recommended).
3. Add a first-class **Native** one-click reset so the Relaxed 1.6 → 1.4 scalar default vs the native 1.75 mismatch cannot surprise a user who just flips the master.
4. A/B drive one route per personality; log `dRel/v` percentiles, `aTarget` jerk, and lead-cut-in count. Pass criteria: Aggressive median raw gap within ±0.15 s of stock (≈1.5 s at 12–20 m/s), Relaxed ≤ 2.2 s p75, Traffic ≥ 0.65 s floor.

## 8. Non-findings, handoffs, open questions

- **Not found:** no evidence the schema validators reject the proposed values. Bounds are satisfied (checked by reading `_validated_category`, not executed).
- **Not owned here:** why realized gaps exceed `t_follow` (T05); the speed-dependent gap shape and car-length idea (T07, where highway ≈ 0.4–0.5 s is unsafe vs ISO ≥ 0.8 s); rubberbanding costs (T08); SLC braking effect (T09).
- **Open for Alexey:** was `CustomPersonalities` on? Which stock ACC gap bar was used in window C? Is `eco` global deceleration intentional?
- **Not tested:** the proposed curves were not run in the planner; nothing was written to the device; jerk values are untested. The spot-check helper is `/tmp/t06_gap.py` (throwaway, not in repo).
