# T07 — Dynamic gap by speed (findings)

Analyst: T07 only. No code edits. Evidence: `evidence.json` (same folder).
Research used: `research/follow-gap-baselines.md`.

## 1. Claim / ask

Gap should be dynamic: wider at higher speed, tighter at low speed. Alexey's targets:

| Speed | Alexey target |
|-------|---------------|
| < 30 km/h | 1 car length |
| stop-and-go | 0.5 car length |
| 80+ km/h | 2 car lengths |
| 100+ km/h | 3 car lengths |

Ask: analyze, and propose a better continuous speed→gap parameterization.

## 2. Verdict

- **Direction is right, numbers are not.** Gap should widen with speed, but in *seconds* (headway), not car lengths. A fixed car-length gap shrinks in time as speed rises.
- **The car-length targets are unsafe at highway speed.** They convert to 0.32–0.54 s time gaps. ISO 15622 minimum is 0.8 s.
- **Stop-and-go at 0.5 length (~2.3 m) is below the 6 m `STOP_DISTANCE`** the MPC enforces. I do not recommend lowering it.
- **Today's native presets do the opposite of what Alexey wants.** The named following presets (`close`/`medium`/`far`) *shrink* time gap with speed. `dom_default` is flat.
- **Proposed fix:** a continuous `t_follow(v)` rising from ~0.85 s to ~1.4 s across 0–90 mph (base/Aggressive tier). Total distance still grows ~10x, from 6 m to ~62 m, so it widens "dynamically" in meters and car lengths.
- **Evidence limit:** the A-window log has almost no highway following. About 0.4 min was engaged and following at 80–100 km/h, and the maximum was 88 km/h. Highway conclusions rest on physics and research, not on this dataset.

## 3. Code facts

| Item | Value | Where |
|------|-------|-------|
| Safe obstacle distance | `v²/(2·2.5) + t_follow·v + 6.0` | `long_mpc.get_safe_obstacle_distance` |
| `COMFORT_BRAKE`, `STOP_DISTANCE` | 2.5 m/s², 6.0 m | `starpilot/longitudinal/follow_distance.py` |
| Following grid | 0–90 mph step 10 (`FOLLOWING_SPEEDS_MPH`) | `profile_document.py` |
| Value bounds | 0.5–3.0 s (custom editor). `FOLLOW_MIN_SECONDS`/`FOLLOW_MAX_SECONDS` = 0.5/3.0 | `profile_document`, `profile_preferences` |
| Runtime follow rate limit | 1.0 s per second | `profile_runtime.py` |
| Native defaults | 1.25 / 1.45 / 1.75 s, flat | `get_T_FOLLOW`, `profile_runtime` |
| Named presets | `close` 1.25 @45 mph → 1.0 @70; `medium` 1.45 → 1.2; `far` 1.6 → 1.4; `traffic` 0.75 @0 → 1.6 @25 m/s | `FOLLOWING_PRESET_CURVES` |
| Stopped-gap add-on | up to +3.048 m, and it only widens the stopped gap | `MAX_EXTRA_STOPPED_GAP_M`, `long_mpc.update` |

Consequences:

- Distance is `t_follow·v + 6 m` (plus a relative-speed term that is ~0 when the lead matches speed). At low speed the **6 m constant dominates**, so `t_follow` has little leverage below about 20 mph.
- Only the `traffic` preset widens with speed (0.75 → 1.6 s). `close`, `medium` and `far` narrow with speed.
- The device was on `dom_default` with custom profiles disabled (per research snapshot). Alexey's wish is not implemented anywhere today, except loosely by `traffic`.

## 4. User targets vs. time gap (4.5 m car length)

| Speed | Target | Gap | Time gap | Result |
|-------|--------|-----|----------|--------|
| 15 km/h (stop-go crawl) | 0.5 len | 2.25 m | 0.54 s | below 6 m stop buffer |
| 30 km/h | 1 len | 4.5 m | 0.54 s | below ISO 0.8 s |
| 50 km/h | 1 len | 4.5 m | 0.32 s | unsafe |
| 80 km/h | 2 len | 9 m | 0.41 s | unsafe |
| 100 km/h | 3 len | 13.5 m | 0.49 s | unsafe |
| 130 km/h | 3 len | 13.5 m | 0.37 s | unsafe |

At 100 km/h, 13.5 m is the distance covered in 0.49 s. That is the entire reaction and actuation budget before a hard-braking lead makes the gap disappear. A typical ACC and brake actuation latency is ~0.3–0.5 s and a human is ~1 s, so there is no margin. Research cites ISO 15622 τmin 0.8 s and typical comfort gaps of 1.1–2.2 s.

