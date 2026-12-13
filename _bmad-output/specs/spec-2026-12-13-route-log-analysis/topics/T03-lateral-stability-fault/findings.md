# T03 — Lateral / lane-stability control disabled; navigation toggle "reset"

Analyst: T03 only. No code, Param, or device changes. All times are MSK (Europe/Moscow) on 2026-12-13.
Section layout: the plan file was not in the repo, so sections 1-8 follow CAP-1 in `SPEC.md`
(claim, evidence, mechanism, root-cause status, severity, candidate fix, non-findings), plus a scope/method section.

## 1. Claim

> "Errors caused lateral and lane stability control to be disabled on the vehicle; turning comma navigation off then on in toggles reset the condition."

Split into three testable parts:

- **C1** — Something in the logs corresponds to the car losing lateral / lane-keep / stability function.
- **C2** — The cause is "errors" (faults) rather than normal limits.
- **C3** — Toggling comma navigation (`NavigationEnabled`) off then on cleared it.

## 2. Scope, data, method

- Data: `realdata/` qlog for all 308 segments, rlog for spot checks (`0000002b--12`, `--14`; `0000002e--2`; `00000032--0`; `00000036--3`; `0000003b--10`), and all 456 `swaglog.*` files (17,244 lines). Vehicle: `JEEP_GRAND_CHEROKEE_2019_EU_CRD`.
- Signals read: `selfdriveState` (state, alerts), `onroadEvents`, `carState` (`steerFault*`, `invalidLkasSetting`, `stockLkas`, `steeringDisengage`, `espDisabled`, `espActive`, `canTimeout`, `canValid`), `carControl.latActive/longActive`, `carParams` (per route: `passive`, `safetyConfigs`), `pandaStates` (`canState0/2` error, bus-off, core-reset, rx/tx/fwd counters), `managerState`, `sendcan`/`can` (rlog).
- Time mapping: swaglog `created` for events (the device clock is wrong before GPS sync, so log lines stamped around 18:58 are boot noise). For qlog/rlog the route start comes from the rlog mtime of segment 0 minus 60 s plus offset from the route's first message. Accuracy is about ±2 s on multi-segment routes. Single-segment routes (`2f`, `30`, `32`, `34`, `37`) were cross-checked against swaglog.
- Windows: A < 21:50 (alpha long + radar), B 21:50-22:30 (visual only), C > 22:30 (alpha long off, stock ACC).
- Limits: qlog is decimated (carState/carControl about 10 Hz; pandaStates about 10 Hz). Panda counters are cumulative, so the rates below come from counter deltas. Nothing in the logs shows the instrument cluster, DTCs inside the EPS/ABS/camera ECUs, or the exact param value toggled.

## 3. Evidence

### 3.1 No explicit lateral / EPS / LKAS / stability fault flag appears in `carState`

| Signal | Result over the whole day |
|---|---|
| `steerFaultPermanent` | never true |
| `invalidLkasSetting`, `stockLkas`, `steeringDisengage`, `espDisabled`, `espActive` | never changed from false |
| `steerFaultTemporary` | true once, 22:35:38 to 22:35:43, at boot of route `0000003b` (event `steerTempUnavailableSilent`); cleared by itself in 5 s |
| swaglog `ERROR` with lateral / EPS / torque / lane / stability text | none. ERROR lines are only boot-time `iso-tp` and fingerprint events, `athenad`, `pigeond` (u-blox NACK), `selfdrived.initialized` and `controls_cycle_overrun` |
| swaglog `steerlearnerd` | 3 WARNINGs, "FLM skipped unreadable drive ... Non-torque or changing original vehicle" (17:36 to 17:46), unrelated to faults |

So openpilot's own view never flagged an EPS or LKAS fault. The car-side "lane / stability" disablement (C1) cannot be seen as a `carState` flag. It shows up indirectly, as below.

### 3.2 What did happen: five CAN-bus-0 death events, each killing all car-side messages

