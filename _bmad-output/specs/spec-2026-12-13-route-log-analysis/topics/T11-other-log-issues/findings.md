# T11 — Other issues in today's logs (not raised by Alexey)

Topic analyst: T11 only. No code edits, no Param writes, no device access.
Data: `StarPilot-device-data/comma-four/2026-12-13-msk/` (swaglog 456 files, 308 qlog segments, rlog spot checks, `tuning/flm`).
Scratch scripts and pickles: `/tmp/t11/` (not part of the repo).

---

## 1. Claim

Beyond the ten themes already assigned (T01–T10), today's logs contain additional faults that need fixing. Ranked by severity, the top item is a **safety-relevant CAN fault on the Jeep**, and it is almost certainly caused by our own DAS_3 transmissions. It shows up as five complete CAN-bus losses while driving. The remaining items are medium or low.

| Rank | ID | Issue | Severity | Confidence |
|---|---|---|---|---|
| 1 | X1 | Panda bus 0 TX-error → bus-off → total CAN loss at speed, tied to our duplicate DAS_3 frames | **Critical (safety)** | High on the symptom, medium-high on the cause |
| 2 | X2 | Bus-off never self-recovers; controlsd stalls; shutdown hang after the failure | High | High |
| 3 | X3 | GPS almanac is never persisted → about 15 min without a fix after a cold boot | Medium | High on the symptom, medium on the cause |
| 4 | X4 | VASM (spot monitor) is effectively non-functional (99% of inferences stale) | Medium-low | High |
| 5 | X5 | FLM analysis produced no usable evidence and was aborted (`omitted_control_metadata` = 100%) | Low-medium | High |
| 6 | X6 | Smaller items: UI frame rate, clock invalid at boot, uploads/athenad, disk fill, boot-time alert flood | Low | High |

---

## 2. Method and data caveats

1. **swaglog sweep.** Parsed every file; levels by count were INFO 10,653 / WARNING 5,314 / ERROR 261, plus the C++ daemons (pandad/camerad/loggerd), which log with `levelnum`/`funcname` and no `level` key. They were normalised to `*_cc`. One line was unparseable.
2. **Wrong-clock lines.** The first lines of three boots (swaglog 2494, 2516, 2517) carry `created` = 2026-10-15 18:58 MSK. The device RTC was invalid until GPS or NTP corrected it. Sort by file index, not by `created`. The "18:58" bucket in any time histogram is boot noise (see X6).
3. **qlog sweep.** All 308 segments in `route-index.json` were read with `openpilot.tools.lib.logreader`: `onroadEvents`, `selfdriveState` alerts, `pandaStates`, `carState`, `deviceState`, `longitudinalPlan`, `carControl` and `managerState`.
4. **rlog confirmation.** Used for the CAN failure only: `sendcan`/`can` 0x1F4 and `pandaStates.canState0` for `0000002c--…--4`, plus sendcan address lists for A/B/C windows.
5. **Windows.** A = before 21:50 (alpha long + radar), B = 21:50–22:30, C = after 22:30 (alpha long off). Segment times are from the index (rlog mtime). This host's local time zone is not MSK.
6. **FLM.** Read `tuning/flm/*-diagnostics.json`, `latest.json` and `flm-training-report.json`.

Not done: no video review, no live device state, no check of whether the Jeep's own dash showed an ACC/radar fault during X1 (that needs Alexey's recollection).

---

## 3. X1 — Panda bus 0 goes error-passive, then bus-off, then CAN is lost while driving (Critical)

### Symptom (high confidence)

- `selfdriveState` shows `CAN Bus Disconnected: Likely Faulty Cable` (6,371 samples ≈ 10.6 min at 10 Hz). It is preceded by a critical `TAKE CONTROL IMMEDIATELY / CAN Bus Disconnected` (`canBusMissing/immediateDisable`, 200 samples ≈ 20 s). `controlsMismatch`, `locationdTemporaryError` and `canError` fire at the same time.
- Five episodes, all in window A while the car was moving (GPS 6–21 m/s) and openpilot was engaged at the onset:

