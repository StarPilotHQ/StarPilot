# T09 — SLC offset vs. ACC set-speed ceiling

Analyst: T09 only. No code edits. No cross-topic conclusions.
Data: `StarPilot-device-data/comma-four/2026-12-13-msk/` (308 rlog segments, 19 routes).

## 1. Claim and verdict

**Claim under test:** StarPilot applies the +10 km/h speed-limit allowance to the *max ACC set speed*. Expected behaviour: ACC set is inviolate. The allowance may only apply to the traffic-sign limit, and only when the sign speed is below the ACC set. Only the downhill-coast exception may exceed the ACC set.

**Verdict: REFUTED for this build and these logs.**

- In code the offset is added to the *sign limit*, never to SET. The result is `min(SET, limit + offset)`. `select_cruise_ceiling` returns `above_driver` and discards the cap whenever `limit + offset >= SET`.
- In 5,878 s of engaged longitudinal control, I found no case where the car settled at SET + offset. The largest sustained excess over SET, away from gas-release or SET-change transients, is **4.71 km/h** (1 episode, causes in section 6). Settled overspeed above 5 km/h: **0 rows**.
- The +10 km/h figure is real, but it is the SLC offset schedule applied to the sign. Observed schedule: +5 km/h at a 40 km/h limit, +10 km/h at 60, 70, 80 and 90 km/h limits.
- The only code path that can legitimately exceed SET is downhill coast. Its param `CoastDownhills` defaults to off and is absent from the device params snapshot (section 4).

Two behaviours are close to the claim and worth knowing. Both are *under*-cap transients. Neither is the offset being applied to SET (section 6).

## 2. Scope, data and method

- Paths read: `longitudinal/cruise_ceiling.py`, `downhill_coast.py`, `slc_coast.py`; `speed_limits/{README.md, SPEED_DOMAIN.md, OVERRIDES.md, composition.py, speed_domain.py, planner_host.py}`; planner `selfdrive/controls/lib/longitudinal_planner.py`; `selfdrive/car/cruise.py`; `card.py` (vCruise fields); `plannerd.py` (downhill wiring).
- Logs: for every segment, `carState`, `carControl`, `longitudinalPlan`, `slcState` were joined at the `slcState` tick (20 Hz). Rows are "engaged" when `carControl.longActive` is true (117,560 rows, 5,878 s; window A 4,970 s, window B 908 s; window C has no engagement because alpha long is off).
- `carState.cruiseState.enabled` is false for the whole dataset on this Jeep (alpha long), so it cannot be used as the engagement gate. `selfdriveState.enabled` / `carControl.longActive` can.
- `vCruiseCluster == vCruise` on every engaged row (max diff 0.0 km/h). SET comparisons use `vCruiseCluster`, as the cheat-sheet prescribes.
- Overspeed = `vEgoCluster*3.6 - vCruiseCluster`.
- Episodes were then replayed against full-rate `carState` / `carControl` / `onroadEvents` to find what preceded them.
- Scripts are in `scripts/` (`scan.py` extracts, `an1/an4/an7` summarise, `an5/an6` explain episodes). They read logs only.

## 3. Code trace: where the offset goes

1. `speed_domain.adjusted_limit(limit, schedule)` gives `limit + offset`, clamped to the cruise-speed bounds. This is the only place the offset is applied. The offset comes from the saved `SLCOffsetSchedule` (fixed speed bands).
2. `composition.step` builds the planner coordinate. `to_planner_coordinate` returns `cap = effective_cluster - ego_delta`. `effective_cluster` is `limit + offset`, or the driver's pedal/persistent override contribution, which is itself `<= selected_cluster` (SET).
3. `CruiseCeiling(cap, authority)` is passed to the planner. `select_cruise_ceiling` (lines 38-59 of `cruise_ceiling.py`):
   - `ceiling.speed_mps >= driver_cruise_mps` returns `CeilingDecision(None, "above_driver")`, so the planner keeps the ordinary SET path.
   - Otherwise it returns `applied` and `v_cruise = ceiling.effective_mps`, which is strictly below SET.
4. `longitudinal_planner.update`: `v_cruise` starts at `min(vCruise, V_CRUISE_MAX)`. Every later modification is `min(...)` or `= effective_mps` (ceiling, curve, navigation, wheel coast, force-stop) or `0.0` (force decel). None of these can raise it above SET. The upstream planner (`upstream/planner.py`) uses the same `select_cruise_ceiling`.
5. The only path that can sit above SET is downhill coast. In the planner (lines ~483-500) it requires all of: `downhill_surplus_mps > 0`, speed already >= SET, no lead, no curve/nav ceiling, no SLC ceiling (`cruise_ceiling is None`), not in traffic mode, negative pitch, and so on. `downhill_coast.speed_error` returns `min(0, limit - speed)`, so it only *delays braking*. It never creates positive speed error and does not chase the allowance. The surplus is capped at 25 mph.
6. Function check: I called `select_cruise_ceiling` directly with SET 46 km/h and caps of 45, 46, 56, 70 and 90 km/h. Result: 45 gives `applied` (45.0). 46, 56, 70 and 90 all give `above_driver` with no effective cap. The pytest suite could not run on this Mac because `msgq` `_ipc.so` is not a valid Mach-O here, so the checks above are by direct call and static read.