Panda `canState0` (bus 0 = car side; bus 2 = camera side, `totalFwdCnt` shows panda forwarding 0 to 2):

| # | Bus 0 starts dying | Bus 0 RX frozen until | Alert / events | Recovery |
|---|---|---|---|---|
| 1 | 15:06:02 (17 core resets in 16 s) | 15:12:11 (354 s) | `canBusMissing/immediateDisable` "TAKE CONTROL IMMEDIATELY - CAN Bus Disconnected" 15:06:17, then `locationdTemporaryError`, `controlsMismatch` | manager cycle 15:12:20 (offroad gap 8.7 s), route `2c` active |
| 2 | about 15:14 (28th reset 15:17:16) | 15:19:29 (133 s) | same set | manager cycle 15:20:02 (33.9 s), route `2d` active |
| 3 | 16:09-16:10 resets; dead 16:11:43 | 16:12:13 (30 s) | same set; swaglog `CANParser bus 0 not valid: 0x102 STEERING, 0x202 SPEED_1, 0x220 EPS_2`, then ESP_1, ORC_1, DAS_3/4, GEAR, BCM_1 ... | cycle 16:12:14, then route `2e` **passive** (see 3.4) |
| 4 | resets 16:27-16:47 (81st at 16:47:30) | 16:49:12 (102 s) | same set | cycle 16:49:13 (route `32` passive), cycle 16:49:24 (route `33` active) |
| 5 | resets 16:50-16:53 (96th at 16:53:46) | 16:54:23 (37 s) | same set | cycle 16:54:24 (route `34` passive), cycle 16:54:26 (route `35` active) |

Total bus-0 dead time was about 656 s (about 11 min). `carState` goes stale during these windows (for example, speed frozen at 38.7 km/h in `0000002b--14`). One more `canBusMissing`/`canTimeout` flag at 22:36:17 (route `3b`) lasted about 1 s. Panda showed no errors then, so it is a one-sample glitch, not an incident.

### 3.3 The bus errors start at engagement and track longitudinal control, not lateral

Exact onset (route `0000002b`, per-second `pandaStates`):

```
15:06:01  controlsAllowed False  bus0 err 0     busOffCnt 0     tx 64/s
15:06:02  controlsAllowed True   bus0 err 139   busOffCnt 106   coreReset 1      (first alpha-long engagement; buttonEnable 15:06:01)
15:06:04  err 453   busOffCnt 315   coreReset 3
15:06:17  err 2539  busOffCnt 1720  coreReset 16   -> canBusMissing
15:06:18  bus 0 RX counter frozen; busOff True; controlsAllowed False
```

Bus-0 counters were all zero before 15:06:02. That was the first engagement of the day (routes `28`, `29` and the first part of `2b` never engaged).

Whole-day split with `carControl.longActive` / `latActive` (qlog, errors per minute on bus 0):

| Window | enabled, longActive | enabled, lateral-only (no long) | tx frames/s on bus 0 |
|---|---|---|---|
| A (alpha long) | 553-582 err/min over about 83 min | 12-36 err/min (about 10 min) | 163 vs 65 |
| B (visual only, still alpha long) | 539-664 err/min over about 15 min | 5-25 err/min | 163 vs 65 |
| C (alpha long off, stock ACC) | n/a | 0-2 err/min over about 18 min | 64 |

Window-level rollup (panda `controlsAllowed`): A and B with `controlsAllowed` = about 490-500 err/min and 189 of 190 core resets; C with `controlsAllowed` = 1.2 err/min and 0 bus-off. The only C-window burst is one 83 bus-off / 1 reset event at 22:45:46 while `controlsAllowed` was False (right after `pcmDisable` at 22:45:34; `safetyTxBlocked` climbing). Not repeated.