| # | Route-seg (MSK) | Engaged at onset | CAN dead (approx.) | Notes |
|---|---|---|---|---|
| 1 | `2b`-12…18 (15:06:27 → ~15:12:30) | yes | ~354 s | GPS 7–14 m/s throughout. Recovered only after the manager restart (`2c` starts 15:13). |
| 2 | `2c`-4…7 (15:17:15 → ~15:19:40) | yes (`TAKE CONTROL IMMEDIATELY` 4 s before) | ~133 s | `controls_cycle_overrun` 663 ms at 15:20:07 while dead (X2). |
| 3 | `2d`-51…52 (16:11:43 → ~16:12:20) | yes | ~30 s | `dmonitoringmodeld` SIGKILL'd (-9) during the restart (X2). |
| 4 | `31`-30…32 (16:47:30 → ~16:49:00) | yes | ~102 s | GPS ~20 m/s at onset. |
| 5 | `33`-4 (16:53:45 → ~16:54:30) | yes | ~37 s | GPS 11–15 m/s. |

  Total ≈ 11 min with no CAN at all (`carState.canValid=false`, `canTimeout=true`, `vEgo` frozen at the last value).
- swaglog corroborates all five: `carcontroller: wk2 long: normal → no fresh stock DAS_3, not sending` at 15:06:17, 15:17:15, 16:11:43, 16:47:30 and 16:53:45. Within about 10 s, `CANParser: bus 0 not valid` lists **every** message (STEERING, ESP_1, DAS_3, SPEED_1, …), repeating every 10 s until the restart.
- Panda counters (`pandaStates.canState0`) in the worst segments (e.g. `2b`-13): `transmitErrorCnt` pinned at 253, `errorPassive=true`, `busOffCnt` climbing about 10/s, `totalRxCnt` frozen. Day totals: `busOffCnt` grew by about 26,000 (A 22,989, B 3,177, C 83), `canCoreResetCnt` reached 195, and `txBufferOverflow` reached 71,412.

### What it correlates with (medium-high)

- **Only runs with alpha-long TX are affected.**
  - Window A and window B: per-route bus-off deltas of 869–5,953 per route while engaged.
  - Window C, alpha long off (`sendcan` only 0x292/0x2A6, **no** 0x1F4): +83 bus-offs total, 186 error counts total, no dead time.
  - Drives with no engagement (`2e`, `2f`, `30`, `32`, `34`, `36`, `37`; mostly dashcam mode): 0.
- **Our TX shares the arbitration ID with the stock radar.**
  - Stock DAS_3 (0x1F4) arrives on the same bus at about 50 Hz (`can` src 0 and its src-130 forward).
  - We transmit 0x1F4 on bus 0 at about 100 Hz (6,000 frames/min in `sendcan`).
  - Many of our frames are repeated duplicates, e.g. the same payload 2–3 times.
  - Payload bytes differ from the stock frame (decel/torque fields, counter offset +2/+3).
- **The panda's last error is a transmit-side bit error.** `lastStoredError` is `bit1Error` (and `bit0Error`). Two transmitters with the same ID but different data, in the same slot, produce exactly that. A TX error counter that rides at about 100–135 (the error-passive edge is 128) in a healthy engaged segment, with spikes to 188 → 248 → bus-off, matches TEC +8 per error.
- **The code is explicit about the design.**
  - `opendbc_repo/opendbc/car/chrysler/carcontroller.py` `update_jeep_wk2_2019_long()` states that "our DAS_3 follows each stock radar frame on bus 0 (the radar cannot be blocked)".
  - `chryslercan.create_das_3_long_command()` builds the frame on bus 0 with `counter_offset` 2 or 3.
  - Nothing in the code prevents arbitration overlap.

### Why it matters

- Loss of CAN means loss of all control: openpilot cannot see speed, cruise state or buttons, and cannot send steering torque.
- Possibly the stock side too: the stock radar sees the same errors. Whether ACC or the cluster threw faults is not in these logs and is **to be checked with Alexey**.

### Not proven