Car lengths are a good **display** unit, since they match how drivers perceive distance. They are a bad **control** unit.

## 5. Measured behavior (A window, radar lead following)

Method: 246 A-window segments, 220.5k radar samples with a lead. Ego speed is `carState.vEgoCluster`. Steady following filter: `vLead > 1.5 m/s`, `modelProb > 0.5`, `|vRel| < 1.5`, `|aLeadK| < 1`. "Engaged" means `selfdriveState.enabled` and `carControl.longActive`. Car length is taken as 4.5 m.

| Speed bin | Engaged (min) | Engaged median THW | Engaged p10 THW | Engaged median dRel | Engaged car lengths | Manual (min) | Manual median THW | Manual median dRel |
|-----------|---------------|--------------------|-----------------|---------------------|---------------------|--------------|-------------------|--------------------|
| < 30 km/h | 7.7 | 2.72 s | 1.91 s | 15.7 m | 3.5 | 20.9 | 2.54 s | 12.1 m |
| 30–50 | 19.9 | 2.73 s | 2.08 s | 32.6 m | 7.2 | 19.4 | 2.00 s | 22.6 m |
| 50–80 | 27.9 | 2.47 s | 1.94 s | 41.3 m | 9.2 | 11.7 | 1.88 s | 30.8 m |
| 80–100 | 0.4 | 2.73 s (n too small) | 1.85 s | 62.8 m | 13.9 | ~0 | — | — |
| 100+ | 0 | — | — | — | — | 0 | — | — |

Observations:

1. **Engaged gaps are not close to the proposed targets.** There were no engaged samples under 1.0 s (0.0% under 0.8 s). The p10 is 1.85–2.1 s. Gaps already widen with speed in meters, but only because THW is roughly constant at ~2.5–2.7 s.
2. **Engaged is looser than the same driver in manual mode.** In the 30–80 km/h bins the engaged median THW is 0.6–0.7 s higher. Manual driving ran 1.9–2.0 s median.
3. **Personality mix is skewed.** Engaged samples were 86.7k Relaxed, 6.8k Aggressive and 0.4k Standard. Relaxed in 50+ km/h: median THW 2.48 s. Aggressive in 50+ km/h: median 1.85 s (only 0.9 min).
4. **The model explains the low-speed gap.** Relaxed 1.75 s at 22 km/h gives `(1.75·6.1+6)/6.1 ≈ 2.7 s`, which matches the measured 2.72 s. So at low speed the 6 m buffer, not `t_follow`, sets the gap. At 44 and 60 km/h the model predicts 2.25 s and 2.1 s against 2.73 s and 2.47 s measured. The extra 0.4–0.5 s is T05 (gap-too-large) territory, not T07.
5. **Crawl, under 14 km/h with a moving lead.** Engaged median dRel is 7.6 m (1.7 lengths) and p10 is 5.2 m. Manual is 7.4 m median. So drivers already hold about 1.6–1.7 lengths in the crawl, which is far from 0.5.
6. **Standstill is not trustworthy as-is.** Engaged stopped-lead dRel is 2.3 m median (1.6 min total, 53% from one segment, 96% radar). That is below `STOP_DISTANCE` 6 m, so it looks like a radar min-range or phantom artifact. Cross-check with T04. Manual standstill median is 5.6 m (p10 1.9 m, wide spread). Do not tune stopped gap from this number.
7. **Highway is unvalidated.** Only 0.97 engaged minutes above 80 km/h with any lead.

## 6. Recommended continuous curve

Design rules:

- Control in **seconds**: `d = t_follow(v)·v + STOP_DISTANCE`, then display car lengths as `d / 4.5`.
- `t_follow` monotonically non-decreasing in speed. Floor 0.65 s, never below ISO 0.8 s except Traffic at low speed where the 6 m buffer dominates.
- Keep `STOP_DISTANCE` = 6.0 m. Do not chase 0.5 length.
- The 0 and 10 mph points are equal, because at v≈0 `t_follow` has no distance effect and a flat start avoids a pointless ramp under the 1 s/s rate limit.
- All values are inside the 0.5–3.0 s editor bounds.

Anchors on the StarPilot 0–90 mph grid (research km/h anchors 15/30/50/80/100/130 km/h → 0.85/0.95/1.05/1.15/1.25/1.35 s, resampled):