`sendcan` (rlog) shows what the extra transmit is. Bus-0 `0x1f4` (DAS_3) goes out at 99/s in `0000002b--12` (alpha long engaged), against 0 in non-engaged `--5` and 31.7/s in window C `3b--10`. `0x292` (LKAS_COMMAND) is steady at 50/s in all three. In window A the stock DAS_3 is still on bus 0. The code comment in `carcontroller.py` `update_jeep_wk2_2019_long` says it directly: "our DAS_3 follows each stock radar frame on bus 0 (the radar cannot be blocked)".

### 3.4 What the car's own lateral / stability ECUs see during the storm

`can` RX rates on bus 0 (rlog), per second:

| Segment | `0x102` STEERING | `0x220` EPS_2 | `0x1f4` DAS_3 |
|---|---|---|---|
| `0000002b--11` (before the storm) | 100 | 100 | 50 |
| `0000002b--12` (storm; segment average) | **24** | **24** | **10.8** |
| `0000002b--14` (bus dead) | 0 | 0 | 0 |
| passive/dashcam `0000002e--2`, `00000036--3` | 100 | 100 | 50 |
| window C `0000003b--10` | 100 | 100 | 50 |

The camera-side copies (src 130) mirror the same collapse, so the stock LKAS camera behind the panda also loses EPS/steering/ESP traffic. The bus-error storm degrades or kills the stock lane-keep / stability inputs. This is the strongest link between "errors" and "lateral and lane stability disabled". The cluster message itself is not in the logs.

### 3.5 Toggles / the "reset"

Manager "offroad cycles" while ignition stays on are 1.2-1.4 s gaps between `killing selfdrived` and `starting selfdrived`. They come from `OnroadCycleRequested` (set by restart-needing toggles: `selfdrive/ui/mici/layouts/settings/toggles.py` `restart_needed_callback`, developer page, Galaxy settings). Observed cycles:

16:12:14, 16:16:35, 16:16:46, 16:16:49, 16:49:13, 16:49:24, 16:54:24, 16:54:26, 17:24:52, 20:44:20, 22:35:34. Longer gaps: 15:12:20 (8.7 s) and 15:20:02 (33.9 s).

Passive ("dashcam") routes: `2e`, `2f`, `30`, `32`, `34`, `36`, `37` have `carParams.passive = True`, `safetyModel = noOutput`, alert `dashcamMode` / `startupNoControl`. Everything else is `passive = False`, `safetyModel = chrysler`.

In `selfdrive/car/card.py:332-333`, `passive = not controller_available or dashcamOnly`, and `controller_available = CI.CC is not None and OpenpilotEnabledToggle and not CP.dashcamOnly`. For this Chrysler platform `dashcamOnly` is false and the car controller exists, so a passive start means `OpenpilotEnabledToggle` was false at that card start (inferred from code, not read from the device).

Pairs in the data:

- 16:12:14 passive (`2e`), then 16:16:35 (`2f`, passive), 16:16:46 (`30`, passive), 16:16:49 active (`31`).
- 16:49:13 passive (`32`), 16:49:24 active (`33`).
- 16:54:24 passive (`34`), 16:54:26 active (`35`).
- 17:24:52 passive (`36`), stayed passive through the ignition-off at 17:36:40, still passive at 20:43:21 (`37`), then 20:44:20 active (`38`).

In passive routes the bus is healthy: bus 0 `STEERING` / `EPS_2` at 100/s, `DAS_3` at 50/s, bus-0 error counters constant, vehicle moving (mean 54 km/h in `2e--2`, 44 km/h in `36--3`). That is the stock-driver-assistance state the toggle text promises ("Disable to use your car's stock driver assistance").

Navigation itself: `managerState` shows `navd` and `mapsd` `running = False` in every route of the day, and swaglog has zero `navd` / `mapsd` start lines. `NavigationEnabled` was therefore false the whole time anything was onroad. `navigationd` and `navtilesd` (always-run) were up throughout. The navigation toggle (`BigParamControl("navigation (alpha)", "NavigationEnabled")` in `selfdrive/ui/mici/layouts/settings/developer.py:118`) has no `toggle_callback`, so it does not request an onroad cycle and does not touch CarParams or panda safety.

