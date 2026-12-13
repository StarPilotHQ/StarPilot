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

PR stays **draft** until (4) is done.