| mph | km/h | **Aggressive (base)** | Standard (+0.20) | Relaxed (+0.40) | Traffic (−0.25, floor 0.65) |
|-----|------|-----------------------|------------------|-----------------|-----------------------------|
| 0 | 0 | 0.85 | 1.05 | 1.25 | 0.65 |
| 10 | 16 | 0.85 | 1.05 | 1.25 | 0.65 |
| 20 | 32 | 0.95 | 1.15 | 1.35 | 0.70 |
| 30 | 48 | 1.05 | 1.25 | 1.45 | 0.80 |
| 40 | 64 | 1.10 | 1.30 | 1.50 | 0.85 |
| 50 | 80 | 1.15 | 1.35 | 1.55 | 0.90 |
| 60 | 97 | 1.25 | 1.45 | 1.65 | 1.00 |
| 70 | 113 | 1.30 | 1.50 | 1.70 | 1.05 |
| 80 | 129 | 1.35 | 1.55 | 1.75 | 1.10 |
| 90 | 145 | 1.40 | 1.60 | 1.80 | 1.15 |

Resulting steady-state gap for the **Aggressive base** (`t·v + 6 m`, lead at equal speed):

| mph | km/h | Gap (m) | Car lengths | Effective THW incl. 6 m |
|-----|------|---------|-------------|--------------------------|
| 0 | 0 | 6.0 | 1.3 | — |
| 10 | 16 | 9.8 | 2.2 | 2.19 s |
| 20 | 32 | 14.5 | 3.2 | 1.62 s |
| 30 | 48 | 20.1 | 4.5 | 1.50 s |
| 40 | 64 | 25.7 | 5.7 | 1.44 s |
| 50 | 80 | 31.7 | 7.0 | 1.42 s |
| 60 | 97 | 39.5 | 8.8 | 1.47 s |
| 70 | 113 | 46.7 | 10.4 | 1.49 s |
| 80 | 129 | 54.3 | 12.1 | 1.52 s |
| 90 | 145 | 62.3 | 13.9 | 1.55 s |

Compare against Alexey's targets: his 80 km/h = 2 lengths and 100 km/h = 3 lengths versus 7.0 lengths at 80 km/h and ~8.8 at 97 km/h here. His *shape* (tight at low speed, wide at high speed) is kept in meters and lengths. The magnitudes are about 3x larger at highway speed, which is the safe minimum.

Notes:

- Effective THW at highway for the base curve is ~1.45–1.55 s. That is at the upper-middle of the Ford 1.0–2.2 s and Delft 1.1/1.7/2.2 s sets. The 6 m term adds ~0.2 s at 100 km/h. If Alexey wants a tighter sport feel, compress the high end by 0.1 s, but do not go under ~1.0 s `t_follow` above 60 mph.
- The Standard/Relaxed/Traffic columns are **scaffolding using the research offsets only**. The personality set is T06's decision. Do not treat those columns as final.
- The Traffic column is tighter at speed than today's native `traffic` preset (1.6 s at 25 m/s). It is an open call for T06 whether Traffic should be tight only at low speed.

## 7. Risks and not-tested

- **No highway evidence.** Anything above 80 km/h is physics and research only. Needs a drive with stable lead at 100–120 km/h before locking the 60–90 mph anchors.
- **Gap overshoot (T05).** Measured engaged THW is 0.4–0.5 s above the model at 44–60 km/h. A tighter curve may not fully show up in the car until that is fixed.
- **Cut-in tradeoff.** The 1.0–1.25 s anchors are cut-in resistant compared with 2+ s. Research says long gaps invite cut-ins.
- **Stopped gap data is suspect** (radar standstill at 2.3 m). Changing `STOP_DISTANCE` is not supported by data and I do not recommend it now.
- **Rate limit.** The runtime follow slew of 1 s/s is fine for this curve (max slope ~0.01 s per mph).
- **Not tested:** no simulation of the curve through the MPC. No replay of recommended values against logs. The Jeep WK2 radar min-range was not verified.

## 8. Recommended next steps (no code edits made)

1. Adopt `t_follow(v)` in seconds as the control quantity. Keep car lengths as a UI-only readout (`(t·v + 6)/4.5`).
2. Load the base Aggressive column into a Custom following curve to trial it on the 10 mph grid, then step Standard and Relaxed by T06's offsets.
3. Replace the shrinking-with-speed `close`/`medium`/`far` shapes with rising shapes, or document them as intentionally narrowing.
4. Keep `STOP_DISTANCE` at 6.0 m. Re-measure standstill gaps after T04 settles the 2.3 m radar readings.
5. Collect one highway session (100–120 km/h, stable lead) and re-run the same binned THW analysis to validate the 60–90 mph anchors.
6. Hand T05 the 0.4–0.5 s overshoot finding (engaged THW above model at 44–60 km/h) and T06 the offset scaffolding table.