## 4. Mechanism (what the evidence supports)

1. At engagement with WK2 alpha longitudinal, openpilot sends `DAS_3` (0x1f4) at about 100/s on bus 0 while the stock radar/ACC ECU still sends its own `DAS_3` on the same bus (not blockable). Bus-0 TX rises from 64/s to 163/s.
2. Bus 0 error counters, bus-off count and CAN-core resets grow at about 500-650 errors/min (hundreds of bus-offs per minute, core resets every few seconds in bad stretches). EPS_2 / STEERING / ESP / DAS RX on bus 0 fall to about 24% of nominal and are forwarded at the same degraded rate to the stock camera on bus 2. Stock lateral/LKAS and stability inputs are corrupted.
3. After some minutes (5 events today) the panda stays in bus-off. All car frames stop (`canBusMissing`, `controlsMismatch`, `locationdTemporaryError`). openpilot disables immediately and the car's own modules are cut off from each other through the panda until restart.
4. The only recovery observed is a manager offroad cycle: a restart-needing toggle (`OnroadCycleRequested`). This restarts card/pandad, resets the panda safety mode and CAN core. Bus 0 resumed in routes `2c` and `2d` and in the passive routes.
5. The toggle pairs 16:12-16:16, 16:49 and 16:54 produced one passive start followed by an active one. The mechanism that fits is `OpenpilotEnabledToggle` off, then on. It is not `NavigationEnabled`, see 3.5.

## 5. Root-cause status

| Item | Status |
|---|---|
| A bus-0 CAN error storm correlates 1:1 with alpha-long (`longActive`, DAS_3 TX) and not with lateral | **Confirmed** (counters, per-second onset, `sendcan`, `can` RX collapse) |
| It disables openpilot lateral/long and, through the panda forwarding path, degrades or cuts the stock lateral/stability inputs on the car | **Confirmed for the CAN layer**; the car-side fault light/message is **not observable** in the logs (inferred) |
| Exact electrical cause (same-ID DAS_3 collision vs panda TX error handling vs bus load) | **Probable** (high on "DAS_3 dual-transmit on bus 0", unproven at frame level) |
| "Turning comma navigation off/on reset it" | **Not supported as stated.** The reset is the onroad cycle from a restart-needing toggle. The off/on pattern fits `OpenpilotEnabledToggle` (passive then active). Navigation had no process running and no cycle effect. Which toggle the user physically pressed is **not recoverable from logs** |
| Lateral absent for long stretches | **Explained, not a fault** (see 8) |

## 6. Severity

**High / safety-relevant.** Five hard CAN losses in about 1.6 h of alpha-long engagement (about 11 min dead bus), each with an immediate-disable alert. The car's stock lane/stability inputs are degraded for minutes before the loss (3.4). Both the dead-bus state and the following manual toggle workaround happened while the car was moving (speeds above 38 km/h in the stale data, 54 km/h in passive segments). The "Likely Faulty Cable" alert text points the driver at the wrong cause.

## 7. Candidate fix (not implemented)

Ordered by safety value. Module hints only; the downstream fix plan merges overlaps with other topics.