Conclusion for the trace: the planner has no code that makes `v_cruise > vCruise` other than downhill coast. The claim cannot hold at the planner level.

## 4. Params and configuration

Device snapshot `tuning/params/` (taken 2026-12-13 15:27, only 10 keys):

| Param | Value | Meaning |
|---|---|---|
| `SpeedLimitController` | `1` | SLC enabled |
| `ShowSpeedLimits` | `1` | sign display on |
| `CoastDownhills` / `DownhillSpeedSurplus` | not present | Registered default is `0` / `0.0` (`params_keys.h`; UI default `False`). `read_surplus` returns 0 unless both are saved. Downhill coast is therefore off here. |
| `SLCOffsetSchedule` | not present in snapshot | Schedule inferred from `slcState.offset`: 40 km/h gets +5; 60, 70, 80, 90 km/h get +10 |

Caveat: the params snapshot is a single point in time (15:27). Windows A/B logs run later. I cannot prove `CoastDownhills` stayed off, but the logs show no downhill-coast signature (section 5, item 5).

SLC source in logs: map 83,553 rows (71%), none/unknown 34,007 rows (29%). In those 29% the accepted limit is retained (`status` `unknown`/`stale`), which is the documented "previous accepted limit + current offset" behaviour.

## 5. Log evidence

All numbers are over engaged rows (`longActive`).

1. **Published cap above SET exists and is correctly ignored.** `slcState.hasCeiling` was true with `effectiveCap > SET` on 16,911 rows (845 s). On every one of those rows `isLimitingMaxSet` was false and `overrideBasis` was `none`. In all 16,911 rows `effectiveCap == acceptedLimit + offset` exactly. That is the `above_driver` case: SLC cap published, planner uses SET. 7,882 of those rows are "settled" (engaged >30 s, SET unchanged >30 s, no gas). Ego minus SET on them: median -15.9, p99 +1.35, max +4.71 km/h. Only 56 rows exceed +2 km/h and none exceed +5 km/h. If the offset were applied to SET, these rows would sit near +5/+10.
2. **Offset signature in steady state is absent.** Steady cruise rows (cruise source, no lead, no gas, |a|<0.15, no override, 1,810 rows): ego minus SET has p95 +0.01, median -14.3 km/h. With SLC limiting (1,334 rows) ego minus `limit + offset` has median -2.6, p95 +0.4, max +3.5. Ego minus the raw sign limit has median +7.4 km/h, which *is* the offset applied to the sign, as designed. Ego minus SET on those rows has max +0.07.
3. **`limMax` consistency.** `isLimitingMaxSet` true on 91,641 rows, all of them with `hasCeiling` true (no violations). On these rows the car tracks `limit + offset`, which is below SET.
4. **Overspeed over SET without gas.** Rows with ego more than 3 km/h above SET: 1,009. Of these, only 39 are outside the first 30 s after engagement/SET change, and the max there is 4.71 km/h. All episodes above 5 km/h are post-gas-release decels (section 6.1).
5. **Downhill-coast signature is absent.** Overspeed rows that persist >30 s after engagement and SET change (221 rows with >1 km/h) have a lead present on 218 of them (`hasLead` is true). Downhill coast requires no lead (`not any(lead.present ...)`), so this is not the downhill path. Pitch is mildly negative (median -0.022 rad), and the planner `aTarget` is ≤ 0 or small while the car drifts, i.e. gravity or lead-tracking, not a raised target.
6. **Override paths never exceed SET.** `overrideBasis` `persistent` ("Override speed limit with +", 5,356 non-gas rows) and `wheel` (8,948 rows): ego minus SET max +18.7 and +1.3 km/h respectively. The +18.7 comes from the gas-release episode in section 6.1. `pedal` rows are only 2 non-gas rows.
7. **Cluster/raw SET agree**, so there is no unit or coordinate path for the offset to leak into SET: `vCruiseCluster - vCruise` is 0.0 on all engaged rows.

## 6. Behaviours that look like the claim but are not

### 6.1 Overshoot after a driver gas press (12 of 13 overspeed episodes)

Episodes with ego more than 3 km/h above SET and no gas: 13 in the whole dataset, excess 4.7 to 19.4 km/h. In 12 of them the first engaged row coincides with gas release. Evidence: `gasPressedOverride` in `onroadEvents`, `longActive=0` while `gasPressed=1`, `carControl.longActive` returns within 0.4 s of the episode start. Examples: `00000038--fda4aab1a0--14` (SET 46, ego 65.4 with cap 70, 19.4 km/h over), `00000038--fda4aab1a0--13` (SET 46, ego 64.7, 18.7 over), `00000035--bd5f23f3f8--28`, `--29` (three episodes), `--1`, `--3`, `00000038--fda4aab1a0--49`, `--53`, `00000039--f91cb612fd--23`.

