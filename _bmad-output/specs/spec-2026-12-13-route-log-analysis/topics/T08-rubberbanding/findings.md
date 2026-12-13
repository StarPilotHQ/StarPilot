# T08 — Rubberbanding with no lead near max speed

Analyst: T08 only. No code edits, no Param writes. Date of logs: 2026-12-13 (MSK), Jeep WK2 2019 EU CRD, alpha long.

## 1. Claim

> Rubberbanding with no lead when max speed is reached: slight accel, then slight braking, repeating, especially on an incline.

## 2. Data and method

- **Source:** qlog for all 308 segments (10 Hz carState/carControl, 2 Hz longitudinalPlan, radarState, selfdriveState, slcState). rlog (100 Hz carState, 20 Hz plan) for the 11 segments that held the best episodes. Helpers sit next to this file (`extract.py`, `load.py`, `episodes.py`, `events.py`, `dips.py`, `ts.py`). The derived pickle cache was removed. Re-run `extract.py qlog` (about 20 s) to rebuild it.
- **Definitions**
  - Active: `carControl.longActive`. `carState.cruiseState.enabled` is always false under alpha long, so it cannot be used.
  - No lead: `radarState.leadOne.present` false and `longitudinalPlan.hasLead` false.
  - Target speed: `min(vCruiseCluster, slcState.effectiveClusterTarget)`. On this fingerprint `vEgo == vEgoCluster` (identical in the logs).
  - Near target: v is 8 km/h below to 3 km/h above target.
  - Pitch is `carControl.orientationNED[1]`. **Sign check:** over 137 twenty-second windows of GPS-altitude slope vs `sin(pitch)`, r = +0.90 and the fit slope is 0.83. **Positive pitch is uphill**, and the series has a zero-offset of about -0.9° (the intercept corresponds to roughly +0.9° of grade). Bins below use raw pitch.
- **Windows:** A is alpha long + radar (before 21:50). B is visual only (21:50–22:30). C is alpha long off (after 22:30).
- **Volume, important:** alpha long was active for 82.8 min in A and 15.1 min in B (0 in C). **No-lead near-target time is small: about 200 s in A, 34 s in B, 0 in C.** Most of the day was lead-following in city traffic.

## 3. Evidence

### 3.1 The cycle exists, and the brake half is a step, not a drift

Best episode is route `00000038--fda4aab1a0`, segment 22 (index MSK 21:07:21), rlog t = 41–60 s. It has no radar lead and no curve ceiling. SLC target is 70 km/h and the car sits at 66–68.6 km/h.

| t (s) | phase | aTarget | aEgo (mean) | what happened |
|---|---|---|---|---|
| 41.7–48.7 | "slight accel" | +0.72 (mean) | **+0.04** | speed +1.0 km/h in 7 s |
| 48.8–50.2 | "slight brake" | falls to −0.50 | −0.30 | speed −1.7 km/h |
| 50.2–54.1 | accel | +0.58 | +0.11 | +1.9 km/h |
| 54.1–55.3 | brake | −0.50 | −0.30 | −1.6 km/h |
| 59.0 | brake again | −0.55 | — | — |

- Downward crossings of `aTarget` are at 40.9, 48.8, 54.2 and 59.1 s, a period of about 5 s.
- Each brake step starts within one 50 ms planner frame and ramps at about −1 m/s³ to the −0.5 m/s² floor.
- **Every step lines up with `selfdriveState.experimentalMode` going False→True at the same frame** (48.8, 54.1, 59.0 s).
  - `slcState.conditionalMode.reason` is `cem_stop` and `perceivedStop` is true at each.
  - Experimental mode drops back after 0.8–1.0 s and `aTarget` recovers, again at the jerk-limited ramp.
- A frame-diff of 48.70→48.95 s shows no other discrete change in carState, carControl, radarState, modelV2 (`shouldStop` 0) or starpilotLongitudinalPlan (`forceStop*` 0). The CEM flag is the only one besides continuous values.

### 3.2 `cem_stop` events with no lead

Every `cem_stop` experimental-mode turn-on with no radar lead produced a brake step. Radar leads are checked over −1 to +1.5 s around the event.

| route-seg (index MSK) | t (s) | aTarget before → min in 1.5 s | raw pitch | v (km/h) | exp dwell |
|---|---|---|---|---|---|
| 0000002d-37 (15:58:03) | 8.6 | +0.76 → −0.54 | +2.4° (uphill) | 77 | 0.8 s |
| 00000038-22 (21:07:21) | 48.8 | +0.63 → −0.50 | −1.7° | 68 | 1.0 s |
| 00000038-22 | 54.1 | +0.62 → −0.50 | −1.8° | 68 | 0.9 s |
| 00000038-35 (21:20:20) | 41.3 | +0.83 → −0.99 | +2.4° (uphill) | 86 | 3.5 s |
| 00000039-22 (22:17:20, window B) | 29.3 | +0.88 → −1.16 | −0.8° | 80 | 0.3 s |

Other CEM reasons (`cem_curve`, `cem_open_road`, `cem_hold`) with no lead produce small steps (about −0.1 to −0.5, returning to ~0). Seen in segments 35-28, 35-30, 38-6, 39-14.