- The bit-level collision mechanism is inferred. A scope or a panda `fwd`/loopback diagnostic would confirm it.
- Why windows after 17:00 had very high bus-off counts but no sustained loss is unexplained (no config diff available from the logs).

### Candidate fix directions (analysis only)

1. Stop transmitting a competing 0x1F4 on bus 0. Gate or replace the stock DAS_3 on a bus we own, if the harness allows it.
2. If we must interleave: transmit once per stock frame, only inside the inter-frame gap, and never duplicate.
3. Add a panda-side or card-side guard: if `canState0.errorPassive` or TEC > 96, stop sending DAS_3 and yield to stock (with a visible event) *before* bus-off.
4. Add a regression metric: per-route `busOffCnt` delta and `max(transmitErrorCnt)`. Target 0 in a drive.

Cross-topic note (not concluded): T02 (ACC cancel/desync) and T01 (ACC set sync) should check whether any "cancel" or "set mismatch" events sit at or after these five onsets. They may be consequences of X1.

---

## 4. X2 — Failure behaviour after X1 (High)

1. **No self-recovery.**
   - Once the bus is lost, `busOffCnt` increments every 100 ms (panda retries) but RX stays at zero for minutes. All five episodes ended only when the manager restarted (`2b`→`2c`, `2c`→`2d`, `2d`-52→`2e`, `31`→`32`, `33`→`34`).
   - The user effectively has to key-cycle to get CAN back.
2. **Control-loop stall.** `controlsd.controls_cycle_overrun`, 15:20:07 (segment `2c`-7, during the dead bus): `publish_ms` 659, of which `optional_feedback` is 658.8 ms wall but 0.9 ms CPU, so it was blocked on I/O. A 0.66 s stall of the control loop (nominally 100 Hz) would be dangerous if it ever coincided with an engaged, healthy-bus window. A second overrun at 15:42:18 (54 ms, `learning` phase 36 ms wall) is minor.
3. **Shutdown hang.** `dmonitoringmodeld` exited with -9 (SIGKILL after SIGINT timeout) at 16:12:19, right after episode 3. The next boot's `selfdrived.initialized` reported `timeout=true`, `driverMonitoringState` invalid and `gpsLocationExternal` not at frequency (16:12:23).
4. **Severity of the user-visible alert.** The alert is `Likely Faulty Cable`. That is misleading when the cause is software-induced bus-off, so the user may waste time on hardware.

Candidate fixes:
- Bus-off auto-recovery policy (panda `can_set_speed` / CAN core reset) when `busOff` or `errorPassive` persists for more than N seconds while the harness is `normal`.
- A watchdog on `optional_feedback` blocking.
- Alert text distinguishing software bus-off from a physical cable fault.

---

## 5. X3 — GPS almanac never stored; cold boot needs ~15 min for a fix (Medium)

- pigeond logs `Received NACK from ublox` 51× and `Error storing almanac` 51× (14:25 → 22:55), and `no almanac backup found` on every one of the 20 boots.
- Route `00000039` (21:55 MSK, about 16 min after route `38` ended): `gpsLocationExternal.hasFix=false` for the first **15 segments** (≈15 min; horizontal accuracy 4,294,968 m, i.e. the "unknown" sentinel, or 20 km). A fix appeared in segment 15 and accuracy reached 1–3 m by segment 17. That is close to the ~12.5 min full-almanac download time when neither AssistNow nor a stored almanac is available. A poor-sky-view park (garage) is an alternative explanation the logs cannot rule out, so confidence in the cause is medium-low.
- Most other re-boots had a fix in 4–8 s.
- Other first-fix times: 4.2–25.8 s, with some very poor accuracy (78 m at 16:13).
- AssistNow download over the AGPS proxy also depends on connectivity (many name-resolution failures, see X6).
- Impact: `vEgo` fusion, anything GPS-dependent in speed limit and SLC logic, and trip distance. T09/T10 owners should be aware that window B had no GPS for its first 15 minutes.

Candidate fix: find why the ublox NACKs almanac storage (`pigeond.py`, UBX-MGA-DBD handling) and make backup persistence verifiable. Add a boot-time metric "time to first fix".

