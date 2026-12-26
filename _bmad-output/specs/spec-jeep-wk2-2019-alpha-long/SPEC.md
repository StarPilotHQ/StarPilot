---
title: Jeep WK2 2019 Alpha-Long Port
slug: jeep-wk2-2019-alpha-long
companions:
  - envelopes.md
sources: []
assumptions:
  - DAS_3 ACC_DECEL sign matches observed stock ACC (negative brake, positive accel request).
  - Pacifica fusion radar DBC scales apply to WK2 2019 EU CRD (20/20 track addrs present on bus 1).
  - Standstill/hold/resume envelopes can start from existing Jeep brake-hold bounds until ACC-to-stop logs arrive.
open_questions:
  - Exact ACC_GO / ACC_STANDSTILL bit timing on this WK2 pending Alexey ACC-to-stop capture.
---

# Jeep WK2 2019 Alpha-Long Port

## Why

StarPilot supports WK2 2019-21 as `JEEP_GRAND_CHEROKEE_2019` (US 3.6 gas) and `JEEP_GRAND_CHEROKEE_2019_EU_CRD` (EU CRD Overland air). Alexey’s car needs admin-reviewable alpha-long so OP can own longitudinal while engaged, fuse OEM radar with vision, and keep OEM AEB/radar alive. firestar will merge only a lean community PR.

## Capabilities

- **CAP-1** Enable alpha-long toggle for WK2 2019 only.
  - intent: Show and honor Experimental/Alpha Longitudinal for this fingerprint.
  - success: `alphaLongitudinalAvailable=True`; with alpha on, `openpilotLongitudinalControl=True` and `pcmCruise=False`; with alpha off, stock ACC retained.
- **CAP-2** Cooperative DAS_3 longitudinal actuation.
  - intent: While alpha-long engaged, command gas/brake via DAS_3 within measured OEM envelopes.
  - success: Moving accel/decel follows planner within locked caps; cancel/gas/brake/gear withdraw; disengaged, stock ACC keeps DAS_3 except the standstill-hold bridge.
- **CAP-3** OEM radar as an aide (alpha long only).
  - intent: Parse stock radar tracks into `radarTracks` alongside vision **without** reintroducing #26842 false planner FCWs.
  - success: `wk2_radar.py` drops slot-hopping/multipath phantoms; radard only refines vision leads; the stationary-object cap brakes only when vision confirms (`require_vision`); radar ECU never disabled.
  - fallback: `radarUnavailable=True` unless every track address is in the bus-1 fingerprint, so a missing or unusable radar is ignored instead of raising `radarFault`.
- **CAP-4** Jeep Brake Hold Galaxy toggle.
  - intent: Eligible WK2 can toggle Jeep Brake Hold when stock ACC (alpha long off).
  - success: `_feature_authority("vehicle")` uses Chrysler `brake_hold_supported`.
- **CAP-5** Lateral stability hygiene.
  - intent: Reduce high-speed ping-pong risk on this platform.
  - success: Jeep PID high-speed gains reduced vs prior; no torque-limit increase.
- **CAP-6** Admin-ready lean delivery.
  - intent: PR contains only modified port files + required tests/docs.
  - success: Checklist evidence, safety tests green, rollback = disable alpha long.

## Constraints

- Must not violate panda safety / DM / dual-long-owner rules.
- LONG safety param distinct from Jeep brake-hold word `4`.
- AOL stock-ACC admission must still work when alpha long is available but off.
- StarPilot-only; no OpenClaw.
- Preserve OEM AEB/FCW message classes beyond existing Chrysler safety.

## Non-goals

- Alpha long for all Chrysler/Ram platforms in this PR.
- Dual stock+OP DAS_3 command owners beyond the bus-0 radar frames that cannot be blocked (gap 4 residual).
- Disabling the forward radar ECU.
- Waiting on ACC-to-stop logs before first implementation.

## Success signal

Device with alpha long on engages OP long in a controlled area using vision+radar leads, respects cancel/pedals, shows Jeep Brake Hold when alpha off, and PR diffs only the touched port surface for firestar review.

## Gap status (2026-11-28 logs: routes `0000000b`, `0000000e`)