1. **Stop the storm at its source.** `opendbc_repo/opendbc/car/chrysler/carcontroller.py` `update_jeep_wk2_2019_long` plus the chrysler safety `DAS_3` TX rules. Do not transmit a second `0x1f4` onto bus 0 while the stock radar `0x1f4` is live, or transmit only when it cannot collide. Check the transmit path against the 99/s observed against stock 50/s. Needs bench validation. Hand off to the longitudinal topics for the WK2 long design; T03 only records the dependency.
2. **Bus-health watchdog.** Read `pandaStates.canState0` (busOffCnt / totalErrorCnt / canCoreResetCnt deltas) in `card.py`. If errors exceed a small per-second threshold while `longActive`, drop alpha-long DAS_3 TX immediately and raise a specific alert such as "CAN bus errors - longitudinal disabled", while keeping stock ACC authority. This turns a 3-6 min total loss into a graceful stock-ACC fallback.
3. **Alert correctness.** Add a differentiated `canBusMissing` text when `canState0.busOff` and a preceding error storm are observed, so the driver does not chase a cable.
4. **Recovery without user toggling.** Optional: on dead bus with ignition on, allow a controlled panda CAN core / safety re-init, with a hard cap so it never re-engages alpha long automatically.
5. **Passive-state visibility.** Persisting `OpenpilotEnabledToggle` = false across an ignition cycle left the car in dashcam mode for 3 h 19 min (17:24 to 20:44), with only a `dashcamMode` alert. Consider a clearer persistent indicator. Out of scope for T03 beyond the note.
6. **Evidence for the next occurrence.** Ask for the exact cluster text, and read ABS/EPS/camera DTCs offroad right after an event. Log `canState0` deltas into a small custom message so a future review does not depend on `pandaStates` decimation.

## 8. Non-findings and confounders

- **No EPS / LKAS / ESP fault flag from the car** ever reached `carState` (3.1). The single `steerFaultTemporary` at 22:35:38 was a 5 s boot transient, with no engagement.
- **Missing lateral is mostly a speed limit, not an error.** `minSteerSpeed` is 17.5 m/s (63 km/h). During `sd.enabled`, `latActive` was false for 5,533 of 7,709 s (72%), and 99% of that time `vEgoCluster` was below 63 km/h. `belowSteerSpeed` ("Steer Assist Unavailable Below 63 km/h") was raised only 7 times (15:43:11, 16:27:07, 16:51:26, 17:23:46, 20:54:25, 22:00:21, 22:41:49). Stock lateral/LKAS behaviour in these stretches is the car's, not a fault. This is likely to feel like "lateral disabled" without any error.
- **`steerOverride`** (driver steering input) accounted for about 15% of enabled time with no lateral and is normal.
- **`ldw`** (15 times, "Lane Departure Detected") and **`laneChange`** / `preLaneChange*` alerts are normal openpilot behaviour, not faults.
- **`dashcamMode` / `startupNoControl`** routes (`2e`, `2f`, `30`, `32`, `34`, `36`, `37`) are passive by toggle, not by CAN failure. The CAN bus was healthy in all of them (3.5). Both 2e and 32 started within 1 s of a dead-bus event (cycle caused the passive start, not the bus).
- **Window C (alpha long off)**: zero bus-off and 1.2 err/min with `controlsAllowed`; one isolated 83 bus-off burst at 22:45:46 with `controlsAllowed` False after `pcmDisable`, and the 22:36:17 one-sample `canTimeout`. Neither evidences the storm.
- **swaglog noise ignored for T03:** `FPS dropped` (3,314), `athenad`/`pigeond`/`uploader` timeouts, u-blox NACKs, time-jump entries, `vasm.status`.
- **No cross-topic conclusions drawn.** The alpha-long `DAS_3` TX is cited only as the traced source of the CAN errors; behaviour of the longitudinal controller itself (gap, rubberbanding, ACC sync) is left to other topics. `wk2 long: normal -> stock braking floor` / `disengaged` flips in swaglog (over 500 lines) were not analysed here.

## Appendix — key numbers

- Storm onset: 2026-12-13 15:06:02 MSK, route `0000002b--295c308aee`, segment 12.
- Core resets (bus 0): 195 by final counter; 190 observed as in-route deltas (158 in A with `controlsAllowed`, 31 in B with `controlsAllowed`, 1 in C); the rest fall between routes.
- Bus-0 dead events: 15:06:17, 15:17:16, 16:11:43, 16:47:30, 16:53:46.
- `canBusMissing` in `onroadEvents`: 6 (5 real, 1 glitch at 22:36:17).
- Passive routes: `2e`, `2f`, `30`, `32`, `34`, `36`, `37`.
- Engaged time (`selfdriveState.enabled`): 7,709 s; `latActive` true: 2,176 s.
