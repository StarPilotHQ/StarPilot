# Pre-AP Model S port notes (`preap-model-s`)

Integration keeps the native Panda interrupt-rate veto and the shared 30 ms AOL freshness limit. The historical notes below describe the original port.


Car: 2014 Tesla Model S P85, pre-Autopilot, comma 3X. Pedal interceptor on bus 2 (0x551/0x552, sum checksum),
Bosch radar retrofit on bus 1 fed by the panda, newer SCCM retrofit.

## References

| Role | Repo and commit | Notes |
|---|---|---|
| Base | `StarPilotHQ/StarPilot` `testing` @ `0db704125` | Branch point. PRs target `testing`; it was 32 commits ahead of `stable`. |
| Primary | `NotAutopilot/openpilot` `naponsp-alpha` @ `e702d13397`, opendbc `81799e45e`, panda `649a6281f` | The commit named in `naponsp-alpha-prebuilt`'s `build.json`. The prebuilt's first commit (`5813362a4e`) has an opendbc tree identical to this pin. |
| Primary, device delta | `naponsp-alpha-prebuilt` @ `7eb09d2a7` | Five source-form commits on top of the build. Two are driving-relevant and neither is ported; see "NAP prebuilt-only changes". |
| Secondary | `IRIT-able/bogpilot-openpilot` `fix/preap-all` @ `9ed906a641` | Used to fill gaps and wherever it is stricter. The only branch with real drives on this car. |

## NAP prebuilt-only changes (`5813362a4..7eb09d2a7`)

| Commit | Change | Driving-relevant | In the port |
|---|---|---|---|
| `04c113384`, `757af40a3`, `c4739e370` | Upside-down radar option: `yRel` and `yvRel` negated when `/data/nap_params.json` has `radar_upside_down`; JSON re-read on change; reboot prompt in the UI | Yes, if the radar is mounted upside down | **No.** BogPilot `9ed906a641` has no such option and its logged drives on this car show radar leads matched to camera leads, so this radar is mounted the normal way up. |
| `2588137b8` | MADS waits up to 200 control samples (about 2 s) for the panda's first lateral grant before giving up; a loss after the grant is still immediate | Yes: first-pull engagement | **No direct port.** MADS does not exist here. StarPilot's equivalent wait is 200 ms (`car/tesla/preap/aol.py` `native_observation`), unchanged. If the first pull ever fails to engage on the car, this is the number to compare. |
| `04c113384` | Pedal calibration tool fix (`calibrate_pedal.py`: interceptor state only checked in one phase), panda heartbeat in the tool transport | No (offroad tool) | No. StarPilot has no calibration tool; it reads `NAPPedalCalibFactor` / `NAPPedalCalibZero`. |
| `04c113384`, merge `7eb09d2a7` | Radar VIN-learn tool (`vin_learn_radar.py`), settings UI | No (offroad tool) | No. |
| `04c113384` then `5700b9f16` | `qcomgpsd` added to selfdrived's ignored processes, then reverted | No (net zero) | No. |

So the reference for driving behavior is `e702d13397` with no prebuilt-only change carried over.

## Reference branch tips checked 2026-11-23

| Branch | Pinned | Tip now | What changed |
|---|---|---|---|
| BogPilot `fix/preap-all` | `9ed906a641` | `9ed906a641` | Nothing. The other pre-AP branches on that remote are ancestors of it or older lines. |
| NAP `naponsp-alpha` | `e702d13397` (opendbc `81799e45e`) | `78085a377` (opendbc `d1793c10`), three commits, 2026-09-08 to 09-10 | (1) Seat belt read from `SDM1` with a 1 s age limit instead of hard-coded latched: the port already does this. (2) Hands-on disengage level configurable through safety param bits 8-9, default still 2: the port uses 2. (3) "wait for initial lateral permission": the MADS change already listed under prebuilt-only. (4) Pedal calibration tool sessions reworked (when values are saved, output disabled before saving). The runtime pedal code, the calibration transform (`zero - 1/factor`), VirtualDAS and the panda's pedal rules are unchanged. |

Nothing in the port needs to change for these. Not ported: the configurable hands-on level.

## Evidence from logs recorded with faulty hardware

The owner reports that some logs were recorded with a radar that was not working and possibly a badly calibrated pedal.

- Radar: routes up to `0000001a` are the period in which the radar raised its VIN alert (not usable); from `0000001c` on it
  worked. Of the two mid-drive radar reboots, one (`00000009`) is from the faulty period, with the radar already reporting
  a hardware fault. With a working radar the evidence is **one** reboot in 4.8 radar-hours (`00000021`). The reboot
  signature and its 5.54 s init time are the same in both. The 8 s fault limit rests on that duration; the "2 silences in
  600 s" window rests on very little data.
- Pedal: everything the panda checks on `0x552` is raw sensor data and does not depend on the pedal calibration: the
  channel relationship (median residual within 0.11 units of the fitted line in each of the 43 routes, slopes 0.0074-0.0103),
  the sensor floors, checksum, counter and interceptor state. The calibration values in use during those drives are not
  recorded in the logs. Anything expressed in DI (gas pressed above 2 DI, the earlier "channel 2 reads as pressed on 1 % of
  frames") depends on a calibration that cannot be verified from the logs.
- The idle and engage wire sequence taken from the logs is also what BogPilot's current code does (silent while idle,
  disabled frames to wake the interceptor from its timeout or startup state, enabled frames only in state 0).

## Approach

StarPilot `testing` already had a pre-AP Model S stack (platform `TESLA_MODEL_S_PREAP`, safety mode 39). It is an older
adaptation of the NAP code to StarPilot's architecture (AOL instead of MADS, a USB startup capsule for pedal calibration).
Per the owner's decision (2026-11-21) there is one stack: StarPilot's existing pre-AP slot is updated to NAP's current
behavior and to this car, instead of adding a second platform. Nobody is known to drive StarPilot pre-AP today, so its
previous pre-AP behavior is not preserved where it conflicts with NAP. Non-pre-AP cars must be unaffected.

Safety rule used for every conflict: follow NAP's model; keep BogPilot's behavior where it is stricter; keep StarPilot's
own extra checks where this car's logs satisfy them. Anything removed is listed under "Checks removed".

## Findings on unmodified StarPilot (`0db704125`) against this car's logs

| Check | Result | Evidence |
|---|---|---|
| CAN fingerprint | No match on any route | 19 bus-0 addresses missing from the dict; GTW `0x227` is 5 bytes here, 4 in the dict |
| Pedal `0x552` two-channel agreement (limit 0.203) | 956 of 5,927 frames pass on `00000021` segs 0–1; median mismatch 0.71 | `safety/modes/tesla_preap_pedal.h` `tesla_preap_pedal_feedback`, `car/tesla/preap/pedal_contract.py` `PedalFeedback.observe` |
| Radar status `0x301` | Car sends 6 bytes; StarPilot DBC and parser filter expect 8 | `dbc/generator/tesla/tesla_radar_bosch.py` (`BO_ 769 ... 8`), `car/tesla/preap/radar.py` |
| Radar alert matrix `0x501` | Not parsed | `car/tesla/preap/radar.py` |
| Stalk `0x45` CRC and counter | CRC valid on 1,243/1,243 frames; counter continuous | StarPilot's checks can stay |
| Radar VIN feed | VIN fed on `0x2B9` equals the car's own `0x405` VIN on anchor drives | StarPilot's plain `0x405`→`0x2B9` copy works for the current radar pairing |

## Changes

### 1. Fingerprint (criterion 2)

- `opendbc_repo/opendbc/car/tesla/fingerprints.py`: second `TESLA_MODEL_S_PREAP` CAN fingerprint entry.
  Source: this car's logs (bus-0 union over all 44 routes, segment 0 plus a mid-drive segment), merged with the existing
  entry so addresses never seen in the sampled segments are still tolerated. `0x227` length 5.