1. **Closed — stop/hold/resume.** Six stock-ACC stops, all held and resumed with no driver input (holds 1.4–45.4 s). Stock sets `ACC_STANDSTILL` ~2–4 s before the stop, steps `ACC_DECEL` to −2.0 ~0.2 s after, times out after ~2 s (`ACC_ACTIVE`→0, 0x346=0x13); OP 100 Hz −2.0 frames bridged every hold (ESP_2 `DAS_REQ_ACTIVE` ~97–100%). Resume: ~120 ms `ACC_GO`, motion 1.2–1.7 s later. Envelopes rebuilt (see `envelopes.md`).
2. **Closed — not implementing DAS_4 TX.** Stock DAS_4 set speed already follows the stalk (+1 km/h per click; `ACC_STATE` 3/4) because stock ACC engages on the same buttons. DAS_4 has no counter, so injection would flicker, and it carries FCW bits. Limitation: HUD shows the stock set speed if OP's target diverges.
3. **Closed — radar is a vision-confirmed aide (see CAP-3).** Raw track parse reproduces #26842 (2,620 in-path TTC<2.5 s ghost samples over 580 s with no real lead), so tracks never create a lead or a brake on their own. OEM FCW (0x346 bit5) → `stockFcw` + yield; firm stock ACC braking (< −1.0 m/s²) is a floor on OP while moving.
4. **Open — next on-device alpha-long smoke.** The 2026-11-29 drive (routes 00000011, 00000012, 00000017, 00000019) engaged alpha long and exposed two DAS_3 owners, SET+/RES blocked on the first engage, a ~6 m stop that closed to ~2.5 m, a stock standstill bit delaying launch, and one-line centering that followed a guessed line. Those are fixed in this branch and still need a drive. `minSteerSpeed` stays 17.5. Engine FW `68422857AD` exact-matches `JEEP_GRAND_CHEROKEE_2019_EU_CRD` (eu_crd_overland_air: 2522 kg / 570 Nm); other WK2 engine FW → `JEEP_GRAND_CHEROKEE_2019` (us_36_gas: 2153 kg / 353 Nm). Shared Nov 28 accel/torque feedforward lives in `wk2/platform.py`. Since then (2026-12-06):
   - **Camera handoff (safety param LONG_CONTROL=32 only).** Panda blocks the camera's LKAS_COMMAND/DAS_6 only while openpilot sent LKAS_COMMAND in the last 100 ms, so startup, CAN errors and a stalled host fall back to factory lane keeping instead of an EPS fault. Param 4 (brake hold) keeps static blocking; bit 16 is Pacifica Hybrid Eco on 7.1. Carcontroller re-enters from zero torque behind the EPS re-enable lockout after a gap.
   - **Disengaged standstill hold** is accepted by the panda only with the car stopped and no pedal pressed.
   - **Post-drive logging (rlog `logMessage`).** carlog `wk2 long: <prev> -> <state>` on every yield, floor, stale DAS_3 and hold edge; cloudlog event `jeep_stationary_cap` on every off/brake/hold/creep edge.
   - Residual: while engaged, our DAS_3 follows each stock radar frame on bus 0 (the radar cannot be blocked there), so DAS_3 has two senders by design.
5. **Out of scope — auto high beam.** No high-beam use in any route (DAS_6 `AUTO_HIGH_BEAM_ON`, BCM high-beam bits constant).

## 7.1.3 status (2026-12-21)

This branch is rebased onto **StarPilot 7.1.3** (`stable` `fe2b7d289`, `DISPLAY_VERSION=7.1.3`). Pacifica Hybrid Eco, Camry highway damping, and 7.1 Chrysler AOL / brake-hold plumbing stay as 7.1.3 shipped them. WK2-only flags remain `LONG_CONTROL=32` and `ALPHA_LONG_AVAILABLE=128`.

Shipped DAS_3 path:
- StarPilot owns DAS_3 while bus 0 is healthy. One `0x1F4` per stock radar counter, requested once the stock frame is 3–12 ms old. A first sighting under 3 ms waits only until that gap opens. Panda accepts the frame from 3 ms to 16 ms after the stock frame, rejects a second TX for the same counter, and rejects any counter other than stock+2.
- Stock ACC takes DAS_3 back only for OEM FCW / `COLLISION_BRK_PREP`, an ACC fault, or the bus-0 CAN health latch (`wk2CanLongYield` / `wk2CanBusLost`).
- SET+, SET−, and RES engage. Stock DAS_4 is the SET source of truth: HUD/`speedCluster` mirror the cluster set, and SLC may only lower a planner ceiling.
- EU cluster speed comes from `UNKNOWN_340` `SPEED_DIGITAL` as kph. The planner converts the cluster set into wheel-speed space with the observed cluster/wheel ratio.
- After a full stop StarPilot holds −2.0 m/s² and resumes when the lead moves. ExperimentalMode stays on the 7.1.3 default; this port no longer forces it off.
- P5 CEM debounce stays gated. 7.1.3 no longer lets CEM override `experimentalMode`, so the Dec 13 `cem_stop` path is gone.
- P6 follow-policy pack is written once at WK2 fingerprint while saved profiles are still the generic native/eco document. Named Close/Medium/Far now rise with speed; `legacy_*` keeps the old flat gaps. Reset to Native restores StarPilot Default following and Comfort deceleration.
- Comma four uses the 7.1.3 paired H7 panda. Bus-0 error IRQs latch CAN health on both safety engines so the next DAS_3 decision cannot disagree and trip the redundancy fault.

