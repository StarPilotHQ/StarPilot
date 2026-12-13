# T02 — Stock ACC cancel vs StarPilot long engagement

Scope: this topic only. Raw numbers in `evidence.json`. Windows from `route-index.json`: A = alpha long + radar (<21:50), B = visual only (21:50–22:30), C = alpha long off (>22:30). Fingerprint `JEEP_GRAND_CHEROKEE_2019_EU_CRD`.

## 1 Claim

Stock ACC often reports "ACC cancelled" and the dash shows ACC ON but not set, while StarPilot keeps controlling the car. Should engagement stay in sync?

## 2 Evidence

Method: all 308 `rlog.zst` segments decoded. Raw stock state came from bus-0 CAN: `DAS_3` ACC_ACTIVE (bit 21) and ACC_AVAILABLE (bit 20), `DAS_4` ACC_STATE (3 = ACC ready/not set, 4 = ACC active), and `CRUISE_BUTTONS`. I compared them with `carState.cruiseState`, `selfdriveState` and `carControl.longActive`.

**E1. The claim reproduces in A and B, not in C.**

| Window | SD enabled + longActive | Stock ACC_ACTIVE=0 during that time | Stock ACC_ACTIVE=1 |
|---|---|---|---|
| A | 4963 s | **2999 s (60.4%)**; DAS_4 ACC_STATE=3 (ready, not set) | 1964 s |
| B | 906 s | **748 s (82.5%)** | 158 s |
| C | 0 s (alpha long off) | SD enabled with stock inactive: **0.0 s**. SD enabled 1081 s, all with `cruiseState.enabled`=True | 1081 s |

- In A and B, `carState.cruiseState.enabled` is False for the whole time SD is enabled. In C it is True for all of it.

**E2. Stock ACC drops by itself while StarPilot keeps long.**

- 38 events where raw ACC_ACTIVE went 1→0 while `selfdriveState.enabled` and `carControl.longActive` were both true: 30 in A, 8 in B, 0 in C.
- 36 of the 38 had no brake or gas in the −0.5 s to +0.1 s window. None had a CANCEL button press. There were zero `cancel` button events in the whole day, in any window.
- No stock fault bits at the drop: ACC_FAULTED=0, no stock DECEL_REQ>1, COLLISION_BRK_PREP=0.
- swaglog has no `yield to stock` entry for FCW or fault. It only shows `normal`, `stock braking floor`, `disengaged` and 5 `no fresh stock DAS_3`.
- Control after the drop: SD stayed engaged a median of **180 s** (A, max 862 s) and **130 s** (B, max 371 s). Of the 38, 35 lasted ≥10 s.
- How SD finally ended: `pedalPressed` 27, `wrongCarMode` (main off) 5, `canBusMissing` 4, `wrongGear` 2.
- Stock ACC came back on its own in only 13 of 30 (A) and 3 of 8 (B) cases.
- At the drop, `longitudinalPlan` stays on lead/cruise sources and `carControl.actuators.accel` stays small, usually within ±0.7 m/s² and mostly near 0. The drops do not line up with a particular accel level, braking flag or `DECEL_REQ` state of our own DAS_3.
- The stock set speed (`DAS_4`, `carState.cruiseState.speed` / `vCruiseCluster`) is retained after the drop. Examples: 70 kph and 145 kph unchanged 10 s later. So StarPilot keeps following the remembered set speed while the cluster shows "not set".

**E3. When SD is not engaged, stock drops are ordinary.** In A and B, 9 of the 11 stock drops with SD off (A 8/10, B 1/1) coincide with brake or gas; only 2 have no pedal. With SD long active the split is reversed: 36 of 38 have no pedal.

**E4. Window C stays in sync.** A stock cancel is followed by SD disabling within ~20 ms with `pcmDisable/userDisable` (e.g. `0000003b--885e57988e--9`). On brake, `pedalPressed/userDisable` fires. There were 10 `pcmDisable` segments in C and 0 in A or B.
- In C, lateral stays on for about 10 s after a brake-driven stock drop (carControl.latActive true, intent allowedLatch/lateralArmed true, `longActive` false). I read that as AOL lateral-only; I did not trace its end.

**E5. Driver main-switch still tracks.** Every `mainCruise` press made while SD was enabled (A: 3, B: 2) led to `cruiseState.available`=False and SD off within 2 s (`wrongCarMode`).

## 3 Mechanism

1. WK2 alpha long sets `openpilotLongitudinalControl=True` and `pcmCruise=False` (`interface.py`).
2. In `carstate.py` (lines 117–121), with `wk2_2019_long`, `cruiseState.enabled` is forced False and the comment says "stock ACC_ACTIVE is not the owner". `cruiseState.available` still follows DAS_3 ACC_AVAILABLE.
3. `car_events.py` (lines 127, 212): `pcm_enable = CP.pcmCruise`, so `pcmDisable` is never generated from the stock ACC state. In C (`pcmCruise=True`) it is.
4. Panda `chrysler.h` (lines 75–90, 121–135) skips `pcm_cruise_check` when `chrysler_long_control`. It sets `controls_allowed` only from SET+/SET−/RES, clears it on CANCEL or when ACC_AVAILABLE falls, and never looks at ACC_ACTIVE for engagement. Only `chrysler_long_stock_owns()` (FCW, ACC_FAULTED, DECEL_REQ>1, braking beyond the envelope) hands DAS_3 back to stock.
5. `carcontroller.update_jeep_wk2_2019_long` keeps writing DAS_3 as long as `CC.longActive and CC.enabled`, and only yields in the `stock_owns` cases above.
6. `aol.py` / `intent.py` do not participate. `aol_contract.qualified()` returns False when `cp.openpilotLongitudinalControl` is True (line 28), so the AOL axis state in A/B is all False. AOL only applies in C, where stock ACC owns long and AOL arbitrates lateral.