- `opendbc_repo/opendbc/car/tesla/tests/test_preap_stock.py`: the uniqueness test now covers both entries.
- Reference handling: neither reference CAN-fingerprints this car. NAP forces the platform with the `NAPForcePreAP` param
  (`nap:openpilot/selfdrive/car/card.py:74`); its CAN dict is the same one StarPilot had. BogPilot detects it from a
  chassis signature plus "no Mobileye frames on bus 2" plus pedal present (`bog:opendbc_repo/opendbc/car/tesla_ap1/preap/detection.py`).
  StarPilot's pedal profile refuses fixed fingerprints (`car/tesla/preap/pedal_profile.py` `qualified`), so a real CAN
  match is required and a forced platform was not ported.
- Result: 44/44 routes fingerprint as `TESLA_MODEL_S_PREAP` from segment 0 and from a mid-drive start
  (`can_fingerprint` only; the FW-query half of `fingerprint()` needs a live car).

### 2. Radar retrofit receiver

Files: `opendbc_repo/opendbc/car/tesla/preap/radar.py` (rewritten), `preap/radar_valid.py` (new), `preap/radar_table_freeze.py` (new).

| Piece | Source | Notes |
|---|---|---|
| Track lifecycle: hold a slot through 2 missed cycles as an estimate, new track ID when a slot jumps > 10 m or > 10 m/s | NAP `opendbc/car/tesla/radar_interface.py` (`BoschTrackLifecycle`) | Replaces StarPilot's drop-on-first-miss. BogPilot also drops at once; NAP is the primary reference here. |
| Point filter (`Index == Index2`, `Tracked`, `0 < LongDist <= 250`, `ProbExist >= 50`, both halves fresh since the last trigger) | Same in all three | Unchanged |
| `RADC_HWFail` -> `radarFault` | All three | NAP's and BogPilot's "ignore HW fail" params are **not** ported (stricter). |
| `RADC_SensorDirty` -> `radarUnavailableTemporary` | NAP | StarPilot and BogPilot ignored it. |
| Frozen table (>= 4 points unchanged for 40 cycles) together with `RADC_SGUFail` -> `radarFault` | NAP `preap/radar_table_freeze.py`, copied unchanged | BogPilot only withholds points in this case. On the logged wrong-donor-VIN drives this raises `radarFault` from about 13-15 s after start, as NAP would. On healthy drives it never fires (0 cycles on `00000021`, `00000024`). |
| **Radar-valid gate**: points reach radard only while VALID | BogPilot `tesla_ap1/preap/radar_valid.py`, copied with behavior unchanged | **Gap fill where BogPilot is safer.** NAP (`e702d13397`) never reads `0x501`: `radar_interface.py` has no reference to it, and `preap/radar_donor_vin.py` only looks at the VIN bit to start a VIN read. So NAP keeps using points after the radar flags `espMIA`/`gtwMIA`/`sccmMIA`/`bdyMIA` or after the panda stops feeding it. That behavior is not carried over. |
| Radar silent (no cycle trigger), tiered | Owner decision 2026-11-23; BogPilot for the first tier | See "Radar silence" below. The gate is evaluated on every call, including calls without a radar cycle, as in BogPilot. The frozen-table count is not reset by a silence (NAP). |
| A target the radar itself withdraws (untracked, range outside 0-250 m, `ProbExist` < 50) is dropped on that cycle | BogPilot | NAP holds it two more cycles. The two-cycle hold is kept only for an incomplete cycle (a half missing, or halves whose index does not match). |
| No points while the parser is invalid | BogPilot | NAP publishes them with `canError`. |
| Status frame `0x301` accepted at 6 or 8 bytes | This car's logs (6 bytes); NAP's DBC says 6 | StarPilot's filter required 8, so status was never read. The shared generated DBC is left at 8 because the HW1 platform uses it too; all `0x301` signals sit in the first 48 bits. |
| Frozen startup context, per-address length filter, offset from the context | StarPilot | Kept. |

Not ported: NAP prebuilt's upside-down radar option. BogPilot `9ed906a641` has no such option and produced radar-matched leads on
this car, so the radar is mounted the normal way up.

Real-drive check (`work/probe/radar_replay.py`, logged CAN through the new receiver):

| Route | Condition | Result |
|---|---|---|
| `00000021` segs 3-6 | healthy | 2,436 of 2,537 cycles with points (BogPilot logged 2,472 of 2,641); no radar fault |
| `00000021`, `00000024` segs 0-1 | boot | PENDING, then NO_ECHO until the panda feed starts, then VALID; no radar fault |
| `00000012` | radar raising `vinValidity` | 0 points, gate F2 (`vinValidity`), same as BogPilot |
| `00000000` | radar never fed | 0 points, gate NO_ECHO then F1, `bdyMIA,espMIA,gtwMIA,sccmMIA` set |

Tests: `car/tesla/tests/test_preap_radar_valid.py` and `test_preap_radar_valid_bits.py` (BogPilot's gate tests, imports changed;
its tests of its own radar interface, card and pull FSM are replaced), `test_preap_radar_table_freeze.py` (NAP, unchanged),
`test_preap_radar_gate.py` (new, end to end). Existing StarPilot radar tests were changed where they asserted behavior this
port replaces: immediate track retirement (`test_preap_radar.py`, `test_preap_radar_receiver.py`) and immediate point
return after a hardware fault (`openpilot/starpilot/car/tesla/tests/test_radar_pipeline.py`).

Safety review of `5e1ba5161` found three blocking issues in the gate wiring and silence handling (gate only evaluated on
radar cycles; stale tracks left in radard during silence; silences resetting the frozen-table count). All three are fixed in
the following commit, with tests. Known remaining differences from that review: BogPilot's radard `StuckTrackFilter` is not
ported, and BogPilot drops a slot the radar marks invalid at once where the port (as NAP) holds it for two cycles.

Second review (of `1723915c6`) found two more blocking gaps in surrounding code; both are fixed in the next commit:

| Finding | Fix | Source |
|---|---|---|
| Parser timeouts were NAP's (status and points listed at 8 Hz = 1.25 s) where BogPilot's are shorter | Status listed at 10 Hz (1.0 s timeout), points at 16 Hz (0.625 s) | BogPilot `tesla_ap1/radar_interface.py` |
| BogPilot's `StuckTrackFilter` missing (a track whose range stays within 0.2 m with |vRel| <= 0.13 m/s for 5 s while ego speed changes >= 3 m/s is not a road object) | `car/tesla/preap/radar_filters.py`, copied; applied in radard | BogPilot `tesla_ap1/preap_radar_filters.py` |
| radard treated held (unmeasured) points as measurements and kept tracks as long as the receiver repeated them | `openpilot/starpilot/car/tesla/preap_radard.py`: NAP's pre-AP radard path. Kalman step from the observed radar interval, unmeasured points skip the filter update, tracks dropped 0.5 s after the last `radarTracks` message, vision-to-track association with distance/lateral/velocity gates and incumbent retention, `radarState` validity independent of the `radarTracks` rate | NAP `openpilot/selfdrive/controls/radard.py` (`_update_preap`, `LeadTrackAssociation`) |