---

## 6. X4 — VASM / spot monitor is functionally dead (Medium-low)

- `vasm_monitor` `vasm.status` events: **394** `stale / camera_expired_after_inference` vs **5** `valid / inference_ok`.
- Frame age after inference is 500–695 ms (median 523 ms) against `SOURCE_TTL_NS = 500_000_000` in `openpilot/starpilot/spot_monitor/runtime.py`. Inference takes about 420 ms on core 2 (the little-core pin).
- So essentially every inference result is discarded, and the feature never emits a usable observation.
- It is also running at all: the module header says "Default-off", but the process was started on every boot.
- Candidate fix: raise the TTL budget to match real latency, or speed up inference or move it off the little core. Add a health counter so it cannot silently stay stale.
- Also check why a "default-off" process is running.

---

## 7. X5 — FLM learning yielded nothing and aborted (Low-medium)

- `flm-training-report.json`: `status=fitting`, `samples=22780`, `blocks=0 / required 6`, `retained control windows 0`, `recommendation_count 0`, reason `more_independent_eligible_tracking_required`.
- `diagnostics.json` `analysis_counts` for completed drive `0000003a`: `omitted_control_metadata=22780` (100% of rows), `original_control_metadata_rows=0`, `active_lateral_request_rows=0`, `evidence_drives=0`, `qualified_whole_windows=0`. The analysed drive was window C and had no active lateral requests, so there was nothing to learn from.
- A second, much larger recording (193,656 rows, 67,063 active) hit `analysis_error: Source or settings changed after fitting` and was interrupted at `checking_recommendations`.
- steerlearnerd `FLM skipped unreadable drive …` ×5 (17:36–17:46). Reasons: "Non-torque or changing original vehicle" (3 drives) and "Original recorded vehicle identity or timestamps are missing" (2 drives).
- Net: FLM produced no evidence today. This does not block any safety function, but `ff_gain_left` / `unwind_taper_left` candidates cannot mature while control metadata is omitted from the recording.
- Candidate fix: confirm what `omitted_control_metadata` means for WK2 (recorder not writing it vs. policy omitting it), and fix the vehicle-identity check for the EU CRD fingerprint. Per SPEC, FLM changes are out of scope unless T03 proves they are needed.

---

## 8. X6 — Smaller items (Low), plus what was excluded

### Small items worth a ticket

1. **UI frame rate.**
   - 3,569 "FPS dropped below 60" warnings (median 26 fps; 114 below 20 fps; 6 below 10).
   - `Slow UI frame diagnostic` ×259: draw CPU median 22–26 ms on the road screen, so the UI cannot hold 60 fps.
   - Likely contention with vision_slc and modeld. Not a control path, but it is the noisiest warning in the logs.
2. **Clock invalid at boot (3 of 19 boots).**
   - `System time is not valid, cannot generate token` (prime status and pairing).
   - Boot logs stamped 2026-10-15; 17 `time jumped` warnings.
   - Cosmetic for control, but breaks log ordering and cloud sync until time arrives.
3. **Uploader and athenad.**
   - `upload_failed` 230 vs `upload_success` 621. 155 are `The write operation timed out` and 46 are `commadata2…` read timeouts. Some are name-resolution failures (e.g. 14:58).
   - `athenad.ws_recv.exception` 67×, `ws_send` 6×, `athenad.main.exception` 8×. `netwatch_changed` shows wlan0 down 14 times (hotspot).
   - Uploads run while driving and compete for network and CPU.