Comma four parked smoke on 2026-12-21: off-car come-up reached 7.1.3 and stayed offroad with ignition off. The first ignition-on start fingerprinted `JEEP_GRAND_CHEROKEE_2019_EU_CRD` and went onroad, then host CAN delivery failed (`canValid` false, `CAN Bus Disconnected`). After the car was turned off, pandad recovered and reflashed the debug panda. The second parked start held: exact EU CRD fingerprint, alpha long on, Chrysler safety 9/32, P6 pack written, live DAS_3 `0x1F4`, `canValid` true, no alert. ACC stayed off, so SET/RES engage and control-when-commanded were not run. Wave 0 (`wave0-bench-gate.md`) is still open.

CI gap: `log.capnp` adds core `EventName` values `wk2CanLongYield @107` and `wk2CanBusLost @108`. Schema policy pins `log.capnp` and forbids those core additions. Runtime alerts work. The policy-compliant fix is to drop the core `EventName` additions, carry WK2 health on an existing custom carrier, and keep driver alerts on existing EventNames with WK2 wording. Do not relax `schema-policy.json`.

## 2026-12-25/26 road smoke and 2026-12-27 deploy

Comma four road drives on 2026-12-25 and 2026-12-26 (MSK) used the 2026-12-21 gap path: one DAS_3 on the next 10 ms cycle, panda minimum 2 ms, no late ceiling. That path failed the road gate.

- Alpha long on crashed selfdrived three times: 2026-12-25 02:37:48 (route 51 deleted), 2026-12-26 17:57:16 (route `0000005f`, engage about 24.7 s at about 51 km/h), and 18:08:54 (route `00000060`, engage about 1.4 s at about 68 km/h). Each crash was `lead.status` on cereal `LeadData`, which has `present` and no `status`. After selfdrived died, `carControl.longActive` stayed true and the UI asked for a reboot while stock ACC continued.
- Accepted alpha-long echoes landed about 17–20 ms after the stock radar frame. Bus 0 went error-passive. Route `00000060` accepted 69 of 71 TX frames and still tripped in 1.4 s.
- Route `0000005f` rubberbanded: lead about 23 m, speed 51 → 33.5 → 42 km/h. Stock ACC stayed active and commanded torque up to 463 Nm while StarPilot was braking. Early TX was mostly blocked, so the ESC saw mixed commanders.
- Alpha long off kept lateral control and stock ACC. Route `00000061` ran about 34.6 min with TEC 0. Route `00000063` ran about 85 min.
- With alpha long off, the first lead stop held. On a later stop the lead moved a little and stopped again: hold re-armed, stock ACC dropped about 0.9 s later, TEC reached 161 / error-passive, and the car crept. The first hold on that drive kept TEC 0.
- Lead-departing chimed with stock ACC off. The radar still sends factory DAS_3 at 50 Hz with ACC off, and with Jeep Radar Assist off.

Fixes now in this tree, deployed to the comma four on 2026-12-27 and not yet road-tested:
- Yield alert uses `lead.present`. A broken alert callback is skipped so selfdrived stays up. If WK2 alpha long is active and `selfdriveState` is not seen, alive, and valid, card clears `longActive` only.
- Host TX waits until the stock frame is 3 ms old, then sends once inside 3–12 ms. Replay keeps the passed clock and does not sleep. Pending is kept until a cycle actually transmits, so a hold can still send on the same counter.
- Panda accepts DAS_3 from 3 ms to 16 ms after stock, and brake-hold TX is one frame per stock counter inside that same window. Hold publishes `brakeHoldActive` while alpha long is selected.
- Lead-departing sounds only while cruise, brake hold, or `longActive` is keeping the car stopped.
- Jeep Radar Assist (`JeepWk2RadarAssist`, default on) chooses the lead source. Off sets `radarUnavailable` and uses camera leads only. Neither setting stops the radar DAS_3 transmitter. Full removal of the second DAS_3 sender needs a hardware intercept between the radar and the car bus.

2026-12-27 comma four deploy: tree `local/wk2-gap-smoke-2026-12-27`, panda `DEV-b77db902`, alpha long on, experimental mode on, brake hold on, radar assist on, updates disabled. After reboot the device was offroad, ignition off, panda faults 0, UI/manager/pandad running. On-road SET/RES, gap timing, second-stop hold, and start-and-go are still unproven on this build.

PR stays **draft** until the next alpha-long road smoke and the Wave 0 road gate are done.