### 3.3 Population check (qlog, window A + B, no lead, v 1–8 km/h below target)

- 156.9 s in A. In 9.0 s of that, `cmd < −0.15` (braking while below target). **79% of those braking seconds (7.1 s) had experimental mode on**, while experimental mode covers only 16% of the same population. Planner source on those frames is `cruise` (6.4 s) or `e2e` (2.6 s). B: 0.5 s, too few to read.
- Accel→brake flips (`cmd` from >+0.2 to <−0.2 within 3 s) while no-lead near target: 5 in A, 0 in B. **All 5 coincide with an experimental-mode toggle.**

### 3.4 Why the "slight accel" half is flat: commanded accel is not delivered

During no-CEM, no-lead stretches the command sits at +0.6 to +0.98 while speed stays 2–4 km/h under target. This is the same road about 4 minutes before the 21:07 segment, route `00000038` segment 18 (index MSK 21:03:20), qlog t = 0–26 s:

- 26 s, no lead, `experimentalMode` False throughout.
- `cmd` mean 0.85, `aEgo` mean **0.015**, v 65.5–68.0 km/h, target 70, raw pitch −1.5° (level-ish).
- The planner's own `speeds[0]` runs 4–5 km/h ahead of the real speed (about 71.9 vs 67.5 km/h at 45 s in segment 22), meaning its state integrates commands that the car did not realise.

Mean realised `aEgo` for a steady command (1.5 s low-variance windows, window A+B, v > 8 m/s):

| steady cmd bin | down (raw < −1.5°) aEgo | level (−1.5…+1°) aEgo | up (raw > +1°) aEgo |
|---|---|---|---|
| −0.4…−0.15 | −0.30 | −0.42 | −0.79 (n=46) |
| −0.15…+0.15 | −0.04 | −0.06 | **−0.29** |
| +0.15…+0.4 | +0.33 | +0.16 | −0.09 |
| +0.4…+0.6 | +0.46 | +0.27 | −0.04 |
| +0.6…+0.8 | +0.32 | +0.39 | +0.08 |
| +0.8…+1.0 | +0.35 | +0.39 | +0.11 |

- Braking tracks closely when level or downhill. Positive accel shortfall grows with command: about −0.3 at +0.7 and −0.5 at +0.9 on level.
- Uphill adds an offset of roughly −0.3 m/s² across all bins. Samples there are few: n of 21–393 per bin, about 18–30 s of no-lead near-target time.

### 3.5 Incline

- No-lead near-target dips: raw-pitch down 3 (59 s), level **0 (123 s)**, up 2 (18 s). That is 3.1 and 6.8 per min in the two non-level classes. Counts are tiny and every one of the five is a CEM toggle (see 3.3).
- The `cem_stop` table above has two uphill cases and three level/slightly-downhill cases. The cycle in segment 22 runs at about −1.7° raw. **The data do not show that incline is necessary for the oscillation.**
- Incline plausibly worsens the accel half (3.4: uphill shortfall about 0.3 m/s²). That is a measured offset, not a demonstrated cause of cycling.
- Window comparison: A has all 5 flips. B (34 s of qualifying data) has none, but one `cem_stop` brake step with no lead (39-22, −1.16) is in B. C has no alpha-long data, so no stock-ACC baseline is possible.

## 4. Mechanism (as supported by the logs)

Two layers compound.

1. **Open-loop acceleration path on WK2 (the plateau).**
   - `LongControl` has no WK2 vehicle policy, so `kp` is 0. Default `longitudinalTuning.kiV` is `[0.]` (`opendbc/car/interfaces.py:213-214`). The PID therefore adds nothing.
   - The log agrees: `carControl.actuators.accel == aTarget` in 95.6% of active frames (|diff| ≤ 0.15 m/s²).
   - `chrysler/carcontroller.py` maps accel to torque as `base(v) + gain(v) * accel`, with breakpoints `[0, 11, 17] m/s` and values `[55, 71, 124]` base / `[100, 130, 165]` gain (`values.py:129-131`). There is no grade term, and the map is flat above 17 m/s (61 km/h).
   - Result: at 66–68 km/h the car holds about 2–4 km/h under target while commanded +0.7 to +0.98.
   - The planner raises `aTarget` to its speed-dependent maximum and nothing closes the loop.
   - Planner `speeds[0]` (the filtered desired speed) runs about 4 km/h ahead of true speed.

2. **Experimental-mode toggles change the cruise accel (the brake half).**
   - The planner outputs `min(MPC, a_cruise)` (`longitudinal_planner.py:658-677`).
   - With CEM off, `aTarget` tracks `(v_cruise − vEgo)`: 0.97 against 0.98 at 44.4 s, 0.51 against 0.50 at 47.6 s.
   - Each time CEM flips experimental on, `aTarget` goes to the −0.5 m/s² cruise brake floor within about 0.5 s, even though speed is below target and no lead or `shouldStop` exists.
   - Offline replay of the repo's own `get_cruise_accel` with the logged values (v_cruise 70, vEgo 67, planner speed 71.5 km/h) gives +0.83 when `predicted_speed` is unused and **−0.42** when `predicted_speed` is the planner's `v_desired_filter` state. That is the same sign flip and similar magnitude to what the log shows.
   - **Not verified:** which planner condition makes `predicted_speed` active only during the experimental window (`longitudinal_planner.py:559-568`). I could not import the planner module here (msgq binary mismatch), so I could not replay the branch conditions.