After release, cruise brakes gently (planner `aTarget` -0.5 m/s², observed ego decel about -0.4 to -0.6 m/s²) and takes 10-13 s to return to SET. The car is *above* SET because the driver put it there, not because the offset raised SET. This is the intended accelerator-override family ("Hold the speed you reached", capped at SET by `composition.py`: `min(selected_cluster, ...)`), followed by a slow settle. Nothing here ties the excess to the offset.

Related note: the slow settle means a driver who releases the pedal above SET can spend about 10 s above the ACC set speed, up to 19 km/h over. That is a gentleness choice (ease in `get_cruise_accel`), not offset leakage. If the requirement is a hard ACC max, this is the place the requirement is not met in the strict sense. It is not what the claim describes.

### 6.2 One non-gas overshoot, +4.7 km/h (`00000035--bd5f23f3f8--2`, ~t=60-100 s of the engagement)

SET 43, SLC cap 45 (sign 40 + 5), lead present, pitch -0.06 to -0.09 rad (steep descent). The plan source is `e2e`/`lead0`, not `cruise`. The planned speed trajectory reached 48.0 km/h while `aTarget` was up to +0.68 m/s² and actual accel up to 1.36 m/s². Ego peaked at 47.7 km/h (SET + 4.7, cap + 2.7). The cruise path was not the source. The `e2e`/lead trajectory is not bounded by the cruise ceiling in the logged window. The match with the +5 km/h offset at that limit (43 + 5 = 48) appears coincidental: the cap in force was 45, not 48. I could not prove the cause from logs alone, because `last_cruise_ceiling_status` and `v_cruise` are not logged.

### 6.3 Slow approach to a newly lowered cap

When the accepted limit drops (for example 60+10 to 40+5), the car stays above the new cap for several seconds while braking at about -0.5 m/s² (`ease_slc_braking`). `00000038--fda4aab1a0--23`: SET 70, cap 45, ego 49.6-51.9 km/h for 58 rows. This is a lowered *cap*, not an exceeded SET. Ego never exceeded SET here.

## 7. Where the claim could be partly right (design interpretation)

The claim's wording and the code differ in one respect that is worth stating plainly:

- **Claim wording:** allowance only if the sign speed is below SET.
- **Code:** `cap = limit + offset`, then `min(SET, cap)`. For `limit < SET < limit + offset` the car runs at SET (the offset is partially used, truncated at SET). For `limit >= SET` the sign is ignored entirely. In no case is SET exceeded.

So "allowance applies only if sign speed < SET" and "never override ACC max" both hold. The code is stricter than the claim requires: the allowance is clipped at SET, not just gated by it.

Other things that legitimately take the car away from "SET is a hard ceiling", all driver- or lead-initiated, none offset-related: driver gas override (6.1), lead/e2e acceleration terms (6.2), and downhill coast (off).

## 8. Recommendations, open items, reproduction

**No code change is justified by this claim.** The reported behaviour (offset applied to max ACC set) does not occur in the code or in these logs.

If the owner still wants a hard guarantee, these are the items to consider, in priority order:

1. Add a logged field for the planner's ceiling decision (`last_cruise_ceiling_status`) and the final `v_cruise` fed to the MPC. Today the log cannot distinguish `above_driver` from "no SLC" or prove `v_cruise <= SET` per frame. This closes the 6.2 ambiguity.
2. Decide whether the post-gas settle (6.1, up to ~19 km/h over SET for ~10 s) is acceptable. If SET must be strictly inviolate, the cruise decel limit after pedal release needs to be stronger than -0.5 m/s². That is a policy decision, separate from this claim.
3. Investigate the e2e/lead-source trajectory exceeding SET + cap (6.2) as a separate item.
4. Add a regression assertion (planner level, not just `select_cruise_ceiling`) that `v_cruise <= vCruise` for every non-downhill path. The existing `test_above_driver_cap_leaves_native_path_equal` covers the function only. I could not run the suite on macOS (`msgq` native module not built for this arch), so no test result is claimed.

**Not tested / limits:**

- Window C has no engaged rows, so it says nothing about SLC there.
- Params are one snapshot. `CoastDownhills` history before and after 15:27 is not known.
- `SLCOffsetSchedule` is inferred from `slcState.offset`, not read from params.
- Sign speeds other than 40/60/70/80/90 km/h were not observed (no 50 km/h data, and so on). Behaviour at those limits is from code, not logs.
- Rows with no live SLC source (29%, `source` = none) were only checked for cap-vs-SET consistency, not for source correctness (outside this topic).

**Reproduce:**

```
cd /Users/alexeya/Projects/StarPilot
.venv/bin/python <topic>/scripts/scan.py      # writes /tmp/t09/scan.json (~30 s, 4 procs)
python3 <topic>/scripts/an4.py                # steady-state excess vs SET / cap
python3 <topic>/scripts/an7.py                # settled-overspeed and cap>SET checks
```

Scripts read `/tmp/t09/` and the data root listed above. `scan.py` uses `Pool(4)`.