`selfdrive/controls/radard.py` is shared code. The change is one constructor flag (`tesla_preap_radar`, default off) and three
`elif` branches behind it; `is_preap_radar(CP)` is true only for brand tesla, `TESLA_MODEL_S_PREAP`, radar available.
Tests: `openpilot/starpilot/car/tesla/tests/test_preap_radard.py` (NAP's eight radard scenarios adapted, plus empty-message
drop, stuck track withheld end to end, other cars unchanged), `car/tesla/tests/test_preap_radar_stuck_tracks.py` (BogPilot's).

Third review (of `7a8f3acf6`) found four blocking items, fixed in the commit after it:

| Finding | Fix |
|---|---|
| Withdrawn targets held for two cycles (NAP) where BogPilot drops at once | Dropped at once; see table above. The two tests that had been changed to expect the hold assert immediate retirement again (`test_preap_radar.py`); the incomplete-cycle hold keeps its own test (`test_preap_radar_receiver.py`). |
| `radarState` validity ignored `radarTracks` (NAP) | `sm.all_checks()` as BogPilot. As radard polls `modelV2`, the `radarTracks` rate floor is 8 Hz; this radar sends 8.7-16.7 Hz. |
| Radar `canError` only soft-disabled (StarPilot maps it to `radarFault`); both references disengage at once | `selfdrived.py`: for `TESLA_MODEL_S_PREAP` only, radar `canError` raises `canError` (immediate disable). Other cars unchanged. StarPilot's text for that event is "Unknown Vehicle Variant". |

#### Upside-down radar (`NAPRadarUpsideDown`, owner request 2026-12-02)

NAP added this after our reference tip (naponsp-alpha-prebuilt `604d9e01c`/`757af40a3`/`c4739e370`). Persistent BOOL, default off.
When on, `preap/radar.py` builds `yRel = -(LatDist + offset)` and `yvRel = -LatSpeed`, exactly NAP naponsp-alpha-prebuilt
(`radar_interface.py:279,282` there). The offset is negated with the position, so a NAP-tuned `NAPRadarOffset` /
document offset keeps its numeric meaning but **acts mirrored** while this setting is on. Note: NAP's `nap-dev` opendbc
(`851e9e1c`) uses the other convention (`-LatDist + offset`); an offset tuned on that build would need its sign flipped.
Also, naponsp-alpha-prebuilt stores the flag only as `radar_upside_down` in `/data/nap_params.json` (no `NAPRadarUpsideDown`
param there); nap-dev uses the param. A device set up on naponsp-alpha-prebuilt therefore has no param, and this port runs
unflipped until `NAPRadarUpsideDown=1` is set explicitly (the startup record shows `radar_upside_down`).
Off or unset: output unchanged (byte-identical test). Read once at startup by `radar_settings.read_radar_settings` (both the
legacy `NAPRadar*` path and the `TeslaPreAPRadarConfig` document path, only when the radar is used), recorded in `sources`,
frozen into the radar startup context (`PreapRadarStartup.upsideDown`, absent = false) and logged as `radar_upside_down`
in the startup record. Fail-safe: an unreadable or non-0/1 value makes the radar configuration invalid (dashcam-only, as an
invalid offset does), never a guessed orientation. Changing it needs a restart. No UI toggle: StarPilot's radar rows edit
the `TeslaPreAPRadarConfig` document, not `NAPRadar*` params. Every consumer of lateral radar data (radard matching,
low-speed override, lead selection) reads the decoded points, so none bypasses the flip.

### Radar silence

Cause, from the logs (`work/log-analyst/radar_gaps_all.csv`, all 45 radar routes, 10.1 h radar-active): the radar reboots
itself. Both mid-drive silences (`00000009` seg 19, 5.659 s; `00000021` seg 6, 5.681 s) show every radar frame stopping at
once, `0x631` (init sync) at 2 Hz for 5.54 s (the same to 0.3 ms in both), then the radar back with power-up state. The panda
feed was complete and byte-correct before and during both (no gap over 11 ms on a 100 Hz source, echoes equal to sources);
bus 0 had no errors; the radar raised no missing-module bit beforehand. It is not a panda feed gap. What makes the radar
reset (its firmware, its supply, interference) cannot be told from the logs. There is no other mid-drive gap between 0.16 s
and 1.8 s anywhere; boot gaps (1.8-2.2 s, before the feed starts) are the only other ones.

| Silence | Behavior | Value from |
|---|---|---|
| > 0.45 s | Tracks and VALID dropped, empty error-free `radarTracks` every 5th call: radard drops its tracks and follows camera leads. No error. | BogPilot |
| > 1.0 s | `starpilotCarState.preapRadarStatus = 2`: "Radar Silent / Using Camera Lead", warning only. Status 1 ("Radar Not Ready") while the gate is closed for any other reason, as BogPilot's `preapRadarNotReady`. | Owner |
| > 8.0 s (owner accepted 2026-11-23) | `radarFault` (soft disable, no entry) until the radar is back. Also applies to a radar that never speaks after startup. | One reboot is 5.66-5.68 s; 8 s is 40 % above it. |
| 2 silences within 600 s (owner accepted 2026-11-23) | `radarFault` while both are inside the window. | Observed: never more than one per route, 0.2 per radar hour. |

After a silence the points return only when the gate has been VALID-eligible for 2 s again.

No radar data older than 0.5 s is used anywhere (fourth review): the drop starts at 0.45 s so the empty message is out
before radard's own 0.5 s limit; a slot the receiver holds as an estimate is dropped once its last real measurement is
0.5 s old (receiver and radard both enforce it, neither reference does); frame halves received before a silence are not
counted as a fresh cycle after it.

Radar errors reach selfdrived for this car whenever the radar retrofit is configured, with or without pedal
longitudinal (NAP; BogPilot and StarPilot only with openpilot longitudinal): `canError` -> immediate disable, `radarFault`
-> soft disable. Test: `openpilot/starpilot/car/tesla/tests/test_preap_radar_events.py`.
`preapRadarStatus @40` is a new `StarPilotCarState` field, registered in `fixtures/custom_reviewed_schema_additions.json`.

### 3. Panda safety (mode 39): pedal interceptor checks and reference tightenings

Files: `opendbc_repo/opendbc/safety/modes/tesla_preap_pedal.h`, `tesla_preap.h`, `tesla_preap_radar.h`.
Evidence for every number: all 600 logged segments, 1,703,610 `0x552` frames (`work/probe/pedal_w.py`, `pedal_w_all.jsonl`).
Pedal travel in those logs runs from raw 416 to 2543 on channel 1 = 21.1 to 129.2 physical units, 108 units rest to floor.

Relaxed from StarPilot `0db704125` (owner approved 2026-11-23). Each is still stricter than NAP and BogPilot, which check
nothing on `0x552` beyond a timeout and read channel 1 only.

| # | StarPilot before | This car | Now | Still caught (test) |
|---|---|---|---|---|
| W1 | Channels must agree within 0.203 units (0.19 % of travel) | Difference -3.35 to +2.49 units. It depends weakly on position: median -0.51 at rest, about 0 at mid travel. Fitted: `one - 2*two = 0.00844*one - 14.17` raw counts; every frame within 2.98 units of the fit (sd 0.86) | Agreement checked against that fitted line, tolerance **4.0 units = 3.7 % of pedal travel** | Open (raw 0), shorted (4095, 65534, 65535) or stuck on **either** channel, engaged or idle: `test_open_or_shorted_channel_on_either_side_disengages`, `test_stuck_channel_on_either_side_disengages_within_the_tolerance` (trips after 4.0 units of pedal movement), `test_agreement_boundary_around_the_measured_relationship` |
| W2 | Gas pressed if either channel > 2.0 DI | Channel 2's offset read as pressed at rest on about 1 % of frames | Driver demand from channel 1 (both references); channel 2 only in the W1 check, which stays | `test_channel2_offset_is_not_driver_demand_but_channel1_is` |
| W3 | Counter must be previous + 1 | 135 breaks, every one a single missing frame (advance 2, 35-48 ms apart). None at the 557 segment joins: they are on the bus, not a logging artifact. 132 in the first 15 s after boot, 3 mid-drive, all while idle | Advance 1 **or 2** accepted. The owner approved 1-3; 3 was never seen, so it stays rejected | Repeated (0), 3, 4, 8, 15: `test_repeated_or_jumping_counter_disengages`; frozen frame: `test_frozen_frame_replayed_forever_disengages`; stream stopped (200 ms, StarPilot's existing rule): `test_stalled_interceptor_withdraws_longitudinal_and_lateral` |
| Idle | `STATE` must be 0 | The interceptor reports `STATE` 5 (command timeout) whenever nothing commands it; BogPilot sent nothing on `0x551` while idle | `STATE` 5 accepted only while not commanding: never after an enabled command, and not once a `0x551` stream is older than 100 ms. An enabled command needs the latest `STATE` to be 0. `STATE` 5 withdraws the longitudinal permission until a new disabled frame | `test_silent_idle_keeps_lateral_and_engages_with_the_logged_sequence`, `test_state5_while_a_command_stream_is_running_is_a_fault`, `test_state5_after_an_enabled_command_is_a_fault`, `test_any_other_interceptor_state_is_a_fault` |

Idle wire behavior chosen: **silent** (nothing on `0x551` while not engaged), which is what the logged drives did: 13
engagements, each `disabled-zero` frames 20 ms apart, `STATE` 5 -> 0 within 4-45 ms, then enabled frames, a disabled frame at
the end, and `STATE` back to 5 after 196-247 ms. StarPilot's alternative (disabled frames at 50 Hz all the time) appears in
no log from this interceptor, so it is not equally proven.

Known limit of W1 + W2, accepted by the owner on 2026-11-23 (found by the independent review): with channel 1 stuck, the
driver's press is seen only through the agreement check, after 4.0 units of pedal travel (3.7 %) from a centered pair and
up to 8.0 units (7.4 %) if the pair sat at the far edge of the band when it stuck
(`test_stuck_channel_from_anywhere_in_the_band_is_caught_within_twice_the_tolerance`). Before the change that was about
0.4 units, on a check this interceptor could never pass. Both references never detect it. With channel 2 stuck, channel 1
still reports gas at 2 DI as normal.

A failed check sets `gas_pressed`, clears `controls_allowed` and the physical arm, and needs a fresh stalk pull, as before.

Tightened to match or exceed both references:

| Change | Source | Test |
|---|---|---|
| Both sensors must read at least raw 300 (channel 1) and 150 (channel 2); the lowest logged readings are 416 and 203. A pair that drops toward zero together (lost or sagging sensor supply) still agrees with itself, so the agreement check alone accepted it, as StarPilot's did before | Review finding | `test_both_channels_low_together_is_a_fault` |
| `0x552` byte 5 checksum (`0x52 + 0x05 + bytes 0..4`) validated; it was unchecked. Valid on all 1.7 M logged frames | This car | `test_bad_feedback_checksum_disengages` |
| `DI_torque2.DI_brakePedal` (`0x118` byte 1 bit 7) is a second brake source, ORed with `0x20A` | Both references | `test_either_brake_source_withdraws_and_one_releasing_does_not_clear_the_other` |
| Hands-on level 2 disengages (was 3) | NAP | `test_hands_on_level_2_disengages` |
| Steering: BogPilot's per-frame table (8/4/2.5 deg up, 9/5/4.5 down at 2/7/17 m/s) and absolute 360 deg cap, on top of the vehicle-model limits | BogPilot | `test_low_speed_steering_rate_follows_the_table`, `test_absolute_angle_cap_is_360_deg` |
| Enabled pedal command capped at raw 2500 on channel 1, on top of the calibrated bounds | BogPilot | `test_enabled_command_above_raw_2500_is_rejected_whatever_the_calibration_allows` |
| `0x2A9` byte 7 left as the patched config byte (StarPilot overwrote it with a sum) | Both references; the logged `0x2A9` ends in `0x10` | `test_tesla_preap_radar.py::test_mount_and_counter_transforms_have_independent_literal_bytes` (expected bytes changed from `...f0`/`...00` to `...10`) |

Each test was checked by loosening its rule in a scratch copy and confirming the test fails.

Not ported on purpose (StarPilot is stricter without them): donor-VIN config `0x560`, radar UDS `0x641`, bus-0 `0x2B9`,
`0x3E9`, hands-on pause, the panda pedal-calibration mode, NAP's "brake does not drop controls".

### 4. Car side: pedal, engagement, longitudinal control

Files under `opendbc_repo/opendbc/car/tesla/preap/` unless noted.

| Change | Source | Notes |
|---|---|---|
| `pedal_contract.py` `PedalFeedback`: same `0x552` rules as the panda (section 3) | This car | `commandable()` is true only with `STATE` 0; `STATE` 5 is healthy idle. Gas from channel 1. |
| `pedal_control.py`: nothing on `0x551` while idle; disabled frames while pedal cruise is wanted but not yet active (interceptor leaves its timeout, panda can grant); enabled frames only with `STATE` 0; one disabled frame to release | Logged BogPilot drives (13 engagements) | StarPilot streamed disabled frames at 50 Hz all the time. The disabled preamble lasts until the panda grants (2-3 frames in the logs); it can last longer here, for example while selfdrived is not enabled. During gas or brake the wire is silent. |
| Calibration zero = saved value - 1/factor; a calibration still at the defaults (factor 1.0, zero 0.0) is refused | Both references | `openpilot/starpilot/car/tesla/pedal_preferences.py`. StarPilot used the saved value directly, which put every command 1 DI higher. |
| Stock cruise cancelled when pedal cruise starts or stops and on every stalk press | NAP | A single pull with DI cruise armed could leave the car's own cruise engaged. |
| Brake gate: a pull with the brake held gives lateral only; the brake level (not edge) drops pedal cruise; a new double pull is needed | NAP | `engagement.py` |
| Double-pull window 400 ms (was 500) | NAP | The panda's own window stays 500 ms. |
| Brake = `DI_brakePedal` or `driverBrakeStatus`; hands-on level 2 disengages; `vEgoCluster` from `DI_digitalSpeed` | NAP (brake: both) | `stock.py`. Published `brakePressed` also stays true for any `driverBrakeStatus` other than not-applied (StarPilot). |
| Steering command clamped to BogPilot's table and 360 deg before sending | BogPilot | Evaluated at the actual speed, the panda at speed - 1 m/s, so a clamped command always passes. |
| `virtual_das.py`, `ff_table_default.py`, `constants.py`, `pedal_dynamics.py`: NAP's VirtualDAS, feedforward table, constants and zero-torque learner | NAP, copied; only the plumbing differs (no `nap_conf` singleton, zero-torque object injected) | Outer `ki` is now zero; the 7-point accel tables apply. |
| Engage: grace timed from the real control start, 0.9 DI/update take-up, `observe()` while inactive, regen under-delivery monitor | NAP `carcontroller.py` | Kept from StarPilot: final clamp to [-5, max(v)], finite-input checks, the wanted/active gates. NAP's seed at `max(feedback, zero-torque)` was replaced; see the sixth-round table below. |
| Adaptive accel ratio uses `dRel + vLead^2/5` | NAP planner | `openpilot/starpilot/car/tesla/preap_adaptive.py`; StarPilot's freshness gates kept. |

Added after the car-side safety review (fifth review, 2026-11-23):

| Finding | Fix | Source |
|---|---|---|
| No failure latch: a command error or a failed takeover was retried every 20 ms without a fault | `pedal_control.py`: any exception, a non-finite input, an interceptor that does not leave its timeout state, or commands that do not come back from the panda latch `failed`; `CS.pedal_command_failed` makes carstate treat it as lost feedback (`accFaulted`, engagement reset, new pull needed) | NAP (latch), StarPilot (fault the engagement) |
| The car accepted `STATE` 5 frames its panda rejects | `PedalFeedback` records what the controller sent and applies the panda's rule (never after an enabled command, not on a stream older than 100 ms) | Panda rule |
| Commands the panda would reject, after which its counter check rejects everything | A disabled frame is sent before the first enabled one after every period in which pedal cruise was not wanted (gas, brake, faults); the engage seed is capped at measured pedal + 4 DI (panda: + 5; superseded in the sixth round below); the encoder clamps enabled commands at raw 2450 (panda: 2500) | Panda rules; BogPilot (2450) |
| Blocked `0x551` frames went unnoticed | The panda returns every frame it sent (bus + 128); enabled commands with no return for 100 ms latch the failure | BogPilot's intent, StarPilot's transport |
| Calibration accepted any factor | Factor must be 0.82-3.0 and the resting pedal below the command cap | BogPilot |
| Engagement dropped pedal cruise only on the narrow brake signal | The FSM gets the published `brakePressed` (DI bit, or brake status anything but "not applied") | BogPilot |

Added after the sixth review round (2026-11-23, the reviews' non-blocking items treated as required):

| Finding | Fix | Evidence |
|---|---|---|
| The command ceiling used the filtered `vEgo`; the panda bounds each enabled frame by the speed table at its newest raw `ESP_B` speed (0x155) with 1 count of slack | `pedal_control.command_ceiling(vEgoRaw)` = speed table at `vEgoRaw - 0.5 m/s`. The car's raw sample can be up to two `ESP_B` frames (40 ms) older than the panda's; 0.5 m/s covers 12 m/s² over that time and costs at most 0.8 DI of ceiling | `test_commands_at_the_ceiling_while_decelerating_hard_are_never_rejected` (5 m/s² at the ceiling, the car one frame behind, nothing rejected; it fails with `vEgo` or with no margin) |
| The first enabled frame (seed capped at feedback + 3.0, plus one 0.9 DI ramp step) is rejected by the panda under this interceptor's rest noise. The panda checks it against its own newest 0x552 on both channels (+5 / -2.5 DI), which can be one frame newer than the car's. | The first enabled frame goes out unramped at min(NAP's seed max(measured, coast point), measured + 1.5 DI); VirtualDAS takes over from the next frame. It is never above NAP's seed. At speed with a coast point well above the pedal it starts lower and the grace ramp climbs at 0.9 DI per update. With the pedal above the coast point it is the measured pedal itself, where NAP's ramped first frame can be up to 2.5 DI lower; the gap is at most 2 DI (an enabled frame needs the pedal at or below 2 DI) for one 20 ms frame, and equals the driver's own pedal at that moment | Logged rest noise, 14,503 consecutive 0x552 pairs (`00000021`, `00000024`, `0000002a`; all working-hardware routes): channel 1 moves up to 67 counts (3.4 units) between frames, and channel 2 scatters around the fit independently. Share of pairs on which a first frame at feedback + c is rejected, by calibration factor: |

| Factor | c = 0 | +1.0 | +1.5 | +2.0 | +3.0 | +3.9 (old) |
|---|---|---|---|---|---|---|
| 1.0 | 0.15 % | 0.03 % | 0.03 % | 0.06 % | 1.3 % | 13.9 % |
| 1.25 | 2.5 % | 0.09 % | 0.09 % | 0.21 % | 5.5 % | 20.2 % |
| 1.5 | 9.0 % | 0.52 % | 0.37 % | 1.3 % | 9.8 % | 25.0 % |
| 2.0 | 23.7 % | 8.6 % | 5.5 % | 7.1 % | 16.5 % | 30.3 % |

Replaying 1,790 consecutive logged rest frames (`opendbc/safety/tests/tesla_preap_pedal_rest_frames.json`, raw channel counts only) through the car controller and the panda hooks, with the panda one frame ahead, rejects nothing over about 35 engagements at factor 1.0 and 1.25. These rates count only the cases where the panda already has a newer frame than the car when the first enabled frame
arrives (likely 30-50 % of engagements). A rejected first frame applies no throttle, and the echo watchdog ends the
engagement within about 120 ms, so the cost is a nuisance fault, not a safety problem. Above a factor of about 2 the
panda's first-frame window (StarPilot's own check, in neither reference) is narrower than this interceptor's noise
whatever the car does. (Superseded: the owner's factor is now known, 0.973; see "Owner decisions" below.) If it were above about 1.5, engagements would
sometimes fault at once; widening that panda window would be the fix, and that is the owner's decision.

`opendbc/safety/tests/test_tesla_preap_pedal_faults.py::test_everything_the_car_controller_sends_is_accepted_by_its_panda`
runs the real controller against the registered safety hooks, including a short driver press and a learned zero-torque
point far above the resting pedal. Changed expectation: NAP's `test_engage_reset_starts_estimator_from_measured_acceleration`
assumed the first controller update is the engage; with the disabled frame first the estimator is already warm, so the test
asserts continuity and keeps the cold-start seeding assertion on VirtualDAS itself.

Added after the closed-loop replay of card, radard, selfdrived and controlsd (seventh round, 2026-11-24, `c97447780`):

| Finding | Fix | Evidence |
|---|---|---|
| openpilot was never available on this car: the panda reports `interruptRateCan2` (FDCAN2, the radar bus), latched from boot, and StarPilot's selfdrived makes any panda fault not exempted for the platform `controlsMismatch`. NAP and BogPilot ignore panda faults except `relayMalfunction`. The CAN interrupt-rate limit (16000/s) is the same in StarPilot, BogPilot and NAP firmware | `starpilot/aol/panda_faults.py`: that bit alone is diagnostic for the admitted single-panda model-39 profiles (stock 0/2/6 and pedal 1/3/7), as StarPilot already does for named Honda, Hyundai and GM profiles. Every other fault, a mix of faults, and the interrupt rate of any other bus still block | All 600 logged segments report only this fault (99.8 % of frames). With the logged faults kept the port never engaged before the change and engages on all 13 logged engagements after it. `test_preap_panda_faults.py` (every fault type alone and mixed, profile mutations) |
| Releasing the gas while engaged was an immediate disable ("TAKE CONTROL IMMEDIATELY", 11 of 13 logged engagements). The panda drops its LONG bit on gas and keeps it off until a fresh disabled `0x551` after any interceptor STATE 5 frame; both edges reach the panda before card publishes them, and pandad's receipt is read at 10 Hz (`pandad.cc`), so selfdrived saw "LONG requested, not allowed, no override" for up to 100 ms after a release, or for one frame after the interceptor's wake frame | `selfdrived.ordinary_native_long_withdrawal`: a LONG-only denial on the admitted pedal profile (AE 32) is an ordinary withdrawal, as it already is for Ford, Honda, GM, Toyota and Hyundai; pedal cruise is a full engagement with no separate AOL latch, like ordinary Ford cruise. LONG output still stops on the first denied tick. Bounded by `starpilot/car/tesla/aol.long_denial_expired`: a LONG request the panda still denies after 1 s with no driver input is the lost-permission fault again (worst-case re-arm after a release is about 165 ms) | Replay: 0 `controlsMismatch`, every disengagement a driver action at the same time as NAP's (`work/replay2/REPORT.md`). `test_pedal_callers.py` `gas_wire` (release on pandad's read tick) and `gas_state5` (the interceptor's logged STATE 5 timeout and 40 ms wake): both fail without the change, the second already at the engagement from idle. `long_withheld`: the fault fires at 1.00 s, not before; fails without the bound. `single_pull`: lateral-only stays up (selfdrived is not "enabled", so the bound cannot apply). Every fault case now runs with AlwaysOnLateral off and on |

Safety review of the seventh round: NON-BLOCKING ONLY (two passes). Its remaining notes: a panda that grants and denies LONG
on alternate ticks with healthy feedback would restart the 1 s bound each time (no such panda path found); the bound needs
the panda's own LONG request bit, and a panda that clears its whole request mask is caught by the existing RX checks.

#### Owner decisions, 2026-11-24

- **Pedal calibration (confirmed by the harness session, 2026-11-25).** As BogPilot's
  `calib.py` consumes them (`~/op-harness/DESIGN.md` section 5.5, `models/pedal_calib.json`, read-only):
  `PedalCalibZero` = **6.062** (IQR 6.054-6.074, field `zero_gp`, INTERCEPTOR_GAS / GAS_COMMAND DBC units) and
  `PedalCalibFactor` = **0.973** (IQR 0.970-0.975, DI % per unit; assumed physical slope, not separately measured). The
  earlier 1.47 was the physical gas-onset point (`zero_onset`) and is superseded. Saved in StarPilot as
  `NAPPedalCalibZero` / `NAPPedalCalibFactor`. **To be confirmed against the device's `/data/params_bogpilot`.**
  - Coast-zero offset: the port applies `zero - 1/factor` (`pedal_preferences.py`), exactly BogPilot's
    `coast_pedal_zero` (`calib.py:175-179`) and NAP's `pedal_zero`: 6.062 - 1/0.973 = **5.034** units, raw 549 on
    channel 1. No code change.
  - Where the released pedal sits: the 1,790 logged rest frames read median **-4.55 DI** (range -6.08 to +1.28), so
    rest is 4.5 DI below coast and always under the panda's 2 DI gas threshold. (At the earlier test values, factor
    1.0 / zero 1.0 or 0.01, rest read about 0 DI and up to +6.9 DI, i.e. over the gas threshold on noise.)
  - First-frame window: the car clamps every command, the first included, to at least -5 DI, the panda's floor
    (`pedal_control.py:219, 271`), so the low resting pedal cannot put a frame under it. On 257,578 consecutive logged
    0x552 pairs (routes 00000021, 00000024, 0000002a; panda one frame newer than the car), a first enabled frame built as
    the car builds it is refused on 0.019 % (coast point 0 DI) and 0.034 % (coast point 30 DI) of the 98,911 pairs on
    which an enabled frame is allowed. Every refusal is a pedal moving 4-5 DI between two frames 20 ms apart (a foot on
    the pedal), not rest noise: at this calibration the "at or below 2 DI" range spans 6.5 DI of pedal travel instead of
    about 2, so more such pairs count. A refused first frame applies no throttle; the engagement ends within about
    120 ms. The panda check stays as it is. Script: `work/calib/first_frame.py`.
  - Tests at this calibration: `test_pedal_calibration_offset.py` (coast zero, raw 549, logged rest under 2 DI);
    `test_tesla_preap_pedal_faults.py` car-on-panda cases, including the logged rest-frame replay, now also run with it
    and the pedal released at -4.55 DI; the card-level fixture (`pedal_fixture.py`, every `test_pedal_callers.py` case)
    now uses it, and five fault cases also still run at factor 1.0 / zero 1.0. Review round 9 additions: a released pedal
    read under -6.5 DI starts at the panda's -5 DI floor and is accepted (the clamp is mutation-checked); a rest spike
    just over the 2 DI gas threshold is handled as a driver press, nothing refused; the seed = measured-pedal branch at
    this calibration (coast point -8 DI). Open (review N1): the logged rest maximum (raw 575, +1.28 DI) is about 15 counts
    under the 2 DI gas threshold; BogPilot keeps the saved zero at least rest p99 + 0.25 at capture, the port has no
    load-time check like it. Check rest noise on the first drive.
  - Safety review of the calibration and relabel round: NON-BLOCKING ONLY (two passes). Still open: five caller faults
    still run at factor 1 through card and selfdrived, the rest only at the owner's calibration (the panda-level 'unit'
    cases cover factor 1); the two new texts have no translations; the IMU going stale after "Radar Bus Fault" is
    already showing (N10/U6): closed 2026-12-02 by a test, no behaviour change. The earlier "non-deterministic" result
    was a test-run artefact: the three 2026-12-01 "passes" never ran the candidate test (two runs deselected it with
    `-k`, the third ran only a mutant), and every real run since has given the same result. With AOL lateral only, the
    takeover alert is raised once, on the frame steering is withdrawn, and stays up for its own duration with the text
    it was raised with; the IMU going stale afterwards neither re-raises nor relabels it ("Radar Bus Fault" stays up;
    event, soft disable, no immediate disable unchanged). The PERMANENT alert (after its 1 s creation delay) is re-added
    every frame and so shows the generic text while the IMU is stale (not pinned by a test; display only). `test_preap_radar_bus_rate.py`
    `test_real_selfdrived_imu_going_stale_while_radar_bus_fault_is_showing_keeps_the_showing_alert`. Closed by tests
    (2026-12-01, no behaviour change):
    the panda's 2 DI gas threshold pinned at the owner's calibration (raw counts either side of 2 DI and 1.8 / 2.2 DI);
    the -5 DI clamp with 0x552 jitter and the panda one frame ahead (pedal at -6.6 / -7.5 / -9 DI, swings of 0.3 and 1 DI,
    both phases: nothing refused), and past the margin (-9 DI swinging 3.4 DI): either accepted or, when the panda's newer
    frame is the low one, the first frame and every enabled frame after it are refused, the car reports the pedal command
    failed within about 120 ms and the panda withdraws longitudinal only.
  - **Device-inferred calibration (2026-12-02, not chosen yet).** The harness inferred what the device actually stored
    from BogPilot's own behaviour (`~/op-harness/models/pedal_calib_device.json`, commit 8dbcebf): first enabled 0x551
    raw 550 on 7 drives (coast zero in [5.0797, 5.1305)), gasPressed bracket [7.0608, 7.1116): factor **1.0095**
    (plausible 0.984-1.036), saved zero **6.0956**, coast zero 5.105 (raw 550). The round-9 checks re-run at it
    (`work/calib_v2/REPORT.md`): rest median -4.79 DI, range -6.38 to +1.26 DI, margin to 2 DI 0.74 DI / 15 counts
    (first pressed raw 590, as at 0.973); first-frame refusals 23 (0.023 %, coast 0 DI) / 39 (0.039 %, coast 30 DI) of
    98,911, none at rest. Over the whole factor range: rest max +1.20..+1.32 DI (never over 2 DI), refusals
    0.019-0.045 %, none at rest; at factor 1.036 the logged rest minimum is -6.53..-6.58 DI, so a few logged frames take
    the -5 DI clamp path (tested, nothing refused). Correction: at coast 0 DI a few refusals are a pedal held slightly
    pressed (channel 1 -0.6..+2 DI), not a moving one; still none at rest. Tests now run at both 0.973 / 6.062 and
    1.0095 / 6.0956 (car-on-panda, logged rest-frame replay, U5' gas-threshold pin, N9 clamp, every caller fault through
    card/selfdrived/controlsd, the startup record, the coast-zero test); the panda-level tests also at the range ends
    (0.984 / 6.0960 and 1.036 / 6.0956). No production change.
  - Startup record of the loaded calibration (2026-12-01, owner request: "the first log shows the loaded values").
    `starpilot/car/tesla/pedal_calibration_log.py`, called from `card.py` right after the pedal startup install, for this
    car only: one `cloudlog.event('tesla_preap_pedal_calibration', error=True, ...)` per card start with the five
    `NAPPedal*` values as read (strings, `None` if absent), the derived coast zero (`zero - 1/factor`, float32) and its raw
    channel-1 count, the calibration actually installed (factor, coast zero, bus) or `None`, the mode (`pedal_active`,
    `stock_cruise`, `dashcam_only`) and, for `dashcam_only`, the reason (`pedal_preferences.read_pedal_settings` now names
    each refusal: `enabled_unreadable`, `unreadable_or_changing`, `calib_not_done`, `bad_can_bus`, `default_calibration`,
    `factor_out_of_range`, `calibration_invalid`, `zero_at_command_limit`, `unparsable_or_read_error`; `not_admitted`
    when the pedal settings were fine but the car or radar configuration was not). ERROR level so that logmessaged also
    puts it on `errorLogMessage`, which loggerd keeps in the qlog (`logMessage` is rlog-only), like car_helpers'
    `fingerprinted` record (in the owner's logs that one is in segment 0, before the first `carParams`, in rlog and qlog).
    The raw `NAPPedal*` params are not in the logs otherwise (not in `initData.params` of any logged route). Diagnostic
    only: no check, fallback or default changed; the reason field is excluded from comparisons. Tests:
    `test_pedal_calibration_log.py` (real card startup in each mode, each refusal reason, no record or param read for
    other cars).
  - Closed-loop replay, all 600 segments, both trees at this calibration (`work/replay2/out_cal`, `tables_cal.md`;
    the earlier runs used factor 1.0 / zero 0.01): engagements 12 port / 13 NAP and disengagements 3 / 5, all driver
    actions, as before; 0 `controlsMismatch`, 0 `sensorDataInvalid`; refused 0x551 frames 2 -> **0**. Longitudinal
    time rose from 15,014 to **27,200** frames for the port and from 20,406 to 27,312 for NAP (now within 0.4 % of each
    other), and NAP's gas-override lateral episodes fell from 6 to 1: at the placeholder calibration the resting
    pedal's noise read above the 2 DI gas threshold, which both trees treated as a driver press.
- **Radar-bus interrupt-rate fault: exemption kept, threshold not changed.** The rates are logged per IRQ
  (`pandaStates[].canState1.irq0CallRate/irq1CallRate`, 600 segments, 698,000 samples). With the car's safety mode active
  (more than 2 s after leaving ELM327) bus 1 runs at a median of 1,315 interrupts/s per IRQ, 1,564 at most; the limit is
  16,000. The fault comes from 86 error storms, each 30,000-42,000 errors in 1.6-2.2 s, peaking at 18,800-21,551/s. In every one
  the panda has a frame queued on bus 1 and nothing acknowledges it (`rx` 0-350 during the storm), so each retry is an error
  interrupt. **All 86 happen in safety model 3 (ELM327, param 0 or 1), i.e. during fingerprinting and the firmware query,
  before openpilot or the panda knows which car this is**; none happens in the car's mode (its 28 small error bursts stay
  under 1,462/s). The bit is not permanent (`PERMANENT_FAULTS` is 0): the firmware only records it, and it stays set until
  the panda reboots, so 27 of the 43 routes started with it already set from an earlier drive. A threshold for this car
  would take effect only when safety mode 39 is set, after the bit has already latched; making it effective would mean
  raising the FDCAN2 limit for every car, or clearing a latched fault on a mode change. Neither is acceptable, so the
  exemption stays as it is. Since the eighth round a live check on the reported bus-1 rate stands in for the bit once the car's
  mode is active (below).
- **Low-speed radar override:** stays on, as in NAP.

#### Eighth round (owner-approved, 2026-11-24)

| Change | Behavior | Evidence |
|---|---|---|
| **Live radar-bus interrupt-rate bound** (`starpilot/car/tesla/radar_bus_rate.py`, hooked in `selfdrived`). Stands in for the exempt panda bit once this car's safety mode is active. Neither reference has it. | Reads the per-IRQ call rates pandad reports for bus 1 (`pandaStates[0].canState1.irq{0,1,2}CallRate`, each the firmware's count over its previous 1 s window). Only for the admitted pre-AP profiles, and only while the panda reports exactly the configured safety model and param; ignores the first 2.1 s after the mode change (the windows that still count pre-mode traffic). Trips when the highest of the three rates stays above **4,000/s** (2.5 times the logged maximum) for 1.3 s, i.e. in two consecutive firmware windows (one window stays visible for at most 1.0 s in the logs, two for 1.8 s); clears after 1.3 s back under the bound. On trip: `sensorDataInvalid` (no entry, soft disable on both axes; not in the AOL longitudinal-only or availability lists). With pedal cruise engaged: the ordinary 3 s soft disable, never an immediate disable. With AOL lateral only (selfdrived not engaged): StarPilot withdraws AOL steering at once on any soft-disable event, with "TAKE CONTROL IMMEDIATELY / Sensor Data Invalid" (existing AOL behaviour; **owner decision 2026-11-24: kept**, AOL semantics are not changed in this port). The event is shared with the IMU check; the trip writes its own log entry, `tesla_preap_bus1_interrupt_rate`, and (owner request, 2026-11-25) the driver sees its own text, "Radar Bus Fault" ("TAKE CONTROL IMMEDIATELY / Radar Bus Fault", "openpilot Unavailable / Radar Bus Fault", "Radar Bus Fault / Radar CAN Bus Overloaded"). Display only: `radar_bus_rate.relabel` copies the `sensorDataInvalid` alerts just before the alert manager, only while the bus-1 bound is tripped and the IMU check is not also firing (then the generic text stays). An alert that is already showing keeps its text while it stays up, so the source that raised the event first decides it (both texts name a real cause); the event, its no-entry and soft-disable behaviour and the AOL handling are unchanged. A separate event name would need a schema enum change (reviewed-schema fixtures, upstream-sync conflicts), so it was not used. Detection delay 1.4-3.5 s accepted by the owner, 2026-11-25. | `test_preap_radar_bus_rate.py`: normal and exactly-at-bound rates never trip; sustained runaway on each IRQ at 4,001, 8,000 and 21,551/s trips and recovers; spikes inside one window (0.1-0.9 s, any strength) and a 0.24 s storm-level spike across a window boundary do not trip; the logged identification-storm shape across the mode change does not trip, a 0.3 s one can (documented); report jitter (-20/+60 ms) and 5 % missed reports: one window never trips, two always do; after a mode drop mid-drive the settling applies again; other modes, other cars and unqualified profiles never trip; real selfdrived, stock-cruise AOL. `test_pedal_callers.py` `bus1_runaway` (real card, selfdrived, controlsd, pedal cruise engaged, 12 cases): trip 1.30-1.32 s after the reported rate goes up, 3 s soft disable, no immediate disable, a new double pull during the trip does not engage, nothing commanded after the disable. 14 mutations, all caught (the first run missed two; both tests were fixed). |
| **Detection delay** | The panda reports a window's count only after the window ends, and a trip needs two windows. From the start of a storm-level runaway to the event: **about 1.4-2.5 s** (up to about 3.5 s for a rate only just above the bound), then the 3 s soft-disable countdown when engaged. This is longer than the "about 1 s" the owner asked for: a window's count only exists once the window has ended, and telling a sustained runaway from a brief spike needs a second window. A strong burst shorter than about 0.27 s never trips; one of 0.3-2 s may or may not, depending on how it falls across the windows. The panda bit it replaces was instantaneous, but it was latched on every drive anyway. | Unit tests bound the delay. Logged pandaStates timing (333,000 car-mode reports): 0.100 s median interval, no gap over 150 ms; one window visible for 0.9 s (at most 1.0 s, 7 of 33,000 windows). |
| **Validation, no false trips** | 0 trips | Offline, the monitor over every logged pandaState (43 routes, 333,490 car-mode reports, 3,916 of them in the first 10 s after a switch into car mode): 0 trips. Had the identification storms happened in car mode, 11 of them would have tripped. Closed-loop replay of all 600 segments (`work/replay2/out_r8`, logged bus-1 rates passed through, zeroed while the logged panda was still in ELM327): 0 `sensorDataInvalid`, and no other change against the previous run (same 13 engagements, same 4 disengagements, no event or alert onset differences after the first 3 s). The replay ran at the first sustain value (1.05 s); 1.3 s can only remove trips. The replay runs the owner's pedal profile, so the stock-cruise warning path is covered by the tests only. |
| **Stock-cruise radar warnings** (`card.py` -> `pedal_events.stock_radar_companion`; `stock_events.StockCruiseConsumer` polls a radar-only `PedalStatusConsumer`). | With the radar configured (stock profiles 2 and 6), card publishes the receiver status in `starpilotCarState` as in pedal mode, and selfdrived shows "Radar Not Ready" / "Radar Silent", "Using Camera Lead", as a warning only; the pedal chimes and regen prompt stay pedal-only. Profile 0 (no radar) publishes nothing and shows nothing. Pedal profiles unchanged. | `test_preap_stock_radar_warning.py`: real receiver states (not ready, healthy, silent) for 2 and 6; 0 silent; pedal profiles keep their own path; stale, re-stamped or invalid status not shown; real selfdrived with AOL lateral: the warning appears, steering stays, no soft-disable, immediate-disable or no-entry event. |

**Possible future improvement (owner, 2026-11-25: leave as is for now, revisit after real drives):** the
identification storms come from openpilot's VIN query (`0x7DF 03 22 F1 90`) and the firmware queries going out on bus 1
in ELM327 mode before the radar is up; nothing acknowledges them. StarPilot already has a Tesla path that queries bus 0
only (`car_helpers.fingerprint(known_tesla_bus0)` / `tesla.discovery.normal_bus0_topology`), but its passive layouts need
the AP1 camera frames 0x488 / 0x2B9 on bus 2, which this car does not have (bus 2 carries only the pedal's 0x552). A
pre-AP layout (the HW1 bus-0 frames, no DAS frames on bus 2) would route this car to the bus-0 path and stop the storms at
the source; it touches shared identification code and needs proof that the car still identifies correctly from bus 0.

Safety review of the eighth round: NON-BLOCKING ONLY (two passes). Changed after the first pass: sustain 1.05 -> 1.3 s
(report jitter), real delay documented, separate log entry on a trip, tests for jitter, missed reports, a boundary burst,
re-arming after a mode drop, and no entry while tripped. Open, for the owner: the delay is longer than the "about 1 s"
asked for (see the delay row); the driver sees the generic "Sensor Data Invalid" text; while tripped, a generic
`commIssue` is not raised (same severity, only the diagnosis is lost); the stock-cruise radar warning needs an AOL intent
session, as the existing pedal path does. Untested: lateral and pedal output during the 3 s soft disable with pedal plus
AOL, and the trip staying latched in selfdrived if pandaStates stops arriving.

Kept from StarPilot although NAP differs (stricter): `steerFaultTemporary` while the EPAS reports `EAC_INHIBITED` (NAP: never).
On this car the EPAS idles in `EAC_AVAILABLE` (678,000 frames) and reports `EAC_INHIBITED` with error 3 or 4 on 56,000
frames while not steering, so NAP's "inhibited is the idle state" deadlock does not apply in general; whether lateral can
start from one of those inhibited periods is not known from the logs.

Not ported: NAP's pedal authority FSM and "keep lateral on pedal loss" (StarPilot faults the whole engagement), the
`/data/vdas_ff_table.json` override (no live file reads in controllers), the planner-side regen demand check, hands-on
pause, follow-distance dial, stalk-tap lane changes and `0x3E9`, donor VIN, `NAPForcePreAP`, the upside-down radar option.

Tests: `car/tesla/tests/test_preap_pedal_car.py`, `test_preap_virtual_das.py` (85 of NAP's 100; the 15 left out test the JSON
override), `test_preap_vdas_grade_control.py` (53), `test_preap_engage_grace.py` (7), `test_preap_accel_limits.py` (7),
`test_preap_pedal_authority.py` (15: zero-torque learner and regen prompt cases),
`openpilot/starpilot/car/tesla/tests/test_pedal_calibration_offset.py`, `test_preap_longitudinal_tuning.py`.
Changed expectation: `test_pedal_planner.py` outer integral gains `.05/.08/.1/.15` -> `0` (NAP).

### 5. Process replay against NAP (criterion 3)

`card` replayed on every logged segment by the port (`09dfac12d`) and by NAP (`e702d13397`), same pedal and radar settings,
`carState` compared frame by frame (`work/replay/`, results `out2/*.cmp`). The port fingerprints from the logged CAN; NAP is
forced with `NAPForcePreAP`. NAP's wall-clock stalk timing is paced at 10 ms per frame in the replay driver, otherwise a fast
replay turns every pair of pulls into a double pull.

600 segments: 578 compared (3,379,632 frames, identical frame counts and timestamps), 22 not replayable by either tree
(20 in routes with no `carParams` message in any segment, 2 with too few CAN frames to fingerprint).

Identical on every frame: `vEgo`, `vEgoRaw`, `aEgo`, steering angle, rate and torque, `steeringPressed`, `gearShifter`,
`doorOpen`, blinkers, `canValid`, `canTimeout`, `cruiseState.available`, `stockAeb`, `espDisabled`.

| Field | Frames differing | Why |
|---|---|---|
| `vEgoCluster` | 57.5 % | The port publishes the dash speed; NAP's `carState` carries 0 in replay. |
| `standstill` | 42.8 % | Port: speed below 0.1 m/s. NAP: only the DI's cruise STANDSTILL state, which a pre-AP car never reports. StarPilot's value kept. |
| `seatbeltUnlatched` | 21.0 % | Port reads the buckle (`0x201`); NAP hard-codes latched. All in parked or unbuckled segments. StarPilot's check kept. |
| `steerFaultTemporary` | 3.4 % | Port sets it while the EPAS reports `EAC_INHIBITED`; NAP never does. StarPilot's check kept. |
| `cruiseState.enabled`, `.speed` | 0.18 %, 0.23 %, in 11 and 20 segments | Always port disengaged where NAP stays engaged. Ten segments: a stalk CANCEL that NAP's 600 ms window ignores as an echo (`buttonEvents` `cancel` vs `unknown`, 23 frames). The logged CANCELs include BogPilot's own spoofed ones, which the port cannot recognize as its own in a replay. One segment (`00000021` seg 21): the segment starts with the stalk already pulled and the port's pedal feedback needs two frames before it allows an engagement. |
| `accFaulted` | 0.05 %, first 1-3 frames of each segment | The port starts fail-closed until two valid `0x552` frames have arrived. |
| `brakePressed`, `gasPressed`, `steerFaultPermanent` | under 0.01 % each | First frames of a segment (fail-closed start), EPAS status 4 at boot, and short runs around edges (longest: `gasPressed` for 17 frames in `00000008` seg 5, port pressed, NAP not). These were classified by where they occur, not examined one by one. |

No field differs in the direction of the port being engaged, or reporting no fault, where NAP is not.

card, radard, selfdrived and controlsd together, closed loop, against NAP on all 600 segments (`work/replay2/REPORT.md`).
Plain `process_replay` cannot run StarPilot's selfdrived on these logs (they have no AOL safety wire), so each tree's own
card, radard, selfdrived and controlsd are stepped in lockstep with its own libsafety as the panda, pandad's 10 Hz receipt
modelled, and the interceptor's STATE derived from that tree's own `0x551` frames. The first run (`7ee687018`) found the
two problems fixed in the seventh round above. On `c97447780`, keeping the logged panda faults: 0 `controlsMismatch`;
port disengagements are driver actions at the same moments as NAP's; differences are the intended stricter ones (radar
gating, seat-belt check, 360 deg steering cap, the panda's gas rule) or replay artifacts. Limits: open loop (BogPilot's
drive), pandad modelled not run, pedal calibration not in the logs (factor 1.0 used), only 13 logged engagements.

## Checks removed

| Check | Was | Now | Why |
|---|---|---|---|
| `0x552` exact two-channel agreement | 0.203 units | 4.0 units around the measured relationship | W1 above |
| Gas from either channel | max of both | channel 1 | W2 above |
| `0x552` counter + 1 | exact | + 1 or + 2 | W3 above |
| Interceptor `STATE` must be 0 | always | 0, or 5 while not commanding | Idle above |

Behavior replaced (not a safety check): StarPilot's immediate radar track retirement on an incomplete cycle, see section 2.

## Adaptations for StarPilot/FrogPilot infrastructure

None yet.