Engagement is therefore designed to be decoupled from stock ACC_ACTIVE in alpha-long mode. The stock ACC state exists only as the "ready" gate (ACC_AVAILABLE). What I could not establish from logs is why stock ACC_ACTIVE falls.

## 4 Root cause

- **Desync (StarPilot keeps control after stock drops): confirmed, by design.** Software engagement ignores `ACC_ACTIVE` in `carstate.py`, `car_events.py` and `chrysler.h`. No code path observes the stock drop.
- **Why stock ACC drops: not proven.** It happens only while OP long is active (36/38 without pedal or button; far fewer drops with SD off) and it is not tied to any stock fault or FCW yield in the logs. Plausible, untested cause: the stock ACC module loses its own closed loop when its DAS_3 is replaced on the bus. This is a hypothesis; the logs do not show it.
- **"ACC cancelled" text is not in the logs.** I infer it from DAS_4 ACC_STATE 4→3 and DAS_3 ACC_ACTIVE 1→0 occurring together. No cluster message, DAS_6/HUD capture or video of the cluster was checked.

## 5 Severity

High (driver-awareness / mode confusion), not a control-loop fault. StarPilot is commanding torque and brake, with panda envelope checks in force, while the cluster says ACC is not set. For about 60% of A's long-active time, the driver's view of "ACC" disagrees with who is in control. Control authority on pedal, CANCEL and main off is unchanged. I saw no safety-envelope violations in this topic's data.

## 6 Candidate fix

In order, smallest first. None of this has been tried.

1. **Visibility, no behaviour change.** When SD is engaged with `longActive` and raw ACC_ACTIVE=0 (or ACC_STATE=3) for more than a short debounce, show a persistent HUD/alert such as "StarPilot long active — stock ACC off", and add a Galaxy/UI indicator. Needs the raw state exposed beyond `cruiseState.enabled` (e.g. a new `carState` field or `starpilotCarState`).
2. **Decide the intended semantics, then enforce them.** Either:
   - (a) stock drop = driver intent to disengage: add a `ret.cruiseState.enabled`-style signal (or a new event) and a panda rule `controls_allowed=false` when ACC_ACTIVE falls from 1 to 0 without our own cancel. Given 38 drops in ~2100 s of A and B, this would turn alpha long into a ~1-minute-per-engage feature unless the drops are fixed first; or
   - (b) alpha long deliberately owns long: keep decoupled and rely on (1).
3. **Root-cause the stock drop before choosing between (a) and (b).** Log DAS_3 as seen by the ESC/ACC module if possible. Test whether the drop rate changes when alpha long yields DAS_3 on a trial basis, and check the ACC module's own cancel reason bytes (not decoded here).
4. If (a) is chosen, mirror the C-window behaviour (`pcmDisable` equivalent) so SD and dash agree. This needs `chrysler.h` plus tests.

## 7 Open questions

- Why does stock ACC_ACTIVE fall with no driver action (rate ≈ 1 per 65 s of stock-active A time)? Radar/ACC internal plausibility, DAS_3 override side effect, or a vehicle-specific ACC timeout.
- Which cluster text appears on the drops, and is it "ACC cancelled"? Needs a cluster capture or driver confirmation by timestamp.
- Should SD restart long when stock ACC re-arms (13 of 30 drops saw stock ACC come back) or stay as is?
- Which device build produced these logs? swaglog shows commit `3594ac673…` on branch `local/wk2-smoke-71-2026-12-09`. It is not in the local repo, so I read the current working tree. If the device ran different Chrysler code, E1–E5 are still valid (they are from logs), but the mechanism section may differ in detail.
- How does the spec treat the 10 s of AOL lateral in C after a stock drop? It is a different, lateral-only question.

## 8 Non-findings

- **Driver CANCEL is not desyncing.** No `cancel` button event appears in any window. By code the panda clears `controls_allowed` on CANCEL (`chrysler.h` line 126–128), but with no CANCEL press in the day's logs I have no log evidence for it either way.
- **Main/ACC_AVAILABLE tracking is fine.** MAIN off disengages SD (`wrongCarMode`).
- **Brake/gas disengage works.** `pedalPressed` ended 27 of the 38 post-drop sessions.
- **Stock FCW/fault handoff did not fire.** No `yield to stock` in swaglog; DAS_3 faults, FCW and `COLLISION_BRK_PREP` were 0 at the drops.
- **`aol.py` / `intent.py` / `aol_policy.h` do not cause this.** AOL is excluded in A/B by `qualified()`; in C its intent only latches lateral and `longActive` was never true.
- **Window C behaves as stock ACC.** `cruiseState.enabled` and SD agree 100% of the time in C (1081 s). The C sample is one ~23 min drive with a single stock drop under SD, so it does not give a rate.
- **Retained set speed is not itself a bug.** StarPilot followed the DAS_4 set speed that the stock system kept after dropping; I did not check whether that is the right ceiling (belongs to other topics).