4. **Boot noise flagged ERROR.** `selfdrived.initialized` is logged at ERROR level 18× (`alertDebug` and `lateralManeuverPlan` not alive, expected). `fingerprinted` is logged at ERROR 18× (info). `hardwared.slow_phase` `power_save` about 540 ms at 3 boots and `alerts` 501 ms at 20:43:56. These bury real errors and should be downgraded.
5. **Calibration at 0% for the first ~40 min (14:21–14:58).** `Calibrating: 0% / Drive Above 24 km/h` for about 12,700 samples. Calibration only completed at about 15:00 (route `2b`). It is a one-time reset today (no later `Calibrating` alerts), but it blocked engagement on the first four drives.
6. **Disk free space fell from 79% to 39.7%** across the day (rlog + video). Watch the deleter threshold if driving continues.
7. **Memory use** rose from 58% to 76% across routes (still within limits).
8. **FCW "BRAKE!" at 22:53 (route `3b`-17, window C, stock ACC).**
   - `plan.fcw` true once, with lead at 8.8–10 m and ego about 7–8 m/s.
   - `aEgo` swung from −4.2 to +6.7 m/s² in 1 s while `aTarget` was about −1 to −2.
   - Looks like a legitimate close-following warning plus noisy `aEgo`. Review with T05 (large gap) and T08, not a separate fix.
9. **`CANParser: 0x23b CRUISE_BUTTONS checksum failed` at 16:58:53** (once). Probably collateral from the same bus health problem.
10. **Panda `safetyTxBlocked` > 0 in 6 routes** (8–77 blocks, including window C 49). Worth a check that the blocked frames are expected (e.g. steering/long gating at engage edges).
11. **Dashcam-mode drives (about 16 min total).** `dashcamMode` / `startupNoControl` fired on `2e` (4.3 min), `2f`, `32`, `36` (11 min) and `37`. `card.py` sets `CP.passive` when `OpenpilotEnabledToggle` is off (or `dashcamOnly`). The toggle is the most likely cause, but the logs do not show the Param change. Presumably deliberate; confirm so they are not misread as faults.

### Excluded or noted-only (T01–T10 themes)

| Observed | Where it belongs |
|---|---|
| `wk2 long: normal ↔ stock braking floor` (≈126 enters) and `normal ↔ disengaged` flaps (≈159) | T01/T02 (ACC sync / cancel). Note that two of five X1 onsets were preceded by `stock braking floor`. |
| `pcmDisable` 879 events (window C, mostly `3b`-1 and `3b`-21) | T02 |
| `steerFaultTemporary` 46 samples and `steerTempUnavailableSilent` at `3b`-0, `belowSteerSpeed` | T03 (lateral) |
| `jeep_stationary_cap` ×166 and lead1 source dominance (6,108 lead1 vs 15,294 lead0 samples) | T04 (phantom radar) / T05 |
| `accelCmd > 2 m/s²` on `38`-27 and `35`-7 (24 samples) | T08 |
| e2e plan source with `experimentalMode=false` (5 samples, one-frame lag) | not a defect |
| `vision.ru_smoke.speed` ×4,422 and `vision.session_reset` ×73 | T10 |

### Non-findings (checked, clean)

- Fingerprint stable at `JEEP_GRAND_CHEROKEE_2019_EU_CRD` on all 19 boots.
- Panda `faults` empty in every sampled `pandaStates` message; `spiErrorCount` constant at 1; ignition line high except 7 samples. (Harness status and heartbeat were only spot-checked on `2b`-12.)
- `managerState`: no required process stayed down; no non-zero exit apart from the one SIGKILL above.
- Thermals `ok` all day (CPU max 73 °C), no throttling.
- No `accFaulted`, `espActive`, `carFaultedNonCritical` or `vehicleSensorsInvalid` anywhere.
- `vEgo` vs `vEgoCluster` never differ by more than 1 m/s.

---

## Appendix — reproducibility

- Bus-off table: per-segment `pandaStates.canState0` (`busOffCnt`, `transmitErrorCnt`, `errorPassive`, `totalRxCnt`) from every qlog; engaged % from `selfdriveState.enabled`.
- X1 raw proof: `rlog.zst` of `0000002c--b270257b36--4`. 0x1F4 TX/RX interleaving and TEC 100 → 188 → 248 over about 0.5 s before `TAKE CONTROL IMMEDIATELY` at t = 295.2 s.
- Windows C control: `0000003b--885e57988e--5` `sendcan` addresses = {0x292, 0x2A6} only.
- Scripts: `/tmp/t11/{ext,sweep,scan1,scan2,scan3,can1,can2}.py` (scratch, not committed).