Net effect: about 5 s period (segment 22). Accel plateau with no real acceleration, a CEM-driven brake step, and recovery at the jerk-limited ramp. The `cem_stop` trigger itself (what the model sees at about 67 km/h on that road) is a vision/CEM question, not a longitudinal-control one.

## 5. Root-cause status

| Item | Status | Basis |
|---|---|---|
| Brake half caused by CEM→experimental toggles with no lead | **Supported (strong correlation, mechanism consistent)** | 5/5 `cem_stop` events with no lead, 3/3 in segment 22, 5/5 no-lead flips; 79% vs 16% enrichment |
| Exact planner branch that turns the toggle into −0.5 | **Not proven** | Offline replay shows the effect exists for the predicted-speed path. Branch condition not replayed |
| Accel half stuck at about 0 m/s² (speed pinned 2–4 km/h under target) | **Supported** | 26 s no-CEM stretch, binned cmd-vs-aEgo table, kp=ki=0, `actuators.accel == aTarget` |
| Incline as a necessary condition | **Not supported** | Cycle occurs at about −1.7° raw. Uphill adds a −0.3 m/s² offset only |
| `cem_stop` trigger validity (is a stop real?) | **Open, outside T08** | Not examined |

## 6. Severity

- **Comfort / drivability: medium.** Cycle amplitude is small (±1.5 km/h, ±0.5 m/s² for about 1 s), repeats about every 5 s, and only occurs with CEM `cem_stop` and no lead.
- **Safety: low.** It never exceeds the stock ACC max (speed stays under target) and braking is shallow. It hurts the "hold the set speed" expectation: the car sits 2–4 km/h under the set speed for tens of seconds.
- **Frequency: low in this dataset.** About 4 minutes of no-lead near-target driving in 98 minutes of active alpha long. A highway-heavy day would show more.

## 7. Candidate fix (not implemented)

Ordered by confidence. All keep stock ACC max inviolate.

1. **Ignore or debounce CEM `cem_stop` switches when there is no lead and no stop evidence.**
   - Examples: require a minimum dwell, or do not allow a CEM flip to change the cruise-accel input (use the same speed-error basis in both modes).
   - Expected to remove the brake half.
   - Test: replay segments 38-22, 38-35, 2d-37, 39-22 and assert no `aTarget` step below −0.2 within 1.5 s of a `cem_stop` turn-on when `radarState` has no lead and v < target.
2. **Close the loop on WK2 accel (kills the plateau and the incline offset).**
   - Options: a small non-zero `kiV`/`kp` for the WK2 fingerprint, and/or pitch feed-forward in the torque map (`orientationNED[1]` is available and its sign is verified), and/or extend the torque map breakpoints beyond 17 m/s.
   - Needs on-car tuning. Cap the integrator so it cannot exceed the existing accel limits.
   - Test: 20–60 s no-lead cruise at 70 and 100 km/h on level and sloped roads. Target mean `aEgo` within about 0.1 of the mean command.
3. Re-check whether the planner's predicted-speed path should be active at all when v < target and the car is not responding. Replay needs a working planner import.

## 8. Non-findings and limits

- **Downhill coast (`downhill_coast.py`):** not involved. It requires `v_ego >= v_cruise`, but speed is always under target in these episodes. The `CoastDownhills` / `DownhillSpeedSurplus` params are not in the tuning snapshot.
- **Pulse & glide / force coast:** `starpilotCarState.pulseAndGlide` and `forceCoast` are false in all 30,008 qlog frames checked (5 segments), and no wheel actions were logged. The cause is not `coast.py`.
- **SLC / curve ceiling flicker:** `effectiveCap` stays at 70 and `hasEffectiveClusterTarget` stays true from 40.5 s on in segment 22. Curve ceiling was never applied (`curve.applied`, `controlling`, `hasCeiling` all false).
- **Radar lead flicker:** radar `present` is false at the 48.8 s and 54.1 s dips. A far lead (about 100 m, 46 km/h) flickers on and off from 56.8 s, but dips were already running without it. That flicker is T04/T05 territory.
- **`cruise_ceiling.py`:** `above_driver` (ceiling equals driver cruise) is not shown to flap. Not proven either way.
- **Lead-following cycles are not T08.** For example 0000002d-37 at 20–60 s is a ~15 s lead-following cycle with a radar lead at 40–80 m.
- **Small sample.** About 200 s of qualifying data in A and 34 s in B, 11 rlog segments. No stock-ACC baseline for comparison (window C has no no-lead near-set-speed data).
- **Pitch bias:** raw pitch reads about 0.9° low. "Level" in the tables is roughly −0.6° to +1.9° true grade.
- **Timestamps:** index MSK is rlog file mtime. t offsets are seconds from the first `carState` in the segment.
